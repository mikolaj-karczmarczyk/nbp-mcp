"""Testy przez klienta MCP w pamięci: opisy i adnotacje narzędzi oraz isError w odpowiedziach (bez sieci)."""

import asyncio

import pytest
from conftest import tresc_bledu
from mcp import Client

import server
from nbp_mcp.baza import polacz, utworz_baze
from nbp_mcp.klient import BladPrzejsciowy


@pytest.fixture
def baza(tmp_path, monkeypatch):
    """Baza z jedną ceną złota, podstawiona narzędziu zamiast data/nbp.db."""
    sciezka = tmp_path / "nbp.db"
    utworz_baze(sciezka)
    db = polacz(sciezka)
    with db:
        db.execute(
            "INSERT INTO meta_load (id, started_at, source, params, status) "
            "VALUES (1, '2026-12-15T12:00:00', 'test', '{}', 'ok')"
        )
        db.execute("INSERT INTO fact_gold_price VALUES ('2026-12-14', 512.34, 1)")
    db.close()
    monkeypatch.setattr(server, "DOMYSLNA_SCIEZKA", sciezka)


def narzedzia_mcp() -> dict[str, dict]:
    """Narzędzia widziane przez klienta MCP: nazwa → definicja z polami jak w protokole."""

    async def scenariusz():
        async with Client(server.mcp) as c:
            return await c.list_tools()

    wynik = asyncio.run(scenariusz()).model_dump(by_alias=True, exclude_none=True)
    return {n["name"]: n for n in wynik["tools"]}


def wywolaj_mcp(narzedzie: str, argumenty: dict) -> tuple[bool, str]:
    """Wynik narzędzia widziany przez klienta MCP: (isError, tekst)."""

    async def scenariusz():
        async with Client(server.mcp) as c:
            return await c.call_tool(narzedzie, argumenty)

    wynik = asyncio.run(scenariusz()).model_dump(by_alias=True)
    (tresc,) = wynik["content"]
    return wynik["isError"], tresc["text"]


def sprawdz_blad(narzedzie: str, argumenty: dict, poczatek: str) -> None:
    blad, tekst = wywolaj_mcp(narzedzie, argumenty)
    assert blad is True
    # Początek po angielsku dodaje SDK; polski komunikat jest zaraz za nim.
    assert tekst.startswith(f"Error executing tool {narzedzie}: {poczatek}")


def test_title_i_adnotacje():
    assert {nazwa: (n["title"], n["annotations"]) for nazwa, n in narzedzia_mcp().items()} == {
        "kursy_walut": ("Kursy walut NBP", {"readOnlyHint": True, "openWorldHint": True}),
        "cena_zlota": ("Cena złota NBP", {"readOnlyHint": True, "openWorldHint": True}),
        "query_sql": ("Analizy SQL kursów i złota", {"readOnlyHint": True, "openWorldHint": False}),
    }


def test_opisy_ponizej_limitu_claude_code():
    """Dłuższy opis Claude Code ucina, gdy ładuje narzędzie od razu."""
    dlugosci = {nazwa: len(n["description"]) for nazwa, n in narzedzia_mcp().items()}
    assert {nazwa: n for nazwa, n in dlugosci.items() if n >= 4096} == {}


@pytest.mark.parametrize(
    ("narzedzie", "argumenty", "poczatek"),
    [
        ("kursy_walut", {"tabela": "D"}, "Tabela musi być jedną z: A, B, C"),
        ("kursy_walut", {"tabela": "B", "ostatnie": 15}, "Dla kilku walut albo całej tabeli B ostatnie może wynosić najwyżej 14"),
        ("cena_zlota", {"data_od": "2012-12-31"}, "data_od 2012-12-31 jest zbyt wczesna"),
    ],
)
def test_zly_parametr_to_blad(api, narzedzie, argumenty, poczatek):
    sprawdz_blad(narzedzie, argumenty, poczatek)
    assert api == []


@pytest.mark.parametrize("narzedzie", ["kursy_walut", "cena_zlota"])
def test_awaria_api_to_blad(api, narzedzie):
    api.podmien("", BladPrzejsciowy("Błąd API NBP (kod HTTP 503)."))
    sprawdz_blad(narzedzie, {}, "Błąd API NBP (kod HTTP 503).")


def test_brak_bazy_to_blad(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DOMYSLNA_SCIEZKA", tmp_path / "nie_ma.db")
    sprawdz_blad("query_sql", {"sql": "SELECT 1"}, "Brak bazy ")


def test_odrzucony_sql_to_blad(baza):
    sprawdz_blad("query_sql", {"sql": "DELETE FROM fact_gold_price"}, "Zapytanie odrzucone: dozwolony jest tylko odczyt")


@pytest.mark.parametrize(
    ("narzedzie", "argumenty", "fragment"),
    [
        ("kursy_walut", {"kody": ["USD"]}, "USD dolar amerykański: 3.7340"),
        ("cena_zlota", {"data_od": "2025-03-13"}, "z dnia 2025-03-13"),
        # NBP nic nie opublikował w sobotę: to odpowiedź, a nie błąd.
        ("kursy_walut", {"kody": ["USD"], "data_od": "2025-03-15"}, "Brak notowań kursu USD w tabeli A z dnia 2025-03-15."),
        ("kursy_walut", {"data_od": "2025-03-15"}, "Brak notowań tabeli A z dnia 2025-03-15."),
        ("cena_zlota", {"data_od": "2025-03-15"}, "Brak notowań ceny złota z dnia 2025-03-15."),
        ("kursy_walut", {"kody": ["XYZ"]}, "Waluty XYZ nie ma w tabeli A"),
        ("query_sql", {"sql": "SELECT price FROM v_gold_price"}, "price\n512.34"),
    ],
)
def test_poprawna_odpowiedz_bez_bledu(api, baza, narzedzie, argumenty, fragment):
    blad, tekst = wywolaj_mcp(narzedzie, argumenty)
    assert blad is False
    assert fragment in tekst


def test_tresc_bledu_odrzuca_zwykla_odpowiedz():
    """Wspólna funkcja testów nie może uznać zwykłego tekstu za błąd."""
    with pytest.raises(AssertionError, match="zwykła odpowiedź zamiast ToolError: Brak bazy"):
        tresc_bledu(lambda: "Brak bazy")
