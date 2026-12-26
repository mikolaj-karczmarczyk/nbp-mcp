"""Zapytania SQL z README.md działają przez query_sql na próbce prawdziwych wierszy NBP (baza w tmp_path)."""

import re
from pathlib import Path

import pytest

import server
from nbp_mcp.baza import polacz, utworz_baze

README = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
ZAPYTANIA = re.findall(r"^```sql\n(.*?)^```", README, re.DOTALL | re.MULTILINE)

# Źródło: nbp.pl. Aktualizacja danych na dzień 23.12.2026.
# Prawdziwe kursy średnie z tabeli A i ceny złota. Próbka jest wycinkiem: między grupami dni brakuje tabel.
KURSY = [
    ("250/A/NBP/2025", "2025-12-30", {"BRL": 0.6451, "EUR": 4.2293, "USD": 3.5936}),
    ("251/A/NBP/2025", "2025-12-31", {"BRL": 0.6575, "EUR": 4.2267, "USD": 3.6016}),
    ("001/A/NBP/2026", "2026-01-02", {"BRL": 0.6565, "EUR": 4.2156, "USD": 3.5963}),
    ("246/A/NBP/2026", "2026-12-18", {"USD": 4.1458}),
    ("247/A/NBP/2026", "2026-12-21", {"USD": 4.142}),
    ("248/A/NBP/2026", "2026-12-22", {"USD": 4.1351}),
]
ZLOTO = [("2026-12-21", 486.88), ("2026-12-22", 485.98)]

# W kolejności z README: roczne kursy euro, ostatnie ceny złota, największe zmiany kursów.
OCZEKIWANE = [
    [
        "rok | notowania | sredni_kurs | minimum | maksimum",
        "2025 | 2 | 4.228 | 4.2267 | 4.2293",
        "2026 | 1 | 4.2156 | 4.2156 | 4.2156",
    ],
    [
        "effective_date | price | usd_effective_date | usd_mid | price_usd",
        "2026-12-22 | 485.98 | 2026-12-21 | 4.142 | 117.33",
        "2026-12-21 | 486.88 | 2026-12-18 | 4.1458 | 117.44",
    ],
    [
        "effective_date | currency_code | prev_mid | mid | zmiana_proc",
        "2026-12-18 | USD | 3.5963 | 4.1458 | 15.28",  # skok tylko w próbce: brak tabel między styczniem a grudniem
        "2026-01-02 | EUR | 4.2267 | 4.2156 | -0.26",
        "2026-12-22 | USD | 4.142 | 4.1351 | -0.17",
        "2026-01-02 | BRL | 0.6575 | 0.6565 | -0.15",
        "2026-01-02 | USD | 3.6016 | 3.5963 | -0.15",
        "2026-12-21 | USD | 4.1458 | 4.142 | -0.09",
    ],
]
ZAKRES = r"\d{4}-\d\d-\d\d – \d{4}-\d\d-\d\d"


@pytest.fixture
def baza(tmp_path, monkeypatch):
    """Baza z próbką, podstawiona narzędziu query_sql zamiast data/nbp.db."""
    sciezka = tmp_path / "nbp.db"
    utworz_baze(sciezka)
    db = polacz(sciezka)
    with db:
        db.execute(
            "INSERT INTO meta_load (id, started_at, source, params, status) "
            "VALUES (1, '2026-12-26T12:00:00', 'test', '{}', 'ok')"
        )
        db.executemany("INSERT INTO dim_currency (code, name) VALUES (?, ?)", [(k, k) for k in ("BRL", "EUR", "USD")])
        for id_tabeli, (numer, dzien, kursy) in enumerate(KURSY, 1):
            db.execute(
                "INSERT INTO dim_nbp_table (id, table_type, table_no, effective_date, load_id) VALUES (?, 'A', ?, ?, 1)",
                (id_tabeli, numer, dzien),
            )
            db.executemany(
                "INSERT INTO fact_mid_rate VALUES (?, ?, ?)", [(id_tabeli, kod, mid) for kod, mid in kursy.items()]
            )
        db.executemany("INSERT INTO fact_gold_price VALUES (?, ?, 1)", ZLOTO)
    db.close()
    monkeypatch.setattr(server, "DOMYSLNA_SCIEZKA", sciezka)


def test_readme_ma_trzy_zapytania():
    assert len(ZAPYTANIA) == len(OCZEKIWANE)


def test_przykladowe_wyniki_maja_obecny_naglowek():
    naglowki = re.findall(r"^```text\n(.*)$", README, re.MULTILINE)
    assert len(naglowki) == 2
    for naglowek in naglowki:
        assert re.fullmatch(
            rf"Dane w bazie: A {ZAKRES}, B {ZAKRES}, C {ZAKRES} \(notowania {ZAKRES}\), złoto {ZAKRES}\.", naglowek
        )


@pytest.mark.parametrize("numer", range(len(OCZEKIWANE)))
def test_zapytanie_z_readme(baza, numer):
    odpowiedz = server.query_sql(ZAPYTANIA[numer])
    assert odpowiedz.startswith("Dane w bazie:"), odpowiedz
    assert odpowiedz.split("\n\n", 1)[1].split("\n") == OCZEKIWANE[numer]
