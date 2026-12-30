"""Testy pobierania notowań dla narzędzi MCP i granicy lista/podsumowanie – bez połączenia z internetem."""

import asyncio
import json
from datetime import date, timedelta
from decimal import Decimal

import httpx2
import pytest
from conftest import _wartosc, odpowiedz_api, tresc_bledu

import server
from nbp_mcp import klient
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
    wiersze, uwagi, ostrzezenia = asyncio.run(pobierz_kursy("A", ["GBP", "CHF", "USD"], D(od), D(do), None))
    assert all(s.startswith(f"exchangerates/{endpoint}/a") for s in api)
    assert uwagi == ostrzezenia == []
    assert [w["code"] for w in wiersze[:6]] == ["GBP", "CHF", "USD"] * 2
    daty = [w["effectiveDate"] for w in wiersze]
    assert daty == sorted(daty)


def test_rates_najpierw_uwagi_o_walutach_spoza_tabeli(api):
    api.podmien("/rates/a/usd", BrakDanych())
    wiersze, uwagi, _ = asyncio.run(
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
    assert tresc_bledu(getattr(server, narzedzie), **argumenty) == "Błąd API NBP."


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
    tekst = tresc_bledu(server.kursy_walut, tabela=tabela, kody=kody, data_od="2002-01-02")
    assert tekst == f"Tabela 002/{tabela}/NBP/2002 podaje dla waluty EUR kilka różnych kursów."


# ---------- waluta, której nie ma już w tabeli ----------

NIE_MA_RUB = (
    "Waluty RUB nie ma w bieżącej tabeli A (publikacja 2026-12-15). "
    "Ostatnio była w niej 2022-03-08. Może być w tabeli B lub C."
)


def kursy(**argumenty):
    return asyncio.run(server.kursy_walut(**argumenty))


def test_biezacy_kurs_wycofanej_waluty_bez_starej_wartosci(api):
    """API /rates/a/rub zwraca kurs z 2022 r.; nie może wyglądać na bieżący."""
    assert kursy(kody=["RUB"]) == NIE_MA_RUB
    assert api == ["exchangerates/tables/a", "exchangerates/rates/a/rub"]


def test_biezacy_kurs_kilku_walut_w_tym_wycofanej(api):
    tekst = kursy(kody=["RUB", "USD", "XYZ"])
    assert "USD dolar amerykański: 3.7340" in tekst and "rubel" not in tekst
    assert tekst.endswith(f"Uwagi:\n{NIE_MA_RUB}\nWaluty XYZ nie ma w tabeli A – może być w tabeli B lub C.")


@pytest.mark.parametrize("tabela", ["A", "B", "C"])
def test_biezacy_kurs_notowanej_waluty_z_jednego_zapytania(api, tabela):
    kod = "MNT" if tabela == "B" else "EUR"
    tekst = kursy(tabela=tabela, kody=[kod])
    data = "2026-12-09" if tabela == "B" else "2026-12-15"  # tabela B: ostatnia środa
    assert f"publikacja {data}" in tekst and "nie ma" not in tekst
    assert api == [f"exchangerates/tables/{tabela.lower()}"]


def test_ostatnie_notowania_wycofanej_waluty_z_uwaga_nad_nimi(api):
    tekst = kursy(kody=["RUB"], ostatnie=2)
    uwaga, _, naglowek, *notowania = tekst.splitlines()
    assert uwaga == f"UWAGA: poniższe kursy RUB nie są bieżące. {NIE_MA_RUB}"
    assert naglowek.startswith("RUB rubel rosyjski – tabela A")
    assert [n[:10] for n in notowania] == ["2022-03-07", "2022-03-08"]


def test_ostatnie_kilka_walut_uwaga_tylko_o_wycofanej(api):
    """Waluta wypadła z tabeli kilka dni temu: o aktualności decyduje data najnowszej tabeli, a nie próg dni."""
    tekst = kursy(kody=["USD", "BGN"], ostatnie=5)
    assert tekst.startswith("UWAGA: poniższe kursy BGN nie są bieżące.")
    assert "Ostatnio była w niej 2026-12-10." in tekst
    assert tekst.count("UWAGA") == 1
    assert tekst.count("BGN lew (Bułgaria):") == 2 and tekst.count("USD dolar amerykański:") == 5


@pytest.mark.parametrize("tabela, kod", [("A", "USD"), ("B", "MNT"), ("C", "EUR")])
def test_ostatnie_notowanej_waluty_bez_uwagi(api, tabela, kod):
    assert "UWAGA" not in kursy(tabela=tabela, kody=[kod], ostatnie=3)


def test_zapytanie_z_datami_o_wycofana_walute_bez_zmian(api):
    tekst = kursy(kody=["RUB"], data_od="2022-03-07", data_do="2022-03-31")
    assert tekst.startswith("RUB rubel rosyjski – tabela A") and "UWAGA" not in tekst
    assert api == ["exchangerates/rates/a/rub/2022-03-07/2022-03-31"]


def test_zapytanie_z_datami_przez_tables_bez_uwagi(api):
    """BGN jest tylko do 2026-12-10, ale zakres dat pokazuje notowania bez porównania z najnowszą tabelą."""
    tekst = kursy(kody=["USD", "BGN"], data_od="2026-12-09", data_do="2026-12-15")
    assert api == ["exchangerates/tables/a/2026-12-09/2026-12-15"]
    assert tekst.count("BGN lew (Bułgaria):") == 2 and "UWAGA" not in tekst


def test_ostatnie_gdy_wszystkie_podane_waluty_wycofane(api):
    """Data najnowszej tabeli pochodzi z całej odpowiedzi, a nie z wierszy podanych walut."""
    assert kursy(kody=["BGN", "XYZ"], ostatnie=5).startswith("UWAGA: poniższe kursy BGN nie są bieżące.")


def test_najnowsza_tabela_pobrana_przed_kursami(api):
    """Odwrotna kolejność dałaby fałszywą uwagę, gdy NBP opublikuje tabelę między zapytaniami."""
    kursy(kody=["USD"], ostatnie=3)
    assert api == ["exchangerates/tables/a", "exchangerates/rates/a/usd/last/3"]


def test_blad_zapytania_pomocniczego_nie_zabiera_kursow(api):
    api.podmien("/rates/a/rub", BladNBP("awaria"))
    tekst = kursy(kody=["USD", "RUB"])
    assert "USD dolar amerykański: 3.7340" in tekst
    assert "Waluty RUB nie ma w bieżącej tabeli A" in tekst and "Nie udało się sprawdzić" in tekst


@pytest.mark.parametrize("argumenty", [{"kody": ["USD"]}, {"kody": ["USD"], "ostatnie": 3}, {"kody": ["USD", "EUR"], "ostatnie": 3}])
def test_pusta_lista_tabel_to_komunikat(api, argumenty):
    api.podmien("/tables/a", lambda _: [])
    assert "UWAGA" not in kursy(**argumenty)


# ---------- limit /last/N ----------


@pytest.mark.parametrize(("argumenty", "limit"), [
    ({"tabela": "C", "kody": ["EUR"]}, 67), ({"kody": ["USD", "EUR"]}, 67), ({}, 67),
    ({"tabela": "B"}, 14), ({"tabela": "B", "kody": ["AFN", "MNT"]}, 14),
])
def test_ostatnie_przez_tables_najwyzej_limit_tabeli(api, argumenty, limit):
    assert "ostatnie może wynosić" not in kursy(**argumenty, ostatnie=limit)
    assert len(api) == 1
    api.clear()
    tekst = tresc_bledu(server.kursy_walut, **argumenty, ostatnie=limit + 1)
    assert f"ostatnie może wynosić najwyżej {limit} " in tekst and f"podano: {limit + 1}." in tekst
    assert "data_od i data_do" in tekst
    assert api == []


@pytest.mark.parametrize("tabela, kod", [("A", "USD"), ("B", "MNT")])
def test_ostatnie_jednej_waluty_do_255(api, tabela, kod):
    kursy(tabela=tabela, kody=[kod], ostatnie=255)
    assert f"exchangerates/rates/{tabela.lower()}/{kod.lower()}/last/255" in api


def test_ostatnie_ceny_zlota_do_255(api):
    assert asyncio.run(server.cena_zlota(ostatnie=255)).startswith("Wynik ma 255 wierszy")


# ---------- najwyżej 4 zapytania naraz w jednym wywołaniu ----------


@pytest.fixture
def ruch(monkeypatch):
    """Fałszywe API na poziomie HTTP: liczy zapytania w toku. Późniejsze zapytania z paczki kończą się wcześniej."""
    stan = {"w_toku": 0, "najwiecej": 0, "wszystkie": 0}

    async def get(_client, url, **_):
        stan["wszystkie"] += 1
        stan["w_toku"] += 1
        stan["najwiecej"] = max(stan["najwiecej"], stan["w_toku"])
        try:
            await asyncio.sleep(0.001 * (4 - stan["wszystkie"] % 4))
        finally:
            stan["w_toku"] -= 1
        sciezka = url.removeprefix(f"{klient.NBP_API}/").removesuffix("/?format=json")
        try:
            return httpx2.Response(200, text=json.dumps(odpowiedz_api(sciezka), default=float))
        except BrakDanych:
            return httpx2.Response(404)

    monkeypatch.setattr(httpx2.AsyncClient, "get", get)
    return stan


WIELE_KODOW = ["USD", "EUR", "CHF", "GBP", "JPY"]


@pytest.mark.parametrize(
    ("narzedzie", "argumenty", "zapytan"),
    [
        # tabela C, cała historia
        (server.kursy_walut, {"tabela": "C", "kody": ["EUR", "USD"], "data_od": "2002-01-02", "data_do": "2026-12-15"}, 98),
        # wiele walut, a każda podzielona na części: limit jest wspólny
        (server.kursy_walut, {"kody": WIELE_KODOW[:3], "data_od": "2005-01-01", "data_do": "2024-12-31"}, 60),
        # wiele walut spoza tabeli: po jednym zapytaniu o ostatnie notowanie
        (server.kursy_walut, {"kody": ["USD", "RUB", *(f"XX{z}" for z in "ABCDEFGHIJ")]}, 12),
        (server.cena_zlota, {"data_od": "2013-01-02", "data_do": "2026-12-15"}, 14),
    ],
)
def test_najwyzej_4_zapytania_naraz(ruch, monkeypatch, narzedzie, argumenty, zapytan):
    wynik = asyncio.run(narzedzie(**argumenty))
    assert (ruch["najwiecej"], ruch["wszystkie"]) == (4, zapytan)

    # Kolejność i treść takie same jak bez limitu.
    monkeypatch.setattr(klient, "MAKS_ZAPYTAN_NARAZ", 1000)
    assert asyncio.run(narzedzie(**argumenty)) == wynik
    assert ruch["najwiecej"] > 4


def test_limit_zwalnia_miejsce_po_bledzie():
    """Nieudane zapytania oddają miejsce – inaczej piąte czekałoby bez końca."""

    async def scenariusz():
        transport = httpx2.MockTransport(lambda _: httpx2.Response(500))
        async with klient.KlientNarzedzi(transport=transport) as c:
            zadania = (klient.pobierz(c, "cenyzlota") for _ in range(10))
            return await asyncio.wait_for(asyncio.gather(*zadania, return_exceptions=True), timeout=5)

    assert [type(w) for w in asyncio.run(scenariusz())] == [klient.BladPrzejsciowy] * 10
