"""Testy pobierania notowań dla narzędzi MCP i granicy lista/podsumowanie – bez połączenia z internetem."""

import asyncio
from datetime import date, timedelta
from decimal import Decimal

import pytest
from conftest import _wartosc, odpowiedz_api

import server
from nbp_mcp.formatowanie import MAKS_WIERSZY, odpowiedz_kursy, odpowiedz_zloto
from nbp_mcp.klient import BladNBP, BrakDanych
from nbp_mcp.notowania import pobierz_kursy, pobierz_zloto
from nbp_mcp.walidacja import waliduj_tabele

D = date.fromisoformat


@pytest.mark.parametrize("podana", ["C", "c", " c "])
def test_waliduj_tabele_ujednolica_zapis(podana):
    assert waliduj_tabele(podana) == "C"


@pytest.mark.parametrize("podana", ["D", "", "AB", None, 1])
def test_waliduj_tabele_blad(podana):
    with pytest.raises(BladNBP, match="Tabela musi być jedną z: A, B, C"):
        waliduj_tabele(podana)


@pytest.mark.parametrize(
    ("od", "do", "endpoint"),
    [
        ("2025-03-10", "2025-03-11", "tables"),
        ("2025-01-01", "2025-12-31", "rates"),  # 3 zapytania zamiast 4
    ],
)
def test_kolejnosc_data_potem_kody(api, od, do, endpoint):
    wiersze, uwagi = asyncio.run(pobierz_kursy("A", ["GBP", "CHF", "USD"], D(od), D(do), None))
    assert all(s.startswith(f"exchangerates/{endpoint}/a") for s in api)
    assert uwagi == []
    assert [w["code"] for w in wiersze[:6]] == ["GBP", "CHF", "USD"] * 2
    daty = [w["effectiveDate"] for w in wiersze]
    assert daty == sorted(daty)


def test_rates_najpierw_uwagi_o_walutach_spoza_tabeli(api):
    api.podmien("/rates/a/usd", BrakDanych())
    wiersze, uwagi = asyncio.run(
        pobierz_kursy("A", ["USD", "XYZ", "EUR"], D("2025-01-01"), D("2025-12-31"), None)
    )
    assert {w["code"] for w in wiersze} == {"EUR"}
    spoza_tabeli, bez_notowan = uwagi
    assert spoza_tabeli.startswith("Waluty XYZ nie ma w tabeli A")
    assert bez_notowan.startswith("Brak notowań kursu USD w tabeli A")
    assert api.count("exchangerates/tables/a") == 1


def test_brak_tabel_z_okresu_przechodzi_do_narzedzia(api):
    with pytest.raises(BrakDanych):
        asyncio.run(pobierz_kursy("A", None, D("2025-03-15"), D("2025-03-15"), None))
    with pytest.raises(BrakDanych):
        asyncio.run(pobierz_zloto(D("2025-03-15"), D("2025-03-15"), None))


@pytest.mark.parametrize(("narzedzie", "argumenty"), [("kursy_walut", {"kody": ["USD"]}), ("cena_zlota", {})])
def test_blad_api_jako_tekst_odpowiedzi(api, narzedzie, argumenty):
    api.podmien("", BladNBP("Błąd API NBP."))
    assert asyncio.run(getattr(server, narzedzie)(**argumenty)) == "Błąd API NBP."


@pytest.mark.parametrize(("liczba", "podsumowanie"), [(MAKS_WIERSZY, False), (MAKS_WIERSZY + 1, True)])
def test_granica_listy_i_podsumowania(liczba, podsumowanie):
    wiersze = [
        {"no": f"{i}/A/NBP/2025", "effectiveDate": "2025-03-13", "tradingDate": None, "code": "USD",
         "currency": "dolar amerykański", "mid": Decimal("3.9"), "cena": Decimal("390.12")}
        for i in range(liczba)
    ]
    for tekst in (odpowiedz_kursy(wiersze, [], "A", None, None, None), odpowiedz_zloto(wiersze, None, None, None)):
        assert tekst.startswith("Wynik ma") is podsumowanie


# ---------- powtórzony kod waluty w /tables (do 2002-02-28) ----------


@pytest.mark.parametrize("tabela", ["A", "C"])
@pytest.mark.parametrize("kody", [None, ["USD", "EUR"]])
def test_powtorzony_kod_pokazany_raz(api, tabela, kody):
    tekst = asyncio.run(server.kursy_walut(tabela=tabela, kody=kody, data_od="2002-01-02"))
    assert api == [f"exchangerates/tables/{tabela.lower()}/2002-01-02"]
    assert len([linia for linia in tekst.splitlines() if linia.startswith("EUR")]) == 1


def test_lista_dni_przez_koniec_powtorzen_tabela_c(api):
    tekst = asyncio.run(server.kursy_walut(tabela="C", kody=["EUR"], data_od="2002-02-27", data_do="2002-03-04"))
    naglowek, *linie = tekst.splitlines()
    assert naglowek.endswith("4 notowania:")
    assert [linia[:10] for linia in linie] == ["2002-02-27", "2002-02-28", "2002-03-01", "2002-03-04"]


@pytest.mark.parametrize(
    ("tabela", "pola"),
    [("A", [("kurs średni", 0)]), ("C", [("kupno", 0), ("sprzedaż", 211)])],
)
def test_podsumowanie_przez_koniec_powtorzen_liczba_i_srednia(api, tabela, pola):
    """Powtórzenia nie zawyżają liczby notowań i nie ważą średniej."""
    tekst = asyncio.run(server.kursy_walut(tabela=tabela, data_od="2002-01-02", data_do="2002-04-04"))
    linie = tekst.splitlines()
    poczatek = linie.index("EUR – 67 notowań:")
    # 67 dni roboczych, w tym 42 (do 2002-02-28) z podwójnym wpisem EUR.
    dni = [d for i in range(93) if (d := D("2002-01-02") + timedelta(days=i)).weekday() < 5]
    assert len(dni) == 67
    for nr, (nazwa, przesuniecie) in enumerate(pola):
        kursy = [_wartosc("EUR", d, przesuniecie) for d in dni]
        z_powtorzeniami = kursy + kursy[:42]
        srednia, zla_srednia = (
            (sum(k) / len(k)).quantize(Decimal("0.000001")) for k in (kursy, z_powtorzeniami)
        )
        assert srednia != zla_srednia
        linia = linie[poczatek + 1 + 2 * nr]
        assert linia.startswith(f"  {nazwa}: min ")
        assert linia.endswith(f"średnia {srednia}")


@pytest.mark.parametrize(
    ("data_do", "poczatek"),
    [
        ("2002-02-26", "Tabela A nr 002/A/NBP/2002"),  # 40 dni × 5 walut = 200 (z powtórzeniami 240)
        ("2002-02-27", "Wynik ma 205 wierszy"),
    ],
)
def test_prog_200_liczony_po_scaleniu(api, data_do, poczatek):
    tekst = asyncio.run(server.kursy_walut(data_od="2002-01-02", data_do=data_do))
    assert tekst.startswith(poczatek)


@pytest.mark.parametrize(("tabela", "pole"), [("A", "mid"), ("C", "bid"), ("C", "ask")])
@pytest.mark.parametrize("kody", [None, ["USD", "EUR"], ["USD", "CHF"]])  # bez EUR: scalanie przed filtrem walut
def test_rozne_kursy_powtorzonego_kodu_to_komunikat(api, tabela, pole, kody):
    def rozne_kursy(sciezka):
        odpowiedz = odpowiedz_api(sciezka)
        euro = [kurs for kurs in odpowiedz[0]["rates"] if kurs["code"] == "EUR"]
        euro[-1][pole] += 1
        return odpowiedz

    api.podmien("/tables/", rozne_kursy)
    tekst = asyncio.run(server.kursy_walut(tabela=tabela, kody=kody, data_od="2002-01-02"))
    assert tekst == f"Tabela 002/{tabela}/NBP/2002 podaje dla waluty EUR kilka różnych kursów."
