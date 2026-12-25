"""Walidacja parametrów narzędzi MCP (tabela, daty, okres, kody walut)."""

import re
from datetime import date

from nbp_mcp.klient import LIMIT_OSTATNIE, NAJWCZESNIEJSZA_DATA, TABELE, BladNBP


def waliduj_tabele(tabela: str) -> str:
    """Litera tabeli (A, B, C) bez spacji i wielką literą."""
    if not isinstance(tabela, str) or tabela.strip().upper() not in TABELE:
        raise BladNBP(f"Tabela musi być jedną z: A, B, C (podano: {tabela!r}).")
    return tabela.strip().upper()


def parsuj_date(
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


def waliduj_okres(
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
    if ostatnie is not None and (
        isinstance(ostatnie, bool) or not isinstance(ostatnie, int) or not 1 <= ostatnie <= LIMIT_OSTATNIE
    ):
        raise BladNBP(f"ostatnie musi być liczbą całkowitą od 1 do {LIMIT_OSTATNIE} (podano: {ostatnie!r}).")
    if data_do is not None and data_od is None:
        raise BladNBP("Podano data_do bez data_od – dla zakresu podaj obie daty, dla jednego dnia samą data_od.")
    od = parsuj_date(data_od, "data_od", najwczesniejsza, co, czego) if data_od is not None else None
    do = parsuj_date(data_do, "data_do", najwczesniejsza, co, czego) if data_do is not None else None
    if od and do and od > do:
        raise BladNBP(f"data_od ({od}) nie może być późniejsza niż data_do ({do}).")
    if od and do is None:
        do = od
    return od, do


def waliduj_kody(kody: list[str] | str | None) -> list[str] | None:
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
