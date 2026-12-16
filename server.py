import asyncio

import httpx2
from mcp.server import MCPServer

from nbp_mcp import klient
from nbp_mcp.formatowanie import (
    MAKS_WIERSZY,
    formatuj,
    formatuj_zloto,
    inne_tabele,
    komunikat_brak_danych,
    komunikat_brak_zlota,
    podsumuj,
    podsumuj_zloto,
)
from nbp_mcp.klient import (
    LIMIT_DNI_RATES,
    LIMIT_DNI_TABLES,
    LIMIT_DNI_ZLOTO,
    NAJWCZESNIEJSZA_DATA_ZLOTO,
    TABELE,
    BladNBP,
    BrakDanych,
)
from nbp_mcp.walidacja import waliduj_kody, waliduj_okres

mcp = MCPServer("nbp")


# ---------- kursy walut ----------


@mcp.tool()
async def kursy_walut(
    tabela: str = "A",
    kody: list[str] | str | None = None,
    data_od: str | None = None,
    data_do: str | None = None,
    ostatnie: int | None = None,
) -> str:
    """Kursy walut NBP (w PLN) z tabel A, B i C – bieżące i archiwalne (od 2002-01-02).

    Tabele NBP:
    - A – kursy średnie walut obcych (najpopularniejsze waluty), publikowana w każdy dzień roboczy.
    - B – kursy średnie pozostałych (rzadszych) walut, publikowana raz w tygodniu (zwykle w środę).
    - C – kursy kupna i sprzedaży (wybrane waluty), publikowana w każdy dzień roboczy.
    NBP nie publikuje kursów w weekendy i dni wolne od pracy.

    Kursy są podawane za 1 jednostkę waluty (tak zwraca API NBP), choć w tabelach
    publikowanych na stronie NBP niektóre waluty (np. HUF, JPY) są podawane za 100 jednostek.

    Tabela C ma dwie daty: datę notowania (dzień ustalenia kursów) i datę publikacji
    (zwykle następny dzień roboczy). Przy pytaniu o kursy z danego dnia lub okresu
    chodzi zwykle o daty notowania.

    „Dolar” bez dopowiedzenia oznacza dolara amerykańskiego (USD).

    Args:
        tabela: "A" lub "B" (kurs średni) albo "C" (kupno i sprzedaż). Domyślnie "A".
        kody: lista kodów walut ISO 4217, np. ["EUR"] albo ["USD", "EUR", "CHF"]
            (wielkość liter bez znaczenia). Brak (None) = cała tabela.
        data_od: data w formacie RRRR-MM-DD. Sama data_od = kursy z jednego dnia.
        data_do: data w formacie RRRR-MM-DD; razem z data_od = zakres dat
            (może być dowolnie długi – serwer dzieli go na części).
            Zakres data_od/data_do (i pojedyncza data_od) filtruje po dacie publikacji.
            Dla tabeli C, żeby objąć notowania z danego okresu, przesuń zakres o jeden
            dzień roboczy do przodu (nie dalej niż do dzisiaj – data z przyszłości jest odrzucana).
        ostatnie: liczba ostatnich notowań (1–255). Nie łącz z datami.
            Bez dat i bez ostatnie = bieżąca (ostatnio opublikowana) tabela.

    Przykłady:
        kursy_walut(kody=["EUR"])                                   – bieżący kurs euro
        kursy_walut(kody=["USD"], data_od="2026-03-13")             – kurs dolara z 13.03.2026
        kursy_walut(kody=["USD","EUR","CHF"], ostatnie=5)           – 5 ostatnich notowań trzech walut
        kursy_walut(tabela="C", kody=["EUR"])                       – kupno/sprzedaż euro
        kursy_walut(kody=["EUR"], data_od="2025-01-01", data_do="2025-12-31")  – cały rok
        kursy_walut(tabela="B")                                     – cała ostatnia tabela B

    Przy ponad 200 wierszach wyniku zamiast pełnej listy zwracane jest podsumowanie
    dla każdej waluty (min, max, średnia, pierwszy i ostatni kurs, liczba notowań).
    """
    try:
        # --- walidacja ---
        if not isinstance(tabela, str) or tabela.strip().upper() not in TABELE:
            raise BladNBP(f"Tabela musi być jedną z: A, B, C (podano: {tabela!r}).")
        tabela = tabela.strip().upper()
        lista_kodow = waliduj_kody(kody)
        od, do = waliduj_okres(data_od, data_do, ostatnie)

        t = tabela.lower()
        async with httpx2.AsyncClient() as client:
            # --- wybór endpointu: mniej zapytań do API (tabela C zawsze przez /tables) ---
            uzyj_rates = klient.wybierz_rates(tabela, lista_kodow, od, do)

            uwagi: list[str] = []
            if uzyj_rates:
                wiersze, brak_kodu, brak_danych = [], [], []
                bez_danych = []

                async def dla_kodu(kod):
                    try:
                        return kod, await klient.pobierz_wiele(
                            client, f"exchangerates/rates/{t}/{kod.lower()}", od, do, ostatnie, LIMIT_DNI_RATES
                        )
                    except BrakDanych:
                        return kod, None

                for kod, odp in await asyncio.gather(*(dla_kodu(k) for k in lista_kodow)):
                    if odp is None:
                        bez_danych.append(kod)
                    else:
                        wiersze += klient.z_rates(odp)
                if bez_danych:
                    # 404 z /rates nie mówi, czy waluty nie ma w tabeli, czy brak danych z tych dni
                    # – sprawdzamy w bieżącej tabeli.
                    biezaca = klient.z_tabel([await klient.pobierz(client, f"exchangerates/tables/{t}")])
                    w_tabeli = {w["code"] for w in biezaca}
                    for kod in bez_danych:
                        (brak_danych if kod in w_tabeli else brak_kodu).append(kod)
                    for kod in brak_kodu:
                        uwagi.append(
                            f"Waluty {kod} nie ma w tabeli {tabela} – może być w tabeli {inne_tabele(tabela)}."
                        )
                    for kod in brak_danych:
                        uwagi.append(komunikat_brak_danych(tabela, od, do, ostatnie, kod))
            else:
                odp = await klient.pobierz_wiele(client, f"exchangerates/tables/{t}", od, do, ostatnie, LIMIT_DNI_TABLES)
                wiersze = klient.z_tabel(odp)
                if lista_kodow is not None:
                    znalezione = {w["code"] for w in wiersze}
                    for kod in lista_kodow:
                        if kod not in znalezione:
                            uwagi.append(
                                f"Waluty {kod} nie ma w tabeli {tabela} (w zwróconych notowaniach) – "
                                f"może być w tabeli {inne_tabele(tabela)}."
                            )
                    kolejnosc = {k: i for i, k in enumerate(lista_kodow)}
                    wiersze = [w for w in wiersze if w["code"] in kolejnosc]
                    wiersze.sort(key=lambda w: (w["effectiveDate"], kolejnosc[w["code"]]))

        if not wiersze:
            return "\n".join(uwagi) if uwagi else komunikat_brak_danych(tabela, od, do, ostatnie)
        if uzyj_rates:
            kolejnosc = {k: i for i, k in enumerate(lista_kodow)}
            wiersze.sort(key=lambda w: (w["effectiveDate"], kolejnosc[w["code"]]))

        tresc = podsumuj(wiersze, tabela) if len(wiersze) > MAKS_WIERSZY else formatuj(wiersze, tabela)
        if uwagi:
            tresc += "\n\nUwagi:\n" + "\n".join(uwagi)
        return tresc
    except BrakDanych:
        return komunikat_brak_danych(tabela, od, do, ostatnie)
    except BladNBP as e:
        return str(e)


# ---------- ceny złota ----------


@mcp.tool()
async def cena_zlota(
    data_od: str | None = None,
    data_do: str | None = None,
    ostatnie: int | None = None,
) -> str:
    """Cena złota NBP: cena 1 grama czystego złota (próby 1000) wyliczona przez NBP, w PLN.

    Dane bieżące i archiwalne, dostępne od 2013-01-02. NBP publikuje cenę w dni robocze –
    w weekendy i dni wolne od pracy ceny nie ma. Ceny podawane są dokładnie tak,
    jak zwraca NBP (bez zaokrąglania).

    Args:
        data_od: data w formacie RRRR-MM-DD (nie wcześniej niż 2013-01-02).
            Sama data_od = cena z jednego dnia.
        data_do: data w formacie RRRR-MM-DD; razem z data_od = zakres dat
            (może być dowolnie długi – serwer dzieli go na części).
        ostatnie: liczba ostatnich notowań (1–255). Nie łącz z datami.
            Bez dat i bez ostatnie = bieżąca (ostatnio opublikowana) cena.

    Przykłady:
        cena_zlota()                                              – bieżąca cena złota
        cena_zlota(data_od="2026-03-13")                          – cena z 13.03.2026
        cena_zlota(ostatnie=5)                                    – 5 ostatnich notowań
        cena_zlota(data_od="2025-01-01", data_do="2025-12-31")    – cały rok

    Przy ponad 200 wierszach wyniku zamiast pełnej listy zwracane jest podsumowanie
    (min, max, średnia, pierwsza i ostatnia cena z datami, liczba notowań).
    """
    try:
        od, do = waliduj_okres(
            data_od, data_do, ostatnie, NAJWCZESNIEJSZA_DATA_ZLOTO, co="ceny złota", czego="cen złota"
        )
        async with httpx2.AsyncClient() as client:
            odpowiedzi = await klient.pobierz_wiele(client, "cenyzlota", od, do, ostatnie, LIMIT_DNI_ZLOTO)
        # Ujednolicamy do kluczy używanych przez _statystyki (effectiveDate).
        wiersze = [
            {"effectiveDate": w["data"], "cena": w["cena"]} for odpowiedz in odpowiedzi for w in odpowiedz
        ]
        if not wiersze:
            return komunikat_brak_zlota(od, do, ostatnie)
        wiersze.sort(key=lambda w: w["effectiveDate"])
        return podsumuj_zloto(wiersze) if len(wiersze) > MAKS_WIERSZY else formatuj_zloto(wiersze)
    except BrakDanych:
        return komunikat_brak_zlota(od, do, ostatnie)
    except BladNBP as e:
        return str(e)


if __name__ == "__main__":
    mcp.run(transport="stdio")
