"""Pobieranie notowań dla narzędzi MCP: wybór endpointu, scalenie odpowiedzi i uwagi o brakujących walutach."""

import asyncio
from datetime import date

from nbp_mcp import klient
from nbp_mcp.formatowanie import (
    inne_tabele,
    komunikat_brak_danych,
    komunikat_waluta_nieaktualna,
)
from nbp_mcp.klient import (
    LIMIT_DNI_RATES,
    LIMIT_DNI_TABLES,
    LIMIT_DNI_ZLOTO,
    LIMIT_OSTATNIE_TABLES,
    BladNBP,
    BrakDanych,
)


async def pobierz_kursy(
    tabela: str, lista_kodow: list[str] | None, od: date | None, do: date | None, ostatnie: int | None
) -> tuple[list[dict], list[str], list[str]]:
    """Kursy z jednej tabeli dla sprawdzonych parametrów. Zwraca (wiersze, uwagi, ostrzeżenia).

    Dla podanych kodów wiersze są ułożone według daty, a w niej według kolejności kodów.
    Uwagi dotyczą walut bez notowań. Brak danych z całego okresu: przez /tables wyjątek BrakDanych,
    przez /rates puste wiersze i uwaga dla każdej waluty. Ostrzeżenia (tylko przy ostatnie=N) dotyczą walut,
    których notowania kończą się przed najnowszą tabelą.
    """
    # Wybór endpointu: mniej zapytań do API (tabela C zawsze przez /tables).
    rates = klient.wybierz_rates(tabela, lista_kodow, od, do)
    limit = LIMIT_OSTATNIE_TABLES[tabela]
    if ostatnie is not None and ostatnie > limit and not rates:
        czego = "tabeli C" if tabela == "C" else f"kilku walut albo całej tabeli {tabela}"
        raise BladNBP(
            f"Dla {czego} ostatnie może wynosić najwyżej {limit} "
            f"(limit API NBP), podano: {ostatnie}. Podaj zamiast tego zakres dat: data_od i data_do."
        )
    ostrzezenia: list[str] = []
    async with klient.KlientNarzedzi() as client:
        if lista_kodow is not None and od is None and ostatnie is None:
            wiersze, uwagi = await _biezace(client, tabela, lista_kodow)
        elif rates and ostatnie is not None:
            wiersze, uwagi, ostrzezenia = await _ostatnie_przez_rates(client, tabela, lista_kodow, ostatnie)
        elif rates:
            wiersze, uwagi = await _przez_rates(client, tabela, lista_kodow, od, do, ostatnie)
        else:
            wiersze, uwagi, ostrzezenia = await _przez_tables(client, tabela, lista_kodow, od, do, ostatnie)
    if lista_kodow is not None:
        kolejnosc = {k: i for i, k in enumerate(lista_kodow)}
        wiersze.sort(key=lambda w: (w["effectiveDate"], kolejnosc[w["code"]]))
    return wiersze, uwagi, ostrzezenia


async def _najnowsza_tabela(client, tabela: str) -> list[dict]:
    """Wiersze ostatnio opublikowanej tabeli, bez powtórzonych kodów; nigdy pusta lista."""
    wiersze, _ = klient.scal_powtorzenia(
        klient.z_tabel([await klient.pobierz(client, f"exchangerates/tables/{tabela.lower()}")])
    )
    if not wiersze:
        raise BrakDanych()
    return wiersze


async def _biezace(client, tabela: str, lista_kodow: list[str]) -> tuple[list[dict], list[str]]:
    """Bieżące kursy zawsze z najnowszej tabeli: /rates dla waluty już nienotowanej zwraca bez ostrzeżenia
    jej ostatni kurs, nawet sprzed lat. Służy więc tylko do ustalenia, kiedy waluta była w tabeli ostatnio."""
    najnowsza = await _najnowsza_tabela(client, tabela)
    data_najnowszej = najnowsza[0]["effectiveDate"]
    w_tabeli = {w["code"] for w in najnowsza}

    async def uwaga(kod):
        try:
            odp = await klient.pobierz(client, f"exchangerates/rates/{tabela.lower()}/{kod.lower()}")
        except BrakDanych:
            return f"Waluty {kod} nie ma w tabeli {tabela} – może być w tabeli {inne_tabele(tabela)}."
        except BladNBP:  # błąd zapytania pomocniczego nie może zabrać pobranych już kursów innych walut
            return komunikat_waluta_nieaktualna(kod, tabela, None, data_najnowszej)
        return komunikat_waluta_nieaktualna(kod, tabela, klient.z_rates([odp])[-1]["effectiveDate"], data_najnowszej)

    uwagi = await asyncio.gather(*(uwaga(kod) for kod in lista_kodow if kod not in w_tabeli))
    return [w for w in najnowsza if w["code"] in lista_kodow], list(uwagi)


def _ostrzezenia_o_nieaktualnych(wiersze: list[dict], tabela: str, data_najnowszej: str) -> list[str]:
    """Waluty z notowaniami, które kończą się przed najnowszą tabelą."""
    ostatnie = {}
    for w in wiersze:
        ostatnie[w["code"]] = max(w["effectiveDate"], ostatnie.get(w["code"], ""))
    return [
        f"UWAGA: poniższe kursy {kod} nie są bieżące. "
        + komunikat_waluta_nieaktualna(kod, tabela, ostatnia, data_najnowszej)
        for kod, ostatnia in ostatnie.items()
        if ostatnia < data_najnowszej
    ]


async def _ostatnie_przez_rates(
    client, tabela: str, lista_kodow: list[str], ostatnie: int
) -> tuple[list[dict], list[str], list[str]]:
    """Ostatnie notowania z /rates, porównane z datą najnowszej tabeli."""
    # Najpierw tabela, potem kursy: publikacja między zapytaniami nie da wtedy fałszywego ostrzeżenia.
    najnowsza = await _najnowsza_tabela(client, tabela)
    wiersze, uwagi = await _przez_rates(client, tabela, lista_kodow, None, None, ostatnie, najnowsza)
    return wiersze, uwagi, _ostrzezenia_o_nieaktualnych(wiersze, tabela, najnowsza[0]["effectiveDate"])


async def _przez_rates(
    client, tabela: str, lista_kodow: list[str], od, do, ostatnie, najnowsza: list[dict] | None = None
) -> tuple[list[dict], list[str]]:
    """Osobne zapytania /rates dla każdej waluty; najnowsza = najnowsza tabela, jeśli już pobrana."""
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
    if najnowsza is None:
        najnowsza = await _najnowsza_tabela(client, tabela)
    w_tabeli = {w["code"] for w in najnowsza}
    uwagi = [
        f"Waluty {kod} nie ma w tabeli {tabela} – może być w tabeli {inne_tabele(tabela)}."
        for kod in bez_danych
        if kod not in w_tabeli
    ]
    uwagi += [komunikat_brak_danych(tabela, od, do, ostatnie, kod) for kod in bez_danych if kod in w_tabeli]
    return wiersze, uwagi


async def _przez_tables(
    client, tabela: str, lista_kodow: list[str] | None, od, do, ostatnie
) -> tuple[list[dict], list[str], list[str]]:
    """Całe tabele z /tables bez powtórzonych kodów, ograniczone do podanych walut (None = wszystkie)."""
    odp = await klient.pobierz_wiele(
        client, f"exchangerates/tables/{tabela.lower()}", od, do, ostatnie, LIMIT_DNI_TABLES
    )
    wiersze, _ = klient.scal_powtorzenia(klient.z_tabel(odp))
    if lista_kodow is None:
        return wiersze, [], []
    znalezione = {w["code"] for w in wiersze}
    uwagi = [
        f"Waluty {kod} nie ma w tabeli {tabela} (w zwróconych notowaniach) – "
        f"może być w tabeli {inne_tabele(tabela)}."
        for kod in lista_kodow
        if kod not in znalezione
    ]
    wybrane = [w for w in wiersze if w["code"] in lista_kodow]
    if ostatnie is None or not wiersze:
        return wybrane, uwagi, []
    return wybrane, uwagi, _ostrzezenia_o_nieaktualnych(wybrane, tabela, max(w["effectiveDate"] for w in wiersze))


async def pobierz_zloto(od: date | None, do: date | None, ostatnie: int | None) -> list[dict]:
    """Ceny złota według daty; klucze effectiveDate (jak w kursach) i cena."""
    async with klient.KlientNarzedzi() as client:
        odpowiedzi = await klient.pobierz_wiele(client, "cenyzlota", od, do, ostatnie, LIMIT_DNI_ZLOTO)
    wiersze = [{"effectiveDate": w["data"], "cena": w["cena"]} for odpowiedz in odpowiedzi for w in odpowiedz]
    wiersze.sort(key=lambda w: w["effectiveDate"])
    return wiersze
