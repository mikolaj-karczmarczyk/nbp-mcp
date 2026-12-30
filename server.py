from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from nbp_mcp.baza import DOMYSLNA_SCIEZKA
from nbp_mcp.formatowanie import (
    komunikat_brak_danych,
    komunikat_brak_zlota,
    odpowiedz_kursy,
    odpowiedz_sql,
    odpowiedz_zloto,
)
from nbp_mcp.klient import NAJWCZESNIEJSZA_DATA_ZLOTO, BladNBP, BrakDanych
from nbp_mcp.notowania import pobierz_kursy, pobierz_zloto
from nbp_mcp.walidacja import waliduj_kody, waliduj_okres, waliduj_tabele
from nbp_mcp.zapytania import BladZapytania, wykonaj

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

    Waluta mogła zniknąć z tabeli albo przejść do innej (np. RUB: tabela A do 2022-03-08, potem B).
    Pytanie o bieżący kurs takiej waluty zwraca informację, kiedy była w tabeli ostatnio, a nie stary kurs;
    wtedy zapytaj o inną tabelę. Przy ostatnie=N stare notowania są poprzedzone linią „UWAGA: … nie są bieżące”.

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
        ostatnie: liczba ostatnich notowań. Nie łącz z datami. Jedna waluta z tabeli A lub B: 1–255.
            Tabela C, kilka walut z tabeli A albo cała tabela A: 1–67.
            Kilka walut z tabeli B albo cała tabela B: 1–14. Po więcej podaj zakres dat.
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
        wiersze, uwagi, ostrzezenia = await pobierz_kursy(tabela, lista_kodow, od, do, ostatnie)
        return odpowiedz_kursy(wiersze, uwagi, tabela, od, do, ostatnie, ostrzezenia)
    except BrakDanych:
        return komunikat_brak_danych(tabela, od, do, ostatnie)
    except BladNBP as e:
        raise ToolError(str(e)) from e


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
        raise ToolError(str(e)) from e


# ---------- zapytania SQL do lokalnej bazy ----------


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def query_sql(sql: str) -> str:
    """Zapytanie SQL (SQLite, tylko odczyt) do lokalnej bazy z historią kursów NBP i cen złota.

    Używaj do analiz: średnie, zmiany, rankingi, porównania walut, łączenie kursów z ceną złota.
    Po najnowsze kursy i ceny użyj kursy_walut i cena_zlota: baza sięga tylko do dnia ostatniego ładowania.
    Każda odpowiedź podaje początek i koniec danych każdego źródła, a UWAGA nad wynikiem ostrzega o lukach
    w środku (nie wykrywa braku kilku ostatnich dni roku ani kilku kolejnych cen złota). Gdy pytanie wykracza poza te dane, powiedz to użytkownikowi.

    Widoki:
    - v_mid_rate(effective_date, table_type, table_no, currency_code, currency_name, mid, prev_effective_date, prev_mid)
      Kursy średnie z tabel A i B, od 2002-01-02. mid = PLN za 1 jednostkę waluty.
      prev_effective_date, prev_mid = data i kurs z poprzedniej tabeli tego samego typu.
      Puste prev_mid = waluty nie było w poprzedniej tabeli (pierwsze notowanie, luka albo przejście między A i B).
    - v_bid_ask_rate(effective_date, trading_date, table_no, currency_code, currency_name, bid, ask, spread)
      Tabela C, od 2002-01-02. bid = kupno, ask = sprzedaż, spread = ask - bid.
    - v_gold_price(effective_date, price, usd_effective_date, usd_mid, price_usd)
      price = cena 1 g złota próby 1000 w PLN, od 2013-01-02. price_usd = price / usd_mid, USD za 1 g, bez zaokrąglenia.
      usd_mid = kurs USD z poprzedniej tabeli A (z dnia usd_effective_date): tego kursu używa cena NBP.
      Reguła odtworzona z danych, 3526 z 3526 cen do 2026-12-23; to nie jest oficjalna metodologia NBP.
      Puste kolumny USD = w bazie nie ma tabeli A z dnia ceny.

    Pomocniczo: dim_currency.successor_code (waluta, która zastąpiła daną, tylko przejścia na euro)
    i dim_date (kalendarz do 2035 r., więc jego ostatnia data nie jest datą danych).

    Pułapki:
    - Kursy są za 1 jednostkę waluty, także HUF i JPY. Nie dziel przez 100.
    - Filtruj table_type: A = główne waluty, codziennie; B = pozostałe, zwykle co środę.
      USD, EUR i AUD są do 2004-04-28 w obu tabelach, więc bez filtra liczą się podwójnie.
      Waluta mogła przejść między tabelami (RON: B do 2007-03-28, potem A).
    - W tabeli C effective_date to publikacja, a trading_date dzień notowania, zwykle poprzedni
      dzień roboczy. Pytanie o kurs z danego dnia dotyczy zwykle trading_date.
    - Zmiany kursu licz z mid i prev_mid, nie przez lag(): lag() porównuje przez luki
      (np. RUB w tabeli B: 2002-12-24 i 2022-03-09).
    - Złoto w USD licz z usd_mid. Z kursem z tego samego dnia wynik jest błędny, a tego nie widać:
      rozkład zmiany ceny na złoto w USD i USD/PLN sumuje się dla każdego kursu.
    - Brak kursów w weekendy i święta. Kurs na dzień D weź z ostatniej tabeli danego typu:
      SELECT currency_code, effective_date, mid FROM v_mid_rate WHERE table_type = 'A' AND effective_date =
      (SELECT max(effective_date) FROM dim_nbp_table WHERE table_type = 'A' AND effective_date <= '2026-04-05')
    - Denominacje i zmiany zapisu dają skoki pod tym samym kodem, głównie w tabeli B
      (np. VES 2021-10-13, IQD 2004-03-02). Nie licz przez nie zmian procentowych. Skoki ponad dwukrotne:
      SELECT effective_date, currency_code, prev_mid, mid FROM v_mid_rate WHERE table_type = 'B'
      AND (mid > 2 * prev_mid OR prev_mid > 2 * mid) ORDER BY effective_date
      ZWR nie ma notowań z 2009-02-11 i 2009-02-18 (NBP podał kurs 0), a od 2009-02-25 ma kurs w innej skali.
    - currency_name to najnowsza znana nazwa; grupuj po currency_code.
    - Rok z substr(effective_date, 1, 4) to tekst: porównuj z '2025', nie z 2025. Porównanie >= z liczbą
      zwraca po cichu wszystkie wiersze, a = z liczbą żadnego.

    Zasady: jedno zapytanie SELECT (także WITH). Zapis i tworzenie trwałych plików są blokowane, PRAGMA i ATTACH odrzucane.
    Daty to tekst 'RRRR-MM-DD'. Teksty w apostrofach, nie w cudzysłowach.
    Funkcje zwykłe są z listy: agregaty, okna, matematyczne, daty i podstawowe tekstowe. Nie ma median, percentile, trim
    ani json(); medianę policz przez row_number(). Kilka wbudowanych funkcji tabelarycznych SQLite (np. json_each)
    też działa, ale tylko czyta.
    Ostatni kurs każdej waluty bez powolnego podzapytania dla każdego wiersza:
    SELECT currency_code, max(effective_date), mid FROM v_mid_rate WHERE table_type = 'A' GROUP BY currency_code
    Limity: 3 s, 500 wierszy, 20 000 znaków. Agreguj w SQL i używaj ORDER BY.
    Przy sortowaniu całego v_mid_rate używaj LIMIT albo filtra.

    Args:
        sql: jedno zapytanie, np.
            SELECT substr(effective_date, 1, 4) AS rok, avg(mid) AS srednia FROM v_mid_rate
            WHERE table_type = 'A' AND currency_code = 'EUR' GROUP BY rok ORDER BY rok
    """
    try:
        wynik = wykonaj(sql, DOMYSLNA_SCIEZKA)
        return odpowiedz_sql(wynik.stan, wynik.luki, wynik.naglowek, wynik.wiersze, wynik.limit)
    except BladZapytania as e:
        raise ToolError(str(e)) from e


if __name__ == "__main__":
    mcp.run(transport="stdio")
