"""Testy loadera CLI – bez internetu (fałszywe API z conftest.py), na bazie w tmp_path."""

import asyncio
import json
import os
import runpy
import signal
import subprocess
import sys
from datetime import date
from decimal import Decimal

import conftest
import pytest
from conftest import odpowiedz_api

from nbp_mcp import baza, ladowanie
from nbp_mcp.baza import polacz, utworz_baze
from nbp_mcp.klient import BladNBP, BladPrzejsciowy, BrakDanych

DZIS = date(2026, 12, 15)  # wtorek
TYDZIEN = ("--od", "2025-03-10", "--do", "2025-03-14")  # pn–pt, środa 12.03
# Dwa fragmenty tabeli A.
POLROCZE = ("--zrodla", "A", "--od", "2025-01-01", "--do", "2025-06-30")
FRAGMENT_1 = "exchangerates/tables/a/2025-01-01/2025-04-03"
FRAGMENT_2 = "exchangerates/tables/a/2025-04-04/2025-06-30"


@pytest.fixture
def sciezka(tmp_path):
    sciezka = tmp_path / "nbp.db"
    utworz_baze(sciezka)
    return sciezka


@pytest.fixture
def db(sciezka):
    """Osobne połączenie testu: widzi tylko zatwierdzone dane."""
    polaczenie = polacz(sciezka)
    yield polaczenie
    polaczenie.close()


@pytest.fixture
def pauzy():
    return []


@pytest.fixture(autouse=True)
def kupno_ponizej_sprzedazy(monkeypatch):
    """Fałszywe API dla części dni daje ask < bid, co baza słusznie odrzuca (CHECK). Wzorce
    odpowiedzi narzędzi zależą od tych wartości, więc porządkujemy je tylko tutaj."""
    oryginalny = conftest._kurs

    def kurs(tabela, kod, d):
        k = oryginalny(tabela, kod, d)
        return k if "mid" in k else dict(zip(("bid", "ask"), sorted(k.values()), strict=True))

    monkeypatch.setattr(conftest, "_kurs", kurs)


@pytest.fixture
def laduj(api, sciezka, pauzy):
    def uruchom(*argv, dzis=DZIS):
        return ladowanie.main(list(argv), sciezka=sciezka, dzis=dzis, pauza=pauzy.append)

    return uruchom


def ile(db, tabela):
    return db.execute(f"SELECT count(*) FROM {tabela}").fetchone()[0]


def przebiegi(db):
    return db.execute("SELECT status, rows_inserted, rows_skipped, error FROM meta_load ORDER BY id").fetchall()


def waluta(db, kod):
    return db.execute(
        "SELECT name, name_effective_date, successor_code FROM dim_currency WHERE code = ?", (kod,)
    ).fetchone()


def tabela_a(*tabele):
    """Odpowiedź /tables/a z podanych (numer, data, [(kod, nazwa, kurs), …])."""
    return lambda _sciezka: [
        {"table": "A", "no": no, "effectiveDate": data, "rates": [
            {"code": kod, "mid": Decimal(kurs), **({"currency": nazwa} if nazwa else {"country": "kraj"})}
            for kod, nazwa, kurs in kursy
        ]}
        for no, data, kursy in tabele
    ]


def laduj_dzien(laduj, api, data, *kursy, no=None):
    """Ładuje jedną tabelę A o podanej treści."""
    api.podmien(f"tables/a/{data}", tabela_a((no or f"{data}/A", data, kursy)), razy=1)
    return laduj("--zrodla", "A", "--od", data, "--do", data)


# ---------- pełny i ponowny przebieg ----------


def test_pelny_przebieg(laduj, api, db, capsys):
    assert laduj(*TYDZIEN) == 0
    assert api == [
        "exchangerates/tables/a/2025-03-10/2025-03-14",
        "exchangerates/tables/b/2025-03-10/2025-03-14",
        "exchangerates/tables/c/2025-03-10/2025-03-14",
        "cenyzlota/2025-03-10/2025-03-14",
    ]
    assert db.execute("SELECT table_type, count(*) FROM dim_nbp_table GROUP BY 1 ORDER BY 1").fetchall() == [
        ("A", 5), ("B", 1), ("C", 5)]
    assert (ile(db, "fact_mid_rate"), ile(db, "fact_bid_ask_rate"), ile(db, "fact_gold_price")) == (28, 20, 5)

    # Wartości dokładnie z API: po jednym wierszu z każdej tabeli faktów.
    dzien = "2025-03-12"
    (a,) = odpowiedz_api(f"exchangerates/tables/a/{dzien}")
    (c,) = odpowiedz_api(f"exchangerates/tables/c/{dzien}")
    (zloto,) = odpowiedz_api(f"cenyzlota/{dzien}")
    usd, usd_c = a["rates"][0], c["rates"][0]
    assert db.execute(
        "SELECT effective_date, table_type, table_no, currency_code, currency_name, mid FROM v_mid_rate "
        "WHERE effective_date = ? AND table_type = 'A' AND currency_code = 'USD'", (dzien,)
    ).fetchall() == [(dzien, "A", a["no"], "USD", "dolar amerykański", float(usd["mid"]))]
    assert db.execute(
        "SELECT effective_date, trading_date, table_no, bid, ask FROM v_bid_ask_rate "
        "WHERE effective_date = ? AND currency_code = 'USD'", (dzien,)
    ).fetchall() == [(dzien, "2025-03-11", c["no"], float(usd_c["bid"]), float(usd_c["ask"]))]
    assert db.execute("SELECT price FROM fact_gold_price WHERE date = ?", (dzien,)).fetchone() == (
        float(zloto["cena"]),)
    assert waluta(db, "USD") == ("dolar amerykański", "2025-03-14", None)

    # 11 nagłówków + 28 + 20 + 5; dim_currency poza licznikiem.
    assert przebiegi(db) == [("ok", 64, 0, None)]
    assert "Tabela A 2025-03-10 – 2025-03-14: wstawione 30, pominięte 0" in capsys.readouterr().out


def test_kursy_zapisane_z_pelna_dokladnoscia(laduj, api, db):
    """Prawdziwe kursy z tabeli A: IDR ma 8 miejsc po przecinku, HUF 6."""
    # Źródło: nbp.pl, tabela A z 23.12.2026 (w teście pod inną datą).
    laduj_dzien(laduj, api, "2025-03-12", ("HUF", "forint", "0.012093"), ("IDR", "rupia", "0.00022547"))
    assert db.execute("SELECT currency_code, mid FROM fact_mid_rate ORDER BY 1").fetchall() == [
        ("HUF", 0.012093), ("IDR", 0.00022547)]


def test_meta_load_source_i_params(laduj, db):
    laduj("--zrodla", "zloto,a", *TYDZIEN)
    source, params, poczatek, koniec = db.execute(
        "SELECT source, params, started_at, finished_at FROM meta_load").fetchone()
    assert source == "A,zloto"  # stała kolejność, nie kolejność z argumentu
    assert json.loads(params) == {
        "zrodla": ["A", "zloto"], "od": "2025-03-10", "do": "2025-03-14", "tryb": "od",
        "zakresy": {"A": ["2025-03-10", "2025-03-14"], "zloto": ["2025-03-10", "2025-03-14"]},
    }
    assert poczatek <= koniec


def test_ponowny_przebieg_niczego_nie_dubluje(laduj, db):
    laduj(*TYDZIEN)
    tabele = ("dim_currency", "dim_nbp_table", "fact_mid_rate", "fact_bid_ask_rate", "fact_gold_price")
    przed = {t: db.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall() for t in tabele}
    assert laduj(*TYDZIEN) == 0
    assert {t: db.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall() for t in tabele} == przed
    assert przebiegi(db) == [("ok", 64, 0, None), ("ok", 0, 64, None)]


def test_fragment_to_jedno_zapytanie_i_jedna_transakcja(laduj, api, db):
    """W chwili drugiego zapytania pierwszy fragment jest już zatwierdzony (widać go z innego połączenia)."""
    widoczne = []

    def drugi(sciezka):
        widoczne.append((ile(db, "dim_nbp_table"), przebiegi(db)))
        return odpowiedz_api(sciezka)

    api.podmien("2025-04-04", drugi)
    assert laduj(*POLROCZE) == 0
    assert api == [FRAGMENT_1, FRAGMENT_2]
    assert widoczne == [(67, [("running", 67 * 6, 0, None)])]


def test_zloto_fragmenty_po_367_dni(laduj, api):
    assert laduj("--zrodla", "zloto", "--od", "2013-01-02", "--do", "2014-12-31") == 0
    assert api == ["cenyzlota/2013-01-02/2014-01-03", "cenyzlota/2014-01-04/2014-12-31"]


# ---------- konflikty ----------


def test_druga_tabela_tego_samego_dnia_to_blad(laduj, api, db):
    assert laduj_dzien(laduj, api, "2025-03-12", ("USD", "dolar", "4"), no="50/A/NBP/2025") == 0
    assert laduj_dzien(laduj, api, "2025-03-12", ("USD", "dolar", "4"), no="50a/A/NBP/2025") == 1
    status, wstawione, pominiete, blad = przebiegi(db)[1]
    assert (status, wstawione, pominiete) == ("error", 0, 0)
    assert "UNIQUE" in blad and "Tabela A, fragment 2025-03-12" in blad
    assert ile(db, "dim_nbp_table") == 1


def test_ten_sam_numer_z_inna_data_to_blad(laduj, api, db):
    laduj_dzien(laduj, api, "2025-03-12", ("USD", "dolar", "4"), no="50/A/NBP/2025")
    assert laduj_dzien(laduj, api, "2025-03-13", ("USD", "dolar", "4"), no="50/A/NBP/2025") == 1
    status, *_, blad = przebiegi(db)[1]
    assert status == "error"
    assert "50/A/NBP/2025" in blad and "2025-03-12" in blad and "2025-03-13" in blad
    assert ile(db, "fact_mid_rate") == 1


def test_ten_sam_numer_z_inna_data_notowania_to_blad(laduj, api, db):
    def inne_notowanie(sciezka):
        (tabela,) = odpowiedz_api(sciezka)
        return [{**tabela, "tradingDate": "2025-03-07"}]

    argumenty = ("--zrodla", "C", "--od", "2025-03-12", "--do", "2025-03-12")
    assert laduj(*argumenty) == 0
    api.podmien("tables/c", inne_notowanie)
    assert laduj(*argumenty) == 1
    assert "2025-03-07" in przebiegi(db)[1][3]


def test_ten_sam_numer_z_innym_typem_to_blad(laduj, api, db):
    laduj_dzien(laduj, api, "2025-03-12", ("USD", "dolar", "4"), no="50/NBP/2025")
    api.podmien("tables/b", lambda _: [
        {**tabela, "table": "B"} for tabela in tabela_a(("50/NBP/2025", "2025-03-12", [("USD", "dolar", "4")]))("")])
    assert laduj("--zrodla", "B", "--od", "2025-03-12", "--do", "2025-03-12") == 1
    assert "50/NBP/2025" in przebiegi(db)[1][3]


def test_load_id_wskazuje_przebieg_ktory_wstawil_wiersz(laduj, db):
    laduj("--zrodla", "A,zloto", "--od", "2025-03-10", "--do", "2025-03-11")
    laduj("--zrodla", "A,zloto", "--od", "2025-03-11", "--do", "2025-03-12")
    oczekiwane = [("2025-03-10", 1), ("2025-03-11", 1), ("2025-03-12", 2)]
    assert db.execute("SELECT effective_date, load_id FROM dim_nbp_table ORDER BY 1").fetchall() == oczekiwane
    assert db.execute("SELECT date, load_id FROM fact_gold_price ORDER BY 1").fetchall() == oczekiwane


def test_pominiety_kurs_z_inna_wartoscia_to_ostrzezenie(laduj, api, db, capsys):
    laduj_dzien(laduj, api, "2025-03-12", ("USD", "dolar", "4.10"), ("EUR", "euro", "4.5"))
    capsys.readouterr()
    assert laduj_dzien(laduj, api, "2025-03-12", ("USD", "dolar", "4.20"), ("EUR", "euro", "4.50")) == 0
    wyjscie = capsys.readouterr().out
    assert "USD (tabela A) 2025-03-12: mid 4.1 → 4.2" in wyjscie
    assert "ostrzeżenia 1" in wyjscie
    assert db.execute("SELECT currency_code, mid FROM fact_mid_rate ORDER BY 1").fetchall() == [
        ("EUR", 4.5), ("USD", 4.1)]
    assert przebiegi(db)[1] == ("ok", 0, 3, None)


@pytest.mark.parametrize(("pole", "kursy"), [("bid", ("3.8", "4.1")), ("ask", ("3.9", "4.2"))])
def test_tabela_c_ostrzega_o_zmianie_kazdego_z_kursow(laduj, api, db, capsys, pole, kursy):
    def tabela_c(bid, ask):
        return lambda _: [{
            "table": "C", "no": "50/C/NBP/2025", "tradingDate": "2025-03-11", "effectiveDate": "2025-03-12",
            "rates": [{"code": "USD", "currency": "dolar", "bid": Decimal(bid), "ask": Decimal(ask)}],
        }]

    argumenty = ("--zrodla", "C", "--od", "2025-03-12", "--do", "2025-03-12")
    api.podmien("tables/c", tabela_c("3.9", "4.1"), razy=1)
    api.podmien("tables/c", tabela_c(*kursy))
    laduj(*argumenty)
    capsys.readouterr()
    assert laduj(*argumenty) == 0
    wyjscie = capsys.readouterr().out
    assert f"USD (tabela C) 2025-03-12: {pole} " in wyjscie and "ostrzeżenia 1" in wyjscie
    assert db.execute("SELECT bid, ask FROM fact_bid_ask_rate").fetchall() == [(3.9, 4.1)]


def test_pominieta_cena_zlota_z_inna_wartoscia_to_ostrzezenie(laduj, api, db, capsys):
    argumenty = ("--zrodla", "zloto", "--od", "2025-03-12", "--do", "2025-03-12")
    api.podmien("cenyzlota", lambda _: [{"data": "2025-03-12", "cena": Decimal("370.5")}], razy=1)
    laduj(*argumenty)
    api.podmien("cenyzlota", lambda _: [{"data": "2025-03-12", "cena": 371}], razy=1)
    assert laduj(*argumenty) == 0
    assert "Złoto 2025-03-12: price 370.5 → 371.0" in capsys.readouterr().out
    assert db.execute("SELECT date, price, load_id FROM fact_gold_price").fetchall() == [("2025-03-12", 370.5, 1)]
    assert przebiegi(db)[1] == ("ok", 0, 1, None)


def test_api_zwraca_inny_typ_tabeli_to_blad(laduj, api, db):
    """Fakty mid tylko dla A i B, bid/ask tylko dla C – schemat tego nie pilnuje."""
    api.podmien("tables/b", tabela_a(("50/A/NBP/2025", "2025-03-12", [("USD", "dolar", "4")])))
    assert laduj("--zrodla", "B", *TYDZIEN) == 1
    assert ile(db, "dim_nbp_table") == ile(db, "fact_mid_rate") == 0


# ---------- powtórzony kod w jednej tabeli ----------


def test_powtorzony_kod_identyczne_kursy(laduj, api, db, capsys):
    assert laduj_dzien(laduj, api, "2025-03-12", *[("XOF", "frank CFA", "0.0054")] * 3) == 0
    assert ile(db, "fact_mid_rate") == 1
    assert przebiegi(db) == [("ok", 2, 0, None)]
    assert "usunięte powtórzenia 2" in capsys.readouterr().out


def test_powtorzony_kod_rozne_kursy_to_blad(laduj, api, db):
    assert laduj_dzien(laduj, api, "2025-03-12", ("XOF", "frank CFA", "0.0054"), ("XOF", "frank CFA", "0.0055")) == 1
    status, wstawione, pominiete, blad = przebiegi(db)[0]
    assert (status, wstawione, pominiete) == ("error", 0, 0)
    assert "XOF" in blad
    assert ile(db, "dim_nbp_table") == ile(db, "dim_currency") == 0


# ---------- kursy zerowe i fakty odrzucone przez bazę ----------


def tabela_b(*tabele):
    """Jak tabela_a, ale tabela B."""
    return lambda sciezka: [{**tabela, "table": "B"} for tabela in tabela_a(*tabele)(sciezka)]


ZERA_ZWR = (
    ("5/B/NBP/2009", "2009-02-04", [("ZWR", "dolar Zimbabwe", "0.0001"), ("AFN", "afgani", "0.07")]),
    ("6/B/NBP/2009", "2009-02-11", [("ZWR", "dolar Zimbabwe", "0.0000"), ("AFN", "afgani", "0.07")]),
    ("7/B/NBP/2009", "2009-02-18", [("ZWR", "dolar Zimbabwe", "0")]),  # bez kropki: int, nie Decimal
)
LUTY_2009 = ("--zrodla", "B", "--od", "2009-02-04", "--do", "2009-02-18")


def test_kurs_zerowy_pominiety_z_ostrzezeniem(laduj, api, db, capsys):
    api.podmien("tables/b", tabela_b(*ZERA_ZWR))
    assert laduj(*LUTY_2009) == 0
    assert db.execute("SELECT table_no, currency_code, mid FROM v_mid_rate ORDER BY 1, 2").fetchall() == [
        ("5/B/NBP/2009", "AFN", 0.07), ("5/B/NBP/2009", "ZWR", 0.0001), ("6/B/NBP/2009", "AFN", 0.07)]
    assert ile(db, "dim_nbp_table") == 3  # nagłówki wszystkich tabel, także tej z samym zerem
    assert waluta(db, "ZWR") == ("dolar Zimbabwe", "2009-02-18", None)
    assert przebiegi(db) == [("ok", 6, 0, None)]
    wyjscie = capsys.readouterr().out
    for numer, data in (("6/B/NBP/2009", "2009-02-11"), ("7/B/NBP/2009", "2009-02-18")):
        assert f"Ostrzeżenie – ZWR (tabela B) {data}: kurs 0 w tabeli nr {numer}" in wyjscie
    assert "wstawione 6, pominięte 0, usunięte powtórzenia 0, ostrzeżenia 2, w tym kursy zerowe 2" in wyjscie


def test_ponowny_przebieg_z_kursem_zerowym(laduj, api, db, capsys):
    api.podmien("tables/b", tabela_b(*ZERA_ZWR))
    laduj(*LUTY_2009)
    capsys.readouterr()
    assert laduj(*LUTY_2009) == 0
    assert przebiegi(db) == [("ok", 6, 0, None), ("ok", 0, 6, None)]
    assert "w tym kursy zerowe 2" in capsys.readouterr().out


def test_kursy_zerowe_sumowane_z_kilku_fragmentow(laduj, api, db, capsys):
    """Jak w pełnym ładowaniu: granica fragmentu wypada między dwoma zerami ZWR."""
    api.podmien("tables/b/2008-11-17/2009-02-17", tabela_b(*ZERA_ZWR[:2]))
    api.podmien("tables/b/2009-02-18", tabela_b(ZERA_ZWR[2]))
    assert laduj("--zrodla", "B", "--od", "2008-11-17", "--do", "2009-02-18") == 0
    assert len(api) == 2
    assert przebiegi(db) == [("ok", 6, 0, None)]
    assert "ostrzeżenia 2, w tym kursy zerowe 2" in capsys.readouterr().out


def test_kurs_zerowy_w_tabeli_a_tez_pominiety(laduj, api, db):
    assert laduj_dzien(laduj, api, "2025-03-12", ("USD", "dolar", "0"), ("EUR", "euro", "4.5")) == 0
    assert db.execute("SELECT currency_code FROM fact_mid_rate").fetchall() == [("EUR",)]
    assert przebiegi(db) == [("ok", 2, 0, None)]


def test_kurs_ujemny_to_blad(laduj, api, db):
    assert laduj_dzien(laduj, api, "2025-03-12", ("EUR", "euro", "4.5"), ("USD", "dolar", "-0.0001")) == 1
    status, wstawione, pominiete, blad = przebiegi(db)[0]
    assert (status, wstawione, pominiete) == ("error", 0, 0)
    assert "USD (tabela A) 2025-03-12: baza odrzuciła mid -0.0001" in blad
    assert "CHECK" in blad and "EUR" not in blad
    assert ile(db, "dim_nbp_table") == ile(db, "fact_mid_rate") == 0


@pytest.mark.parametrize(("bid", "ask"), [("0", "0"), ("0", "4.1"), ("3.9", "0")])
def test_zero_w_tabeli_c_to_blad(laduj, api, db, bid, ask):
    api.podmien("tables/c", lambda _: [{
        "table": "C", "no": "50/C/NBP/2025", "tradingDate": "2025-03-11", "effectiveDate": "2025-03-12",
        "rates": [{"code": "USD", "currency": "dolar", "bid": Decimal(bid), "ask": Decimal(ask)}],
    }])
    assert laduj("--zrodla", "C", "--od", "2025-03-12", "--do", "2025-03-12") == 1
    status, *_, blad = przebiegi(db)[0]
    assert status == "error"
    assert f"USD (tabela C) 2025-03-12: baza odrzuciła bid {float(bid)}, ask {float(ask)}" in blad
    assert ile(db, "dim_nbp_table") == ile(db, "fact_bid_ask_rate") == 0


@pytest.mark.parametrize("cena", ["0", "-1.5"])
def test_zla_cena_zlota_to_blad(laduj, api, db, cena):
    api.podmien("cenyzlota", lambda _: [
        {"data": "2025-03-11", "cena": Decimal("370.5")}, {"data": "2025-03-12", "cena": Decimal(cena)}])
    assert laduj("--zrodla", "zloto", *TYDZIEN) == 1
    status, wstawione, _, blad = przebiegi(db)[0]
    assert (status, wstawione) == ("error", 0)
    assert f"Złoto 2025-03-12: baza odrzuciła price {float(cena)}" in blad
    assert ile(db, "fact_gold_price") == 0


# ---------- nazwy walut ----------


def test_stary_format_bez_nazw(laduj, db):
    """Tabele A i C z 2002-01-02: bez nazw, EUR dwa razy, notowanie C z 2001-12-31."""
    assert laduj("--zrodla", "A,C", "--od", "2002-01-02", "--do", "2002-01-02") == 0
    assert db.execute("SELECT DISTINCT name = code, name_effective_date FROM dim_currency").fetchall() == [(1, None)]
    assert db.execute("SELECT trading_date FROM dim_nbp_table WHERE table_type = 'C'").fetchone() == ("2001-12-31",)
    assert przebiegi(db) == [("ok", 1 + 5 + 1 + 4, 0, None)]


def test_nazwa_uzupelniana_i_nie_kasowana(laduj, api, db):
    laduj_dzien(laduj, api, "2004-04-30", ("USD", None, "4"))
    assert waluta(db, "USD") == ("USD", None, None)
    laduj_dzien(laduj, api, "2004-05-04", ("USD", "dolar amerykański", "4"))
    assert waluta(db, "USD") == ("dolar amerykański", "2004-05-04", None)
    laduj_dzien(laduj, api, "2004-05-05", ("USD", None, "4"))
    assert waluta(db, "USD") == ("dolar amerykański", "2004-05-04", None)


def test_nazwa_nowsza_nadpisuje_starsza_nie(laduj, api, db):
    laduj_dzien(laduj, api, "2010-01-05", ("TRY", "nazwa z 2010", "2"))
    laduj_dzien(laduj, api, "2020-01-07", ("TRY", "nazwa z 2020", "2"))
    assert waluta(db, "TRY") == ("nazwa z 2020", "2020-01-07", None)
    laduj_dzien(laduj, api, "2015-01-07", ("TRY", "nazwa z 2015", "2"))  # uzupełnienie wstecz
    assert waluta(db, "TRY") == ("nazwa z 2020", "2020-01-07", None)


def test_nazwa_poprawiona_dla_tej_samej_daty(laduj, api, db):
    laduj_dzien(laduj, api, "2020-01-07", ("TRY", "literowka", "2"))
    laduj_dzien(laduj, api, "2020-01-07", ("TRY", "lira turecka", "2"))
    assert waluta(db, "TRY") == ("lira turecka", "2020-01-07", None)


def test_nazwa_najnowsza_w_jednym_fragmencie(laduj, api, db):
    """Kolejność tabel w odpowiedzi nie ma znaczenia; tabela bez nazwy nie zasłania nazwy."""
    api.podmien("tables/a", tabela_a(
        ("2", "2004-05-05", [("USD", "nowa", "4")]),
        ("1", "2004-05-04", [("USD", "stara", "4")]),
        ("3", "2004-05-06", [("USD", None, "4")]),
    ))
    assert laduj("--zrodla", "A", "--od", "2004-05-04", "--do", "2004-05-06") == 0
    assert waluta(db, "USD") == ("nowa", "2004-05-05", None)


# ---------- waluty następcze ----------


def test_mapa_nastepczyn():
    assert set(ladowanie.NASTEPCZYNIE) == {
        "ATS", "BEF", "ESP", "FIM", "FRF", "GRD", "IEP", "ITL", "LUF", "NLG", "PTE",
        "SIT", "CYP", "MTL", "SKK", "EEK", "LVL", "LTL", "HRK", "BGN",
    }
    assert set(ladowanie.NASTEPCZYNIE.values()) == {"EUR"}


def test_nastepczyni_tymczasowa_dostaje_nazwe_z_api(laduj, api, db):
    laduj_dzien(laduj, api, "2008-01-02", ("SKK", "korona słowacka", "0.1"))  # EUR nie ma w tabeli ani w bazie
    assert waluta(db, "SKK") == ("korona słowacka", "2008-01-02", "EUR")
    assert waluta(db, "EUR") == ("EUR", None, None)
    laduj_dzien(laduj, api, "2008-01-03", ("EUR", "euro", "3.6"))
    assert waluta(db, "EUR") == ("euro", "2008-01-03", None)


def test_nastepczyni_bez_nazwy_w_api_tez_ustawiana(laduj, api, db):
    laduj_dzien(laduj, api, "2002-01-02", ("ATS", None, "0.258"))  # Źródło: nbp.pl, tabela A z 02.01.2002
    assert waluta(db, "ATS") == ("ATS", None, "EUR")


def test_nastepczyni_waluty_z_bazy_po_rozszerzeniu_mapy(laduj, api, db, monkeypatch):
    """Wpis dodany do mapy później działa też dla waluty, której nie ma już w nowych tabelach."""
    with monkeypatch.context() as m:
        m.delitem(ladowanie.NASTEPCZYNIE, "HRK")
        laduj_dzien(laduj, api, "2020-01-02", ("HRK", "kuna", "0.57"))
        assert waluta(db, "HRK") == ("kuna", "2020-01-02", None)
    laduj_dzien(laduj, api, "2025-03-12", ("USD", "dolar", "4"))
    assert waluta(db, "HRK") == ("kuna", "2020-01-02", "EUR")
    assert waluta(db, "EUR") == ("EUR", None, None)


# ---------- błędy i przerwanie ----------


def test_blad_w_drugim_fragmencie(laduj, api, db, capsys):
    api.podmien("2025-04-04", BladNBP("awaria testowa"))
    assert laduj("--zrodla", "A,zloto", *POLROCZE[2:]) == 1
    assert api == [FRAGMENT_1, FRAGMENT_2]  # złoto już nieładowane
    assert db.execute("SELECT max(effective_date) FROM dim_nbp_table").fetchone() == ("2025-04-03",)
    (przebieg,) = przebiegi(db)
    assert przebieg == ("error", 67 * 6, 0, "Tabela A, fragment 2025-04-04 – 2025-06-30: awaria testowa")
    assert db.execute("SELECT finished_at IS NOT NULL FROM meta_load").fetchone() == (1,)
    wyjscie = capsys.readouterr()
    assert "uv run python -m nbp_mcp.ladowanie --zrodla A,zloto --od 2025-01-01 --do 2025-06-30\n" in wyjscie.err
    assert "Złoto 2025-01-01 – 2025-06-30: nie rozpoczęto" in wyjscie.out


def test_blad_w_trakcie_zapisu_wycofuje_caly_fragment(laduj, api, db):
    """Druga tabela fragmentu jest błędna: znika też pierwsza i jej waluty."""
    api.podmien("tables/a", tabela_a(
        ("1", "2025-03-11", [("USD", "dolar", "4")]), ("2", "2025-03-11", [("EUR", "euro", "4")])))
    assert laduj("--zrodla", "A", *TYDZIEN) == 1
    assert [ile(db, t) for t in ("dim_currency", "dim_nbp_table", "fact_mid_rate")] == [0, 0, 0]
    assert przebiegi(db)[0][:3] == ("error", 0, 0)


def test_liczniki_w_tej_samej_transakcji_co_dane(laduj, db):
    with db:
        db.execute("CREATE TRIGGER blad BEFORE UPDATE OF rows_inserted ON meta_load "
                   "BEGIN SELECT raise(ABORT, 'awaria licznika'); END")
    assert laduj("--zrodla", "A", *TYDZIEN) == 1
    assert ile(db, "dim_nbp_table") == ile(db, "fact_mid_rate") == 0
    assert "awaria licznika" in przebiegi(db)[0][3]


def test_ctrl_c_w_trakcie_zapytania(laduj, api, db):
    """Prawdziwy SIGINT: asyncio anuluje zadanie, a status i tak zostaje zapisany."""
    w_zadaniu = []

    async def sigint(_sciezka):
        os.kill(os.getpid(), signal.SIGINT)
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            w_zadaniu.append("CancelledError")
            raise

    api.podmien("2025-04-04", sigint)
    assert laduj(*POLROCZE) == 130
    assert w_zadaniu == ["CancelledError"]
    (przebieg,) = przebiegi(db)
    assert przebieg == ("error", 67 * 6, 0, "Przerwano przez użytkownika (Ctrl+C).")


def test_ctrl_c_w_trakcie_transakcji(laduj, api, db, monkeypatch):
    oryginalna = ladowanie._zapisz_tabele

    def przerwij(db, load_id, zrodlo, tabela):
        if tabela["effectiveDate"] == "2025-04-08":
            raise KeyboardInterrupt
        return oryginalna(db, load_id, zrodlo, tabela)

    monkeypatch.setattr(ladowanie, "_zapisz_tabele", przerwij)
    assert laduj(*POLROCZE) == 130
    assert db.execute("SELECT max(effective_date) FROM dim_nbp_table").fetchone() == ("2025-04-03",)
    assert przebiegi(db)[0][:3] == ("error", 67 * 6, 0)


# ---------- tryb przyrostowy ----------


def test_przyrostowy_start_osobno_dla_kazdego_zrodla(laduj, api, db):
    laduj("--zrodla", "A", "--od", "2026-12-01", "--do", "2026-12-10")
    laduj("--zrodla", "B,C", "--od", "2026-12-01", "--do", "2026-12-04")
    laduj("--zrodla", "zloto", "--od", "2026-12-01", "--do", "2026-12-08")
    api.clear()
    assert laduj() == 0
    assert api == [
        "exchangerates/tables/a/2026-12-11/2026-12-15",
        "exchangerates/tables/b/2026-12-03/2026-12-15",  # ostatnia tabela B: środa 2026-12-02
        "exchangerates/tables/c/2026-12-05/2026-12-15",
        "cenyzlota/2026-12-09/2026-12-15",
    ]
    (params,) = db.execute("SELECT params FROM meta_load ORDER BY id DESC").fetchone()
    assert (json.loads(params)["tryb"], json.loads(params)["od"]) == ("przyrostowy", None)


def test_przyrostowy_zrodlo_aktualne(laduj, api, db, capsys):
    laduj("--zrodla", "A", "--od", "2026-12-14")
    api.clear()
    assert laduj("--zrodla", "A") == 0
    assert api == []
    assert przebiegi(db)[1] == ("ok", 0, 0, None)
    assert "Tabela A: dane są aktualne" in capsys.readouterr().out


def test_przyrostowy_puste_zrodlo(laduj, api, db, capsys):
    laduj("--zrodla", "A", "--od", "2026-12-14")
    api.clear()
    assert laduj() == 1
    blad = capsys.readouterr().err
    # Wszystkie puste źródła naraz, z podpowiedzią właściwej daty.
    assert "Tabela B" in blad and "Tabela C" in blad and "Tabela A" not in blad
    assert "Złoto: brak danych w bazie, nie wiadomo, od kiedy ładować – podaj początek, np. --od 2013-01-02" in blad
    assert api == [] and len(przebiegi(db)) == 1


# ---------- granice zakresu ----------


def test_przyciecie_od_do_poczatku_historii(laduj, api, capsys):
    assert laduj("--zrodla", "A,zloto", "--od", "2012-12-20", "--do", "2013-01-10") == 0
    assert api == ["exchangerates/tables/a/2012-12-20/2013-01-10", "cenyzlota/2013-01-02/2013-01-10"]
    wyjscie = capsys.readouterr().out
    assert "Złoto: historia zaczyna się 2013-01-02" in wyjscie
    assert "Tabela A: historia" not in wyjscie


def test_caly_zakres_przed_historia(laduj, api, db, capsys):
    assert laduj("--od", "2012-01-02", "--do", "2013-01-01") == 1
    blad = capsys.readouterr().err
    assert "Złoto" in blad and "--zrodla" in blad and "Tabela A" not in blad
    assert api == [] and przebiegi(db) == []


def test_przyciecie_do_do_dzis(laduj, api, capsys):
    assert laduj("--zrodla", "A", "--od", "2026-12-14", "--do", "2027-01-31") == 0
    assert api == ["exchangerates/tables/a/2026-12-14/2026-12-15"]
    assert "ładuję do dziś (2026-12-15)" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("argumenty", "komunikat"),
    [
        (("--od", "2025-03-14", "--do", "2025-03-10"), "nie może być późniejsze"),
        (("--od", "2026-12-16"), "z przyszłości"),
        (("--od", "2026-12-16", "--do", "2026-12-20"), "z przyszłości"),
    ],
)
def test_bledny_zakres_bez_wiersza_w_meta_load(laduj, api, db, capsys, argumenty, komunikat):
    assert laduj(*argumenty) == 1
    assert komunikat in capsys.readouterr().err
    assert api == [] and przebiegi(db) == []


@pytest.mark.parametrize(
    "argumenty",
    [("--od", "2025-02-30"), ("--od", "20250310"), ("--do", "10.03.2025"), ("--zrodla", "A,D"), ("--zrodla", "")],
)
def test_zle_argumenty_bez_wiersza_w_meta_load(laduj, api, db, argumenty):
    with pytest.raises(SystemExit) as e:
        laduj(*argumenty)
    assert e.value.code == 2
    assert api == [] and przebiegi(db) == []


@pytest.mark.parametrize(("od", "luka"), [("2025-03-14", False), ("2025-03-15", False), ("2025-03-16", True)])
def test_ostrzezenie_o_luce(laduj, capsys, od, luka):
    laduj("--zrodla", "A", *TYDZIEN)  # ostatnia data: 2025-03-14
    capsys.readouterr()
    assert laduj("--zrodla", "A", "--od", od, "--do", "2025-03-20") == 0
    assert ("zostawi lukę" in capsys.readouterr().out) is luka


# ---------- 404 i ponowienia ----------


def test_404_dla_14_dni_to_zero_wierszy(laduj, api, db):
    api.podmien("tables/b", BrakDanych())
    assert laduj("--zrodla", "B", "--od", "2025-03-01", "--do", "2025-03-14") == 0
    assert przebiegi(db) == [("ok", 0, 0, None)]


def test_404_dla_15_dni_to_blad(laduj, api, db):
    api.podmien("tables/b", BrakDanych())
    assert laduj("--zrodla", "B", "--od", "2025-03-01", "--do", "2025-03-15") == 1
    assert "15 dni" in przebiegi(db)[0][3]
    assert len(api) == 1  # 404 nie jest ponawiane


def test_ponowienia_az_do_skutku(laduj, api, db, pauzy):
    api.podmien("tables/a", BladPrzejsciowy("kod HTTP 503"), razy=3)
    assert laduj("--zrodla", "A", *TYDZIEN) == 0
    assert len(api) == 4
    assert pauzy == [ladowanie.PAUZA_S, 1, 2, 4]
    assert przebiegi(db) == [("ok", 30, 0, None)]


def test_uporczywy_blad_po_wyczerpaniu_ponowien(laduj, api, db, pauzy):
    api.podmien("tables/a", BladPrzejsciowy("kod HTTP 503"))
    assert laduj("--zrodla", "A", *TYDZIEN) == 1
    assert len(api) == 4
    assert pauzy == [ladowanie.PAUZA_S, 1, 2, 4]
    assert "kod HTTP 503" in przebiegi(db)[0][3]


def test_inne_4xx_bez_ponowien(laduj, api, pauzy):
    api.podmien("tables/a", BladNBP("kod HTTP 400"))
    assert laduj("--zrodla", "A", *TYDZIEN) == 1
    assert len(api) == 1
    assert pauzy == [ladowanie.PAUZA_S]


def test_pauza_przed_kazdym_zapytaniem(laduj, pauzy):
    laduj(*TYDZIEN)
    assert pauzy == [ladowanie.PAUZA_S] * 4


# ---------- start: wcześniejsze przebiegi i stan bazy ----------


def test_wypisuje_wczesniejsze_nieudane_przebiegi(laduj, db, capsys):
    laduj("--zrodla", "A", *TYDZIEN)
    assert "Wcześniejsze przebiegi" not in capsys.readouterr().out
    with db:
        db.executemany(
            "INSERT INTO meta_load (started_at, source, params, status, error) VALUES (?, 'A', ?, ?, ?)",
            [(f"2026-12-0{i}", f"params-{i}", "error", f"blad-{i}") for i in range(1, 7)]
            + [("2026-12-07", "params-7", "running", None)],
        )
    assert laduj("--zrodla", "A", *TYDZIEN) == 0
    wyjscie = capsys.readouterr().out
    assert "2026-12-07 [running] params-7" in wyjscie
    assert "2026-12-03 [error] params-3: blad-3" in wyjscie
    assert "params-2" not in wyjscie and "starsze: 2" in wyjscie  # pięć najnowszych
    assert db.execute("SELECT count(*) FROM meta_load WHERE status = 'running'").fetchone() == (1,)  # bez wznawiania


def test_start_po_naglym_zabiciu_procesu_w_trakcie_zapisu(laduj, sciezka, db):
    """Zostaje dziennik do wycofania (nbp.db-journal), a do tego potrzebne jest połączenie do zapisu."""
    zabity = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA cache_size = 1")
db.executemany("INSERT INTO dim_currency (code, name) VALUES (?, ?)", ((f"{i:03}", "x" * 500) for i in range(1000)))
os._exit(0)
"""
    subprocess.run([sys.executable, "-c", zabity, str(sciezka)], check=True)
    assert os.path.getsize(f"{sciezka}-journal") > 0
    assert laduj("--zrodla", "A", *TYDZIEN) == 0
    assert ile(db, "dim_currency") == 5  # niezatwierdzone wiersze wycofane


@pytest.mark.filterwarnings("ignore:.*found in sys.modules.*:RuntimeWarning")
def test_uruchomienie_modulu_zwraca_kod_bledu(api, tmp_path, monkeypatch):
    monkeypatch.setattr(baza, "DOMYSLNA_SCIEZKA", tmp_path / "brak.db")
    monkeypatch.setattr(sys, "argv", ["ladowanie", "--od", "2025-03-10"])
    with pytest.raises(SystemExit) as e:
        runpy.run_module("nbp_mcp.ladowanie", run_name="__main__")
    assert e.value.code == 1
    assert api == []


def test_brak_bazy_nie_tworzy_pliku(api, tmp_path, capsys):
    brak = tmp_path / "brak.db"
    assert ladowanie.main(["--od", "2025-03-10"], sciezka=brak, dzis=DZIS, pauza=lambda _: None) == 1
    assert "uv run python -m nbp_mcp.baza" in capsys.readouterr().err
    assert not brak.exists() and api == []


def test_baza_bez_schematu(api, tmp_path, capsys):
    pusta = tmp_path / "pusta.db"
    pusta.touch()
    assert ladowanie.main(["--od", "2025-03-10"], sciezka=pusta, dzis=DZIS, pauza=lambda _: None) == 1
    blad = capsys.readouterr().err
    assert "nie ma schematu" in blad
    assert "uv run python -m nbp_mcp.baza" in blad
    assert api == []


@pytest.mark.parametrize(
    "brakujace",
    [
        ["meta_load.rows_skipped"],
        ["dim_currency.name_effective_date"],
        ["meta_load.rows_skipped", "dim_currency.name_effective_date"],
    ],
)
def test_stary_schemat_podaje_kolumny_i_nie_radzi_usuniecia(laduj, api, db, sciezka, capsys, brakujace):
    assert laduj(*TYDZIEN) == 0  # baza z danymi
    for tabela, kolumna in (nazwa.split(".") for nazwa in brakujace):
        db.execute(f"ALTER TABLE {tabela} RENAME COLUMN {kolumna} TO dawna_{kolumna}")
    db.close()
    api.clear()
    capsys.readouterr()
    przed = sciezka.read_bytes()

    assert laduj(*TYDZIEN) == 1
    blad = capsys.readouterr().err
    assert f"Baza {sciezka} ma stary schemat, brakuje kolumn: {', '.join(brakujace)}. " in blad
    assert "Loader niczego w niej nie zmienił. Nie usuwaj tego pliku, bo zawiera dane" in blad
    assert "migracja schematu" in blad
    for zla_rada in ("usuń", "przenieś", "od nowa", "nbp_mcp.baza"):
        assert zla_rada not in blad.lower()
    assert sciezka.read_bytes() == przed
    assert api == []
