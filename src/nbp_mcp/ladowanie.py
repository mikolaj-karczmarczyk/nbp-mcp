"""Loader CLI: idempotentne ładowanie kursów walut i cen złota z API NBP do data/nbp.db.

Uruchomienie:
    uv run python -m nbp_mcp.ladowanie [--od RRRR-MM-DD] [--do RRRR-MM-DD] [--zrodla A,B,C,zloto]

Bez --od tryb przyrostowy: każde źródło od dnia po ostatniej dacie w bazie.
Fragment zakresu dat = jedno zapytanie = jedna transakcja, wszystko po kolei.
Kod wyjścia: 0 – ok, 1 – błąd, 2 – zła składnia argumentów, 130 – Ctrl+C.
"""

import argparse
import asyncio
import json
import sqlite3
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx2

from nbp_mcp import klient
from nbp_mcp.baza import DOMYSLNA_SCIEZKA, polacz
from nbp_mcp.ciaglosc import ostrzezenie_o_lukach
from nbp_mcp.klient import BladNBP, BladPrzejsciowy, BrakDanych

ZLOTO = "zloto"
ZRODLA = (*klient.TABELE, ZLOTO)  # także kolejność ładowania

PAUZA_S = 0.3  # przed każdym zapytaniem
ODSTEPY_PONOWIEN_S = (1, 2, 4)
# Dłuższy zakres bez danych jest podejrzany (tabela B wychodziła dawniej co około dwa tygodnie).
MAKS_DNI_BEZ_DANYCH = 14
MAKS_NIEUDANYCH = 5  # ile wcześniejszych nieudanych przebiegów wypisać

# Waluty zastąpione przez euro.
NASTEPCZYNIE = dict.fromkeys(
    (
        "ATS", "BEF", "ESP", "FIM", "FRF", "GRD", "IEP", "ITL", "LUF", "NLG", "PTE",
        "SIT", "CYP", "MTL", "SKK", "EEK", "LVL", "LTL", "HRK", "BGN",
    ),
    "EUR",
)

# Tabela faktów i jej kolumny z kursami. Schemat nie pilnuje, że fakty mid należą
# do tabel A/B, a bid/ask do C – pilnuje tego ten słownik.
FAKTY_KURSOW = {
    "A": ("fact_mid_rate", ("mid",)),
    "B": ("fact_mid_rate", ("mid",)),
    "C": ("fact_bid_ask_rate", ("bid", "ask")),
}


@dataclass
class Plan:
    """Zakres dat do załadowania dla jednego źródła."""

    zrodlo: str
    od: date
    do: date

    @property
    def aktualne(self) -> bool:
        return self.od > self.do


@dataclass
class Wynik:
    """Liczniki jednego fragmentu albo całego źródła."""

    wstawione: int = 0
    pominiete: int = 0
    powtorzenia: int = 0
    zerowe: int = 0  # niezapisane kursy średnie równe 0 (poza wstawionymi i pominiętymi)
    ostrzezenia: list[str] = field(default_factory=list)

    def dodaj(self, inny: "Wynik") -> None:
        self.wstawione += inny.wstawione
        self.pominiete += inny.pominiete
        self.powtorzenia += inny.powtorzenia
        self.zerowe += inny.zerowe
        self.ostrzezenia += inny.ostrzezenia


# ---------- argumenty i plan ----------


def _data(tekst: str) -> date:
    try:
        d = date.fromisoformat(tekst)
    except ValueError:
        d = None
    if d is None or d.isoformat() != tekst:  # fromisoformat przyjmuje też np. 20260313
        raise argparse.ArgumentTypeError(f"{tekst!r} nie jest poprawną datą w formacie RRRR-MM-DD")
    return d


def _lista_zrodel(tekst: str) -> list[str]:
    podane = {z.strip().lower() for z in tekst.split(",")}
    if nieznane := podane - {z.lower() for z in ZRODLA}:
        raise argparse.ArgumentTypeError(
            f"nieznane źródło: {', '.join(repr(z) for z in sorted(nieznane))} (dostępne: {','.join(ZRODLA)})"
        )
    return [z for z in ZRODLA if z.lower() in podane]


def _parsuj_argumenty(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m nbp_mcp.ladowanie",
        description="Ładuje kursy walut i ceny złota z API NBP do bazy SQLite.",
        allow_abbrev=False,
    )
    parser.add_argument("--od", type=_data, metavar="RRRR-MM-DD",
                        help="początek zakresu; bez --od każde źródło od dnia po ostatniej dacie w bazie")
    parser.add_argument("--do", type=_data, metavar="RRRR-MM-DD", help="koniec zakresu (domyślnie dziś)")
    parser.add_argument("--zrodla", type=_lista_zrodel, default=list(ZRODLA), metavar=",".join(ZRODLA),
                        help="źródła oddzielone przecinkami (domyślnie wszystkie)")
    return parser.parse_args(argv)


def _polecenie(opcje: argparse.Namespace) -> str:
    """Polecenie powtarzające ten sam przebieg."""
    czesci = ["uv run python -m nbp_mcp.ladowanie", f"--zrodla {','.join(opcje.zrodla)}"]
    if opcje.od:
        czesci.append(f"--od {opcje.od}")
    if opcje.do:
        czesci.append(f"--do {opcje.do}")
    return " ".join(czesci)


def _nazwa(zrodlo: str) -> str:
    return "Złoto" if zrodlo == ZLOTO else f"Tabela {zrodlo}"


def _ostatnia_data(db: sqlite3.Connection, zrodlo: str) -> date | None:
    if zrodlo == ZLOTO:
        kursor = db.execute("SELECT max(date) FROM fact_gold_price")
    else:
        kursor = db.execute("SELECT max(effective_date) FROM dim_nbp_table WHERE table_type = ?", (zrodlo,))
    (ostatnia,) = kursor.fetchone()
    return date.fromisoformat(ostatnia) if ostatnia else None


def _zaplanuj(db: sqlite3.Connection, opcje: argparse.Namespace, dzis: date) -> list[Plan]:
    """Zakres dat każdego źródła; błędy wszystkich źródeł zgłasza razem, przed pierwszym zapytaniem."""
    if opcje.od and opcje.do and opcje.od > opcje.do:
        raise BladNBP(f"--od ({opcje.od}) nie może być późniejsze niż --do ({opcje.do}).")
    if opcje.od and opcje.od > dzis:
        raise BladNBP(f"--od ({opcje.od}) jest z przyszłości (dziś: {dzis}).")
    do = opcje.do or dzis
    if do > dzis:
        print(f"--do ({do}) jest z przyszłości – ładuję do dziś ({dzis}).")
        do = dzis

    plany, bledy = [], []
    for zrodlo in opcje.zrodla:
        nazwa = _nazwa(zrodlo)
        poczatek = klient.NAJWCZESNIEJSZA_DATA_ZLOTO if zrodlo == ZLOTO else klient.NAJWCZESNIEJSZA_DATA
        ostatnia = _ostatnia_data(db, zrodlo)
        nastepny = ostatnia + timedelta(days=1) if ostatnia else None
        if opcje.od is None:
            if nastepny is None:
                bledy.append(f"{nazwa}: brak danych w bazie, nie wiadomo, od kiedy ładować – "
                             f"podaj początek, np. --od {poczatek}.")
                continue
            od = nastepny
        else:
            od = opcje.od
            if do < poczatek:
                bledy.append(f"{nazwa}: cały zakres kończy się przed początkiem historii ({poczatek}) – "
                             "pomiń to źródło, wymieniając pozostałe w --zrodla.")
                continue
            if od < poczatek:
                print(f"{nazwa}: historia zaczyna się {poczatek} – ładuję od tego dnia zamiast od {od}.")
                od = poczatek
            if nastepny and od > nastepny:
                print(f"Ostrzeżenie – {nazwa}: ostatnie dane w bazie są z {ostatnia}, więc ładowanie od {od} "
                      "zostawi lukę, której tryb przyrostowy nie uzupełni.")
        plany.append(Plan(zrodlo, od, do))
    if bledy:
        raise BladNBP("\n".join(bledy))
    return plany


# ---------- baza: stan przed przebiegiem ----------

# Kolumny dodane po pierwszej wersji schematu; bez nich loader nie może działać.
WYMAGANE_KOLUMNY = (("meta_load", "rows_skipped"), ("dim_currency", "name_effective_date"))


def _otworz_baze(sciezka: Path) -> sqlite3.Connection:
    """Otwiera istniejącą bazę z aktualnym schematem; tworzy ją wyłącznie nbp_mcp.baza.

    Od razu do zapisu: po nagłym zabiciu procesu SQLite musi wycofać niedokończoną
    transakcję, a w trybie mode=ro nie może tego zrobić.
    """
    utworz = "uv run python -m nbp_mcp.baza"
    if not sciezka.exists():
        raise BladNBP(f"Brak bazy {sciezka}. Utwórz ją: {utworz}")
    db = polacz(sciezka)
    try:
        kolumny = {
            tabela: {wiersz[1] for wiersz in db.execute(f"PRAGMA table_info({tabela})")}
            for tabela, _ in WYMAGANE_KOLUMNY
        }
        if not all(kolumny.values()):
            raise BladNBP(f"Baza {sciezka} nie ma schematu. Utwórz go: {utworz}")
        brakujace = [f"{tabela}.{nazwa}" for tabela, nazwa in WYMAGANE_KOLUMNY if nazwa not in kolumny[tabela]]
        if brakujace:
            raise BladNBP(
                f"Baza {sciezka} ma stary schemat, brakuje kolumn: {', '.join(brakujace)}. "
                "Loader niczego w niej nie zmienił. Nie usuwaj tego pliku, bo zawiera dane – "
                "potrzebna jest migracja schematu."
            )
    except BaseException:
        db.close()
        raise
    return db


def _wypisz_nieudane(db: sqlite3.Connection) -> None:
    warunek = "FROM meta_load WHERE status IN ('error', 'running')"
    (liczba,) = db.execute(f"SELECT count(*) {warunek}").fetchone()
    if not liczba:
        return
    print("Wcześniejsze przebiegi zakończone błędem lub niedokończone (nie są wznawiane automatycznie):")
    for poczatek, status, params, blad in db.execute(
        f"SELECT started_at, status, params, error {warunek} ORDER BY id DESC LIMIT ?", (MAKS_NIEUDANYCH,)
    ):
        print(f"  {poczatek} [{status}] {params}: {blad or 'brak komunikatu – przerwany nagle albo nadal trwa'}")
    if liczba > MAKS_NIEUDANYCH:
        print(f"  … i starsze: {liczba - MAKS_NIEUDANYCH}")


# ---------- pobieranie ----------


def _pobierz_fragment(
    runner: asyncio.Runner, client: httpx2.AsyncClient, zrodlo: str, od: date, do: date, pauza: Callable
) -> list:
    """Jedno zapytanie z ponowieniami. Brak danych (404) dla krótkiego zakresu = pusta lista."""
    sciezka = "cenyzlota" if zrodlo == ZLOTO else f"exchangerates/tables/{zrodlo.lower()}"
    sciezka += klient.sufiks(od, do, None)
    pauza(PAUZA_S)
    for odstep in (*ODSTEPY_PONOWIEN_S, None):
        try:
            return runner.run(klient.pobierz(client, sciezka))
        except BrakDanych:
            dni = (do - od).days + 1
            if dni > MAKS_DNI_BEZ_DANYCH:
                raise BladNBP(f"API nie ma żadnych danych z {dni} dni – podejrzany brak publikacji.") from None
            return []
        except BladPrzejsciowy as e:
            if odstep is None:
                raise BladNBP(f"{e} Nie pomogły ponowienia ({len(ODSTEPY_PONOWIEN_S)}).") from e
            print(f"  {e} Ponawiam za {odstep} s.")
            pauza(odstep)
    raise AssertionError("nieosiągalne")


# ---------- zapis (wywołujący otwiera transakcję) ----------


def _na_float(wartosc: Decimal | int) -> float:
    """Jedyne miejsce zamiany kursów z API na REAL – przed zapisem i przed porównaniem."""
    return float(wartosc)


def _dodaj_bez_nazwy(db: sqlite3.Connection, kody: Iterable[str]) -> None:
    """Waluty o nieznanej nazwie: name = kod, name_effective_date = NULL. Istniejących nie zmienia."""
    db.executemany(
        "INSERT INTO dim_currency (code, name) VALUES (?, ?) ON CONFLICT (code) DO NOTHING",
        [(kod, kod) for kod in kody],
    )


def _ustaw_nastepczynie(db: sqlite3.Connection, kody: Iterable[str]) -> None:
    """Uzupełnia successor_code walut obecnych w bazie; brakującą następczynię dodaje tymczasowo."""
    pary = [(NASTEPCZYNIE[kod], kod) for kod in kody if kod in NASTEPCZYNIE]
    _dodaj_bez_nazwy(db, {nastepczyni for nastepczyni, _ in pary})
    db.executemany("UPDATE dim_currency SET successor_code = ? WHERE code = ?", pary)


def _zapisz_waluty(db: sqlite3.Connection, wiersze: list[dict]) -> None:
    kody = dict.fromkeys(w["code"] for w in wiersze)
    nazwy: dict[str, tuple[str, str]] = {}  # kod → (data, nazwa); najnowsza nazwa z fragmentu
    for w in wiersze:
        if w["currency"] and (w["code"] not in nazwy or w["effectiveDate"] >= nazwy[w["code"]][0]):
            nazwy[w["code"]] = (w["effectiveDate"], w["currency"])

    # Następczyni musi istnieć przed walutą, która na nią wskazuje.
    _dodaj_bez_nazwy(db, {NASTEPCZYNIE[kod] for kod in kody if kod in NASTEPCZYNIE})
    _dodaj_bez_nazwy(db, (kod for kod in kody if kod not in nazwy))
    db.executemany(
        "INSERT INTO dim_currency (code, name, name_effective_date) VALUES (?, ?, ?) "
        "ON CONFLICT (code) DO UPDATE SET name = excluded.name, name_effective_date = excluded.name_effective_date "
        "WHERE dim_currency.name_effective_date IS NULL "
        "OR excluded.name_effective_date >= dim_currency.name_effective_date",
        [(kod, nazwa, data) for kod, (data, nazwa) in nazwy.items()],
    )
    _ustaw_nastepczynie(db, kody)


def _zapisz_tabele(db: sqlite3.Connection, load_id: int, zrodlo: str, tabela: dict) -> tuple[int, bool]:
    """Nagłówek tabeli. Zwraca (id, czy wstawiona); inne dane pod tym samym numerem = błąd."""
    z_api = (zrodlo, tabela["effectiveDate"], tabela.get("tradingDate"))
    wstawiona = db.execute(
        "INSERT INTO dim_nbp_table (table_no, table_type, effective_date, trading_date, load_id) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT (table_no) DO NOTHING",
        (tabela["no"], *z_api, load_id),
    ).rowcount == 1
    table_id, *w_bazie = db.execute(
        "SELECT id, table_type, effective_date, trading_date FROM dim_nbp_table WHERE table_no = ?", (tabela["no"],)
    ).fetchone()
    if tuple(w_bazie) != z_api:
        raise BladNBP(
            f"Tabela nr {tabela['no']} jest już w bazie z innymi danymi (typ, data publikacji, data notowania): "
            f"w bazie {tuple(w_bazie)}, z API {z_api}."
        )
    return table_id, wstawiona


def _zapisz_fakt(
    db: sqlite3.Connection, tabela: str, klucz: dict, wartosci: dict, dodatkowe: dict, opis: str, wynik: Wynik
) -> None:
    """Wstawia fakt albo go pomija; inna wartość w bazie = ostrzeżenie, bez nadpisania."""
    wiersz = {**klucz, **wartosci, **dodatkowe}
    try:
        kursor = db.execute(
            f"INSERT INTO {tabela} ({', '.join(wiersz)}) VALUES ({', '.join('?' * len(wiersz))}) "
            f"ON CONFLICT ({', '.join(klucz)}) DO NOTHING",
            tuple(wiersz.values()),
        )
    except sqlite3.IntegrityError as e:
        odrzucone = ", ".join(f"{pole} {wartosc}" for pole, wartosc in wartosci.items())
        raise BladNBP(f"{opis}: baza odrzuciła {odrzucone} ({e}).") from e
    if kursor.rowcount == 1:
        wynik.wstawione += 1
        return
    wynik.pominiete += 1
    w_bazie = db.execute(
        f"SELECT {', '.join(wartosci)} FROM {tabela} WHERE {' AND '.join(f'{k} = ?' for k in klucz)}",
        tuple(klucz.values()),
    ).fetchone()
    for (pole, nowa), stara in zip(wartosci.items(), w_bazie, strict=True):
        if nowa != stara:
            wynik.ostrzezenia.append(f"{opis}: {pole} {stara} → {nowa} (w bazie zostaje {stara})")


def _zapisz_kursy(db: sqlite3.Connection, load_id: int, zrodlo: str, odpowiedz: list) -> Wynik:
    """Jeden fragment tabel A, B lub C: waluty, nagłówki tabel, kursy."""
    wynik = Wynik()
    tabele = []
    for tabela in odpowiedz:
        if tabela["table"] != zrodlo:
            raise BladNBP(f"API zwróciło tabelę {tabela['table']} (nr {tabela['no']}) zamiast {zrodlo}.")
        wiersze, usuniete = klient.scal_powtorzenia(klient.z_tabel([[tabela]]))
        wynik.powtorzenia += usuniete
        tabele.append((tabela, wiersze))

    _zapisz_waluty(db, [w for _, wiersze in tabele for w in wiersze])
    tabela_faktow, pola = FAKTY_KURSOW[zrodlo]
    for tabela, wiersze in tabele:
        table_id, wstawiona = _zapisz_tabele(db, load_id, zrodlo, tabela)
        wynik.wstawione += wstawiona
        wynik.pominiete += not wstawiona
        for w in wiersze:
            if any(w[pole] is None for pole in pola):
                raise BladNBP(f"Tabela nr {w['no']}: brak kursu {'/'.join(pola)} dla waluty {w['code']}.")
            opis = f"{w['code']} (tabela {zrodlo}) {w['effectiveDate']}"
            # Kurs średni poniżej dokładności zapisu NBP (np. ZWR w lutym 2009). Tylko A i B: zero w C to błąd.
            if pola == ("mid",) and w["mid"] == 0:
                wynik.zerowe += 1
                wynik.ostrzezenia.append(f"{opis}: kurs 0 w tabeli nr {w['no']}, nie zapisano")
                continue
            _zapisz_fakt(
                db, tabela_faktow,
                klucz={"table_id": table_id, "currency_code": w["code"]},
                wartosci={pole: _na_float(w[pole]) for pole in pola},
                dodatkowe={},
                opis=opis,
                wynik=wynik,
            )
    return wynik


def _zapisz_zloto(db: sqlite3.Connection, load_id: int, odpowiedz: list) -> Wynik:
    wynik = Wynik()
    for w in odpowiedz:
        _zapisz_fakt(
            db, "fact_gold_price",
            klucz={"date": w["data"]},
            wartosci={"price": _na_float(w["cena"])},
            dodatkowe={"load_id": load_id},
            opis=f"Złoto {w['data']}",
            wynik=wynik,
        )
    return wynik


# ---------- przebieg ----------


def _teraz() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _rozpocznij(db: sqlite3.Connection, opcje: argparse.Namespace, plany: list[Plan]) -> int:
    params = {
        "zrodla": opcje.zrodla,
        "od": opcje.od and opcje.od.isoformat(),
        "do": opcje.do and opcje.do.isoformat(),
        "tryb": "od" if opcje.od else "przyrostowy",
        "zakresy": {p.zrodlo: None if p.aktualne else [p.od.isoformat(), p.do.isoformat()] for p in plany},
    }
    with db:
        return db.execute(
            "INSERT INTO meta_load (started_at, source, params, rows_inserted, rows_skipped, status) "
            "VALUES (?, ?, ?, 0, 0, 'running')",
            (_teraz(), ",".join(opcje.zrodla), json.dumps(params, ensure_ascii=False)),
        ).lastrowid


def _zakoncz(db: sqlite3.Connection, load_id: int, status: str, blad: str | None = None) -> None:
    db.rollback()  # gdyby przerwanie zostawiło otwartą transakcję
    with db:
        db.execute(
            "UPDATE meta_load SET finished_at = ?, status = ?, error = ? WHERE id = ?",
            (_teraz(), status, blad, load_id),
        )


def _laduj_zrodlo(
    db: sqlite3.Connection, load_id: int, plan: Plan, wynik: Wynik,
    runner: asyncio.Runner, client: httpx2.AsyncClient, pauza: Callable,
) -> None:
    nazwa = _nazwa(plan.zrodlo)
    if plan.aktualne:
        print(f"{nazwa}: dane są aktualne, nic do pobrania.")
        return
    limit = klient.LIMIT_DNI_ZLOTO if plan.zrodlo == ZLOTO else klient.LIMIT_DNI_TABLES
    for od, do in klient.podziel_zakres(plan.od, plan.do, limit):
        try:
            odpowiedz = _pobierz_fragment(runner, client, plan.zrodlo, od, do, pauza)
            with db:
                if plan.zrodlo == ZLOTO:
                    fragment = _zapisz_zloto(db, load_id, odpowiedz)
                else:
                    fragment = _zapisz_kursy(db, load_id, plan.zrodlo, odpowiedz)
                # W tej samej transakcji co dane: liczniki są zgodne z bazą także po nagłym przerwaniu.
                db.execute(
                    "UPDATE meta_load SET rows_inserted = rows_inserted + ?, rows_skipped = rows_skipped + ? "
                    "WHERE id = ?",
                    (fragment.wstawione, fragment.pominiete, load_id),
                )
        except Exception as e:
            opis = str(e) if isinstance(e, BladNBP) else f"{type(e).__name__}: {e}"
            raise BladNBP(f"{nazwa}, fragment {od} – {do}: {opis}") from e
        wynik.dodaj(fragment)
        print(f"{nazwa} {od} – {do}: wstawione {fragment.wstawione}, pominięte {fragment.pominiete}")
        for ostrzezenie in fragment.ostrzezenia:
            print(f"  Ostrzeżenie – {ostrzezenie}")


def _wypisz_podsumowanie(db: sqlite3.Connection, plany: list[Plan], wyniki: dict[str, Wynik]) -> None:
    print("\nPodsumowanie:")
    for plan in plany:
        nazwa = _nazwa(plan.zrodlo)
        if plan.aktualne:
            print(f"  {nazwa}: aktualne")
        elif plan.zrodlo not in wyniki:
            print(f"  {nazwa} {plan.od} – {plan.do}: nie rozpoczęto")
        else:
            w = wyniki[plan.zrodlo]
            print(f"  {nazwa} {plan.od} – {plan.do}: wstawione {w.wstawione}, pominięte {w.pominiete}, "
                  f"usunięte powtórzenia {w.powtorzenia}, ostrzeżenia {len(w.ostrzezenia)}, "
                  f"w tym kursy zerowe {w.zerowe}")
    try:
        # Cała baza, a nie tylko ten przebieg: zwykła aktualizacja nie uzupełnia luk po dawnym przerwaniu.
        luki = ostrzezenie_o_lukach(db)
    except sqlite3.Error as e:
        luki = f"Nie udało się sprawdzić ciągłości danych: {e}"
    if luki:
        print(f"\n{luki}")


def _wykonaj_przebieg(db: sqlite3.Connection, opcje: argparse.Namespace, plany: list[Plan], pauza: Callable) -> int:
    """Ładuje źródła po kolei i zawsze zapisuje status końcowy. Zwraca kod wyjścia."""
    wyniki: dict[str, Wynik] = {}
    load_id = _rozpocznij(db, opcje, plany)
    try:
        with db:
            _ustaw_nastepczynie(db, [kod for (kod,) in db.execute("SELECT code FROM dim_currency").fetchall()])
        # Runner zamiast asyncio.run: pętla i zapis do bazy są synchroniczne, więc Ctrl+C
        # w trakcie zapytania dociera tu jako KeyboardInterrupt (CancelledError zostaje w środku).
        with asyncio.Runner() as runner:
            client = httpx2.AsyncClient()
            try:
                for plan in plany:
                    wynik = wyniki[plan.zrodlo] = Wynik()
                    _laduj_zrodlo(db, load_id, plan, wynik, runner, client, pauza)
            finally:
                runner.run(client.aclose())
        _zakoncz(db, load_id, "ok")
    except BaseException as e:
        przerwany = isinstance(e, KeyboardInterrupt)
        komunikat = "Przerwano przez użytkownika (Ctrl+C)." if przerwany else str(e) or type(e).__name__
        try:
            _zakoncz(db, load_id, "error", komunikat)
        except sqlite3.Error as blad_zapisu:
            print(f"Nie udało się zapisać statusu przebiegu: {blad_zapisu}", file=sys.stderr)
        _wypisz_podsumowanie(db, plany, wyniki)
        print(f"\nBłąd: {komunikat}\nZapisane fragmenty zostają w bazie. Aby powtórzyć ten sam przebieg:\n"
              f"  {_polecenie(opcje)}", file=sys.stderr)
        if not isinstance(e, (Exception, KeyboardInterrupt)):
            raise
        return 130 if przerwany else 1
    _wypisz_podsumowanie(db, plany, wyniki)
    return 0


def main(
    argv: list[str] | None = None,
    sciezka: str | Path = DOMYSLNA_SCIEZKA,
    dzis: date | None = None,
    pauza: Callable[[float], None] = time.sleep,
) -> int:
    """Punkt wejścia CLI; sciezka, dzis i pauza są podmieniane w testach."""
    opcje = _parsuj_argumenty(argv)
    db = None
    try:
        db = _otworz_baze(Path(sciezka))
        _wypisz_nieudane(db)
        plany = _zaplanuj(db, opcje, dzis or date.today())
        return _wykonaj_przebieg(db, opcje, plany, pauza)
    except (BladNBP, sqlite3.Error) as e:  # błędy sprzed utworzenia wiersza w meta_load
        print(f"Błąd: {e}", file=sys.stderr)
        return 1
    finally:
        if db is not None:
            db.close()


if __name__ == "__main__":
    sys.exit(main())
