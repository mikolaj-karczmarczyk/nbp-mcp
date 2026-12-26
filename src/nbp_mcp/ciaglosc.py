"""Luki w środku danych: wspólne sprawdzenie dla query_sql i podsumowania loadera."""

import sqlite3

# Najdłuższy dopuszczalny odstęp w dniach między kolejnymi datami: dla złota zawsze, dla tabel na przełomie roku
# (tam sam numer 1 nie pokazuje, że brakuje końcówki poprzedniego roku). W całej historii najdłuższe odstępy to:
# złoto 6 dni, A i C na przełomie roku 4 dni, B na przełomie roku 14 dni. Braku kilku ostatnich tabel roku
# (w B jednej) ta reguła nie wykryje, bo odstęp mieści się wtedy w limicie.
MAKS_ODSTEP_DNI = {"A": 7, "B": 14, "C": 7, "złoto": 7}
MAKS_LUK = 3  # ile luk jednego źródła wypisać

# Numery tabel jednego typu są w roku kolejne i zaczynają się od 1 (np. '051/B/NBP/2026' → 51).
_LUKI_W_TABELACH = """
SELECT poprzednia, effective_date FROM (
  SELECT effective_date, CAST(table_no AS INTEGER) AS numer,
         lag(effective_date) OVER w AS poprzednia, lag(CAST(table_no AS INTEGER)) OVER w AS poprzedni_numer
  FROM dim_nbp_table WHERE table_type = ? WINDOW w AS (ORDER BY effective_date))
WHERE poprzednia IS NOT NULL  -- dane mogą zaczynać się w środku roku
  AND NOT CASE WHEN substr(effective_date, 1, 4) = substr(poprzednia, 1, 4) THEN numer = poprzedni_numer + 1
               ELSE numer = 1 AND julianday(effective_date) - julianday(poprzednia) <= ? END
"""
# Ceny złota nie mają numerów. Pojedynczy brak (2018-11-12, nie ma go też w API) mieści się w odstępie.
_LUKI_W_ZLOCIE = """
SELECT poprzednia, date FROM (SELECT date, lag(date) OVER (ORDER BY date) AS poprzednia FROM fact_gold_price)
WHERE julianday(date) - julianday(poprzednia) > ?
"""


def znajdz_luki(db: sqlite3.Connection) -> dict[str, list[tuple[str, str]]]:
    """Źródło → luki jako (ostatnia data przed, pierwsza data po); tylko źródła z lukami."""
    luki = {t: db.execute(_LUKI_W_TABELACH, (t, MAKS_ODSTEP_DNI[t])).fetchall() for t in ("A", "B", "C")}
    luki["złoto"] = db.execute(_LUKI_W_ZLOCIE, (MAKS_ODSTEP_DNI["złoto"],)).fetchall()
    return {zrodlo: lista for zrodlo, lista in luki.items() if lista}


def ostrzezenie_o_lukach(db: sqlite3.Connection) -> str | None:
    """Gotowy tekst: źródła, okresy i polecenie naprawcze; None, gdy dane są ciągłe."""
    luki = znajdz_luki(db)
    if not luki:
        return None
    opisy = []
    for zrodlo, lista in luki.items():
        okresy = ", ".join(f"między {po} a {przed}" for po, przed in lista[:MAKS_LUK])
        if len(lista) > MAKS_LUK:
            okresy += f" i dalsze ({len(lista) - MAKS_LUK})"
        opisy.append(f"{zrodlo if zrodlo == 'złoto' else f'tabela {zrodlo}'} {okresy}")
    # Od początku najstarszego źródła, a nie od luki: po przerwanym ładowaniu inne źródła mogą zaczynać się za późno.
    (od,) = db.execute(
        "SELECT min(d) FROM (SELECT min(effective_date) AS d FROM dim_nbp_table UNION ALL SELECT min(date) FROM fact_gold_price)"
    ).fetchone()
    return (
        f"UWAGA: w środku danych brakuje tabel lub cen: {'; '.join(opisy)}. "
        "Wyniki z tych okresów i porównania przez lukę (także prev_mid i price_usd) mogą być błędne. "
        f"Uzupełnij dane: uv run python -m nbp_mcp.ladowanie --od {od}"
    )
