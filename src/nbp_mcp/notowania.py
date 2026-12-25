"""Pobieranie notowań dla narzędzi MCP: wybór endpointu, scalenie odpowiedzi i uwagi o brakujących walutach."""

import asyncio
from datetime import date

import httpx2

from nbp_mcp import klient
from nbp_mcp.formatowanie import inne_tabele, komunikat_brak_danych
from nbp_mcp.klient import (
    LIMIT_DNI_RATES,
    LIMIT_DNI_TABLES,
    LIMIT_DNI_ZLOTO,
    BrakDanych,
)


async def pobierz_kursy(
    tabela: str, lista_kodow: list[str] | None, od: date | None, do: date | None, ostatnie: int | None
) -> tuple[list[dict], list[str]]:
    """Kursy z jednej tabeli dla sprawdzonych parametrów. Zwraca (wiersze, uwagi).

    Dla podanych kodów wiersze są ułożone według daty, a w niej według kolejności kodów.
    Uwagi dotyczą walut bez notowań. Brak danych z całego okresu: przez /tables wyjątek BrakDanych,
    przez /rates puste wiersze i uwaga dla każdej waluty.
    """
    async with httpx2.AsyncClient() as client:
        # Wybór endpointu: mniej zapytań do API (tabela C zawsze przez /tables).
        if klient.wybierz_rates(tabela, lista_kodow, od, do):
            wiersze, uwagi = await _przez_rates(client, tabela, lista_kodow, od, do, ostatnie)
        else:
            wiersze, uwagi = await _przez_tables(client, tabela, lista_kodow, od, do, ostatnie)
    if lista_kodow is not None:
        kolejnosc = {k: i for i, k in enumerate(lista_kodow)}
        wiersze.sort(key=lambda w: (w["effectiveDate"], kolejnosc[w["code"]]))
    return wiersze, uwagi


async def _przez_rates(client, tabela: str, lista_kodow: list[str], od, do, ostatnie) -> tuple[list[dict], list[str]]:
    """Osobne zapytania /rates dla każdej waluty."""
    t = tabela.lower()

    async def dla_kodu(kod):
        try:
            return kod, await klient.pobierz_wiele(
                client, f"exchangerates/rates/{t}/{kod.lower()}", od, do, ostatnie, LIMIT_DNI_RATES
            )
        except BrakDanych:
            return kod, None

    wiersze, bez_danych = [], []
    for kod, odp in await asyncio.gather(*(dla_kodu(k) for k in lista_kodow)):
        if odp is None:
            bez_danych.append(kod)
        else:
            wiersze += klient.z_rates(odp)
    if not bez_danych:
        return wiersze, []

    # 404 z /rates nie mówi, czy waluty nie ma w tabeli, czy brak danych z tych dni
    # – sprawdzamy w bieżącej tabeli.
    biezaca = klient.z_tabel([await klient.pobierz(client, f"exchangerates/tables/{t}")])
    w_tabeli = {w["code"] for w in biezaca}
    uwagi = [
        f"Waluty {kod} nie ma w tabeli {tabela} – może być w tabeli {inne_tabele(tabela)}."
        for kod in bez_danych
        if kod not in w_tabeli
    ]
    uwagi += [komunikat_brak_danych(tabela, od, do, ostatnie, kod) for kod in bez_danych if kod in w_tabeli]
    return wiersze, uwagi


async def _przez_tables(
    client, tabela: str, lista_kodow: list[str] | None, od, do, ostatnie
) -> tuple[list[dict], list[str]]:
    """Całe tabele z /tables bez powtórzonych kodów, ograniczone do podanych walut (None = wszystkie)."""
    odp = await klient.pobierz_wiele(
        client, f"exchangerates/tables/{tabela.lower()}", od, do, ostatnie, LIMIT_DNI_TABLES
    )
    wiersze, _ = klient.scal_powtorzenia(klient.z_tabel(odp))
    if lista_kodow is None:
        return wiersze, []
    znalezione = {w["code"] for w in wiersze}
    uwagi = [
        f"Waluty {kod} nie ma w tabeli {tabela} (w zwróconych notowaniach) – "
        f"może być w tabeli {inne_tabele(tabela)}."
        for kod in lista_kodow
        if kod not in znalezione
    ]
    return [w for w in wiersze if w["code"] in lista_kodow], uwagi


async def pobierz_zloto(od: date | None, do: date | None, ostatnie: int | None) -> list[dict]:
    """Ceny złota według daty; klucze effectiveDate (jak w kursach) i cena."""
    async with httpx2.AsyncClient() as client:
        odpowiedzi = await klient.pobierz_wiele(client, "cenyzlota", od, do, ostatnie, LIMIT_DNI_ZLOTO)
    wiersze = [{"effectiveDate": w["data"], "cena": w["cena"]} for odpowiedz in odpowiedzi for w in odpowiedz]
    wiersze.sort(key=lambda w: w["effectiveDate"])
    return wiersze
