"""Formatowanie odpowiedzi narzędzi MCP: listy notowań, podsumowania, komunikaty o braku danych."""

from datetime import date, timedelta
from decimal import Decimal

from nbp_mcp.klient import NAJWCZESNIEJSZA_DATA, NAJWCZESNIEJSZA_DATA_ZLOTO, TABELE

MAKS_WIERSZY = 200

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

def _waluta(kod: str, nazwa: str | None) -> str:
    """Kod z nazwą waluty albo sam kod, gdy API nie podało nazwy (starsze tabele A i C)."""
    return f"{kod} {nazwa}" if nazwa else kod

def _ostatnia_nazwa(wiersze: list[dict]) -> str | None:
    """Ostatnia znana nazwa waluty w wierszach jednej waluty; None, gdy nie ma jej żaden wiersz."""
    return next((w["currency"] for w in reversed(wiersze) if w["currency"]), None)

def _naglowek_tabeli(tabela: str, w: dict) -> str:
    tekst = f"Tabela {tabela} nr {w['no']}, publikacja {w['effectiveDate']}"
    if w.get("tradingDate"):
        tekst += f" (notowanie {w['tradingDate']})"
    return tekst

def formatuj(wiersze: list[dict], tabela: str) -> str:
    kody = list(dict.fromkeys(w["code"] for w in wiersze))
    jednostka = "PLN za 1 jednostkę waluty (kupno/sprzedaż)" if tabela == "C" else "kurs średni w PLN"
    linie = []
    if len(kody) == 1 and len({w["no"] for w in wiersze}) > 1:
        # Jedna waluta, wiele dni: zwarta lista dzień po dniu.
        waluta = _waluta(wiersze[0]["code"], _ostatnia_nazwa(wiersze))
        linie.append(f"{waluta} – tabela {tabela}, {jednostka}, {_notowan(len(wiersze))}:")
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
        linie.append(f"{_waluta(w['code'], w['currency'])}: {_kurs(w, tabela)}")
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
        (
            f"  {nazwa}: min {mn[0]} ({mn[1]['effectiveDate']}), max {mx[0]} ({mx[1]['effectiveDate']}), "
            f"średnia {srednia}"
        ),
        (
            f"  {nazwa}: pierwszy {pierwszy[0]} ({kiedy(pierwszy[1])}), "
            f"ostatni {ostatni[0]} ({kiedy(ostatni[1])})"
        ),
    ]

def podsumuj(wiersze: list[dict], tabela: str) -> str:
    linie = [
        (
            f"Wynik ma {_odmien(len(wiersze), 'wiersz', 'wiersze', 'wierszy')} (więcej niż {MAKS_WIERSZY}), dlatego zamiast pełnej listy "
            f"podaję podsumowanie osobno dla każdej waluty (tabela {tabela}, "
            f"od {wiersze[0]['effectiveDate']} do {wiersze[-1]['effectiveDate']}). "
            "Średnia zaokrąglona do 6 miejsc; pozostałe kursy dokładnie jak w NBP. "
            "Aby zobaczyć pełne dane, zawęź zakres dat lub listę walut."
        ),
    ]
    grupy: dict[str, list[dict]] = {}
    for w in wiersze:
        grupy.setdefault(w["code"], []).append(w)
    for kod, grupa in grupy.items():
        linie.append("")
        linie.append(f"{_waluta(kod, _ostatnia_nazwa(grupa))} – {_notowan(len(grupa))}:")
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

def komunikat_brak_danych(tabela: str, od, do, ostatnie, kod: str | None = None) -> str:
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

def inne_tabele(tabela: str) -> str:
    return " lub ".join(t for t in TABELE if t != tabela)

def komunikat_waluta_nieaktualna(kod: str, tabela: str, ostatnia: str | None, najnowsza: str) -> str:
    kiedy = f"Ostatnio była w niej {ostatnia}." if ostatnia else "Nie udało się sprawdzić, kiedy była w niej ostatnio."
    return (
        f"Waluty {kod} nie ma w bieżącej tabeli {tabela} (publikacja {najnowsza}). "
        f"{kiedy} Może być w tabeli {inne_tabele(tabela)}."
    )

def odpowiedz_kursy(
    wiersze: list[dict], uwagi: list[str], tabela: str, od, do, ostatnie, ostrzezenia: list[str] | None = None
) -> str:
    """Pełna odpowiedź narzędzia: ostrzeżenia, lista albo podsumowanie (ponad MAKS_WIERSZY) i uwagi."""
    if not wiersze:
        return "\n".join(uwagi) if uwagi else komunikat_brak_danych(tabela, od, do, ostatnie)
    tresc = podsumuj(wiersze, tabela) if len(wiersze) > MAKS_WIERSZY else formatuj(wiersze, tabela)
    if uwagi:
        tresc += "\n\nUwagi:\n" + "\n".join(uwagi)
    if ostrzezenia:
        # Nad notowaniami, żeby nie zginęły pod długą listą.
        tresc = "\n".join(ostrzezenia) + "\n\n" + tresc
    return tresc

# ---------- ceny złota ----------

OPIS_ZLOTA = "Cena 1 g złota (próby 1000) wyliczona przez NBP, w PLN"

def komunikat_brak_zlota(od, do, ostatnie) -> str:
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

def formatuj_zloto(wiersze: list[dict]) -> str:
    if len(wiersze) == 1:
        w = wiersze[0]
        return f"Cena 1 g złota (próby 1000) wyliczona przez NBP z dnia {w['effectiveDate']}: {w['cena']} PLN"
    linie = [f"{OPIS_ZLOTA} – {_notowan(len(wiersze))}:"]
    linie += [f"{w['effectiveDate']}: {w['cena']}" for w in wiersze]
    return "\n".join(linie)

def podsumuj_zloto(wiersze: list[dict]) -> str:
    return "\n".join([
        (
            f"Wynik ma {_odmien(len(wiersze), 'wiersz', 'wiersze', 'wierszy')} (więcej niż {MAKS_WIERSZY}), "
            f"dlatego zamiast pełnej listy podaję podsumowanie (od {wiersze[0]['effectiveDate']} "
            f"do {wiersze[-1]['effectiveDate']}). Średnia zaokrąglona do 2 miejsc; pozostałe ceny "
            "dokładnie jak w NBP. Aby zobaczyć pełne dane, zawęź zakres dat."
        ),
        "",
        f"{OPIS_ZLOTA} – {_notowan(len(wiersze))}:",
        *_statystyki("cena", wiersze, "cena", miejsca=2),
    ])

def odpowiedz_zloto(wiersze: list[dict], od, do, ostatnie) -> str:
    """Pełna odpowiedź narzędzia: lista albo podsumowanie (ponad MAKS_WIERSZY)."""
    if not wiersze:
        return komunikat_brak_zlota(od, do, ostatnie)
    return podsumuj_zloto(wiersze) if len(wiersze) > MAKS_WIERSZY else formatuj_zloto(wiersze)

# ---------- zapytania SQL ----------

MAKS_ZNAKOW_WARTOSCI = 1000

def _wartosc_sql(wartosc) -> str:
    """Jedna komórka w jednej linii: długie teksty ucięte, znaki sterujące i separator zabezpieczone."""
    if wartosc is None:
        return "NULL"
    if isinstance(wartosc, bytes):
        return f"<BLOB {len(wartosc)} B>"
    if isinstance(wartosc, float):
        # 12 cyfr znaczących: bez szumu obliczeń (ask - bid), a kursy i ceny NBP mają ich mniej.
        return format(wartosc, ".12g")
    tekst = str(wartosc)
    widoczny = tekst[:MAKS_ZNAKOW_WARTOSCI].replace("\\", "\\\\").replace("|", "\\|")
    widoczny = "".join(z if z.isprintable() else z.encode("unicode_escape").decode() for z in widoczny)
    if len(tekst) > MAKS_ZNAKOW_WARTOSCI:
        widoczny += f"… [ucięto, razem {len(tekst)} znaków]"
    return widoczny

def wiersz_sql(wartosci) -> str:
    return " | ".join(_wartosc_sql(w) for w in wartosci)

def odpowiedz_sql(
    stan: dict[str, tuple[str, str] | None], luki: str | None, naglowek: str, wiersze: list[str], limit: str | None
) -> str:
    """Pełna odpowiedź query_sql. Zakres danych, luki i ucięcie są nad tabelą, żeby nie zginęły pod długim wynikiem."""
    daty = {zrodlo: " – ".join(zakres) if zakres else "brak danych" for zrodlo, zakres in stan.items()}
    linie = [
        (
            f"Dane w bazie: A {daty['A']}, B {daty['B']}, C {daty['C']} "
            f"(notowania {daty['notowania C']}), złoto {daty['złoto']}."
        ),
    ]
    if luki:
        linie.append(luki)
    if limit:
        linie.append(
            f"UWAGA: wynik ucięty (limit {limit}). Pokazano wierszy: {len(wiersze)}, jest ich więcej. "
            "Zawęź zapytanie albo agreguj w SQL."
        )
    else:
        linie.append(f"Wierszy: {len(wiersze)}")
    return "\n".join([*linie, "", naglowek, *wiersze])
