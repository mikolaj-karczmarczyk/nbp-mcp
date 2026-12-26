"""Zapytania SQL tylko do odczytu dla narzędzia query_sql: strażnik, limity i opisy błędów.

Zapis blokują dwie niezależne warstwy: połączenie mode=ro i strażnik (authorizer SQLite).
Samo mode=ro nie wystarcza: ATTACH i VACUUM INTO tworzą wtedy nowe pliki na dysku.
"""

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from nbp_mcp.baza import polacz
from nbp_mcp.ciaglosc import ostrzezenie_o_lukach
from nbp_mcp.formatowanie import wiersz_sql

LIMIT_SEKUND = 3.0  # krócej niż 5 s, które loader czeka na zapis zablokowany przez odczyt
# Co ile kroków SQLite sprawdza czas. Rzadziej = większe opóźnienie; częściej = równoległe zapytania
# czekają na siebie, bo czas mierzy Python (przy 100 osiem zwykłych analiz naraz przekraczało limit).
KROKI_MIEDZY_POMIARAMI = 1000
LIMIT_WIERSZY = 500
LIMIT_ZNAKOW = 20_000  # nagłówek i wiersze razem
LIMIT_ZNAKOW_SQL = 10_000
# SQLite sprawdza czas tylko między krokami, nigdy w trakcie funkcji ani długiego wyrażenia.
# Limit czasu działa więc tylko razem z limitami wielkości danych: bez nich setki wywołań
# instr albo LIKE w jednym wierszu trwają minuty.
LIMIT_BAJTOW_WARTOSCI = 10_000
LIMIT_WZORCA_LIKE = 50
LIMIT_KOLUMN = 100
LIMIT_BAJTOW_PAMIECI = 256 * 1024 * 1024  # pamięć SQLite w całym procesie

UTWORZ = "uv run python -m nbp_mcp.baza"
ZALADUJ = "uv run python -m nbp_mcp.ladowanie --od 2002-01-02"

DOZWOLONE = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
# Lista dozwolonych, a nie zakazanych: SQLite ma ok. 190 funkcji, a część (np. median, trim, jsonb_patch)
# działa tak długo w jednym kroku, że omija limit czasu. Nową funkcję dopisz dopiero po zmierzeniu czasu.
DOZWOLONE_FUNKCJE = {
    # agregaty i okna
    "count", "sum", "total", "avg", "min", "max", "group_concat", "string_agg",
    "row_number", "rank", "dense_rank", "percent_rank", "cume_dist",
    "ntile", "lag", "lead", "first_value", "last_value", "nth_value",
    # liczby
    "abs", "round", "sign", "floor", "ceil", "ceiling", "trunc", "mod", "pow", "power",
    "sqrt", "exp", "ln", "log", "log2", "log10", "random",
    # daty
    "date", "time", "datetime", "julianday", "unixepoch", "strftime",
    "timediff", "current_date", "current_time", "current_timestamp",
    # teksty (like i glob to także operatory LIKE i GLOB)
    "substr", "substring", "replace", "instr", "length", "lower", "upper",
    "char", "unicode", "printf", "format", "concat", "concat_ws", "like", "glob",
    # pozostałe
    "coalesce", "ifnull", "nullif", "iif", "if", "typeof",
}


class BladZapytania(Exception):
    """Zapytania nie da się wykonać; treść jest gotową odpowiedzią dla modelu."""


@dataclass(frozen=True)
class WynikSQL:
    stan: dict[str, tuple[str, str] | None]  # pierwsza i ostatnia data źródeł A, B, C i złoto oraz notowania C
    luki: str | None  # ostrzeżenie o brakach w środku danych
    naglowek: str
    wiersze: list[str]  # sformatowane, w granicach limitów
    limit: str | None  # limit, na którym wynik ucięto; None = wynik pełny


def wykonaj(sql: str, sciezka: str | Path) -> WynikSQL:
    """Wykonuje jedno zapytanie odczytujące na bazie `sciezka`; każdy błąd to BladZapytania."""
    if len(sql) > LIMIT_ZNAKOW_SQL:
        raise BladZapytania(f"Zapytanie ma {len(sql)} znaków, a limit to {LIMIT_ZNAKOW_SQL}. Skróć je.")
    if not Path(sciezka).exists():
        raise BladZapytania(f"Brak bazy {sciezka}. Utwórz ją: {UTWORZ}, a potem załaduj dane: {ZALADUJ}")
    db = None
    try:
        try:
            db = polacz(sciezka, tylko_odczyt=True)
            stan, luki, widoki = _stan_danych(db), ostrzezenie_o_lukach(db), _kolumny_widokow(db)
        except sqlite3.Error as e:
            raise BladZapytania(_opisz_blad_bazy(e, sciezka)) from e
        if not any(stan.values()):
            raise BladZapytania(f"Baza {sciezka} nie zawiera danych. Załaduj je: {ZALADUJ}")
        try:
            _zabezpiecz(db)
            return WynikSQL(stan, luki, *_pobierz(db, sql))
        except (sqlite3.Error, UnicodeError) as e:
            raise BladZapytania(_opisz_blad(e, widoki)) from e
    except MemoryError as e:
        # Tak moduł sqlite3 zgłasza przekroczenie LIMIT_BAJTOW_PAMIECI. Limit jest wspólny dla procesu,
        # więc błąd może trafić na każdym etapie, także do zapytania działającego obok kosztownego.
        raise BladZapytania(
            "Zabrakło pamięci na zapytanie. Uprość je, zawęź dane albo spróbuj ponownie za chwilę."
        ) from e
    finally:
        if db is not None:
            db.close()


# ---------- zabezpieczenia ----------


def _straznik(operacja: int, _arg1, arg2, _baza, _zrodlo) -> int:
    """Authorizer SQLite: przepuszcza wyłącznie operacje potrzebne do odczytu."""
    if operacja not in DOZWOLONE:
        return sqlite3.SQLITE_DENY
    if operacja == sqlite3.SQLITE_FUNCTION and arg2.lower() not in DOZWOLONE_FUNKCJE:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _zabezpiecz(db: sqlite3.Connection) -> None:
    """Włącza strażnika i limity. Czas liczy się od tego wywołania."""
    db.execute(f"PRAGMA hard_heap_limit = {LIMIT_BAJTOW_PAMIECI}")
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, LIMIT_BAJTOW_WARTOSCI)
    db.setlimit(sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH, LIMIT_WZORCA_LIKE)
    db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, LIMIT_KOLUMN)
    # Bez tego nieznana kolumna w cudzysłowie po cichu staje się tekstem i fałszuje wynik.
    db.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
    db.text_factory = lambda bajty: bajty.decode("utf-8", "replace")
    db.set_authorizer(_straznik)
    koniec = time.monotonic() + LIMIT_SEKUND
    db.set_progress_handler(lambda: time.monotonic() > koniec, KROKI_MIEDZY_POMIARAMI)


# ---------- odczyt ----------


def _stan_danych(db: sqlite3.Connection) -> dict[str, tuple[str, str] | None]:
    """Pierwszy i ostatni dzień danych. Z faktów i nagłówków, nie z dim_date (kalendarz sięga 2035 r.)."""
    stan = {}
    for tabela in ("A", "B", "C"):
        stan[tabela] = db.execute(
            "SELECT min(effective_date), max(effective_date) FROM dim_nbp_table WHERE table_type = ?", (tabela,)
        ).fetchone()
    stan["notowania C"] = db.execute("SELECT min(trading_date), max(trading_date) FROM dim_nbp_table").fetchone()
    stan["złoto"] = db.execute("SELECT min(date), max(date) FROM fact_gold_price").fetchone()
    return {zrodlo: zakres if zakres[0] else None for zrodlo, zakres in stan.items()}


def _kolumny_widokow(db: sqlite3.Connection) -> dict[str, list[str]]:
    nazwy = [n for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'view' ORDER BY rowid")]
    return {n: [opis[0] for opis in db.execute(f'SELECT * FROM "{n}" LIMIT 0').description] for n in nazwy}


def _pobierz(db: sqlite3.Connection, sql: str) -> tuple[str, list[str], str | None]:
    """Zwraca (nagłówek, wiersze, limit ucięcia). Wiersze formatuje od razu, żeby nie trzymać dużych wartości."""
    kursor = db.execute(sql)
    if kursor.description is None:
        raise BladZapytania("Puste zapytanie. Podaj jedno zapytanie SELECT.")
    naglowek = wiersz_sql([opis[0] for opis in kursor.description])
    znaki = len(naglowek)
    za_szeroki = f"Nagłówek i pierwszy wiersz przekraczają limit {LIMIT_ZNAKOW} znaków. Wybierz mniej kolumn."
    if znaki > LIMIT_ZNAKOW:
        raise BladZapytania(za_szeroki)
    wiersze: list[str] = []
    for wartosci in kursor:
        if len(wiersze) == LIMIT_WIERSZY:
            return naglowek, wiersze, f"{LIMIT_WIERSZY} wierszy"
        wiersz = wiersz_sql(wartosci)
        znaki += len(wiersz) + 1
        if znaki > LIMIT_ZNAKOW:
            if not wiersze:
                raise BladZapytania(za_szeroki)
            return naglowek, wiersze, f"{LIMIT_ZNAKOW} znaków"
        wiersze.append(wiersz)
    return naglowek, wiersze, None


# ---------- opisy błędów ----------


def _kod(e: Exception) -> int | None:
    """Podstawowy kod błędu SQLite (bez rozszerzenia); None, gdy błąd zgłosił sam moduł sqlite3."""
    kod = getattr(e, "sqlite_errorcode", None)
    return None if kod is None else kod & 0xFF


def _opisz_blad_bazy(e: sqlite3.Error, sciezka: str | Path) -> str:
    """Błąd przed wykonaniem zapytania: problem z plikiem bazy, a nie z SQL."""
    if _kod(e) == sqlite3.SQLITE_BUSY:
        return "Baza jest zajęta zapisem (trwa ładowanie danych). Spróbuj ponownie za chwilę."
    if "no such table" in str(e):
        return f"Baza {sciezka} nie ma schematu. Utwórz go: {UTWORZ}, a potem załaduj dane: {ZALADUJ}"
    return f"Nie można odczytać bazy {sciezka}: {e}. Jeśli ładowanie zostało nagle przerwane, uruchom: {UTWORZ}"


def _opisz_blad(e: Exception, widoki: dict[str, list[str]]) -> str:
    """Komunikat SQLite ze wskazówką, jak poprawić zapytanie."""
    kod, tekst = _kod(e), str(e)
    kolumny = "Widoki: " + ", ".join(f"{nazwa}({', '.join(k)})" for nazwa, k in widoki.items())
    if kod == sqlite3.SQLITE_INTERRUPT:
        return (
            f"Zapytanie przerwane po {LIMIT_SEKUND:g} s. Zawęź daty lub waluty, sprawdź warunki złączeń, "
            "a zamiast podzapytania liczonego dla każdego wiersza użyj GROUP BY albo funkcji okna."
        )
    if "not authorized to use function" in tekst:
        return (
            f"Funkcja {tekst.rsplit(' ', 1)[-1]} jest niedostępna. Medianę i percentyle policz przez row_number() "
            f"i count(*) OVER. Dozwolone funkcje: {', '.join(sorted(DOZWOLONE_FUNKCJE))}."
        )
    if kod == sqlite3.SQLITE_AUTH:
        return (
            "Zapytanie odrzucone: dozwolony jest tylko odczyt, czyli jedno zapytanie SELECT (także WITH). "
            f"Zapis, PRAGMA, ATTACH, VACUUM i rozszerzenia są zablokowane.\n{kolumny}"
        )
    if kod == sqlite3.SQLITE_BUSY:
        return "Baza jest zajęta zapisem (trwa ładowanie danych). Spróbuj ponownie za chwilę."
    if kod == sqlite3.SQLITE_TOOBIG:
        return f"Wartość w zapytaniu przekracza limit {LIMIT_BAJTOW_WARTOSCI} bajtów. Zwróć dane w wierszach, zamiast sklejać je w jedną."
    if "one statement at a time" in tekst:
        return "Podaj jedno zapytanie na wywołanie, bez kolejnych poleceń po średniku."
    if "number of bindings" in tekst:
        return "Parametry (?, :nazwa) nie są obsługiwane. Wpisz wartości wprost w zapytaniu."
    opis = f"Błąd SQL: {tekst}"
    if "no such table: v_" in tekst.lower():
        opis += f"\nJeśli ten widok jest w opisie narzędzia, baza ma stary schemat. Odśwież widoki: {UTWORZ}"
    if "no such column" in tekst:
        opis += f"\nJeśli ta kolumna jest w opisie narzędzia, baza może mieć stare widoki. Odśwież je: {UTWORZ}"
    if "no such table" in tekst or "no such column" in tekst:
        opis += f"\n{kolumny}"
    return opis
