# Zasady pracy w tym projekcie

- Nigdy nie wykonuj git push ani żadnej publikacji do zdalnych repozytoriów. Wszystko zostaje lokalnie. Commity robi użytkownik.
- Tryb pracy: najpierw plan, potem diff do akceptacji, potem testy. Nie commituj.
- Refaktoryzacja i nowe funkcje to osobne zmiany.

## Zakres
- Projekt obejmuje wyłącznie Web API NBP (api.nbp.pl): kursy walut (tabele A, B, C) i ceny złota.
- Inne źródła danych (np. stopy procentowe, RCN) nie należą do tego projektu.

## Architektura
- server.py (katalog główny): punkt wejścia serwera MCP (stdio), tylko definicje narzędzi. Nie przenoś bez uzgodnienia.
- src/nbp_mcp/: kod biblioteczny (klient API, baza danych, loader).
  - schemat.sql: schemat bazy (CREATE … IF NOT EXISTS), czytany przez importlib.resources (jest w wheelu).
  - baza.py: polacz(sciezka, tylko_odczyt=False) – zawsze PRAGMA foreign_keys = ON, tryb tylko do odczytu przez URI mode=ro;
    utworz_baze(sciezka) – idempotentne (katalog, schemat, dim_date 2002-01-01…2035-12-31).
    `uv run python -m nbp_mcp.baza` tworzy data/nbp.db.
- httpx2 (klient HTTP) jest jawną zależnością w pyproject.toml, nie tylko pośrednio przez mcp.
- Zapis do bazy wyłącznie przez loader CLI. Narzędzia MCP mają do bazy dostęp tylko do odczytu (mode=ro).
- Nazwy w kodzie Pythona po polsku; zasada nazw angielskich dotyczy tylko bazy danych.

## Baza danych (SQLite)
- Plik: data/nbp.db, poza gitem.
- Nazwy tabel i kolumn po angielsku, snake_case.
- Prefiksy: dim_ (wymiary), fact_ (fakty), meta_ (metadane), v_ (widoki), stg_ (staging).
- Nazwy kolumn według pól JSON API NBP (np. effectiveDate → effective_date).
- Tabele STRICT, daty jako TEXT 'YYYY-MM-DD', PRAGMA foreign_keys = ON przy każdym połączeniu.
- Ładowanie idempotentne: klucze naturalne UNIQUE + INSERT … ON CONFLICT (<klucz naturalny>) DO NOTHING – zawsze z jawnym celem konfliktu.
  Pominięte ma być tylko ponowne wstawienie tego samego klucza naturalnego; naruszenie każdego innego ograniczenia
  (np. UNIQUE (table_type, effective_date)) to błąd, którego loader nie wycisza.
- Schemat nie wymusza typu tabeli dla faktów (fact_mid_rate → tabele A/B, fact_bid_ask_rate → tabela C) – pilnuje tego loader.
- Daty obowiązywania walut wyliczane z faktów, nieprzechowywane; dim_currency.successor_code wskazuje walutę następczą.
- dim_currency: następczyni (successor_code) musi istnieć przed walutą, która na nią wskazuje (np. EUR przed SKK).

## Stan etapów
- Etapy 0 i 1 zakończone (etap 1: schemat SQLite i pusta baza, commity 2c37d40 i 7b8a384).
- Następny: etap 2 – loader CLI.

## Testy
- pytest (uv run pytest). Każda zmiana z testami.
