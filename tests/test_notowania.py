"""Testy pobierania notowań dla narzędzi MCP i granicy lista/podsumowanie – bez połączenia z internetem."""

import asyncio
from datetime import date
from decimal import Decimal

import pytest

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
