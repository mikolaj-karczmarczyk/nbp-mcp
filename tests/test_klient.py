"""Testy klienta API NBP – bez połączenia z internetem."""

import asyncio
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise

import httpx2
import pytest

import server
from nbp_mcp import klient
from nbp_mcp.klient import (
    LIMIT_DNI_RATES,
    LIMIT_DNI_TABLES,
    LIMIT_DNI_ZLOTO,
    NAJWCZESNIEJSZA_DATA_ZLOTO,
    BladNBP,
    BrakDanych,
)
from nbp_mcp.walidacja import waliduj_okres

D = date.fromisoformat


def dni(od: date, do: date) -> int:
    return (do - od).days + 1


# ---------- podział zakresów dat ----------


def test_limity_zgodne_z_nbp():
    assert (LIMIT_DNI_RATES, LIMIT_DNI_TABLES, LIMIT_DNI_ZLOTO) == (367, 93, 367)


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
    tekst = asyncio.run(server.cena_zlota(**argumenty))
    assert "od 2013-01-02" in tekst
    assert api == []
