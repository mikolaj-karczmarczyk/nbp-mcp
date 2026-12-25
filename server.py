from mcp.server import MCPServer

from nbp_mcp.formatowanie import (
    komunikat_brak_danych,
    komunikat_brak_zlota,
    odpowiedz_kursy,
    odpowiedz_zloto,
)
from nbp_mcp.klient import NAJWCZESNIEJSZA_DATA_ZLOTO, BladNBP, BrakDanych
from nbp_mcp.notowania import pobierz_kursy, pobierz_zloto
from nbp_mcp.walidacja import waliduj_kody, waliduj_okres, waliduj_tabele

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
        tabela = waliduj_tabele(tabela)
        lista_kodow = waliduj_kody(kody)
        od, do = waliduj_okres(data_od, data_do, ostatnie)
        wiersze, uwagi = await pobierz_kursy(tabela, lista_kodow, od, do, ostatnie)
        return odpowiedz_kursy(wiersze, uwagi, tabela, od, do, ostatnie)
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
        wiersze = await pobierz_zloto(od, do, ostatnie)
        return odpowiedz_zloto(wiersze, od, do, ostatnie)
    except BrakDanych:
        return komunikat_brak_zlota(od, do, ostatnie)
    except BladNBP as e:
        return str(e)


if __name__ == "__main__":
    mcp.run(transport="stdio")
