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
- Zapis do bazy wyłącznie przez loader CLI. Narzędzia MCP mają do bazy dostęp tylko do odczytu (mode=ro).
- Nazwy w kodzie Pythona po polsku; zasada nazw angielskich dotyczy tylko bazy danych.

## Baza danych (SQLite)
- Plik: data/nbp.db, poza gitem.
- Nazwy tabel i kolumn po angielsku, snake_case.
- Prefiksy: dim_ (wymiary), fact_ (fakty), meta_ (metadane), v_ (widoki), stg_ (staging).
- Nazwy kolumn według pól JSON API NBP (np. effectiveDate → effective_date).
- Tabele STRICT, daty jako TEXT 'YYYY-MM-DD', PRAGMA foreign_keys = ON przy każdym połączeniu.
- Ładowanie idempotentne: klucze naturalne UNIQUE + INSERT … ON CONFLICT DO NOTHING.
- Daty obowiązywania walut wyliczane z faktów, nieprzechowywane; dim_currency.successor_code wskazuje walutę następczą.

## Testy
- pytest (uv run pytest). Każda zmiana z testami.
