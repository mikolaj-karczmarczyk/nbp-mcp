"""Baza SQLite: połączenia i tworzenie schematu.

Uruchomienie `uv run python -m nbp_mcp.baza` tworzy data/nbp.db, a w istniejącej
bazie dodaje brakujące tabele i odświeża widoki (danych nie zmienia).
"""

import sqlite3
from datetime import date, timedelta
from importlib.resources import files
from pathlib import Path

DOMYSLNA_SCIEZKA = Path(__file__).resolve().parents[2] / "data" / "nbp.db"

# Rok zapasu przed historią kursów (od 2002-01-02): pierwsza tabela C ma datę
# notowania 2001-12-31, która też musi istnieć w dim_date.
PIERWSZY_DZIEN = date(2001, 1, 1)
OSTATNI_DZIEN = date(2035, 12, 31)


def polacz(sciezka: str | Path, tylko_odczyt: bool = False) -> sqlite3.Connection:
    """Otwiera połączenie z włączonymi kluczami obcymi.

    Tryb tylko do odczytu działa przez URI mode=ro: nie tworzy pliku, gdy go
    nie ma, i odrzuca każdy zapis.
    """
    if tylko_odczyt:
        uri = Path(sciezka).resolve().as_uri() + "?mode=ro"
        polaczenie = sqlite3.connect(uri, uri=True)
    else:
        polaczenie = sqlite3.connect(sciezka)
    polaczenie.execute("PRAGMA foreign_keys = ON")
    return polaczenie


def _dni():
    """Wiersze dim_date: (date, year, quarter, month, day_of_week, is_weekend)."""
    dzien = PIERWSZY_DZIEN
    while dzien <= OSTATNI_DZIEN:
        dzien_tygodnia = dzien.isoweekday()  # 1 = poniedziałek, 7 = niedziela
        yield (
            dzien.isoformat(),
            dzien.year,
            (dzien.month - 1) // 3 + 1,
            dzien.month,
            dzien_tygodnia,
            int(dzien_tygodnia >= 6),
        )
        dzien += timedelta(days=1)


def utworz_baze(sciezka: str | Path) -> None:
    """Tworzy katalog i schemat, odświeża widoki i wypełnia dim_date. Wywołanie jest idempotentne."""
    sciezka = Path(sciezka)
    sciezka.parent.mkdir(parents=True, exist_ok=True)
    schemat = files("nbp_mcp").joinpath("schemat.sql").read_text(encoding="utf-8")
    polaczenie = polacz(sciezka)
    try:
        polaczenie.executescript(schemat)
        with polaczenie:
            polaczenie.executemany(
                "INSERT INTO dim_date (date, year, quarter, month, day_of_week, is_weekend) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (date) DO NOTHING",
                _dni(),
            )
    finally:
        polaczenie.close()


def main() -> None:
    utworz_baze(DOMYSLNA_SCIEZKA)
    polaczenie = polacz(DOMYSLNA_SCIEZKA, tylko_odczyt=True)
    try:
        (liczba_dni,) = polaczenie.execute("SELECT count(*) FROM dim_date").fetchone()
    finally:
        polaczenie.close()
    print(f"Baza gotowa: {DOMYSLNA_SCIEZKA} (dim_date: {liczba_dni} dni)")


if __name__ == "__main__":
    main()
