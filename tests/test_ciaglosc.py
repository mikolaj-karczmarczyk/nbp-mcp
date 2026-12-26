"""Testy wykrywania luk w środku danych (baza w tmp_path, bez internetu)."""

import sqlite3

import pytest
from conftest import odpowiedz_api

import server
from nbp_mcp import ladowanie
from nbp_mcp.baza import polacz, utworz_baze
from nbp_mcp.ciaglosc import MAKS_LUK, ostrzezenie_o_lukach, znajdz_luki


@pytest.fixture
def db(tmp_path):
    utworz_baze(tmp_path / "nbp.db")
    polaczenie = polacz(tmp_path / "nbp.db")
    with polaczenie:
        polaczenie.execute(
            "INSERT INTO meta_load (id, started_at, source, params, status) VALUES (1, '2026-12-26', 'test', '{}', 'ok')"
        )
    yield polaczenie
    polaczenie.close()


def dodaj(db, typ, *tabele):
    """Nagłówki tabel z par (numer, data publikacji)."""
    with db:
        db.executemany(
            "INSERT INTO dim_nbp_table (table_type, table_no, effective_date, trading_date, load_id) VALUES (?, ?, ?, ?, 1)",
            [(typ, f"{nr}/{typ}/NBP/{data[:4]}", data, data if typ == "C" else None) for nr, data in tabele],
        )


def dodaj_zloto(db, *daty):
    with db:
        db.executemany("INSERT INTO fact_gold_price VALUES (?, 500, 1)", [(d,) for d in daty])


@pytest.mark.parametrize(
    ("typ", "tabele", "luki"),
    [
        # Prawdziwe numery i daty, także stary zapis bez zer na początku i przełom roku.
        ("A", [("253", "2007-12-31"), ("1", "2008-01-02"), ("2", "2008-01-03")], []),
        ("A", [("250", "2025-12-30"), ("251", "2025-12-31"), ("001", "2026-01-02")], []),
        ("B", [("26", "2002-12-24"), ("1", "2003-01-07")], []),  # najdłuższy odstęp B na przełomie roku: 14 dni
        ("A", [("66", "2005-04-07"), ("67", "2005-04-11")], []),  # dzień roboczy bez tabeli, numeracja ciągła
        ("A", [("230", "2026-12-01")], []),  # dane mogą zaczynać się w środku roku
        ("A", [], []),
        # Brak jednej tabeli, choć odstęp w dniach jest zwyczajny.
        ("A", [("246", "2026-12-18"), ("248", "2026-12-22")], [("2026-12-18", "2026-12-22")]),
        ("B", [("049", "2026-12-09"), ("051", "2026-12-23")], [("2026-12-09", "2026-12-23")]),
        ("C", [("1", "2026-01-02"), ("3", "2026-01-07")], [("2026-01-02", "2026-01-07")]),
        # Brak początku roku.
        ("A", [("251", "2025-12-31"), ("002", "2026-01-05")], [("2025-12-31", "2026-01-05")]),
        # Brak końcówki roku i całych lat: numer 1 sam tego nie pokazuje.
        ("A", [("210", "2025-10-28"), ("001", "2026-01-02")], [("2025-10-28", "2026-01-02")]),
        ("A", [("253", "2007-12-31"), ("001", "2026-01-02")], [("2007-12-31", "2026-01-02")]),
        # Tuż ponad limitem dni na przełomie roku.
        ("B", [("25", "2002-12-23"), ("1", "2003-01-07")], [("2002-12-23", "2003-01-07")]),
        ("C", [("248", "2025-12-25"), ("001", "2026-01-02")], [("2025-12-25", "2026-01-02")]),
        # Ten sam kolejny numer w innym roku.
        ("A", [("29", "2008-02-11"), ("030", "2026-02-13")], [("2008-02-11", "2026-02-13")]),
    ],
)
def test_luki_w_tabelach(db, typ, tabele, luki):
    dodaj(db, typ, *tabele)
    assert znajdz_luki(db) == ({typ: luki} if luki else {})


@pytest.mark.parametrize(
    ("daty", "luki"),
    [
        (["2018-11-09", "2018-11-13"], []),  # brak ceny z 2018-11-12 także w API
        (["2025-12-23", "2025-12-29"], []),  # najdłuższy odstęp w historii
        (["2026-12-01", "2026-12-08"], []),
        (["2026-12-01", "2026-12-09"], [("2026-12-01", "2026-12-09")]),
    ],
)
def test_luki_w_zlocie(db, daty, luki):
    dodaj_zloto(db, *daty)
    assert znajdz_luki(db) == ({"złoto": luki} if luki else {})


def test_typy_tabel_sprawdzane_osobno(db):
    dodaj(db, "A", ("246", "2026-12-18"), ("247", "2026-12-21"))
    dodaj(db, "B", ("050", "2026-12-16"), ("051", "2026-12-23"))
    assert ostrzezenie_o_lukach(db) is None


def test_tresc_ostrzezenia(db):
    dodaj(db, "A", ("29", "2008-02-11"), ("231", "2026-12-01"))
    dodaj(db, "B", *[(str(nr), f"2026-{nr:02}-07") for nr in range(1, 12, 2)])  # pięć luk
    dodaj_zloto(db, "2013-01-02", "2026-12-01")
    tekst = ostrzezenie_o_lukach(db)
    assert "tabela A między 2008-02-11 a 2026-12-01; tabela B między 2026-01-07 a 2026-03-07, " in tekst
    assert tekst.count("między 2026") == MAKS_LUK and "i dalsze (2)" in tekst
    assert "złoto między 2013-01-02 a 2026-12-01" in tekst
    # Od najstarszych danych w bazie, żeby jedno polecenie uzupełniło wszystkie źródła.
    assert tekst.endswith("uv run python -m nbp_mcp.ladowanie --od 2008-02-11")


# ---------- nagłówek query_sql ----------


def test_naglowek_query_sql_ostrzega_o_luce(db, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DOMYSLNA_SCIEZKA", tmp_path / "nbp.db")
    dodaj(db, "A", ("29", "2008-02-11"), ("231", "2026-12-01"))
    zakres, uwaga, liczba, pusta, *tabela = server.query_sql("SELECT 1 AS x").split("\n")
    assert zakres.startswith("Dane w bazie: A 2008-02-11 – 2026-12-01, B brak danych,")
    assert uwaga == ostrzezenie_o_lukach(db)
    assert (liczba, pusta, tabela) == ("Wierszy: 1", "", ["x", "1"])


# ---------- podsumowanie loadera ----------


def test_blad_sprawdzania_luk_nie_zmienia_wyniku_przebiegu(api, tmp_path, monkeypatch, capsys):
    def zablokowana(_db):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(ladowanie, "ostrzezenie_o_lukach", zablokowana)
    utworz_baze(tmp_path / "nbp.db")
    argumenty = ["--zrodla", "A", "--od", "2025-03-10", "--do", "2025-03-14"]
    assert ladowanie.main(argumenty, sciezka=tmp_path / "nbp.db", pauza=lambda _: None) == 0
    assert "Nie udało się sprawdzić ciągłości danych: database is locked" in capsys.readouterr().out


def ciagle_numery(sciezka):
    """Fałszywe API numeruje tabele dniem roku; tu numery ciągłe jak w NBP: kolejny dzień roboczy 2025 r."""
    odpowiedz = odpowiedz_api(sciezka)
    rok = [t["effectiveDate"] for zakres in ("2025-01-01/2025-03-31", "2025-04-01/2025-06-30")
           for t in odpowiedz_api(f"exchangerates/tables/a/{zakres}")]
    for tabela in odpowiedz:
        tabela["no"] = f"{rok.index(tabela['effectiveDate']) + 1:03}/A/NBP/2025"
    return odpowiedz


def test_podsumowanie_loadera_ostrzega_az_do_uzupelnienia(api, tmp_path, capsys):
    """Jak w kroku 5 README: próbne ładowanie, przerwane pełne, zwykła aktualizacja, powtórzone pełne."""
    sciezka = tmp_path / "nbp.db"
    utworz_baze(sciezka)
    api.podmien("tables/a/2025-04-04", KeyboardInterrupt(), razy=1)
    api.podmien("tables/a", ciagle_numery)

    def laduj(*argv):
        kod = ladowanie.main(["--zrodla", "A", *argv, "--do", "2025-06-27"], sciezka=sciezka, pauza=lambda _: None)
        return kod, capsys.readouterr().out.split("Podsumowanie:")[1]

    luka = "tabela A między 2025-04-03 a 2025-06-02"
    kod, wyjscie = laduj("--od", "2025-06-01")
    assert kod == 0 and "UWAGA" not in wyjscie
    kod, wyjscie = laduj("--od", "2025-01-01")
    assert kod == 130 and luka in wyjscie
    kod, wyjscie = laduj()
    assert kod == 0 and luka in wyjscie and "ladowanie --od 2025-01-01" in wyjscie
    kod, wyjscie = laduj("--od", "2025-01-01")
    assert kod == 0 and "UWAGA" not in wyjscie
