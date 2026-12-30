"""Wspólne fixture'y testów: fałszywe API NBP (bez sieci).

Fałszywe pobierz odpowiada jak API NBP (struktura JSON, liczby jako Decimal),
generując deterministyczne dane, i zapisuje ścieżki wszystkich zapytań.
"""

import asyncio
import inspect
import re
from datetime import date, timedelta
from decimal import Decimal

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from nbp_mcp import klient

# Jedyne miejsce zależne od układu modułów: co podmieniamy i skąd bierzemy BrakDanych.
CEL_PODMIANY = (klient, "pobierz")
BrakDanych = klient.BrakDanych

# Dzień "dzisiejszy" fałszywego API – zapytania bez dat i /last/N liczą się od niego.
DZIS_API = date(2026, 12, 15)

WALUTY = {
    "a": {"USD": "dolar amerykański", "EUR": "euro", "CHF": "frank szwajcarski",
          "GBP": "funt szterling", "JPY": "jen (Japonia)"},
    "b": {"AFN": "afgani (Afganistan)", "MNT": "tugrik (Mongolia)", "VES": "boliwar soberano (Wenezuela)"},
    "c": {"USD": "dolar amerykański", "EUR": "euro", "CHF": "frank szwajcarski", "GBP": "funt szterling"},
}
# Waluty, które wypadły z tabeli A: (nazwa, pierwszy i ostatni dzień). RUB dawno, BGN kilka dni przed DZIS_API.
WYCOFANE = {
    "RUB": ("rubel rosyjski", date(2022, 1, 3), date(2022, 3, 8)),
    "BGN": ("lew (Bułgaria)", date(2026, 12, 7), date(2026, 12, 10)),
}
# Jak w prawdziwym API: tabele A i C do 2004-04-30 mają stary format (country i symbol
# zamiast currency), a do 2002-02-28 także powtórzony kod EUR (wpis na kraj, tylko w /tables).
STARY_FORMAT_DO = date(2004, 4, 30)
POWTORZENIA_EUR_DO = date(2002, 2, 28)
LIMITY = {"tables": 93, "rates": 367, "cenyzlota": 367}
LIMITY_OSTATNIE = {"rates": 255, "cenyzlota": 255}
LIMITY_OSTATNIE_TABLES = {"a": 67, "b": 14, "c": 67}

DATA = r"(\d{4}-\d{2}-\d{2})"


def _dni_publikacji(tabela: str | None, od: date, do: date) -> list[date]:
    """Dni robocze (pn–pt); tabela B tylko w środy. Złoto: tabela None."""
    dni = []
    d = od
    while d <= do:
        if d.weekday() < 5 and (tabela != "b" or d.weekday() == 2):
            dni.append(d)
        d += timedelta(days=1)
    return dni


def _ostatnie_dni(tabela: str | None, n: int, koniec: date = DZIS_API) -> list[date]:
    return _dni_publikacji(tabela, koniec - timedelta(days=400), koniec)[-n:]


def _numer(tabela: str, d: date) -> str:
    return f"{d.timetuple().tm_yday:03d}/{tabela.upper()}/NBP/{d.year}"


def _poprzedni_roboczy(d: date) -> date:
    d -= timedelta(days=1)
    # 2002-01-01 to święto: pierwsza tabela C ma datę notowania 2001-12-31.
    while d.weekday() >= 5 or d == date(2002, 1, 1):
        d -= timedelta(days=1)
    return d


def _wartosc(kod: str, d: date, przesuniecie: int = 0) -> Decimal:
    baza = sum(ord(z) for z in kod) % 50 + 1
    return Decimal(baza * 1000 + (d.toordinal() * 7 + przesuniecie) % 997).scaleb(-4)


def _kurs(tabela: str, kod: str, d: date) -> dict:
    if tabela == "c":
        return {"bid": _wartosc(kod, d), "ask": _wartosc(kod, d, 211)}
    return {"mid": _wartosc(kod, d)}


def _stary_format(tabela: str, d: date) -> bool:
    return tabela in ("a", "c") and d <= STARY_FORMAT_DO


def _kursy_tabeli(tabela: str, d: date) -> list[dict]:
    """Pole rates jednej tabeli z /tables."""
    if not _stary_format(tabela, d):
        waluty = dict(WALUTY[tabela])
        if tabela == "a":
            waluty |= {kod: nazwa for kod, (nazwa, od, do) in WYCOFANE.items() if od <= d <= do}
        return [{"currency": nazwa, "code": kod, **_kurs(tabela, kod, d)} for kod, nazwa in waluty.items()]
    kursy = []
    for kod in WALUTY[tabela]:
        kraje = ("RFN", "UGW") if kod == "EUR" and d <= POWTORZENIA_EUR_DO else (f"kraj {kod}",)
        kursy += [{"country": kraj, "symbol": "000", "code": kod, **_kurs(tabela, kod, d)} for kraj in kraje]
    return kursy


def _wybierz_dni(tabela: str | None, reszta: str, rodzaj: str, koniec: date = DZIS_API) -> list[date]:
    """Interpretuje końcówkę ścieżki: "", /{data}, /{od}/{do}, /last/{n}."""
    if reszta == "":
        return _ostatnie_dni(tabela, 1, koniec)
    if m := re.fullmatch(r"/last/(\d+)", reszta):
        n = int(m.group(1))
        limit = LIMITY_OSTATNIE_TABLES[tabela] if rodzaj == "tables" else LIMITY_OSTATNIE[rodzaj]
        assert n <= limit, f"/last/{n} przekracza limit {rodzaj} ({limit})"
        return _ostatnie_dni(tabela, n, koniec)
    if m := re.fullmatch(rf"/{DATA}", reszta):
        d = date.fromisoformat(m.group(1))
        return _dni_publikacji(tabela, d, d)
    if m := re.fullmatch(rf"/{DATA}/{DATA}", reszta):
        od, do = date.fromisoformat(m.group(1)), date.fromisoformat(m.group(2))
        dlugosc = (do - od).days + 1
        assert dlugosc <= LIMITY[rodzaj], f"zakres {dlugosc} dni przekracza limit {rodzaj}"
        return _dni_publikacji(tabela, od, do)
    raise AssertionError(f"nieznana końcówka ścieżki: {reszta!r}")


def odpowiedz_api(sciezka: str):
    """Odpowiedź fałszywego API NBP dla ścieżki względem /api."""
    if m := re.fullmatch(r"exchangerates/tables/([abc])(.*)", sciezka):
        t, reszta = m.groups()
        dni = _wybierz_dni(t, reszta, "tables")
        if not dni:
            raise BrakDanych()
        wynik = []
        for d in dni:
            tabela = {"table": t.upper(), "no": _numer(t, d), "effectiveDate": d.isoformat()}
            if t == "c":
                tabela["tradingDate"] = _poprzedni_roboczy(d).isoformat()
            tabela["rates"] = _kursy_tabeli(t, d)
            wynik.append(tabela)
        return wynik
    if m := re.fullmatch(r"exchangerates/rates/([abc])/([a-z]{3})(.*)", sciezka):
        t, kod, reszta = m.groups()
        kod = kod.upper()
        notowana = (WALUTY[t].get(kod), date.min, DZIS_API)
        nazwa, pierwszy, ostatni = WYCOFANE.get(kod, notowana) if t == "a" else notowana
        # Jak w NBP: bez dat i dla /last/N ostatnie notowania waluty, nawet sprzed lat.
        dni = [d for d in _wybierz_dni(t, reszta, "rates", ostatni) if pierwszy <= d <= ostatni]
        if nazwa is None or not dni:
            raise BrakDanych()
        # Jak w NBP: /rates/c nie podaje tradingDate, a o nazwie waluty dla całej
        # odpowiedzi decyduje format pierwszego dnia.
        opis = {"country": f"kraj {kod}", "symbol": "000"} if _stary_format(t, dni[0]) else {"currency": nazwa}
        return {
            "table": t.upper(),
            **opis,
            "code": kod,
            "rates": [{"no": _numer(t, d), "effectiveDate": d.isoformat(), **_kurs(t, kod, d)} for d in dni],
        }
    if m := re.fullmatch(r"cenyzlota(.*)", sciezka):
        dni = _wybierz_dni(None, m.group(1), "cenyzlota")
        if not dni:
            raise BrakDanych()
        return [{"data": d.isoformat(), "cena": _wartosc("XAU", d) * 100} for d in dni]
    raise AssertionError(f"nieznana ścieżka: {sciezka!r}")


# ---------- odbiór odpowiedzi narzędzi ----------


def wywolaj(narzedzie, *args, **kwargs) -> tuple[bool, str]:
    """Wywołuje narzędzie z server.py (zwykłe albo asynchroniczne). Zwraca (czy ToolError, tekst)."""
    try:
        wynik = narzedzie(*args, **kwargs)
        return False, asyncio.run(wynik) if inspect.iscoroutine(wynik) else wynik
    except ToolError as e:
        return True, str(e)


def tresc_bledu(narzedzie, *args, **kwargs) -> str:
    """Tekst błędu narzędzia. Ten sam tekst zwrócony jako zwykła odpowiedź nie przechodzi."""
    blad, tekst = wywolaj(narzedzie, *args, **kwargs)
    assert blad, f"zwykła odpowiedź zamiast ToolError: {tekst}"
    return tekst


class Zapytania(list):
    """Lista ścieżek zapytań z możliwością podmiany wybranych odpowiedzi."""

    def __init__(self):
        super().__init__()
        self._podmiany: list[list] = []

    def podmien(self, fragment: str, wynik, razy: int | None = None) -> None:
        """Dla ścieżek zawierających fragment: wyjątek jest zgłaszany, a funkcja(sciezka)
        – także asynchroniczna – daje odpowiedź. razy = ile zapytań podmienić (None = wszystkie)."""
        self._podmiany.append([fragment, wynik, razy])

    async def odpowiedz(self, sciezka: str):
        self.append(sciezka)
        for podmiana in self._podmiany:
            fragment, wynik, razy = podmiana
            if fragment in sciezka and razy != 0:
                if razy is not None:
                    podmiana[2] -= 1
                if isinstance(wynik, BaseException):
                    raise wynik
                odpowiedz = wynik(sciezka)
                return await odpowiedz if inspect.isawaitable(odpowiedz) else odpowiedz
        return odpowiedz_api(sciezka)


@pytest.fixture
def api(monkeypatch):
    """Podmienia pobierz na fałszywe API; zwraca listę ścieżek zapytań (zob. Zapytania.podmien)."""
    zapytania = Zapytania()

    async def falszywe_pobierz(client, sciezka):
        return await zapytania.odpowiedz(sciezka)

    monkeypatch.setattr(*CEL_PODMIANY, falszywe_pobierz)
    return zapytania
