"""Testy schematu bazy SQLite (baza w tmp_path, bez sieci)."""

import sqlite3

import pytest

from nbp_mcp.baza import polacz, utworz_baze

TABELE = {
    "meta_load", "dim_currency", "dim_date", "dim_nbp_table",
    "fact_mid_rate", "fact_bid_ask_rate", "fact_gold_price",
}
WIDOKI = {"v_mid_rate", "v_bid_ask_rate", "v_gold_price"}
# 2001-01-01 .. 2035-12-31: 35 lat po 365 dni + 8 dni przestępnych (2004–2032).
LICZBA_DNI = 12_783


@pytest.fixture
def sciezka(tmp_path):
    sciezka = tmp_path / "podkatalog" / "nbp.db"
    utworz_baze(sciezka)
    return sciezka


@pytest.fixture
def db(sciezka):
    polaczenie = polacz(sciezka)
    yield polaczenie
    polaczenie.close()


@pytest.fixture
def dane(db):
    """Minimalne dane: jeden load, USD, tabela A i C z 2026-12-15 (wtorek)."""
    with db:
        db.execute(
            "INSERT INTO meta_load (id, started_at, source, params, status) "
            "VALUES (1, '2026-12-15T12:00:00', 'test', '{}', 'ok')"
        )
        db.execute(
            "INSERT INTO dim_currency (code, name, name_effective_date) "
            "VALUES ('USD', 'dolar amerykański', '2026-12-15')"
        )
        db.execute(
            "INSERT INTO dim_nbp_table (id, table_type, table_no, effective_date, load_id) "
            "VALUES (1, 'A', '242/A/NBP/2026', '2026-12-15', 1)"
        )
        db.execute(
            "INSERT INTO dim_nbp_table (id, table_type, table_no, effective_date, trading_date, load_id) "
            "VALUES (2, 'C', '242/C/NBP/2026', '2026-12-15', '2026-12-14', 1)"
        )
    return db


def obiekty(db, typ):
    return {n for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type = ?", (typ,))}


# --- tworzenie schematu ---

def test_schemat_na_pustej_bazie(sciezka, db):
    assert sciezka.exists()
    assert obiekty(db, "table") == TABELE
    assert obiekty(db, "view") == WIDOKI


def test_tabele_sa_strict(db):
    for tabela in TABELE:
        (strict,) = db.execute(
            "SELECT strict FROM pragma_table_list WHERE name = ?", (tabela,)
        ).fetchone()
        assert strict == 1, tabela


def test_ponowne_utworzenie_idempotentne(sciezka, dane):
    utworz_baze(sciezka)
    utworz_baze(sciezka)
    assert obiekty(dane, "table") == TABELE
    assert dane.execute("SELECT count(*) FROM dim_date").fetchone() == (LICZBA_DNI,)
    assert dane.execute("SELECT count(*) FROM dim_nbp_table").fetchone() == (2,)


# --- dim_date ---

def test_dim_date_liczba_i_zakres(db):
    assert db.execute("SELECT count(*), min(date), max(date) FROM dim_date").fetchone() == (
        LICZBA_DNI, "2001-01-01", "2035-12-31",
    )


def test_dim_date_rok_przestepny(db):
    def istnieje(dzien):
        return db.execute("SELECT count(*) FROM dim_date WHERE date = ?", (dzien,)).fetchone()[0]

    assert istnieje("2023-02-29") == 0
    assert istnieje("2024-02-29") == 1
    assert db.execute("SELECT count(*) FROM dim_date WHERE year = 2024").fetchone() == (366,)
    assert db.execute("SELECT count(*) FROM dim_date WHERE year = 2023").fetchone() == (365,)


@pytest.mark.parametrize(
    "dzien, oczekiwane",
    [
        # (year, quarter, month, day_of_week, is_weekend)
        ("2001-01-01", (2001, 1, 1, 1, 0)),  # poniedziałek
        ("2001-12-31", (2001, 4, 12, 1, 0)),  # poniedziałek
        ("2002-01-01", (2002, 1, 1, 2, 0)),  # wtorek
        ("2002-01-05", (2002, 1, 1, 6, 1)),  # sobota
        ("2002-01-06", (2002, 1, 1, 7, 1)),  # niedziela
        ("2002-01-07", (2002, 1, 1, 1, 0)),  # poniedziałek
        ("2026-12-18", (2026, 4, 12, 5, 0)),  # piątek
        ("2035-12-31", (2035, 4, 12, 1, 0)),  # poniedziałek
    ],
)
def test_dim_date_atrybuty_dnia(db, dzien, oczekiwane):
    wiersz = db.execute(
        "SELECT year, quarter, month, day_of_week, is_weekend FROM dim_date WHERE date = ?",
        (dzien,),
    ).fetchone()
    assert wiersz == oczekiwane


def test_dim_date_weekendy_to_sobota_i_niedziela(db):
    assert db.execute(
        "SELECT count(*) FROM dim_date WHERE is_weekend != (day_of_week IN (6, 7))"
    ).fetchone() == (0,)


# --- klucze obce ---

@pytest.mark.parametrize("tylko_odczyt", [False, True])
def test_foreign_keys_wlaczone_na_kazdym_polaczeniu(sciezka, tylko_odczyt):
    polaczenie = polacz(sciezka, tylko_odczyt=tylko_odczyt)
    try:
        assert polaczenie.execute("PRAGMA foreign_keys").fetchone() == (1,)
    finally:
        polaczenie.close()


def test_klucz_obcy_odrzuca_nieistniejaca_walute(dane):
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), dane:
        dane.execute("INSERT INTO fact_mid_rate VALUES (1, 'XYZ', 1.0)")


def test_klucz_obcy_na_nowym_polaczeniu(sciezka, dane):
    """Każde nowe połączenie z polacz() pilnuje kluczy obcych."""
    drugie = polacz(sciezka)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), drugie:
            drugie.execute(
                "INSERT INTO dim_currency (code, name, successor_code) VALUES ('SKK', 'SKK', 'EUR')"
            )
    finally:
        drugie.close()


def test_pierwsza_tabela_c_z_data_notowania_2001_12_31(dane):
    """1/C/NBP/2002: publikacja 2002-01-02, notowanie 2001-12-31 – sprzed historii kursów."""
    with dane:
        dane.execute(
            "INSERT INTO dim_nbp_table (table_type, table_no, effective_date, trading_date, load_id) "
            "VALUES ('C', '1/C/NBP/2002', '2002-01-02', '2001-12-31', 1)"
        )
    assert dane.execute(
        "SELECT trading_date FROM dim_nbp_table WHERE table_no = '1/C/NBP/2002'"
    ).fetchone() == ("2001-12-31",)


def test_name_effective_date_spoza_dim_date(dane):
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), dane:
        dane.execute(
            "INSERT INTO dim_currency (code, name, name_effective_date) VALUES ('EUR', 'euro', '2000-12-31')"
        )


# --- nowe kolumny ---

def test_name_effective_date_data_albo_null(dane):
    """NULL = nazwa nieznana (name zawiera kod); bez daty umownej."""
    with dane:
        dane.execute("INSERT INTO dim_currency (code, name) VALUES ('EUR', 'EUR')")
    assert dane.execute("SELECT code, name, name_effective_date FROM dim_currency ORDER BY code").fetchall() == [
        ("EUR", "EUR", None),
        ("USD", "dolar amerykański", "2026-12-15"),
    ]


def test_meta_load_rows_skipped(dane):
    assert dane.execute("SELECT rows_skipped FROM meta_load").fetchone() == (None,)
    with dane:
        dane.execute("UPDATE meta_load SET rows_inserted = 3, rows_skipped = 2")
    assert dane.execute("SELECT rows_inserted, rows_skipped FROM meta_load").fetchone() == (3, 2)


# --- CHECK ---

@pytest.mark.parametrize(
    "sql",
    [
        pytest.param("INSERT INTO fact_bid_ask_rate VALUES (2, 'USD', 4.0, 4.0)", id="ask_rowny_bid"),
        pytest.param("INSERT INTO fact_bid_ask_rate VALUES (2, 'USD', 4.1, 4.0)", id="ask_mniejszy_od_bid"),
        pytest.param("INSERT INTO fact_mid_rate VALUES (1, 'USD', 0.0)", id="mid_zero"),
        pytest.param("INSERT INTO fact_mid_rate VALUES (1, 'USD', -1.0)", id="mid_ujemny"),
        pytest.param(
            "INSERT INTO dim_nbp_table (table_type, table_no, effective_date, trading_date, load_id) "
            "VALUES ('A', '243/A/NBP/2026', '2026-12-16', '2026-12-15', 1)",
            id="trading_date_dla_tabeli_A",
        ),
        pytest.param(
            "INSERT INTO dim_nbp_table (table_type, table_no, effective_date, load_id) "
            "VALUES ('C', '243/C/NBP/2026', '2026-12-16', 1)",
            id="brak_trading_date_dla_tabeli_C",
        ),
        pytest.param(
            "INSERT INTO dim_nbp_table (table_type, table_no, effective_date, load_id) "
            "VALUES ('D', '243/D/NBP/2026', '2026-12-16', 1)",
            id="typ_tabeli_spoza_ABC",
        ),
        pytest.param("INSERT INTO dim_currency (code, name) VALUES ('US', 'za krótki')", id="kod_2_znaki"),
        pytest.param("INSERT INTO dim_currency (code, name) VALUES ('USDX', 'za długi')", id="kod_4_znaki"),
    ],
)
def test_check_odrzuca(dane, sql):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"), dane:
        dane.execute(sql)


# --- UNIQUE ---

def test_unique_druga_tabela_tego_typu_w_tym_samym_dniu(dane):
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"), dane:
        dane.execute(
            "INSERT INTO dim_nbp_table (table_type, table_no, effective_date, load_id) "
            "VALUES ('A', '242a/A/NBP/2026', '2026-12-15', 1)"
        )


def test_unique_duplikat_table_no(dane):
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"), dane:
        dane.execute(
            "INSERT INTO dim_nbp_table (table_type, table_no, effective_date, load_id) "
            "VALUES ('A', '242/A/NBP/2026', '2026-12-16', 1)"
        )


# --- tylko do odczytu ---

def test_polaczenie_tylko_do_odczytu_odrzuca_insert(sciezka):
    polaczenie = polacz(sciezka, tylko_odczyt=True)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            polaczenie.execute("INSERT INTO dim_currency (code, name) VALUES ('USD', 'dolar')")
    finally:
        polaczenie.close()


def test_tylko_do_odczytu_nie_tworzy_pliku(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        polacz(tmp_path / "brak.db", tylko_odczyt=True)
    assert not (tmp_path / "brak.db").exists()


# --- widoki ---

STARY_V_MID_RATE = """
CREATE VIEW v_mid_rate AS
SELECT t.effective_date AS date, t.table_type, t.table_no,
       r.currency_code, c.name AS currency_name, r.mid
FROM fact_mid_rate r
JOIN dim_nbp_table t ON t.id = r.table_id
JOIN dim_currency  c ON c.code = r.currency_code
"""


@pytest.fixture
def stara_baza(dane):
    """Baza z danymi w każdej tabeli, dawnym widokiem v_mid_rate (kolumna date) i bez v_gold_price."""
    with dane:
        dane.execute("INSERT INTO fact_mid_rate VALUES (1, 'USD', 3.9876)")
        dane.execute("INSERT INTO fact_bid_ask_rate VALUES (2, 'USD', 3.95, 4.03)")
        dane.execute("INSERT INTO fact_gold_price VALUES ('2026-12-15', 512.34, 1)")
        dane.execute("DROP VIEW v_mid_rate")
        dane.execute(STARY_V_MID_RATE)
        dane.execute("DROP VIEW v_gold_price")
    assert kolumny(dane, "v_mid_rate")[0] == "date"
    return dane


def kolumny(db, widok):
    return [opis[0] for opis in db.execute(f"SELECT * FROM {widok}").description]


def zawartosc(db):
    return {tabela: db.execute(f"SELECT * FROM {tabela} ORDER BY 1, 2").fetchall() for tabela in TABELE}


def test_kolumny_widokow(db):
    assert kolumny(db, "v_mid_rate") == [
        "effective_date", "table_type", "table_no", "currency_code", "currency_name", "mid",
        "prev_effective_date", "prev_mid",
    ]
    assert kolumny(db, "v_bid_ask_rate") == [
        "effective_date", "trading_date", "table_no", "currency_code", "currency_name", "bid", "ask", "spread",
    ]
    assert kolumny(db, "v_gold_price") == ["effective_date", "price", "usd_effective_date", "usd_mid", "price_usd"]


def test_utworz_baze_odswieza_stary_widok_i_zostawia_dane(sciezka, stara_baza):
    przed = zawartosc(stara_baza)
    assert all(przed.values())
    utworz_baze(sciezka)
    assert stara_baza.execute("SELECT effective_date, currency_code, mid FROM v_mid_rate").fetchall() == [
        ("2026-12-15", "USD", 3.9876),
    ]
    assert stara_baza.execute("SELECT effective_date, price FROM v_gold_price").fetchall() == [("2026-12-15", 512.34)]
    assert obiekty(stara_baza, "view") == WIDOKI
    assert zawartosc(stara_baza) == przed


def test_blad_odswiezania_zostawia_stare_widoki(sciezka, stara_baza):
    """Drugi widok nie daje się odtworzyć (nazwę zajmuje tabela), więc pierwszy też zostaje stary."""
    with stara_baza:
        stara_baza.execute("DROP VIEW v_bid_ask_rate")
        stara_baza.execute("CREATE TABLE v_bid_ask_rate (x INTEGER) STRICT")
    przed = zawartosc(stara_baza)
    with pytest.raises(sqlite3.OperationalError, match="v_bid_ask_rate"):
        utworz_baze(sciezka)
    assert kolumny(stara_baza, "v_mid_rate")[0] == "date"
    assert zawartosc(stara_baza) == przed


def test_widok_v_mid_rate(dane):
    with dane:
        dane.execute("INSERT INTO fact_mid_rate VALUES (1, 'USD', 3.9876)")
    assert dane.execute("SELECT * FROM v_mid_rate").fetchall() == [
        ("2026-12-15", "A", "242/A/NBP/2026", "USD", "dolar amerykański", 3.9876, None, None),
    ]


def test_widok_v_bid_ask_rate(dane):
    with dane:
        dane.execute("INSERT INTO fact_bid_ask_rate VALUES (2, 'USD', 3.95, 4.03)")
    (wiersz,) = dane.execute("SELECT * FROM v_bid_ask_rate").fetchall()
    assert wiersz[:7] == (
        "2026-12-15", "2026-12-14", "242/C/NBP/2026", "USD", "dolar amerykański", 3.95, 4.03,
    )
    assert wiersz[7] == pytest.approx(4.03 - 3.95)


def test_widok_v_gold_price(dane):
    with dane:
        dane.execute("INSERT INTO fact_gold_price VALUES ('2026-12-15', 512.34, 1)")
    # Bez kursu z poprzedniej tabeli A (tu nie ma żadnej) kolumny USD są puste.
    assert dane.execute("SELECT * FROM v_gold_price").fetchall() == [("2026-12-15", 512.34, None, None, None)]
