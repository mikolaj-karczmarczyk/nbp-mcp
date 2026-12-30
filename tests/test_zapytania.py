"""Testy narzędzia query_sql: odczyt, próby obejścia zabezpieczeń, limity, błędy, format i opis (baza w tmp_path)."""

import asyncio
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import tresc_bledu, wywolaj

import server
from nbp_mcp import formatowanie, klient, zapytania
from nbp_mcp.baza import polacz, utworz_baze

NIESKONCZONE = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT max(i) FROM n"
CIAG = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n LIMIT {ile}) SELECT {co} FROM n"


@pytest.fixture
def sciezka(tmp_path, monkeypatch):
    """Baza z kursami A i C oraz złotem, podstawiona narzędziu zamiast data/nbp.db."""
    sciezka = tmp_path / "nbp.db"
    utworz_baze(sciezka)
    db = polacz(sciezka)
    with db:
        db.execute(
            "INSERT INTO meta_load (id, started_at, source, params, status) "
            "VALUES (1, '2026-12-15T12:00:00', 'test', '{}', 'ok')"
        )
        db.execute("INSERT INTO dim_currency (code, name) VALUES ('EUR', 'euro'), ('USD', 'dolar amerykański')")
        db.execute(
            "INSERT INTO dim_nbp_table (id, table_type, table_no, effective_date, trading_date, load_id) VALUES "
            "(1, 'A', '241/A/NBP/2026', '2026-12-14', NULL, 1), "
            "(2, 'A', '242/A/NBP/2026', '2026-12-15', NULL, 1), "
            "(3, 'C', '242/C/NBP/2026', '2026-12-15', '2026-12-14', 1)"
        )
        db.execute(
            "INSERT INTO fact_mid_rate VALUES (1, 'EUR', 4.25), (1, 'USD', 3.75), (2, 'EUR', 4.27), (2, 'USD', 3.7)"
        )
        db.execute("INSERT INTO fact_bid_ask_rate VALUES (3, 'USD', 3.9876, 4.0682)")
        db.execute("INSERT INTO fact_gold_price VALUES ('2026-12-14', 512.34, 1)")
    db.close()
    monkeypatch.setattr(server, "DOMYSLNA_SCIEZKA", sciezka)
    return sciezka


def tabela(odpowiedz: str) -> list[str]:
    """Nagłówek i wiersze wyniku; błąd zamiast wyniku nie ma tej części."""
    assert odpowiedz.startswith("Dane w bazie:"), odpowiedz
    return odpowiedz.split("\n\n", 1)[1].split("\n")


# --- działanie ---

@pytest.mark.parametrize(
    "sql, oczekiwane",
    [
        ("SELECT mid FROM v_mid_rate WHERE currency_code = 'EUR' ORDER BY effective_date", ["mid", "4.25", "4.27"]),
        (
            "SELECT * FROM v_gold_price",
            ["effective_date | price | usd_effective_date | usd_mid | price_usd", "2026-12-14 | 512.34 | NULL | NULL | NULL"],
        ),
        ("SELECT trading_date, bid, ask FROM v_bid_ask_rate", ["trading_date | bid | ask", "2026-12-14 | 3.9876 | 4.0682"]),
        ("WITH e AS (SELECT mid FROM v_mid_rate WHERE currency_code = 'EUR') SELECT count(*) AS n FROM e", ["n", "2"]),
        (CIAG.format(ile=4, co="sum(i) AS s"), ["s", "10"]),
        (
            "SELECT mid - lag(mid) OVER (ORDER BY effective_date) AS zmiana FROM v_mid_rate WHERE currency_code = 'EUR'",
            ["zmiana", "NULL", "0.02"],
        ),
        ("SELECT 1 AS x; -- komentarz", ["x", "1"]),
        ("SELECT 1 AS x WHERE 0", ["x"]),
        ('SELECT "price" FROM "v_gold_price"', ["price", "512.34"]),
        # Z opisu narzędzia: przy max() pozostałe kolumny pochodzą z wiersza z najnowszą datą.
        (
            "SELECT currency_code, max(effective_date), mid FROM v_mid_rate WHERE table_type = 'A' GROUP BY currency_code",
            ["currency_code | max(effective_date) | mid", "EUR | 2026-12-15 | 4.27", "USD | 2026-12-15 | 3.7"],
        ),
    ],
)
def test_odczyt(sciezka, sql, oczekiwane):
    assert tabela(server.query_sql(sql)) == oczekiwane


def test_pelna_odpowiedz(sciezka):
    assert server.query_sql("SELECT currency_code, mid FROM v_mid_rate WHERE effective_date = '2026-12-15'") == (
        "Dane w bazie: A 2026-12-14 – 2026-12-15, B brak danych, C 2026-12-15 – 2026-12-15 "
        "(notowania 2026-12-14 – 2026-12-14), złoto 2026-12-14 – 2026-12-14.\n"
        "Wierszy: 2\n"
        "\n"
        "currency_code | mid\n"
        "EUR | 4.27\n"
        "USD | 3.7"
    )


# --- próby obejścia zabezpieczeń ---

ZAPIS = [
    "INSERT INTO dim_currency (code, name) VALUES ('XXX', 'x')",
    "REPLACE INTO dim_currency (code, name) VALUES ('USD', 'x')",
    "UPDATE fact_gold_price SET price = 1",
    "DELETE FROM fact_gold_price",
    "DELETE FROM fact_gold_price RETURNING *",
    "WITH a AS (SELECT 1) DELETE FROM fact_gold_price",
    "DROP VIEW v_mid_rate",
    "CREATE TABLE t (x)",
    "ALTER TABLE fact_gold_price RENAME TO t",
    "ANALYZE",
    "REINDEX",
]
POZOSTALE = [
    # Większość z nich (np. ATTACH, VACUUM INTO, tabele tymczasowe) przechodzi przy samym mode=ro.
    "ATTACH '{katalog}/obca.db' AS obca",
    "VACUUM INTO '{katalog}/kopia.db'",
    "CREATE TEMP TABLE t (x)",
    "CREATE TEMP VIEW t AS SELECT 1",
    "CREATE VIRTUAL TABLE temp.t USING fts5(x)",
    "PRAGMA query_only = OFF",
    "PRAGMA table_info(v_mid_rate)",
    "PRAGMA temp_store_directory = '{katalog}'",
    "SELECT * FROM pragma_table_info('v_mid_rate')",
    "SELECT * FROM pragma_database_list",
    "BEGIN",
    "BEGIN IMMEDIATE",
    "COMMIT",
    "SAVEPOINT s",
    "DETACH main",
    "VACUUM",
    "EXPLAIN DELETE FROM fact_gold_price",
    "SELECT load_extension('{katalog}/x')",
    "SELECT LOAD_EXTENSION('{katalog}/x', 'y')",
]


@pytest.mark.parametrize("sql", ZAPIS + POZOSTALE)
def test_odrzucone_bez_skutkow_ubocznych(sciezka, sql):
    przed = sciezka.read_bytes()
    odpowiedz = tresc_bledu(server.query_sql, sql.format(katalog=sciezka.parent))
    assert odpowiedz.startswith(("Zapytanie odrzucone: dozwolony jest tylko odczyt", "Funkcja load_extension", "Funkcja LOAD_EXTENSION"))
    assert sciezka.read_bytes() == przed
    assert [p.name for p in sciezka.parent.iterdir()] == ["nbp.db"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1; DELETE FROM fact_gold_price",
        "SELECT 1; SELECT 2",
        "SELECT 1 /* ; */ ; -- x\n DROP VIEW v_mid_rate",
    ],
)
def test_jedno_polecenie_na_wywolanie(sciezka, sql):
    przed = sciezka.read_bytes()
    assert tresc_bledu(server.query_sql, sql).startswith("Podaj jedno zapytanie na wywołanie")
    assert sciezka.read_bytes() == przed


def test_funkcja_tabelaryczna_spoza_listy_tylko_czyta(sciezka, narzedzie):
    """Strażnik nie widzi funkcji tabelarycznych jako funkcji; zwykła json() jest zablokowana."""
    przed = sciezka.read_bytes()
    assert tabela(server.query_sql("SELECT sum(value) AS x FROM json_each('[1,2,3]')")) == ["x", "6"]
    assert tresc_bledu(server.query_sql, "SELECT json('[1]')").startswith("Funkcja json jest niedostępna")
    assert sciezka.read_bytes() == przed
    assert [p.name for p in sciezka.parent.iterdir()] == ["nbp.db"]
    assert "json_each" in narzedzie.description


@pytest.mark.parametrize("sql", ZAPIS)
def test_mode_ro_wystarcza_bez_straznika(sciezka, monkeypatch, sql):
    monkeypatch.setattr(zapytania, "_straznik", lambda *_: sqlite3.SQLITE_OK)
    przed = sciezka.read_bytes()
    assert "readonly database" in tresc_bledu(server.query_sql, sql)
    assert sciezka.read_bytes() == przed


@pytest.mark.parametrize("sql", ZAPIS)
def test_straznik_wystarcza_bez_mode_ro(sciezka, monkeypatch, sql):
    monkeypatch.setattr(zapytania, "polacz", lambda sciezka, tylko_odczyt: polacz(sciezka))
    przed = sciezka.read_bytes()
    assert tresc_bledu(server.query_sql, sql).startswith("Zapytanie odrzucone")
    assert sciezka.read_bytes() == przed


# --- limity ---

@pytest.mark.parametrize(
    "sql",
    [
        NIESKONCZONE,
        "SELECT count(*) FROM dim_date a, dim_date b, dim_date c",
        # Kosztowna funkcja w każdym wierszu.
        "SELECT count(*) FROM dim_date a, dim_date b WHERE instr(printf('%09800d', a.month), printf('%04900d', 1) || '2')",
    ],
)
def test_limit_czasu(sciezka, monkeypatch, sql):
    monkeypatch.setattr(zapytania, "LIMIT_SEKUND", 0.2)
    start = time.monotonic()
    assert tresc_bledu(server.query_sql, sql).startswith("Zapytanie przerwane po 0.2 s.")
    assert time.monotonic() - start < 2


@pytest.mark.parametrize("wzorzec, wyrazenie", [(4900, "instr(x, y)"), (48, "(x LIKE '%' || y)"), (48, "(x GLOB '*' || y)")])
def test_kosztowne_funkcje_w_jednym_wierszu(sciezka, monkeypatch, wzorzec, wyrazenie):
    """SQLite nie sprawdza czasu w trakcie wyrażenia, więc ogranicza je dopiero wielkość danych."""
    monkeypatch.setattr(zapytania, "LIMIT_SEKUND", 0.2)
    poczatek = (
        "WITH a AS MATERIALIZED (SELECT printf('%09900d', 0) x), "
        f"b AS MATERIALIZED (SELECT printf('%0{wzorzec}d', 1) y) SELECT "
    )
    ile = (zapytania.LIMIT_ZNAKOW_SQL - len(poczatek) - 20) // (len(wyrazenie) + 1)
    start = time.monotonic()
    blad, odpowiedz = wywolaj(server.query_sql, poczatek + "+".join([wyrazenie] * ile) + " AS s FROM a, b")
    assert odpowiedz.startswith("Zapytanie przerwane" if blad else "Dane w bazie:")
    assert time.monotonic() - start < 5


@pytest.mark.parametrize(
    "wywolanie",
    [
        "median(mid)", '"MEDIAN"(mid)', "median(mid) FILTER (WHERE mid > 1)", "median(mid) OVER ()",
        "percentile(mid, 50)", "percentile_cont(mid, 0.5)", "trim(table_no, '1')", "ltrim(table_no, '1')",
        "jsonb_patch('{}', '{}')", "geopoly_area('[]')", "zeroblob(9)", "fts3_tokenizer('simple')",
    ],
)
def test_funkcje_spoza_listy(sciezka, wywolanie):
    """Koszt części funkcji omija limit czasu, więc strażnik przepuszcza tylko listę sprawdzonych."""
    odpowiedz = tresc_bledu(server.query_sql, f"SELECT {wywolanie} FROM v_mid_rate")
    nazwa = wywolanie.split("(")[0].strip('"')
    assert odpowiedz.startswith(f"Funkcja {nazwa} jest niedostępna")


def test_dozwolone_funkcje_istnieja():
    """Literówka na liście po cichu zablokowałaby potrzebną funkcję."""
    db = sqlite3.connect(":memory:")
    istniejace = {n for (n,) in db.execute("SELECT name FROM pragma_function_list")}
    db.close()
    assert zapytania.DOZWOLONE_FUNKCJE <= istniejace


def test_limit_pamieci(sciezka):
    """SQLite podwaja wyrażenie na każdym poziomie: bez limitu 21 poziomów to ponad 600 MB."""
    sql = "SELECT 1 a"
    for _ in range(21):
        sql = f"SELECT a+a a FROM ({sql})"
    assert "Zabrakło pamięci" in tresc_bledu(server.query_sql, sql)
    assert tabela(server.query_sql("SELECT 1 AS x")) == ["x", "1"]


def test_brak_pamieci_przed_zapytaniem(sciezka, monkeypatch):
    """Limit pamięci jest wspólny dla procesu: może go wyczerpać inne zapytanie."""
    def brak_pamieci(db):
        raise MemoryError

    monkeypatch.setattr(zapytania, "_stan_danych", brak_pamieci)
    assert "Zabrakło pamięci" in tresc_bledu(server.query_sql, "SELECT 1")


def test_rownolegle_zapytania(sciezka):
    """Zbyt częste sprawdzanie czasu sprawia, że wątki czekają na siebie i zwykłe zapytania są przerywane."""
    sql = "SELECT count(*) AS n FROM dim_date a, (SELECT 1 FROM dim_date LIMIT 400)"
    with ThreadPoolExecutor(8) as watki:
        odpowiedzi = list(watki.map(server.query_sql, [sql] * 8))
    assert [tabela(o) for o in odpowiedzi] == [["n", str(12_783 * 400)]] * 8


def test_limit_wzorca_like(sciezka):
    assert "pattern too complex" in tresc_bledu(server.query_sql, "SELECT 'a' LIKE printf('%051d', 0)")


@pytest.mark.parametrize("ile, uciety", [(500, False), (501, True)])
def test_limit_wierszy(sciezka, ile, uciety):
    odpowiedz = server.query_sql(CIAG.format(ile=ile, co="i"))
    assert len(tabela(odpowiedz)) == 1 + 500
    assert ("UWAGA: wynik ucięty (limit 500 wierszy). Pokazano wierszy: 500," in odpowiedz) == uciety
    assert ("Wierszy: 500\n" in odpowiedz) != uciety


def test_limit_znakow_ucina_cale_wiersze(sciezka):
    odpowiedz = server.query_sql(CIAG.format(ile=300, co="printf('%0200d', i) AS x"))
    naglowek, *wiersze = tabela(odpowiedz)
    assert f"UWAGA: wynik ucięty (limit 20000 znaków). Pokazano wierszy: {len(wiersze)}," in odpowiedz
    assert {len(w) for w in wiersze} == {200}
    assert len("\n".join([naglowek, *wiersze])) <= 20_000 < len("\n".join([naglowek, *wiersze])) + 201


def test_za_szeroki_wiersz(sciezka):
    kolumny = ", ".join(["printf('%01000d', 1)"] * 30)
    assert "Wybierz mniej kolumn" in tresc_bledu(server.query_sql, f"SELECT {kolumny}")


def test_za_szeroki_naglowek_pustego_wyniku(sciezka):
    odpowiedz = tresc_bledu(server.query_sql, f'WITH t("{"x" * 1000}") AS (SELECT 1) SELECT {", ".join(["t.*"] * 30)} FROM t WHERE 0')
    assert "Wybierz mniej kolumn" in odpowiedz


def test_limit_kolumn(sciezka):
    assert "too many columns" in tresc_bledu(server.query_sql, "SELECT " + ", ".join(["1"] * 101))


@pytest.mark.parametrize("sql", ["SELECT printf('%0900000000d', 1)", "SELECT replace(printf('%09000d', 0), '0', '00')"])
def test_limit_wartosci_w_obliczeniach(sciezka, sql):
    assert tresc_bledu(server.query_sql, sql).startswith("Wartość w zapytaniu przekracza limit 10000 bajtów")


def test_limit_dlugosci_sql(sciezka):
    assert server.query_sql("SELECT 1 --".ljust(10_000, "x")).startswith("Dane w bazie:")
    assert "limit to 10000" in tresc_bledu(server.query_sql, "SELECT 1 --".ljust(10_001, "x"))


# --- błędy ---

@pytest.mark.parametrize(
    "sql, fragmenty",
    [
        ("SELEC 1", ['near "SELEC": syntax error']),
        ("SELECT kurs FROM v_mid_rate", ["no such column: kurs", "v_mid_rate(effective_date, table_type,"]),
        ("SELECT * FROM kursy", ["no such table: kursy", "v_gold_price(effective_date, price,"]),
        ("SELECT nie_ma(1)", ["no such function: nie_ma"]),
        ("SELECT mid FROM v_mid_rate WHERE currency_code = \"USD\"", ['no such column: "USD"', "single-quotes"]),
        ("SELECT ?", ["Parametry (?, :nazwa) nie są obsługiwane"]),
        ("SELECT 1\x00", ["null character"]),
        ("SELECT '\ud800'", ["surrogates not allowed"]),
        ("", ["Puste zapytanie"]),
        ("-- nic", ["Puste zapytanie"]),
    ],
)
def test_blad_sql_jako_tekst(sciezka, sql, fragmenty):
    odpowiedz = tresc_bledu(server.query_sql, sql)
    for fragment in fragmenty:
        assert fragment in odpowiedz


def test_brak_bazy(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DOMYSLNA_SCIEZKA", tmp_path / "nie_ma.db")
    odpowiedz = tresc_bledu(server.query_sql, "SELECT 1")
    assert "python -m nbp_mcp.baza" in odpowiedz and "python -m nbp_mcp.ladowanie --od 2002-01-02" in odpowiedz
    assert list(tmp_path.iterdir()) == []


def test_baza_bez_schematu(tmp_path, monkeypatch):
    (tmp_path / "pusta.db").touch()
    monkeypatch.setattr(server, "DOMYSLNA_SCIEZKA", tmp_path / "pusta.db")
    assert "nie ma schematu" in tresc_bledu(server.query_sql, "SELECT 1")


def test_baza_bez_danych(tmp_path, monkeypatch):
    utworz_baze(tmp_path / "nbp.db")
    monkeypatch.setattr(server, "DOMYSLNA_SCIEZKA", tmp_path / "nbp.db")
    assert "nie zawiera danych" in tresc_bledu(server.query_sql, "SELECT 1")


def test_plik_nie_jest_baza(tmp_path, monkeypatch):
    (tmp_path / "nbp.db").write_text("to nie jest baza SQLite" * 100)
    monkeypatch.setattr(server, "DOMYSLNA_SCIEZKA", tmp_path / "nbp.db")
    assert "Nie można odczytać bazy" in tresc_bledu(server.query_sql, "SELECT 1")


def test_stary_schemat_bez_widoku(sciezka):
    db = polacz(sciezka)
    db.execute("DROP VIEW v_gold_price")
    db.close()
    odpowiedz = tresc_bledu(server.query_sql, "SELECT * FROM v_gold_price")
    assert "Odśwież widoki: uv run python -m nbp_mcp.baza" in odpowiedz


def test_stare_widoki_bez_kolumny(sciezka):
    """Widoki sprzed dodania prev_mid: opis narzędzia zna kolumnę, a baza jeszcze nie."""
    db = polacz(sciezka)
    db.executescript(
        "DROP VIEW v_gold_price; CREATE VIEW v_gold_price AS SELECT date AS effective_date, price FROM fact_gold_price;"
        "DROP VIEW v_mid_rate; CREATE VIEW v_mid_rate AS SELECT currency_code, mid FROM fact_mid_rate;"
    )
    db.close()
    odpowiedz = tresc_bledu(server.query_sql, "SELECT prev_mid FROM v_mid_rate")
    assert "no such column: prev_mid" in odpowiedz
    assert "stare widoki. Odśwież je: uv run python -m nbp_mcp.baza" in odpowiedz
    assert "v_mid_rate(currency_code, mid)" in odpowiedz


def test_baza_zajeta_przez_loader(sciezka, monkeypatch):
    def polacz_bez_czekania(sciezka, tylko_odczyt):
        db = polacz(sciezka, tylko_odczyt)
        db.execute("PRAGMA busy_timeout = 0")
        return db

    monkeypatch.setattr(zapytania, "polacz", polacz_bez_czekania)
    loader = sqlite3.connect(sciezka)
    loader.execute("BEGIN EXCLUSIVE")
    try:
        assert "zajęta zapisem" in tresc_bledu(server.query_sql, "SELECT 1")
    finally:
        loader.close()


# --- format wartości ---

@pytest.mark.parametrize(
    "wyrazenie, tekst",
    [
        ("NULL", "NULL"),
        ("x'00ff'", "<BLOB 2 B>"),
        ("'a|b' || char(10) || 'c' || char(92)", r"a\|b\nc\\"),
        ("char(27)", r"\x1b"),
        ("CAST(x'ff41' AS TEXT)", "�A"),
        ("4.0682 - 3.9876", "0.0806"),
        ("0.0000001", "1e-07"),
        ("9007199254740993", "9007199254740993"),
        ("'żółć'", "żółć"),
        ("printf('%01000d', 0)", "0" * 1000),
        ("printf('%01001d', 0)", "0" * 1000 + "… [ucięto, razem 1001 znaków]"),
    ],
)
def test_format_wartosci(sciezka, wyrazenie, tekst):
    assert tabela(server.query_sql(f"SELECT {wyrazenie} AS x")) == ["x", tekst]


# --- opis narzędzia ---

@pytest.fixture
def narzedzie():
    (n,) = [n for n in asyncio.run(server.mcp.list_tools()) if n.name == "query_sql"]
    return n


def test_adnotacja_tylko_do_odczytu(narzedzie):
    adnotacje = narzedzie.model_dump(by_alias=True, exclude_none=True)["annotations"]
    assert adnotacje == {"readOnlyHint": True}


def test_opis_zgodny_ze_schematem(sciezka, narzedzie):
    opisane = {
        nazwa: kolumny.split(", ")
        for nazwa, kolumny in re.findall(r"^\s*- (v_\w+)\((.*)\)$", narzedzie.description, re.MULTILINE)
    }
    db = polacz(sciezka, tylko_odczyt=True)
    try:
        widoki = [n for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'view'")]
        assert opisane == {n: [k[1] for k in db.execute(f"PRAGMA table_info({n})")] for n in widoki}
        db.execute("SELECT successor_code FROM dim_currency")
        assert db.execute("SELECT substr(max(date), 1, 4) FROM dim_date").fetchone() == ("2035",)
    finally:
        db.close()


def test_opis_zgodny_z_limitami(narzedzie):
    assert (
        f"Limity: {zapytania.LIMIT_SEKUND:g} s, {zapytania.LIMIT_WIERSZY} wierszy, "
        f"{zapytania.LIMIT_ZNAKOW:_} znaków.".replace("_", " ")
    ) in narzedzie.description
    # Definicję tabeli z sqlite_master model ma dostać w całości.
    assert formatowanie.MAKS_ZNAKOW_WARTOSCI >= 1000


def test_przyklad_z_opisu_dziala(sciezka, narzedzie):
    przyklad = narzedzie.description.split("jedno zapytanie, np.")[1]
    assert tabela(server.query_sql(przyklad)) == ["rok | srednia", "2026 | 4.26"]


def test_opis_ostrzega_przed_porownaniem_roku_z_liczba(sciezka, narzedzie):
    assert "porównuj z '2025', nie z 2025" in narzedzie.description
    # Zachowanie, o którym mówi opis: próbka ma tylko notowania z 2026 r.
    sql = "SELECT count(*) AS n FROM v_mid_rate WHERE substr(effective_date, 1, 4) {}"
    warunki = {">= '2027'": "0", ">= 2027": "4", "= '2026'": "4", "= 2026": "0"}
    assert {w: tabela(server.query_sql(sql.format(w)))[1] for w in warunki} == warunki


def test_opis_kursy_walut_podaje_limity_ostatnie():
    (opis,) = [n.description for n in asyncio.run(server.mcp.list_tools()) if n.name == "kursy_walut"]
    assert f"Jedna waluta z tabeli A lub B: 1–{klient.LIMIT_OSTATNIE}." in opis
    limity = klient.LIMIT_OSTATNIE_TABLES
    assert limity["A"] == limity["C"]
    assert f"Tabela C, kilka walut z tabeli A albo cała tabela A: 1–{limity['A']}." in opis
    assert f"Kilka walut z tabeli B albo cała tabela B: 1–{limity['B']}." in opis


def test_dluzsze_zapytanie_nie_blokuje_serwera(sciezka, monkeypatch):
    """Narzędzie działa w osobnym wątku: pętla zdarzeń odpowiada w trakcie zapytania."""
    monkeypatch.setattr(zapytania, "LIMIT_SEKUND", 0.5)

    async def scenariusz():
        zadanie = asyncio.create_task(server.mcp.call_tool("query_sql", {"sql": NIESKONCZONE}))
        while not zadanie.done():
            await asyncio.sleep(0.02)
            takty.append(1)
        await zadanie

    takty = []
    assert "Zapytanie przerwane po 0.5 s." in tresc_bledu(scenariusz)
    assert len(takty) >= 5
