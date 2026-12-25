-- Schemat bazy danych NBP (SQLite 3.37+, tabele STRICT).
-- Każde połączenie musi włączać PRAGMA foreign_keys = ON (robi to baza.polacz).
-- Ponowne wykonanie skryptu: tabele (IF NOT EXISTS) i dane zostają bez zmian, widoki są tworzone od nowa.

-- Rejestr uruchomień loadera.
CREATE TABLE IF NOT EXISTS meta_load (
  id            INTEGER PRIMARY KEY,
  started_at    TEXT NOT NULL,
  finished_at   TEXT,
  source        TEXT NOT NULL,
  params        TEXT NOT NULL,   -- parametry uruchomienia jako JSON
  rows_inserted INTEGER,
  rows_skipped  INTEGER,         -- wiersze już obecne w bazie (ten sam klucz naturalny)
  status        TEXT NOT NULL CHECK (status IN ('running', 'ok', 'error')),
  error         TEXT
) STRICT;

CREATE TABLE IF NOT EXISTS dim_currency (
  code                TEXT PRIMARY KEY CHECK (length(code) = 3),
  name                TEXT NOT NULL,
  -- Data publikacji, z której pochodzi bieżąca nazwa. NULL = nazwa nieznana,
  -- a name zawiera wtedy kod waluty (waluta wstawiona tylko jako następcza
  -- albo API nie podało nazwy).
  name_effective_date TEXT REFERENCES dim_date(date),
  -- Waluta następcza (np. SKK -> EUR). Następczyni musi istnieć przed walutą,
  -- która na nią wskazuje: kolejność wstawiania np. EUR przed SKK.
  successor_code      TEXT REFERENCES dim_currency(code)
) STRICT;

CREATE TABLE IF NOT EXISTS dim_date (
  date        TEXT PRIMARY KEY,   -- 'YYYY-MM-DD'
  year        INTEGER NOT NULL,
  quarter     INTEGER NOT NULL CHECK (quarter BETWEEN 1 AND 4),
  month       INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
  day_of_week INTEGER NOT NULL CHECK (day_of_week BETWEEN 1 AND 7),  -- 1 = poniedziałek
  is_weekend  INTEGER NOT NULL CHECK (is_weekend IN (0, 1))
) STRICT;

-- Tabele kursów NBP (nagłówki).
CREATE TABLE IF NOT EXISTS dim_nbp_table (
  id             INTEGER PRIMARY KEY,
  table_type     TEXT NOT NULL CHECK (table_type IN ('A', 'B', 'C')),
  table_no       TEXT NOT NULL UNIQUE,                 -- numer tabeli, np. '001/A/NBP/2026'
  effective_date TEXT NOT NULL REFERENCES dim_date(date),  -- data publikacji (obowiązywania) tabeli
  trading_date   TEXT REFERENCES dim_date(date),       -- tylko tabela C: dzień notowania kursów (zwykle poprzedni dzień roboczy)
  load_id        INTEGER NOT NULL REFERENCES meta_load(id),
  -- Hipoteza biznesowa (celowa): najwyżej jedna tabela danego typu dziennie.
  -- Loader używa ON CONFLICT (table_no) DO NOTHING: ponowne wstawienie tej samej
  -- tabeli jest pomijane, a druga tabela tego samego typu z tego samego dnia
  -- (inny table_no) narusza to UNIQUE i kończy się błędem – sygnał, że hipoteza
  -- jest fałszywa.
  UNIQUE (table_type, effective_date),
  CHECK ((table_type = 'C') = (trading_date IS NOT NULL))
) STRICT;

-- Kursy średnie (tabele A i B).
-- Schemat NIE wymusza, że table_id wskazuje tabelę typu A/B (CHECK nie widzi
-- innych tabel); pilnuje tego loader (etap 2). Celowo bez triggerów.
CREATE TABLE IF NOT EXISTS fact_mid_rate (
  table_id      INTEGER NOT NULL REFERENCES dim_nbp_table(id),
  currency_code TEXT    NOT NULL REFERENCES dim_currency(code),
  mid           REAL    NOT NULL CHECK (mid > 0),
  PRIMARY KEY (table_id, currency_code)
) STRICT, WITHOUT ROWID;

-- Kursy kupna i sprzedaży (tabela C).
-- Schemat NIE wymusza, że table_id wskazuje tabelę typu C (CHECK nie widzi
-- innych tabel); pilnuje tego loader (etap 2). Celowo bez triggerów.
CREATE TABLE IF NOT EXISTS fact_bid_ask_rate (
  table_id      INTEGER NOT NULL REFERENCES dim_nbp_table(id),
  currency_code TEXT    NOT NULL REFERENCES dim_currency(code),
  bid           REAL    NOT NULL CHECK (bid > 0),
  ask           REAL    NOT NULL,
  PRIMARY KEY (table_id, currency_code),
  CHECK (ask > bid)
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS fact_gold_price (
  date    TEXT PRIMARY KEY REFERENCES dim_date(date),
  price   REAL NOT NULL CHECK (price > 0),   -- PLN za 1 g złota próby 1000
  load_id INTEGER NOT NULL REFERENCES meta_load(id)
) STRICT;

-- Widoki nie zawierają danych, więc są zawsze odtwarzane z bieżącej definicji.
-- Jedna transakcja: po błędzie zostają stare (wycofuje ją zamknięcie połączenia).
BEGIN IMMEDIATE;

DROP VIEW IF EXISTS v_mid_rate;
CREATE VIEW v_mid_rate AS
SELECT t.effective_date, t.table_type, t.table_no,
       r.currency_code, c.name AS currency_name, r.mid
FROM fact_mid_rate r
JOIN dim_nbp_table t ON t.id = r.table_id
JOIN dim_currency  c ON c.code = r.currency_code;

DROP VIEW IF EXISTS v_bid_ask_rate;
CREATE VIEW v_bid_ask_rate AS
SELECT t.effective_date, t.trading_date, t.table_no,
       r.currency_code, c.name AS currency_name, r.bid, r.ask,
       r.ask - r.bid AS spread
FROM fact_bid_ask_rate r
JOIN dim_nbp_table t ON t.id = r.table_id
JOIN dim_currency  c ON c.code = r.currency_code;

-- Data pod tą samą nazwą co w pozostałych widokach (w tabeli: date).
DROP VIEW IF EXISTS v_gold_price;
CREATE VIEW v_gold_price AS
SELECT date AS effective_date, price
FROM fact_gold_price;

COMMIT;
