"""Testy klienta API NBP – bez połączenia z internetem."""

import asyncio
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise

import httpx2
import pytest
from conftest import tresc_bledu

import server
from nbp_mcp import klient
from nbp_mcp.formatowanie import formatuj, podsumuj
from nbp_mcp.klient import (
    LIMIT_DNI_RATES,
    LIMIT_DNI_TABLES,
    LIMIT_DNI_ZLOTO,
    NAJWCZESNIEJSZA_DATA_ZLOTO,
    BladNBP,
    BladPrzejsciowy,
    BrakDanych,
)
from nbp_mcp.walidacja import waliduj_okres

D = date.fromisoformat


def dni(od: date, do: date) -> int:
    return (do - od).days + 1


# ---------- podział zakresów dat ----------


def test_limity_zgodne_z_nbp():
    assert (LIMIT_DNI_RATES, LIMIT_DNI_TABLES, LIMIT_DNI_ZLOTO) == (367, 93, 367)
    assert (klient.LIMIT_OSTATNIE, klient.LIMIT_OSTATNIE_TABLES) == (255, {"A": 67, "B": 14, "C": 67})


@pytest.mark.parametrize(
    ("max_dni", "dlugosc", "oczekiwane"),
    [
        (367, 1, 1),
        (367, 367, 1),
        (367, 368, 2),
        (367, 734, 2),
        (367, 735, 3),
        (93, 93, 1),
        (93, 94, 2),
        (93, 365, 4),
        (93, 366, 4),
        (93, 372, 4),
        (93, 373, 5),
    ],
)
def test_podziel_zakres_granice(max_dni, dlugosc, oczekiwane):
    od = D("2024-01-01")
    do = od + timedelta(days=dlugosc - 1)
    kawalki = klient.podziel_zakres(od, do, max_dni)
    assert len(kawalki) == oczekiwane
    assert klient.liczba_kawalkow(od, do, max_dni) == oczekiwane


@pytest.mark.parametrize("max_dni", [LIMIT_DNI_RATES, LIMIT_DNI_TABLES])
@pytest.mark.parametrize("dlugosc", [1, 2, 92, 93, 94, 186, 187, 366, 367, 368, 1000, 9000])
def test_podziel_zakres_ciaglosc(max_dni, dlugosc):
    """Kawałki pokrywają zakres bez dziur i nakładek; każdy mieści się w limicie."""
    od = D("2002-01-02")
    do = od + timedelta(days=dlugosc - 1)
    kawalki = klient.podziel_zakres(od, do, max_dni)
    assert kawalki[0][0] == od
    assert kawalki[-1][1] == do
    for (p1, k1), (p2, _) in pairwise(kawalki):
        assert p2 == k1 + timedelta(days=1)
    assert all(p <= k and dni(p, k) <= max_dni for p, k in kawalki)
    # Wszystkie poza ostatnim są pełne.
    assert all(dni(p, k) == max_dni for p, k in kawalki[:-1])
    assert len(kawalki) == klient.liczba_kawalkow(od, do, max_dni)


def test_podziel_zakres_przelom_roku_przestepnego():
    kawalki = klient.podziel_zakres(D("2024-01-01"), D("2025-12-31"), LIMIT_DNI_RATES)
    assert kawalki == [(D("2024-01-01"), D("2025-01-01")), (D("2025-01-02"), D("2025-12-31"))]


@pytest.mark.parametrize(
    ("od", "do", "ostatnie", "oczekiwany"),
    [
        (None, None, None, ""),
        (None, None, 5, "/last/5"),
        (D("2025-03-13"), None, None, "/2025-03-13"),
        (D("2025-03-13"), D("2025-03-13"), None, "/2025-03-13"),
        (D("2025-03-01"), D("2025-03-13"), None, "/2025-03-01/2025-03-13"),
    ],
)
def test_sufiks(od, do, ostatnie, oczekiwany):
    assert klient.sufiks(od, do, ostatnie) == oczekiwany


def test_pobierz_wiele_rok_rates_jedno_zapytanie(api):
    asyncio.run(klient.pobierz_wiele(None, "exchangerates/rates/a/eur", D("2025-01-01"), D("2025-12-31"),
                                     None, LIMIT_DNI_RATES))
    assert api == ["exchangerates/rates/a/eur/2025-01-01/2025-12-31"]


def test_pobierz_wiele_rok_tables_cztery_zapytania(api):
    asyncio.run(klient.pobierz_wiele(None, "exchangerates/tables/a", D("2025-01-01"), D("2025-12-31"),
                                     None, LIMIT_DNI_TABLES))
    assert sorted(api) == [
        "exchangerates/tables/a/2025-01-01/2025-04-03",
        "exchangerates/tables/a/2025-04-04/2025-07-05",
        "exchangerates/tables/a/2025-07-06/2025-10-06",
        "exchangerates/tables/a/2025-10-07/2025-12-31",
    ]


def test_pobierz_wiele_pomija_kawalek_bez_danych(monkeypatch):
    async def falszywe(_client, sciezka):
        if sciezka.endswith("2025-04-03"):
            raise BrakDanych()
        return [sciezka]

    monkeypatch.setattr(klient, "pobierz", falszywe)
    wynik = asyncio.run(klient.pobierz_wiele(None, "x", D("2025-01-01"), D("2025-06-30"), None, LIMIT_DNI_TABLES))
    assert wynik == [["x/2025-04-04/2025-06-30"]]


def test_pobierz_wiele_brak_danych_gdy_zaden_kawalek(monkeypatch):
    async def falszywe(_client, _sciezka):
        raise BrakDanych()

    monkeypatch.setattr(klient, "pobierz", falszywe)
    with pytest.raises(BrakDanych):
        asyncio.run(klient.pobierz_wiele(None, "x", D("2025-01-01"), D("2025-06-30"), None, LIMIT_DNI_TABLES))


# ---------- pobierz: obsługa odpowiedzi HTTP ----------


def _pobierz_z_odpowiedzia(status: int, tekst: str):
    adresy = []

    def obsluga(zadanie):
        adresy.append(str(zadanie.url))
        return httpx2.Response(status, text=tekst)

    async def uruchom():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(obsluga)) as c:
            return await klient.pobierz(c, "exchangerates/tables/a")

    return uruchom, adresy


def test_pobierz_adres_i_liczby_jako_decimal():
    uruchom, adresy = _pobierz_z_odpowiedzia(200, '[{"rates": [{"mid": 4.2512}]}]')
    wynik = asyncio.run(uruchom())
    assert adresy == ["https://api.nbp.pl/api/exchangerates/tables/a/?format=json"]
    assert wynik[0]["rates"][0]["mid"] == Decimal("4.2512")
    assert isinstance(wynik[0]["rates"][0]["mid"], Decimal)


def test_pobierz_404_to_brak_danych():
    uruchom, _ = _pobierz_z_odpowiedzia(404, "404 NotFound - Not Found - Brak danych")
    with pytest.raises(BrakDanych):
        asyncio.run(uruchom())


def test_pobierz_400_to_blad_z_opisem():
    uruchom, _ = _pobierz_z_odpowiedzia(400, "400 BadRequest - Przekroczony limit 93 dni")
    with pytest.raises(BladNBP, match="Przekroczony limit 93 dni"):
        asyncio.run(uruchom())


@pytest.mark.parametrize("tresc", ["<html><body>Przerwa techniczna</body></html>", "", '[{"table": "A", "ra'])
def test_pobierz_200_bez_poprawnego_json(tresc):
    uruchom, _ = _pobierz_z_odpowiedzia(200, tresc)
    with pytest.raises(BladNBP, match="nie jest poprawnym JSON") as e:
        asyncio.run(uruchom())
    assert not isinstance(e.value, BladPrzejsciowy)


@pytest.mark.parametrize(("status", "przejsciowy"), [(500, True), (503, True), (400, False), (403, False), (429, False)])
def test_pobierz_tylko_5xx_to_blad_przejsciowy(status, przejsciowy):
    uruchom, _ = _pobierz_z_odpowiedzia(status, "opis")
    with pytest.raises(BladNBP) as e:
        asyncio.run(uruchom())
    assert isinstance(e.value, BladPrzejsciowy) is przejsciowy


@pytest.mark.parametrize(
    ("status", "poczatek", "koniec"),
    [
        (403, "API NBP odmówiło dostępu (kod HTTP 403).", "sprawdź, czy api.nbp.pl otwiera się w przeglądarce."),
        (429, "API NBP odrzuciło zapytanie, bo było ich zbyt wiele", "Odczekaj kilka minut i spróbuj ponownie."),
    ],
)
def test_pobierz_403_i_429_maja_wlasne_komunikaty(status, poczatek, koniec):
    uruchom, _ = _pobierz_z_odpowiedzia(status, "opis")
    with pytest.raises(BladNBP) as e:
        asyncio.run(uruchom())
    tekst = str(e.value)
    assert tekst.startswith(poczatek) and tekst.endswith(koniec) and f"kod HTTP {status}" in tekst


@pytest.mark.parametrize("wyjatek", [httpx2.ConnectError, httpx2.ReadTimeout])
def test_pobierz_blad_sieci_to_blad_przejsciowy(wyjatek):
    def obsluga(_zadanie):
        raise wyjatek("test")

    async def uruchom():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(obsluga)) as c:
            await klient.pobierz(c, "exchangerates/tables/a")

    with pytest.raises(BladPrzejsciowy, match=wyjatek.__name__):
        asyncio.run(uruchom())


# ---------- powtórzony kod waluty w jednej tabeli ----------


# Domyślny kurs XOF. Źródło: nbp.pl, tabela B z 02.01.2002; pozostałe wartości są zmyślone.
def _notowanie(kod="XOF", nazwa="frank CFA", no="1/B/NBP/2002", mid="0.005411", bid=None, ask=None) -> dict:
    return {"no": no, "effectiveDate": "2002-01-02", "tradingDate": None, "code": kod, "currency": nazwa,
            "mid": mid and Decimal(mid), "bid": bid and Decimal(bid), "ask": ask and Decimal(ask)}


def test_scal_powtorzenia_identyczne():
    wiersze = [_notowanie(), _notowanie("USD", "dolar USA", mid="3.9"), _notowanie(), _notowanie()]
    assert klient.scal_powtorzenia(wiersze) == ([wiersze[0], wiersze[1]], 2)
    assert len(wiersze) == 4


def test_scal_powtorzenia_ten_sam_kod_w_roznych_tabelach_zostaje():
    wiersze = [_notowanie(), _notowanie(no="2/B/NBP/2002", mid="0.0055")]
    assert klient.scal_powtorzenia(wiersze) == (wiersze, 0)


@pytest.mark.parametrize(
    ("nazwy", "oczekiwana"),
    [
        (["frank CFA", "frank CFA BCEAO"], "frank CFA"),  # różne nazwy to nie błąd: pierwsza
        ([None, "frank CFA", "inna"], "frank CFA"),  # pierwsza niepusta
        (["", "frank CFA"], "frank CFA"),
        ([None, None], None),
    ],
)
def test_scal_powtorzenia_o_zgodnosci_decyduja_tylko_kursy(nazwy, oczekiwana):
    wiersze = [_notowanie(nazwa=n) for n in nazwy]
    (scalony,), usuniete = klient.scal_powtorzenia(wiersze)
    assert (scalony["currency"], usuniete) == (oczekiwana, len(nazwy) - 1)
    assert [w["currency"] for w in wiersze] == nazwy  # wejście bez zmian


@pytest.mark.parametrize(
    "inny", [{"mid": "0.0055"}, {"mid": None, "bid": "1", "ask": "3"}, {"mid": None, "bid": "2", "ask": "2.5"}]
)
def test_scal_powtorzenia_rozne_kursy_to_blad(inny):
    pierwszy = _notowanie() if inny["mid"] else _notowanie(mid=None, bid="1", ask="2.5")
    with pytest.raises(BladNBP, match="1/B/NBP/2002.*XOF.*różnych kursów"):
        klient.scal_powtorzenia([pierwszy, _notowanie(**inny)])


# ---------- tabela C zawsze przez /tables ----------


@pytest.mark.parametrize(
    ("kody", "od", "do"),
    [
        (["EUR"], None, None),
        (["EUR"], D("2025-03-13"), D("2025-03-13")),
        (["EUR"], D("2020-01-01"), D("2025-12-31")),
        (["USD", "EUR"], D("2025-01-01"), D("2025-12-31")),
    ],
)
def test_wybierz_rates_tabela_c_nigdy(kody, od, do):
    assert klient.wybierz_rates("C", kody, od, do) is False


def test_wybierz_rates_pozostale_przypadki():
    rok = (D("2025-01-01"), D("2025-12-31"))
    assert klient.wybierz_rates("A", None, *rok) is False  # cała tabela
    assert klient.wybierz_rates("A", ["EUR"], None, None) is True  # jedna waluta
    assert klient.wybierz_rates("B", ["MNT"], *rok) is True
    assert klient.wybierz_rates("A", ["USD", "EUR"], None, None) is False  # remis 2 vs 1 → tables
    assert klient.wybierz_rates("A", ["USD", "EUR", "CHF"], *rok) is True  # 3×1 < 4
    assert klient.wybierz_rates("A", ["USD", "EUR", "CHF", "GBP"], *rok) is False  # 4×1 = 4 → tables


@pytest.mark.parametrize(
    "argumenty",
    [
        {"kody": ["EUR"]},
        {"kody": ["EUR"], "ostatnie": 3},
        {"kody": ["EUR"], "data_od": "2025-03-13"},
        {"kody": ["USD"], "data_od": "2025-01-01", "data_do": "2025-06-30"},  # 2 kawałki po 93 dni
    ],
)
def test_kursy_walut_tabela_c_tylko_tables(api, argumenty):
    tekst = asyncio.run(server.kursy_walut(tabela="C", **argumenty))
    assert api, "brak zapytań do API"
    assert all(s.startswith("exchangerates/tables/c") for s in api), api
    assert "notowanie" in tekst  # data notowania (tradingDate) dostępna tylko z /tables


# ---------- stary format: tabele A i C do 2004-04-30 bez nazwy waluty ----------


@pytest.mark.parametrize(("tabela", "pola"), [("a", ["mid"]), ("c", ["bid", "ask"])])
def test_z_tabel_stary_format(api, tabela, pola):
    odpowiedz = asyncio.run(klient.pobierz(None, f"exchangerates/tables/{tabela}/2002-01-02"))
    assert all("currency" not in kurs for kurs in odpowiedz[0]["rates"])
    wiersze = klient.z_tabel([odpowiedz])
    assert all(w["currency"] is None for w in wiersze)
    euro = [w for w in wiersze if w["code"] == "EUR"]
    assert len(euro) == 2  # z_tabel zostawia powtórzenia (wpis na kraj), loader je liczy
    assert euro[0] == euro[1]
    assert all(isinstance(euro[0][pole], Decimal) for pole in pola)


def test_z_rates_stary_format(api):
    odpowiedz = asyncio.run(klient.pobierz(None, "exchangerates/rates/a/usd/2002-01-02"))
    assert "currency" not in odpowiedz
    (wiersz,) = klient.z_rates([odpowiedz])
    assert (wiersz["code"], wiersz["currency"]) == ("USD", None)


@pytest.mark.parametrize(
    ("argumenty", "poczatki"),
    [
        ({"tabela": "A"}, ["USD", "EUR", "CHF", "GBP", "JPY"]),
        ({"tabela": "C"}, ["USD", "EUR", "CHF", "GBP"]),
        ({"tabela": "A", "kody": ["USD"]}, ["USD"]),  # przez /rates
        ({"tabela": "B"}, ["AFN afgani (Afganistan)", "MNT tugrik (Mongolia)",
                           "VES boliwar soberano (Wenezuela)"]),  # tabela B zawsze ma nazwy
    ],
)
def test_kursy_walut_stary_format_jeden_dzien(api, argumenty, poczatki):
    tekst = asyncio.run(server.kursy_walut(data_od="2002-01-02", **argumenty))
    _naglowek, *linie = tekst.splitlines()
    assert [linia.split(":")[0] for linia in linie] == poczatki


def test_lista_dni_bez_zadnej_nazwy_sam_kod(api):
    tekst = asyncio.run(server.kursy_walut(kody=["USD"], data_od="2003-01-02", data_do="2003-01-10"))
    assert tekst.splitlines()[0] == "USD – tabela A, kurs średni w PLN, 7 notowań:"


def test_podsumowanie_bez_zadnej_nazwy_sam_kod(api):
    tekst = asyncio.run(server.kursy_walut(kody=["USD"], data_od="2003-01-02", data_do="2003-12-31"))
    assert _naglowki_grup(tekst) == ["USD – 260 notowań:"]


def _naglowki_grup(podsumowanie: str) -> list[str]:
    """Nagłówki walut w podsumowaniu: linie zaraz po pustej linii."""
    return [linia for poprzednia, linia in pairwise(podsumowanie.splitlines()) if poprzednia == ""]


def test_przez_granice_formatow_tabela_c_lista_dni(api):
    tekst = asyncio.run(server.kursy_walut(tabela="C", kody=["EUR"], data_od="2004-04-29", data_do="2004-05-05"))
    assert api == ["exchangerates/tables/c/2004-04-29/2004-05-05"]
    naglowek, *linie = tekst.splitlines()
    assert naglowek == "EUR euro – tabela C, PLN za 1 jednostkę waluty (kupno/sprzedaż), 5 notowań:"
    assert [linia[:10] for linia in linie] == ["2004-04-29", "2004-04-30", "2004-05-03", "2004-05-04", "2004-05-05"]


@pytest.mark.parametrize(
    ("argumenty", "oczekiwane"),
    [
        ({"tabela": "C", "kody": ["USD", "EUR"]}, ["USD dolar amerykański", "EUR euro"]),
        ({"tabela": "A"}, ["USD dolar amerykański", "EUR euro", "CHF frank szwajcarski",
                           "GBP funt szterling", "JPY jen (Japonia)"]),
    ],
)
def test_przez_granice_formatow_podsumowanie_jedna_grupa_na_walute(api, argumenty, oczekiwane):
    tekst = asyncio.run(server.kursy_walut(data_od="2004-01-01", data_do="2004-08-31", **argumenty))
    # 174 dni robocze w zakresie: żadna grupa nie jest rozbita na wiersze z nazwą i bez nazwy.
    assert _naglowki_grup(tekst) == [f"{waluta} – 174 notowania:" for waluta in oczekiwane]


def test_przez_granice_formatow_rates_ponad_367_dni(api):
    tekst = asyncio.run(server.kursy_walut(kody=["USD"], data_od="2004-01-01", data_do="2005-06-30"))
    assert sorted(api) == [
        "exchangerates/rates/a/usd/2004-01-01/2005-01-01",  # zaczyna się w starym formacie: bez nazwy
        "exchangerates/rates/a/usd/2005-01-02/2005-06-30",  # z nazwą
    ]
    assert _naglowki_grup(tekst) == ["USD dolar amerykański – 391 notowań:"]


@pytest.mark.parametrize(
    ("nazwy", "oczekiwana"),
    [
        (["stara", "nowa"], "XYZ nowa"),
        (["stara", None], "XYZ stara"),  # brak nazwy w ostatnim wierszu nie kasuje znanej
        ([None, None], "XYZ"),
    ],
)
def test_naglowek_ostatnia_znana_nazwa(nazwy, oczekiwana):
    wiersze = [
        {"no": f"{i}/A/NBP/2004", "effectiveDate": f"2004-05-0{i}", "tradingDate": None,
         "code": "XYZ", "currency": nazwa, "mid": Decimal("1.5")}
        for i, nazwa in enumerate(nazwy, start=4)
    ]
    assert formatuj(wiersze, "A").startswith(f"{oczekiwana} – tabela A")
    assert _naglowki_grup(podsumuj(wiersze, "A")) == [f"{oczekiwana} – 2 notowania:"]


def test_naglowek_listy_dni_gdy_brak_pierwszej_z_podanych_walut(api):
    """Kod w nagłówku pochodzi z danych, nie z listy walut podanej przez użytkownika."""
    tekst = asyncio.run(server.kursy_walut(kody=["HRK", "eur"], data_od="2025-03-10", data_do="2025-03-14"))
    assert tekst.splitlines()[0] == "EUR euro – tabela A, kurs średni w PLN, 5 notowań:"
    _lista, uwagi = tekst.split("\n\nUwagi:\n")
    assert uwagi.startswith("Waluty HRK nie ma w tabeli A")


# ---------- cena złota ----------


def test_zloto_zakres_dzielony_po_367_dni(api):
    asyncio.run(server.cena_zlota(data_od="2013-01-02", data_do="2016-12-31"))
    zakresy = sorted(tuple(D(x) for x in s.removeprefix("cenyzlota/").split("/")) for s in api)
    assert all(s.startswith("cenyzlota/") for s in api)
    assert len(zakresy) == klient.liczba_kawalkow(D("2013-01-02"), D("2016-12-31"), 367) == 4
    assert zakresy[0][0] == D("2013-01-02") and zakresy[-1][1] == D("2016-12-31")
    assert all(dni(p, k) <= LIMIT_DNI_ZLOTO for p, k in zakresy)


def test_zloto_najwczesniejsza_data():
    assert NAJWCZESNIEJSZA_DATA_ZLOTO == D("2013-01-02")
    od, do = waliduj_okres("2013-01-02", None, None, NAJWCZESNIEJSZA_DATA_ZLOTO, "ceny złota", "cen złota")
    assert od == do == D("2013-01-02")
    with pytest.raises(BladNBP, match="ceny złota od 2013-01-02"):
        waliduj_okres("2013-01-01", None, None, NAJWCZESNIEJSZA_DATA_ZLOTO, "ceny złota", "cen złota")


@pytest.mark.parametrize("argumenty", [{"data_od": "2012-12-31"}, {"data_od": "2012-06-01", "data_do": "2013-06-01"}])
def test_cena_zlota_przed_2013_bez_zapytania(api, argumenty):
    tekst = tresc_bledu(server.cena_zlota, **argumenty)
    assert "od 2013-01-02" in tekst
    assert api == []
