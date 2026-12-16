import asyncio
import json
import math
import re
from datetime import date, timedelta
from decimal import Decimal

import httpx2
from mcp.server import MCPServer

mcp = MCPServer("nbp")

NBP_API = "https://api.nbp.pl/api"

TABELE = ("A", "B", "C")
NAJWCZESNIEJSZA_DATA = date(2002, 1, 2)
NAJWCZESNIEJSZA_DATA_ZLOTO = date(2013, 1, 2)
# Limity NBP: zakres dat w jednym zapytaniu (liczony włącznie, z zapasem)
# i maksymalna liczba wyników dla /last/{N}.
LIMIT_DNI_TABLES = 93
LIMIT_DNI_RATES = 367
LIMIT_DNI_ZLOTO = 367
LIMIT_OSTATNIE = 255
MAKS_WIERSZY = 200


class BladNBP(Exception):
    """Błąd z czytelnym komunikatem dla użytkownika (nie wychodzi poza narzędzie)."""


class BrakDanych(Exception):
    """NBP zwrócił 404 – brak danych dla zapytania."""


# ---------- walidacja ----------


def _parsuj_date(
    tekst: str,
    nazwa: str,
    najwczesniejsza: date = NAJWCZESNIEJSZA_DATA,
    co: str = "kursy",
    czego: str = "kursów",
) -> date:
    """Parsuje datę RRRR-MM-DD z zakresu najwczesniejsza…dziś (co/czego – do komunikatów)."""
    if not isinstance(tekst, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", tekst):
        raise BladNBP(f"{nazwa} musi mieć format RRRR-MM-DD (np. 2026-03-13), podano: {tekst!r}.")
    try:
        d = date.fromisoformat(tekst)
    except ValueError:
        raise BladNBP(f"{nazwa} {tekst!r} nie jest poprawną datą.") from None
    if d < najwczesniejsza:
        raise BladNBP(
            f"{nazwa} {tekst} jest zbyt wczesna – API NBP udostępnia {co} od {najwczesniejsza.isoformat()}."
        )
    if d > date.today():
        raise BladNBP(f"{nazwa} {tekst} jest z przyszłości – NBP nie publikuje {czego} z wyprzedzeniem.")
    return d


def _waliduj_okres(
    data_od,
    data_do,
    ostatnie,
    najwczesniejsza: date = NAJWCZESNIEJSZA_DATA,
    co: str = "kursy",
    czego: str = "kursów",
) -> tuple[date | None, date | None]:
    """Wspólna walidacja dat i parametru ostatnie. Zwraca (od, do); sama data_od → do = od."""
    if ostatnie is not None and (data_od is not None or data_do is not None):
        raise BladNBP(
            "Parametr ostatnie wyklucza się z datami – podaj albo ostatnie=N, albo data_od/data_do."
        )
    if ostatnie is not None:
        if isinstance(ostatnie, bool) or not isinstance(ostatnie, int) or not 1 <= ostatnie <= LIMIT_OSTATNIE:
            raise BladNBP(f"ostatnie musi być liczbą całkowitą od 1 do {LIMIT_OSTATNIE} (podano: {ostatnie!r}).")
    if data_do is not None and data_od is None:
        raise BladNBP("Podano data_do bez data_od – dla zakresu podaj obie daty, dla jednego dnia samą data_od.")
    od = _parsuj_date(data_od, "data_od", najwczesniejsza, co, czego) if data_od is not None else None
    do = _parsuj_date(data_do, "data_do", najwczesniejsza, co, czego) if data_do is not None else None
    if od and do and od > do:
        raise BladNBP(f"data_od ({od}) nie może być późniejsza niż data_do ({do}).")
    if od and do is None:
        do = od
    return od, do


def _waliduj_kody(kody: list[str] | str | None) -> list[str] | None:
    if kody is None:
        return None
    if isinstance(kody, str):
        kody = [k for k in re.split(r"[\s,;]+", kody) if k]
    wynik: list[str] = []
    for kod in kody:
        if not isinstance(kod, str) or not re.fullmatch(r"[A-Za-z]{3}", kod.strip()):
            raise BladNBP(f"Kod waluty musi składać się z trzech liter (ISO 4217, np. EUR), podano: {kod!r}.")
        kod = kod.strip().upper()
        if kod not in wynik:
            wynik.append(kod)
    if not wynik:
        return None
    return wynik


# ---------- komunikacja z API ----------


async def _pobierz(client: httpx2.AsyncClient, sciezka: str):
    """Jedno zapytanie do API NBP (sciezka względem /api, np. "exchangerates/tables/a").

    Liczby jako Decimal – dokładnie tak, jak podał NBP.
    """
    url = f"{NBP_API}/{sciezka}/?format=json"
    try:
        odpowiedz = await client.get(url, timeout=30)
    except httpx2.HTTPError as e:
        raise BladNBP(f"Nie udało się połączyć z API NBP ({type(e).__name__}). Spróbuj ponownie później.") from None
    if odpowiedz.status_code == 404:
        raise BrakDanych()
    if odpowiedz.status_code == 400:
        opis = odpowiedz.text.strip()[:200]
        raise BladNBP(f"API NBP odrzuciło zapytanie jako błędne lub przekraczające limit: {opis}")
    if odpowiedz.status_code != 200:
        raise BladNBP(f"Błąd API NBP (kod HTTP {odpowiedz.status_code}). Spróbuj ponownie później.")
    return json.loads(odpowiedz.text, parse_float=Decimal)


def _podziel_zakres(od: date, do: date, max_dni: int) -> list[tuple[date, date]]:
    """Dzieli zakres [od, do] na kawałki po co najwyżej max_dni dni (włącznie)."""
    kawalki = []
    poczatek = od
    while poczatek <= do:
        koniec = min(poczatek + timedelta(days=max_dni - 1), do)
        kawalki.append((poczatek, koniec))
        poczatek = koniec + timedelta(days=1)
    return kawalki


def _liczba_kawalkow(od: date, do: date, max_dni: int) -> int:
    return math.ceil(((do - od).days + 1) / max_dni)


def _sufiks(od: date | None, do: date | None, ostatnie: int | None) -> str:
    """Końcówka ścieżki API dla jednego zapytania."""
    if ostatnie is not None:
        return f"/last/{ostatnie}"
    if od is None:
        return ""
    if do is None or do == od:
        return f"/{od.isoformat()}"
    return f"/{od.isoformat()}/{do.isoformat()}"


async def _pobierz_wiele(client, sciezka: str, od, do, ostatnie, max_dni: int) -> list:
    """Pobiera dane, dzieląc zakres dat na kawałki; zwraca scaloną listę odpowiedzi.

    Kawałek bez danych (404) jest pomijany; BrakDanych tylko, gdy żaden nie miał danych.
    """
    if od is None or do is None or ostatnie is not None:
        return [await _pobierz(client, sciezka + _sufiks(od, do, ostatnie))]
    kawalki = _podziel_zakres(od, do, max_dni)

    async def jeden(p, k):
        try:
            return await _pobierz(client, sciezka + _sufiks(p, k, None))
        except BrakDanych:
            return None

    wyniki = [w for w in await asyncio.gather(*(jeden(p, k) for p, k in kawalki)) if w is not None]
    if not wyniki:
        raise BrakDanych()
    return wyniki


# ---------- ujednolicenie danych ----------


def _z_tabel(odpowiedzi: list) -> list[dict]:
    """Odpowiedzi z /tables/... → płaska lista notowań."""
    wiersze = []
    for odpowiedz in odpowiedzi:
        for tabela in odpowiedz:
            for kurs in tabela["rates"]:
                wiersze.append({
                    "no": tabela["no"],
                    "effectiveDate": tabela["effectiveDate"],
                    "tradingDate": tabela.get("tradingDate"),
                    "code": kurs["code"],
                    "currency": kurs["currency"],
                    "mid": kurs.get("mid"),
                    "bid": kurs.get("bid"),
                    "ask": kurs.get("ask"),
                })
    return wiersze


def _z_rates(odpowiedzi: list) -> list[dict]:
    """Odpowiedzi z /rates/... (jedna waluta) → płaska lista notowań."""
    wiersze = []
    for odpowiedz in odpowiedzi:
        for kurs in odpowiedz["rates"]:
            wiersze.append({
                "no": kurs["no"],
                "effectiveDate": kurs["effectiveDate"],
                "tradingDate": kurs.get("tradingDate"),
                "code": odpowiedz["code"],
                "currency": odpowiedz["currency"],
                "mid": kurs.get("mid"),
                "bid": kurs.get("bid"),
                "ask": kurs.get("ask"),
            })
    return wiersze


# ---------- formatowanie ----------


def _odmien(n: int, jeden: str, dwa: str, piec: str) -> str:
    """Polska odmiana liczebnika, np. 1 notowanie, 2–4 notowania, 5+ i 12–14 notowań."""
    if n == 1:
        return f"1 {jeden}"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return f"{n} {dwa}"
    return f"{n} {piec}"


def _notowan(n: int) -> str:
    return _odmien(n, "notowanie", "notowania", "notowań")


def _kurs(w: dict, tabela: str) -> str:
    if tabela == "C":
        return f"kupno {w['bid']}, sprzedaż {w['ask']}"
    return f"{w['mid']}"


def _naglowek_tabeli(tabela: str, w: dict) -> str:
    tekst = f"Tabela {tabela} nr {w['no']}, publikacja {w['effectiveDate']}"
    if w.get("tradingDate"):
        tekst += f" (notowanie {w['tradingDate']})"
    return tekst


def _formatuj(wiersze: list[dict], tabela: str) -> str:
    kody = list(dict.fromkeys(w["code"] for w in wiersze))
    jednostka = "PLN za 1 jednostkę waluty (kupno/sprzedaż)" if tabela == "C" else "kurs średni w PLN"
    linie = []
    if len(kody) == 1 and len({w["no"] for w in wiersze}) > 1:
        # Jedna waluta, wiele dni: zwarta lista dzień po dniu.
        w0 = wiersze[0]
        linie.append(f"{w0['code']} {w0['currency']} – tabela {tabela}, {jednostka}, {_notowan(len(wiersze))}:")
        for w in wiersze:
            opis = w["no"]
            if w.get("tradingDate"):
                opis += f", notowanie {w['tradingDate']}"
            linie.append(f"{w['effectiveDate']} ({opis}): {_kurs(w, tabela)}")
        return "\n".join(linie)
    # W pozostałych przypadkach grupujemy według tabeli (numeru i daty publikacji).
    biezacy = None
    for w in wiersze:
        if w["no"] != biezacy:
            biezacy = w["no"]
            if linie:
                linie.append("")
            linie.append(f"{_naglowek_tabeli(tabela, w)} – {jednostka}:")
        linie.append(f"{w['code']} {w['currency']}: {_kurs(w, tabela)}")
    return "\n".join(linie)


def _statystyki(nazwa: str, wiersze: list[dict], pole: str, miejsca: int = 6) -> list[str]:
    """Min, max, średnia (zaokrąglona do `miejsca`), pierwsza i ostatnia wartość z datami."""
    wartosci = [(w[pole], w) for w in wiersze]
    mn = min(wartosci, key=lambda x: x[0])
    mx = max(wartosci, key=lambda x: x[0])
    srednia = (sum(v for v, _ in wartosci) / len(wartosci)).quantize(Decimal(1).scaleb(-miejsca))
    pierwszy, ostatni = wartosci[0], wartosci[-1]

    def kiedy(w: dict) -> str:
        # Numer tabeli tylko, gdy jest (ceny złota go nie mają).
        return f"{w['effectiveDate']}, {w['no']}" if w.get("no") else w["effectiveDate"]

    return [
        f"  {nazwa}: min {mn[0]} ({mn[1]['effectiveDate']}), max {mx[0]} ({mx[1]['effectiveDate']}), "
        f"średnia {srednia}",
        f"  {nazwa}: pierwszy {pierwszy[0]} ({kiedy(pierwszy[1])}), "
        f"ostatni {ostatni[0]} ({kiedy(ostatni[1])})",
    ]


def _podsumuj(wiersze: list[dict], tabela: str) -> str:
    linie = [
        f"Wynik ma {_odmien(len(wiersze), 'wiersz', 'wiersze', 'wierszy')} (więcej niż {MAKS_WIERSZY}), dlatego zamiast pełnej listy "
        f"podaję podsumowanie osobno dla każdej waluty (tabela {tabela}, "
        f"od {wiersze[0]['effectiveDate']} do {wiersze[-1]['effectiveDate']}). "
        "Średnia zaokrąglona do 6 miejsc; pozostałe kursy dokładnie jak w NBP. "
        "Aby zobaczyć pełne dane, zawęź zakres dat lub listę walut."
    ]
    grupy: dict[str, list[dict]] = {}
    for w in wiersze:
        grupy.setdefault(w["code"], []).append(w)
    for kod, grupa in grupy.items():
        linie.append("")
        linie.append(f"{kod} {grupa[-1]['currency']} – {_notowan(len(grupa))}:")
        if tabela == "C":
            linie += _statystyki("kupno", grupa, "bid")
            linie += _statystyki("sprzedaż", grupa, "ask")
        else:
            linie += _statystyki("kurs średni", grupa, "mid")
    return "\n".join(linie)


def _komunikat_brak_okres(
    co: str,
    od,
    do,
    ostatnie,
    *,
    biezaca: str,
    ostatnia: str,
    najwczesniejsza: date = NAJWCZESNIEJSZA_DATA,
    margines_dni: int = 4,
    powody_dodatkowe: tuple[str, ...] = (),
    dzisiaj_powod: str = "dzisiejsza tabela może być jeszcze nieopublikowana",
) -> str:
    """Wspólny komunikat dla 404: przyczyny i gotowy zakres dat w podpowiedzi.

    co – czego brakuje (dopełniacz), np. "tabeli A", "ceny złota";
    biezaca – co zwraca zapytanie bez dat, np. "bieżącej tabeli A";
    ostatnia – co zwraca ostatnie=1, np. "ostatnią opublikowaną tabelę".
    """
    if od is None and ostatnie is None:
        return f"NBP nie zwrócił {biezaca}. Spróbuj ponownie lub użyj ostatnie=1."
    if ostatnie is not None:
        return f"Brak notowań {co}."
    if do is None or do == od:
        kiedy = f"z dnia {od.isoformat()}"
    else:
        kiedy = f"w okresie {od.isoformat()} – {do.isoformat()}"
    koniec = do or od
    dzisiaj = koniec == date.today()
    powody = ["dzień wolny od pracy (weekend lub święto)", *powody_dodatkowe]
    if dzisiaj:
        powody.append(dzisiaj_powod)
    # Podpowiadamy zakres wokół żądanych dat, przycięty do dostępnych danych
    # (od najwcześniejszej daty do dzisiaj).
    margines = timedelta(days=margines_dni)
    zakres_od = max(od - margines, najwczesniejsza).isoformat()
    zakres_do = min(koniec + margines, date.today()).isoformat()
    podpowiedz = (
        f'podaj szerszy zakres, np. data_od="{zakres_od}", data_do="{zakres_do}", '
        "aby zobaczyć najbliższe notowania"
    )
    if dzisiaj:
        podpowiedz = f"użyj ostatnie=1, aby dostać {ostatnia}, albo " + podpowiedz
    return f"Brak notowań {co} {kiedy}. Możliwe przyczyny: {'; '.join(powody)}. Podpowiedź: {podpowiedz}."


def _komunikat_brak_danych(tabela: str, od, do, ostatnie, kod: str | None = None) -> str:
    co = f"kursu {kod} w tabeli {tabela}" if kod else f"tabeli {tabela}"
    # Tabela B jest cotygodniowa – szerszy zakres w podpowiedzi i dodatkowa przyczyna.
    return _komunikat_brak_okres(
        co,
        od,
        do,
        ostatnie,
        biezaca=f"bieżącej {co}",
        ostatnia="ostatnią opublikowaną tabelę",
        margines_dni=7 if tabela == "B" else 4,
        powody_dodatkowe=("tabela B jest publikowana raz w tygodniu (zwykle w środę)",) if tabela == "B" else (),
    )


def _inne_tabele(tabela: str) -> str:
    return " lub ".join(t for t in TABELE if t != tabela)


# ---------- narzędzie ----------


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
        lista_kodow = _waliduj_kody(kody)
        od, do = _waliduj_okres(data_od, data_do, ostatnie)

        t = tabela.lower()
        async with httpx2.AsyncClient() as client:
            # --- wybór endpointu: mniej zapytań do API ---
            if lista_kodow is None or tabela == "C":
                # Tabela C: tylko /tables zwraca datę notowania (tradingDate),
                # /rates/c/{kod} jej nie podaje – dlatego zawsze /tables.
                uzyj_rates = False
            elif len(lista_kodow) == 1:
                uzyj_rates = True
            else:
                if od is not None and do != od:
                    koszt_rates = len(lista_kodow) * _liczba_kawalkow(od, do, LIMIT_DNI_RATES)
                    koszt_tables = _liczba_kawalkow(od, do, LIMIT_DNI_TABLES)
                else:
                    koszt_rates, koszt_tables = len(lista_kodow), 1
                # Kilka walut: przy remisie tables – od razu widać, których kodów brak w tabeli.
                uzyj_rates = koszt_rates < koszt_tables

            uwagi: list[str] = []
            if uzyj_rates:
                wiersze, brak_kodu, brak_danych = [], [], []
                bez_danych = []

                async def dla_kodu(kod):
                    try:
                        return kod, await _pobierz_wiele(
                            client, f"exchangerates/rates/{t}/{kod.lower()}", od, do, ostatnie, LIMIT_DNI_RATES
                        )
                    except BrakDanych:
                        return kod, None

                for kod, odp in await asyncio.gather(*(dla_kodu(k) for k in lista_kodow)):
                    if odp is None:
                        bez_danych.append(kod)
                    else:
                        wiersze += _z_rates(odp)
                if bez_danych:
                    # 404 z /rates nie mówi, czy waluty nie ma w tabeli, czy brak danych z tych dni
                    # – sprawdzamy w bieżącej tabeli.
                    biezaca = _z_tabel([await _pobierz(client, f"exchangerates/tables/{t}")])
                    w_tabeli = {w["code"] for w in biezaca}
                    for kod in bez_danych:
                        (brak_danych if kod in w_tabeli else brak_kodu).append(kod)
                    for kod in brak_kodu:
                        uwagi.append(
                            f"Waluty {kod} nie ma w tabeli {tabela} – może być w tabeli {_inne_tabele(tabela)}."
                        )
                    for kod in brak_danych:
                        uwagi.append(_komunikat_brak_danych(tabela, od, do, ostatnie, kod))
            else:
                odp = await _pobierz_wiele(client, f"exchangerates/tables/{t}", od, do, ostatnie, LIMIT_DNI_TABLES)
                wiersze = _z_tabel(odp)
                if lista_kodow is not None:
                    znalezione = {w["code"] for w in wiersze}
                    for kod in lista_kodow:
                        if kod not in znalezione:
                            uwagi.append(
                                f"Waluty {kod} nie ma w tabeli {tabela} (w zwróconych notowaniach) – "
                                f"może być w tabeli {_inne_tabele(tabela)}."
                            )
                    kolejnosc = {k: i for i, k in enumerate(lista_kodow)}
                    wiersze = [w for w in wiersze if w["code"] in kolejnosc]
                    wiersze.sort(key=lambda w: (w["effectiveDate"], kolejnosc[w["code"]]))

        if not wiersze:
            return "\n".join(uwagi) if uwagi else _komunikat_brak_danych(tabela, od, do, ostatnie)
        if uzyj_rates:
            kolejnosc = {k: i for i, k in enumerate(lista_kodow)}
            wiersze.sort(key=lambda w: (w["effectiveDate"], kolejnosc[w["code"]]))

        tresc = _podsumuj(wiersze, tabela) if len(wiersze) > MAKS_WIERSZY else _formatuj(wiersze, tabela)
        if uwagi:
            tresc += "\n\nUwagi:\n" + "\n".join(uwagi)
        return tresc
    except BrakDanych:
        return _komunikat_brak_danych(tabela, od, do, ostatnie)
    except BladNBP as e:
        return str(e)


# ---------- ceny złota ----------

OPIS_ZLOTA = "Cena 1 g złota (próby 1000) wyliczona przez NBP, w PLN"


def _komunikat_brak_zlota(od, do, ostatnie) -> str:
    return _komunikat_brak_okres(
        "ceny złota",
        od,
        do,
        ostatnie,
        biezaca="bieżącej ceny złota",
        ostatnia="ostatnią opublikowaną cenę",
        najwczesniejsza=NAJWCZESNIEJSZA_DATA_ZLOTO,
        dzisiaj_powod="dzisiejsza cena może być jeszcze nieopublikowana",
    )


def _formatuj_zloto(wiersze: list[dict]) -> str:
    if len(wiersze) == 1:
        w = wiersze[0]
        return f"Cena 1 g złota (próby 1000) wyliczona przez NBP z dnia {w['effectiveDate']}: {w['cena']} PLN"
    linie = [f"{OPIS_ZLOTA} – {_notowan(len(wiersze))}:"]
    linie += [f"{w['effectiveDate']}: {w['cena']}" for w in wiersze]
    return "\n".join(linie)


def _podsumuj_zloto(wiersze: list[dict]) -> str:
    return "\n".join([
        f"Wynik ma {_odmien(len(wiersze), 'wiersz', 'wiersze', 'wierszy')} (więcej niż {MAKS_WIERSZY}), "
        f"dlatego zamiast pełnej listy podaję podsumowanie (od {wiersze[0]['effectiveDate']} "
        f"do {wiersze[-1]['effectiveDate']}). Średnia zaokrąglona do 2 miejsc; pozostałe ceny "
        "dokładnie jak w NBP. Aby zobaczyć pełne dane, zawęź zakres dat.",
        "",
        f"{OPIS_ZLOTA} – {_notowan(len(wiersze))}:",
        *_statystyki("cena", wiersze, "cena", miejsca=2),
    ])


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
        od, do = _waliduj_okres(
            data_od, data_do, ostatnie, NAJWCZESNIEJSZA_DATA_ZLOTO, co="ceny złota", czego="cen złota"
        )
        async with httpx2.AsyncClient() as client:
            odpowiedzi = await _pobierz_wiele(client, "cenyzlota", od, do, ostatnie, LIMIT_DNI_ZLOTO)
        # Ujednolicamy do kluczy używanych przez _statystyki (effectiveDate).
        wiersze = [
            {"effectiveDate": w["data"], "cena": w["cena"]} for odpowiedz in odpowiedzi for w in odpowiedz
        ]
        if not wiersze:
            return _komunikat_brak_zlota(od, do, ostatnie)
        wiersze.sort(key=lambda w: w["effectiveDate"])
        return _podsumuj_zloto(wiersze) if len(wiersze) > MAKS_WIERSZY else _formatuj_zloto(wiersze)
    except BrakDanych:
        return _komunikat_brak_zlota(od, do, ostatnie)
    except BladNBP as e:
        return str(e)


if __name__ == "__main__":
    mcp.run(transport="stdio")
