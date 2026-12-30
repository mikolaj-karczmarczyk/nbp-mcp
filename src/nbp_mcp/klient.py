"""Klient Web API NBP (api.nbp.pl): zapytania, dzielenie zakresów dat, ujednolicanie odpowiedzi."""

import asyncio
import json
import math
from datetime import date, timedelta
from decimal import Decimal

import httpx2

NBP_API = "https://api.nbp.pl/api"

TABELE = ("A", "B", "C")
NAJWCZESNIEJSZA_DATA = date(2002, 1, 2)
NAJWCZESNIEJSZA_DATA_ZLOTO = date(2013, 1, 2)
# Limity NBP zmierzone na API (dokumentacja podaje tylko 93 dni): zakres dat w jednym zapytaniu (liczony włącznie,
# z zapasem) i maksymalna liczba wyników dla /last/{N}: w /rates i cenach złota 255, w /tables zależnie od tabeli.
LIMIT_DNI_TABLES = 93
LIMIT_DNI_RATES = 367
LIMIT_DNI_ZLOTO = 367
LIMIT_OSTATNIE = 255
LIMIT_OSTATNIE_TABLES = {"A": 67, "B": 14, "C": 67}
MAKS_ZAPYTAN_NARAZ = 4  # w jednym wywołaniu narzędzia MCP, żeby nie przeciążać serwisu NBP

KOMUNIKATY_HTTP = {
    403: (
        "API NBP odmówiło dostępu (kod HTTP 403). To nie jest błąd parametrów. "
        "Nie ponawiaj od razu; sprawdź, czy api.nbp.pl otwiera się w przeglądarce."
    ),
    429: (
        "API NBP odrzuciło zapytanie, bo było ich zbyt wiele w krótkim czasie (kod HTTP 429). "
        "Odczekaj kilka minut i spróbuj ponownie."
    ),
}


class BladNBP(Exception):
    """Błąd z czytelnym komunikatem dla użytkownika (narzędzia MCP zamieniają go na ToolError)."""


class BladPrzejsciowy(BladNBP):
    """Błąd sieci (w tym timeout) albo 5xx – ponowienie zapytania może pomóc (ponawia tylko loader)."""


class BrakDanych(Exception):
    """NBP zwrócił 404 – brak danych dla zapytania."""


# ---------- komunikacja z API ----------


class KlientNarzedzi(httpx2.AsyncClient):
    """Klient HTTP jednego wywołania narzędzia MCP: najwyżej MAKS_ZAPYTAN_NARAZ zapytań jednocześnie.

    Limit jest w kliencie, więc obejmuje łącznie wszystkie części zakresu dat i wszystkie waluty. Nie zastępuje
    go limit połączeń httpx2: tam czekanie na wolne połączenie wlicza się do limitu czasu zapytania.
    Loader wysyła zapytania pojedynczo i używa zwykłego klienta.
    """

    def __init__(self, **opcje):
        super().__init__(**opcje)
        self._miejsca = asyncio.Semaphore(MAKS_ZAPYTAN_NARAZ)

    async def get(self, *args, **opcje):
        async with self._miejsca:
            return await super().get(*args, **opcje)


async def pobierz(client: httpx2.AsyncClient, sciezka: str):
    """Jedno zapytanie do API NBP (sciezka względem /api, np. "exchangerates/tables/a").

    Liczby jako Decimal – dokładnie tak, jak podał NBP.
    """
    url = f"{NBP_API}/{sciezka}/?format=json"
    try:
        odpowiedz = await client.get(url, timeout=30)
    except httpx2.HTTPError as e:
        raise BladPrzejsciowy(f"Nie udało się połączyć z API NBP ({type(e).__name__}). Spróbuj ponownie później.") from None
    if odpowiedz.status_code == 404:
        raise BrakDanych()
    if odpowiedz.status_code == 400:
        opis = odpowiedz.text.strip()[:200]
        raise BladNBP(f"API NBP odrzuciło zapytanie jako błędne lub przekraczające limit: {opis}")
    if odpowiedz.status_code in KOMUNIKATY_HTTP:
        raise BladNBP(KOMUNIKATY_HTTP[odpowiedz.status_code])
    if odpowiedz.status_code != 200:
        klasa = BladPrzejsciowy if odpowiedz.status_code >= 500 else BladNBP
        raise klasa(f"Błąd API NBP (kod HTTP {odpowiedz.status_code}). Spróbuj ponownie później.")
    try:
        return json.loads(odpowiedz.text, parse_float=Decimal)
    except ValueError:
        raise BladNBP("API NBP zwróciło odpowiedź, która nie jest poprawnym JSON. Spróbuj ponownie później.") from None


def podziel_zakres(od: date, do: date, max_dni: int) -> list[tuple[date, date]]:
    """Dzieli zakres [od, do] na kawałki po co najwyżej max_dni dni (włącznie)."""
    kawalki = []
    poczatek = od
    while poczatek <= do:
        koniec = min(poczatek + timedelta(days=max_dni - 1), do)
        kawalki.append((poczatek, koniec))
        poczatek = koniec + timedelta(days=1)
    return kawalki


def liczba_kawalkow(od: date, do: date, max_dni: int) -> int:
    return math.ceil(((do - od).days + 1) / max_dni)


def sufiks(od: date | None, do: date | None, ostatnie: int | None) -> str:
    """Końcówka ścieżki API dla jednego zapytania."""
    if ostatnie is not None:
        return f"/last/{ostatnie}"
    if od is None:
        return ""
    if do is None or do == od:
        return f"/{od.isoformat()}"
    return f"/{od.isoformat()}/{do.isoformat()}"


async def pobierz_wiele(client, sciezka: str, od, do, ostatnie, max_dni: int) -> list:
    """Pobiera dane, dzieląc zakres dat na kawałki; zwraca scaloną listę odpowiedzi.

    Kawałek bez danych (404) jest pomijany; BrakDanych tylko, gdy żaden nie miał danych.
    """
    if od is None or do is None or ostatnie is not None:
        return [await pobierz(client, sciezka + sufiks(od, do, ostatnie))]
    kawalki = podziel_zakres(od, do, max_dni)

    async def jeden(p, k):
        try:
            return await pobierz(client, sciezka + sufiks(p, k, None))
        except BrakDanych:
            return None

    wyniki = [w for w in await asyncio.gather(*(jeden(p, k) for p, k in kawalki)) if w is not None]
    if not wyniki:
        raise BrakDanych()
    return wyniki


def wybierz_rates(tabela: str, lista_kodow: list[str] | None, od: date | None, do: date | None) -> bool:
    """Czy pobierać przez /rates (po walucie) zamiast /tables – mniej zapytań do API."""
    if lista_kodow is None or tabela == "C":
        # Tabela C: tylko /tables zwraca datę notowania (tradingDate),
        # /rates/c/{kod} jej nie podaje – dlatego zawsze /tables.
        return False
    if len(lista_kodow) == 1:
        return True
    if od is not None and do != od:
        koszt_rates = len(lista_kodow) * liczba_kawalkow(od, do, LIMIT_DNI_RATES)
        koszt_tables = liczba_kawalkow(od, do, LIMIT_DNI_TABLES)
    else:
        koszt_rates, koszt_tables = len(lista_kodow), 1
    # Kilka walut: przy remisie tables – od razu widać, których kodów brak w tabeli.
    return koszt_rates < koszt_tables


# ---------- ujednolicenie danych ----------
# Starsze tabele A i C (do 2004-04-30) nie mają nazwy waluty – wtedy currency = None.


def z_tabel(odpowiedzi: list) -> list[dict]:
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
                    "currency": kurs.get("currency"),
                    "mid": kurs.get("mid"),
                    "bid": kurs.get("bid"),
                    "ask": kurs.get("ask"),
                })
    return wiersze


def z_rates(odpowiedzi: list) -> list[dict]:
    """Odpowiedzi z /rates/... (jedna waluta) → płaska lista notowań."""
    wiersze = []
    for odpowiedz in odpowiedzi:
        for kurs in odpowiedz["rates"]:
            wiersze.append({
                "no": kurs["no"],
                "effectiveDate": kurs["effectiveDate"],
                "tradingDate": kurs.get("tradingDate"),
                "code": odpowiedz["code"],
                "currency": odpowiedz.get("currency"),
                "mid": kurs.get("mid"),
                "bid": kurs.get("bid"),
                "ask": kurs.get("ask"),
            })
    return wiersze


def scal_powtorzenia(wiersze: list[dict]) -> tuple[list[dict], int]:
    """Sprowadza powtórzony kod waluty w jednej tabeli do jednego wiersza.

    Starsze tabele mają wpis na kraj, np. XOF 7 razy. O zgodności decydują tylko
    kursy: różne = BladNBP. Nazwa: pierwsza niepusta. Zwraca (wiersze, liczba usuniętych);
    listy wejściowej nie zmienia.
    """
    scalone: dict[tuple[str, str], dict] = {}
    for w in wiersze:
        pierwszy = scalone.setdefault((w["no"], w["code"]), dict(w))
        if any(pierwszy[pole] != w[pole] for pole in ("mid", "bid", "ask")):
            raise BladNBP(f"Tabela {w['no']} podaje dla waluty {w['code']} kilka różnych kursów.")
        pierwszy["currency"] = pierwszy["currency"] or w["currency"]
    return list(scalone.values()), len(wiersze) - len(scalone)
