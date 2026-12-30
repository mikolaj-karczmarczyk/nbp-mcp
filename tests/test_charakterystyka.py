"""Testy charakteryzujące: dokładny tekst odpowiedzi narzędzi i lista zapytań do API.

Wzorce (tests/wzorce/*.txt) zostały wygenerowane na kodzie sprzed refaktoryzacji.
Każda różnica oznacza zmianę zachowania narzędzia.

Ponowne wygenerowanie wzorców (tylko przy świadomej zmianie zachowania):
    NBP_ZAPISZ_WZORCE=1 uv run pytest tests/test_charakterystyka.py
"""

import asyncio
import os
from pathlib import Path

import pytest
from conftest import tresc_bledu

import server

WZORCE = Path(__file__).parent / "wzorce"

PRZYPADKI = {
    # --- kursy_walut: tabela A ---
    "a_biezaca_cala_tabela": ("kursy_walut", {}),
    "a_jedna_waluta_dzien": ("kursy_walut", {"kody": ["USD"], "data_od": "2025-03-13"}),
    "a_jedna_waluta_male_litery_str": ("kursy_walut", {"kody": "usd", "data_od": "2025-03-13"}),
    "a_kilka_walut_ostatnie": ("kursy_walut", {"kody": ["USD", "EUR", "CHF"], "ostatnie": 5}),
    "a_kilka_walut_zakres": ("kursy_walut", {"kody": "USD, EUR", "data_od": "2025-01-01", "data_do": "2025-02-28"}),
    "a_jedna_waluta_ponad_367_dni_podsumowanie": (
        "kursy_walut", {"kody": ["EUR"], "data_od": "2024-01-01", "data_do": "2025-03-31"}),
    "a_cala_tabela_podsumowanie": ("kursy_walut", {"data_od": "2025-01-01", "data_do": "2025-02-28"}),
    "a_waluta_spoza_tabeli": ("kursy_walut", {"kody": ["MNT"]}),
    "a_kilka_walut_jedna_spoza": ("kursy_walut", {"kody": ["USD", "XYZ"], "data_od": "2025-03-13"}),
    "a_weekend_jedna_waluta": ("kursy_walut", {"kody": ["USD"], "data_od": "2025-03-15"}),
    "a_weekend_cala_tabela": ("kursy_walut", {"data_od": "2025-03-15"}),
    # --- kursy_walut: tabela B ---
    "b_cala_tabela_sroda": ("kursy_walut", {"tabela": "B", "data_od": "2025-03-12"}),
    "b_poniedzialek_brak": ("kursy_walut", {"tabela": "b", "data_od": "2025-03-10"}),
    "b_jedna_waluta_ponad_367_dni": (
        "kursy_walut", {"tabela": "B", "kody": ["MNT"], "data_od": "2023-01-01", "data_do": "2025-06-30"}),
    # --- kursy_walut: tabela C ---
    "c_jedna_waluta_ostatnie": ("kursy_walut", {"tabela": "C", "kody": ["EUR"], "ostatnie": 3}),
    "c_cala_tabela_dzien": ("kursy_walut", {"tabela": "C", "data_od": "2025-03-13"}),
    "c_kilka_walut_podsumowanie": (
        "kursy_walut", {"tabela": "C", "kody": ["USD", "EUR"], "data_od": "2025-01-01", "data_do": "2025-06-30"}),
    "c_waluta_spoza_tabeli": ("kursy_walut", {"tabela": "C", "kody": ["JPY"], "data_od": "2025-03-13"}),
    # --- kursy_walut: błędy walidacji ---
    "blad_tabela": ("kursy_walut", {"tabela": "D"}),
    "blad_kod": ("kursy_walut", {"kody": ["EURO"]}),
    "blad_format_daty": ("kursy_walut", {"data_od": "13.03.2025"}),
    "blad_niepoprawna_data": ("kursy_walut", {"data_od": "2025-02-30"}),
    "blad_data_za_wczesna": ("kursy_walut", {"data_od": "2001-12-31"}),
    "blad_data_z_przyszlosci": ("kursy_walut", {"data_od": "2999-01-01"}),
    "blad_data_do_bez_od": ("kursy_walut", {"data_do": "2025-03-13"}),
    "blad_od_po_do": ("kursy_walut", {"data_od": "2025-03-13", "data_do": "2025-03-01"}),
    "blad_ostatnie_zero": ("kursy_walut", {"ostatnie": 0}),
    "blad_ostatnie_za_duzo": ("kursy_walut", {"ostatnie": 256}),
    "blad_ostatnie_z_data": ("kursy_walut", {"ostatnie": 3, "data_od": "2025-03-13"}),
    # --- cena_zlota ---
    "zloto_biezaca": ("cena_zlota", {}),
    "zloto_dzien": ("cena_zlota", {"data_od": "2025-03-13"}),
    "zloto_ostatnie": ("cena_zlota", {"ostatnie": 5}),
    "zloto_zakres": ("cena_zlota", {"data_od": "2025-01-01", "data_do": "2025-03-31"}),
    "zloto_ponad_367_dni_podsumowanie": ("cena_zlota", {"data_od": "2023-01-01", "data_do": "2024-12-31"}),
    "zloto_od_pierwszego_dnia": ("cena_zlota", {"data_od": "2013-01-02", "data_do": "2013-01-10"}),
    "zloto_weekend": ("cena_zlota", {"data_od": "2025-03-15"}),
    "zloto_blad_za_wczesna": ("cena_zlota", {"data_od": "2012-12-31"}),
    "zloto_blad_ostatnie": ("cena_zlota", {"ostatnie": 300}),
    "zloto_blad_ostatnie_z_data": ("cena_zlota", {"ostatnie": 2, "data_od": "2025-03-13"}),
}


@pytest.mark.parametrize("nazwa", PRZYPADKI)
def test_odpowiedz_jak_przed_zmiana(nazwa, api):
    narzedzie, argumenty = PRZYPADKI[nazwa]
    funkcja = getattr(server, narzedzie)
    tekst = tresc_bledu(funkcja, **argumenty) if "blad" in nazwa else asyncio.run(funkcja(**argumenty))
    wynik = tekst + "\n\n--- zapytania do API ---\n" + "\n".join(sorted(api)) + "\n"

    plik = WZORCE / f"{nazwa}.txt"
    if os.environ.get("NBP_ZAPISZ_WZORCE") == "1":
        WZORCE.mkdir(exist_ok=True)
        plik.write_text(wynik, encoding="utf-8")
        pytest.skip("zapisano wzorzec")
    assert plik.exists(), f"brak wzorca {plik.name} – wygeneruj go na kodzie sprzed zmiany"
    assert wynik == plik.read_text(encoding="utf-8")
