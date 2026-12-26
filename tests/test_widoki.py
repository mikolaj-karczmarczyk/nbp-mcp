"""Testy widoków na próbce prawdziwych wierszy NBP i przykładowe analizy przez query_sql (baza w tmp_path)."""

import asyncio
import math

import pytest

import server
from nbp_mcp.baza import polacz, utworz_baze

# Źródło: nbp.pl. Aktualizacja danych na dzień 23.12.2026.
# Prawdziwe kursy i ceny złota z API NBP. Próbka jest wycinkiem: między tabelami z różnych lat jest przerwa,
# więc „poprzednia tabela” zgadza się z prawdziwą tylko w obrębie jednej grupy dni.
KURSY = [
    ("B", "27/B/NBP/2002", "2002-12-24", {"RUB": 0.1218, "USD": 3.8736}),
    # USD w obu tabelach
    ("B", "8/B/NBP/2004", "2004-04-14", {"USD": 3.9785}),
    ("B", "9/B/NBP/2004", "2004-04-21", {"USD": 4.0102}),
    ("A", "82/A/NBP/2004", "2004-04-27", {"USD": 4.0183}),
    ("A", "83/A/NBP/2004", "2004-04-28", {"USD": 4.011}),
    ("B", "10/B/NBP/2004", "2004-04-28", {"USD": 4.011}),
    # początek cen złota
    ("A", "252/A/NBP/2012", "2012-12-31", {"EUR": 4.0882, "RUB": 0.1017, "USD": 3.0996}),
    ("A", "001/A/NBP/2013", "2013-01-02", {"EUR": 4.0671, "RUB": 0.1014, "USD": 3.066}),
    ("A", "002/A/NBP/2013", "2013-01-03", {"EUR": 4.077, "RUB": 0.1028, "USD": 3.1005}),
    # 2018-11-12: jest tabela A, nie ma ceny złota
    ("A", "217/A/NBP/2018", "2018-11-08", {"USD": 3.7599}),
    ("A", "218/A/NBP/2018", "2018-11-09", {"USD": 3.7838}),
    ("A", "219/A/NBP/2018", "2018-11-12", {"USD": 3.8163}),
    ("A", "220/A/NBP/2018", "2018-11-13", {"USD": 3.8268}),
    # RUB przechodzi z tabeli A do B, gdzie ostatnio był w 2002 r.
    ("B", "009/B/NBP/2022", "2022-03-02", {"BYN": 1.4004}),
    ("A", "046/A/NBP/2022", "2022-03-08", {"RUB": 0.033, "USD": 4.5115}),
    ("A", "047/A/NBP/2022", "2022-03-09", {"USD": 4.4147}),
    ("B", "010/B/NBP/2022", "2022-03-09", {"BYN": 1.4306, "RUB": 0.0333}),
    ("B", "011/B/NBP/2022", "2022-03-16", {"BYN": 1.2936, "RUB": 0.0428}),
    # skoki SYP i IRR
    ("B", "052/B/NBP/2025", "2025-12-31", {"BYN": 1.2274, "IRR": 8.6e-05, "SYP": 0.000326}),
    ("B", "001/B/NBP/2026", "2026-01-07", {"BYN": 1.2255, "IRR": 8.6e-05, "SYP": 0.031183}),
    ("B", "002/B/NBP/2026", "2026-01-14", {"BYN": 1.2402, "IRR": 3.46e-06, "SYP": 0.031288}),
]
ZLOTO = [("2013-01-02", 165.83), ("2013-01-03", 166.97), ("2018-11-09", 147.99), ("2018-11-13", 147.92)]


@pytest.fixture
def db(tmp_path, monkeypatch):
    """Baza z próbką, podstawiona też narzędziu query_sql."""
    sciezka = tmp_path / "nbp.db"
    utworz_baze(sciezka)
    db = polacz(sciezka)
    with db:
        db.execute(
            "INSERT INTO meta_load (id, started_at, source, params, status) "
            "VALUES (1, '2026-12-25T12:00:00', 'test', '{}', 'ok')"
        )
        kody = sorted({kod for *_, kursy in KURSY for kod in kursy})
        db.executemany("INSERT INTO dim_currency (code, name) VALUES (?, ?)", [(kod, kod) for kod in kody])
        for id_tabeli, (typ, numer, dzien, kursy) in enumerate(KURSY, 1):
            db.execute(
                "INSERT INTO dim_nbp_table (id, table_type, table_no, effective_date, load_id) VALUES (?, ?, ?, ?, 1)",
                (id_tabeli, typ, numer, dzien),
            )
            db.executemany(
                "INSERT INTO fact_mid_rate VALUES (?, ?, ?)", [(id_tabeli, kod, mid) for kod, mid in kursy.items()]
            )
        db.executemany("INSERT INTO fact_gold_price VALUES (?, ?, 1)", ZLOTO)
    monkeypatch.setattr(server, "DOMYSLNA_SCIEZKA", sciezka)
    yield db
    db.close()


def wiersze(sql: str) -> list[list[str]]:
    """Wiersze wyniku query_sql (bez nagłówka), podzielone na kolumny."""
    odpowiedz = server.query_sql(sql)
    assert odpowiedz.startswith("Dane w bazie:"), odpowiedz
    return [wiersz.split(" | ") for wiersz in odpowiedz.split("\n\n", 1)[1].split("\n")[1:]]


# --- v_mid_rate: kurs z poprzedniej tabeli ---

def test_poprzedni_kurs_osobno_w_tabelach_a_i_b(db):
    """2004-04-28 USD jest w obu tabelach; każda ma własną poprzednią tabelę."""
    assert db.execute(
        "SELECT table_type, mid, prev_effective_date, prev_mid FROM v_mid_rate "
        "WHERE currency_code = 'USD' AND effective_date = '2004-04-28' ORDER BY table_type"
    ).fetchall() == [
        ("A", 4.011, "2004-04-27", 4.0183),
        ("B", 4.011, "2004-04-21", 4.0102),
    ]


def test_poprzedni_kurs_nie_siega_przez_luke(db):
    """RUB wraca do tabeli B po 20 latach: poprzednia tabela jest, ale kursu RUB w niej nie ma."""
    assert db.execute(
        "SELECT effective_date, prev_effective_date, prev_mid FROM v_mid_rate "
        "WHERE currency_code = 'RUB' AND table_type = 'B' ORDER BY effective_date"
    ).fetchall() == [
        ("2002-12-24", None, None),
        ("2022-03-09", "2022-03-02", None),
        ("2022-03-16", "2022-03-09", 0.0333),
    ]


def test_widok_ma_kazdy_kurs_dokladnie_raz(db):
    """Także pierwsze tabele, które nie mają poprzedniej."""
    oczekiwane = sorted((typ, dzien, kod, mid) for typ, _, dzien, kursy in KURSY for kod, mid in kursy.items())
    assert db.execute(
        "SELECT table_type, effective_date, currency_code, mid FROM v_mid_rate ORDER BY 1, 2, 3"
    ).fetchall() == oczekiwane


# --- v_gold_price: cena w USD ---

def test_zloto_uzywa_kursu_z_poprzedniej_tabeli_a(db):
    """Z poprzedniej tabeli A, a nie z poprzedniego dnia z ceną złota (2018-11-12 ceny nie ma)."""
    assert db.execute(
        "SELECT effective_date, price, usd_effective_date, usd_mid FROM v_gold_price ORDER BY effective_date"
    ).fetchall() == [
        ("2013-01-02", 165.83, "2012-12-31", 3.0996),
        ("2013-01-03", 166.97, "2013-01-02", 3.066),
        ("2018-11-09", 147.99, "2018-11-08", 3.7599),
        ("2018-11-13", 147.92, "2018-11-12", 3.8163),
    ]


def test_cena_usd_odtwarza_cene_nbp(db):
    """Cena w USD za gram do centa razy kurs daje cenę NBP z dokładnością do pół grosza."""
    ceny = db.execute("SELECT price, usd_mid, price_usd FROM v_gold_price").fetchall()
    assert len(ceny) == len(ZLOTO)
    for price, usd_mid, price_usd in ceny:
        assert price_usd == price / usd_mid  # bez zaokrąglenia
        assert abs(round(price_usd, 2) * usd_mid - price) <= 0.005 + 1e-9  # 1e-9: błąd zapisu REAL


def test_zloto_dalej_niz_tabela_a(db):
    """Bez tabeli A z dnia ceny kolumny USD są puste, zamiast podstawić starszy kurs."""
    ostatnia = "(SELECT id FROM dim_nbp_table WHERE table_no = '220/A/NBP/2018')"
    with db:
        db.execute(f"DELETE FROM fact_mid_rate WHERE table_id = {ostatnia}")
        db.execute("DELETE FROM dim_nbp_table WHERE table_no = '220/A/NBP/2018'")
    assert db.execute(
        "SELECT price, usd_effective_date, usd_mid, price_usd FROM v_gold_price WHERE effective_date >= '2018-11-09' "
        "ORDER BY effective_date"
    ).fetchall() == [(147.99, "2018-11-08", 3.7599, 147.99 / 3.7599), (147.92, None, None, None)]


# --- przykładowe analizy przez query_sql ---

def test_rozklad_zmiany_ceny_zlota(db):
    """Zmiana ceny w PLN = zmiana ceny w USD + zmiana USD/PLN (logarytmy), od ostatniej ceny przed okresem."""
    ((okres, koniec, *zmiany),) = wiersze("""
        WITH o AS (
          SELECT CASE WHEN effective_date < '2018-01-01' THEN 'start' ELSE substr(effective_date, 1, 4) END AS okres,
                 max(effective_date) AS koniec, price, usd_mid, price_usd
          FROM v_gold_price WHERE effective_date <= '2018-12-31' GROUP BY okres),
        z AS (
          SELECT okres, koniec, ln(price / lag(price) OVER w) AS pln,
                 ln(price_usd / lag(price_usd) OVER w) AS zloto_usd, ln(usd_mid / lag(usd_mid) OVER w) AS usd_pln
          FROM o WINDOW w AS (ORDER BY koniec))
        SELECT okres, koniec, pln, zloto_usd, usd_pln FROM z WHERE okres <> 'start' ORDER BY koniec
    """)
    pln, zloto_usd, usd_pln = map(float, zmiany)
    assert (okres, koniec) == ("2018", "2018-11-13")
    assert pln == pytest.approx(math.log(147.92 / 166.97))
    assert usd_pln == pytest.approx(math.log(3.8163 / 3.066))
    assert zloto_usd + usd_pln == pytest.approx(pln)


def test_najbardziej_zmienne_waluty_tabeli_a(db):
    wynik = wiersze("""
        SELECT currency_code, count(*) AS n, sqrt(avg(z * z) - avg(z) * avg(z)) AS odchylenie
        FROM (SELECT currency_code, ln(mid / prev_mid) AS z FROM v_mid_rate
              WHERE table_type = 'A' AND substr(effective_date, 1, 4) = '2013' AND prev_mid IS NOT NULL)
        GROUP BY currency_code ORDER BY odchylenie DESC
    """)
    assert [(kod, n) for kod, n, _ in wynik] == [("USD", "2"), ("RUB", "2"), ("EUR", "2")]
    # Odchylenie standardowe dwóch wartości to połowa ich różnicy.
    assert float(wynik[0][2]) == pytest.approx((math.log(3.1005 / 3.066) - math.log(3.066 / 3.0996)) / 2)


def test_zmiany_ponad_dwukrotne_w_tabeli_b(db):
    """RUB z 2022-03-09 (0.1218 → 0.0333 przez 20 lat) nie jest skokiem."""
    assert wiersze("""
        SELECT effective_date, currency_code, prev_mid, mid FROM v_mid_rate
        WHERE table_type = 'B' AND (mid / prev_mid > 2 OR mid / prev_mid < 0.5) ORDER BY effective_date
    """) == [
        ["2026-01-07", "SYP", "0.000326", "0.031183"],
        ["2026-01-14", "IRR", "8.6e-05", "3.46e-06"],
    ]


# --- zapytania z opisu narzędzia ---

def zapytanie_z_opisu(po: str) -> str:
    """Dwuwierszowe zapytanie z opisu query_sql, zapisane pod wierszem zakończonym tekstem `po`."""
    (narzedzie,) = [n for n in asyncio.run(server.mcp.list_tools()) if n.name == "query_sql"]
    return "\n".join(narzedzie.description.split(f"{po}\n")[1].split("\n")[:2])


def test_kurs_na_dzien_z_opisu(db):
    """Niedziela 2018-11-11: kurs z piątku, bez walut, których nie ma w tej tabeli (EUR i RUB są tylko w starszych)."""
    sql = zapytanie_z_opisu("Kurs na dzień D weź z ostatniej tabeli danego typu:")
    assert "'2026-04-05'" in sql
    assert wiersze(sql.replace("2026-04-05", "2018-11-11")) == [["USD", "2018-11-09", "3.7838"]]


def test_skoki_z_opisu(db):
    assert [w[:2] for w in wiersze(zapytanie_z_opisu("Skoki ponad dwukrotne:"))] == [
        ["2026-01-07", "SYP"], ["2026-01-14", "IRR"],
    ]
