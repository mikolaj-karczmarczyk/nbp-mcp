# nbp-mcp

*nbp-mcp is an **unofficial** tool that lets Claude answer questions about Polish exchange rates and gold prices published by NBP (the National Bank of Poland). It loads the history into a local SQLite database and gives Claude read-only SQL access to it, along with two tools that query the NBP API directly. The project is independent, not affiliated with NBP and not endorsed by NBP. The documentation below is in Polish.*

## Co to jest i dla kogo

nbp-mcp to **nieoficjalne** narzędzie, które łączy Claude z kursami walut i cenami złota publikowanymi przez NBP (Narodowy Bank Polski). Projekt jest niezależny, niezwiązany z NBP i przez NBP niepopierany.

Pytasz zwykłym językiem, a Claude pobiera dane z NBP albo liczy na ich lokalnej kopii. Projekt jest dla osób, które analizują kursy lub ceny złota i chcą widzieć, z jakich danych i z jakiego dnia pochodzi wynik.

## Przykład

Poniżej są prawdziwe wyniki narzędzia `query_sql`, z danymi do 2026-12-23. Zapytania, które je dały, są w sekcji [Przykładowe zapytania](#przykładowe-zapytania).

**„Jaki był średni kurs euro w kolejnych latach od 2022 roku?”**

Kursy w złotych za 1 euro; rok 2026 jest niepełny.

```text
Dane w bazie: A 2002-01-02 – 2026-12-23, B 2002-01-02 – 2026-12-23, C 2002-01-02 – 2026-12-23 (notowania 2001-12-31 – 2026-12-22), złoto 2013-01-02 – 2026-12-23.
Wierszy: 5

rok | notowania | sredni_kurs | minimum | maksimum
2022 | 252 | 4.6876 | 4.4879 | 4.9647
2023 | 251 | 4.5437 | 4.3053 | 4.7895
2024 | 252 | 4.3065 | 4.2499 | 4.4016
2025 | 251 | 4.2402 | 4.1339 | 4.3033
2026 | 249 | 4.3057 | 4.2009 | 4.4809
```

**„Ile kosztował gram złota w ostatnich dniach, w złotych i w dolarach?”**

`price` to cena w złotych, `price_usd` w dolarach amerykańskich, a `usd_mid` to kurs dolara użyty do przeliczenia.

```text
Dane w bazie: A 2002-01-02 – 2026-12-23, B 2002-01-02 – 2026-12-23, C 2002-01-02 – 2026-12-23 (notowania 2001-12-31 – 2026-12-22), złoto 2013-01-02 – 2026-12-23.
Wierszy: 5

effective_date | price | usd_effective_date | usd_mid | price_usd
2026-12-23 | 476.9 | 2026-12-22 | 4.1351 | 115.33
2026-12-22 | 485.98 | 2026-12-21 | 4.142 | 117.33
2026-12-21 | 486.88 | 2026-12-18 | 4.1458 | 117.44
2026-12-18 | 491.77 | 2026-12-17 | 4.1587 | 118.25
2026-12-17 | 490.79 | 2026-12-16 | 4.167 | 117.78
```

## Raport Power BI

Na danych z tego projektu powstał raport o ryzyku walutowym firmy: [nbp-powerbi](https://github.com/mikolaj-karczmarczyk/nbp-powerbi). Pokazuje, ile polska firma może zyskać lub stracić na zmianie kursu EUR, USD, GBP i CHF. Też jest nieoficjalny i niezwiązany z NBP.

## Jak to działa

```mermaid
flowchart LR
    API["API NBP"] --> L["loader<br/>(uruchamiasz ręcznie)"]
    L --> DB[("SQLite<br/>data/nbp.db")]
    DB -->|tylko odczyt| S["serwer MCP"]
    API -->|najnowsze dane| S
    S <--> C["Claude"]
```

- **API** (interfejs programistyczny) NBP to publiczna usługa, która udostępnia kursy i ceny złota.
- **Loader** to program, który pobiera historię i zapisuje ją w bazie SQLite, czyli w jednym pliku na Twoim komputerze.
- **Serwer MCP** (Model Context Protocol, protokół łączenia modeli językowych z narzędziami) udostępnia dane Claude. Claude sam go uruchamia.

## Uruchomienie krok po kroku

Polecenia wpisuj w terminalu. Dwa miejsca musisz uzupełnić własnymi wartościami:

| Wpis w instrukcji | Co wstawić |
|---|---|
| `SCIEZKA_DO_PROJEKTU` | pełna ścieżka katalogu projektu (krok 2 pokazuje, jak ją sprawdzić) |
| `SCIEZKA_DO_UV` | pełna ścieżka programu uv (krok 1 pokazuje, jak ją sprawdzić) |

### 1. Wymagania

- macOS. Projekt sprawdzono tylko na macOS 27.3.1 z procesorem Apple (arm64), z uv 0.13.16 i Pythonem 3.12.16. Na Linuksie i Windows nie był sprawdzany.
- [Git](https://git-scm.com/downloads).
- [uv](https://docs.astral.sh/uv/getting-started/installation/), program do instalowania pakietów Pythona. Odpowiedniego Pythona uv pobierze sam, jeśli go nie masz.
- Claude Desktop albo Claude Code.
- Połączenie z internetem.

Po instalacji uv otwórz nowe okno terminala. Sprawdź, czy Git i uv działają:

```bash
git --version
uv --version
which uv
```

Ostatnie polecenie wypisuje `SCIEZKA_DO_UV`.

### 2. Pobranie

```bash
git clone https://github.com/mikolaj-karczmarczyk/nbp-mcp.git
cd nbp-mcp
pwd
```

Ostatnie polecenie wypisuje `SCIEZKA_DO_PROJEKTU`. Wszystkie dalsze polecenia uruchamiaj w tym katalogu.

### 3. Instalacja

```bash
uv sync
```

### 4. Utworzenie bazy

```bash
uv run python -m nbp_mcp.baza
```

Polecenie tworzy plik `data/nbp.db` bez kursów i cen. Na końcu wypisuje „Baza gotowa”.

### 5. Pierwsze ładowanie

Na próbę załaduj krótki zakres:

```bash
uv run python -m nbp_mcp.ladowanie --od 2026-12-01
```

Udane ładowanie kończy się częścią „Podsumowanie” z liczbą wstawionych wierszy, a nieudane komunikatem „Błąd”. Po tak krótkim ładowaniu pierwsza cena złota nie ma jeszcze ceny w dolarach, bo w bazie brakuje wcześniejszego kursu.

To tylko próba: baza obejmuje wtedy kilka tygodni, więc np. „średnia za 2026 rok” byłaby policzona z samego grudnia. Zakres danych podaje początek każdej odpowiedzi `query_sql`.

Potem pobierz całą historię: kursy od 2002-01-02 i ceny złota od 2013-01-02.

```bash
uv run python -m nbp_mcp.ladowanie --od 2002-01-02
```

Pełna historia do 2026-12-25 to 311 zapytań do API NBP, jedno po drugim. Zmierzony przebieg trwał 1 min 52 s, ale część danych była już wtedy w bazie. Baza zajmuje ok. 13 MB.

Podczas ładowania pojawią się dwa ostrzeżenia o kursie 0 waluty ZWR z lutego 2009 r. To znana cecha danych, a nie błąd. Jeśli ładowanie się przerwie, uruchom to samo pełne polecenie jeszcze raz: zapisane dane zostaną pominięte. Zwykła aktualizacja z kroku 9 nie wystarczy, bo pobiera tylko dane nowsze niż ostatnie w bazie, a luka w środku fałszuje wyniki. Dopóki luka jest w bazie, ostrzegają o niej loader i `query_sql` („UWAGA: w środku danych brakuje…”).

### 6. Sprawdzenie bez Claude

```bash
uv run python -c "import server; print(server.query_sql('SELECT count(*) AS kursy FROM v_mid_rate'))"
```

Wynik zaczyna się od „Dane w bazie:” i podaje liczbę kursów.

### 7. Podłączenie do Claude

Wystarczy jeden z dwóch programów.

**Claude Desktop**

1. W menu **Claude** na pasku menu systemu wybierz **Settings…**, potem **Developer** i **Edit Config**. Jeśli pliku konfiguracji jeszcze nie ma, Claude go utworzy: `~/Library/Application Support/Claude/claude_desktop_config.json`. Otwórz go w edytorze tekstu.
2. Dodaj do pliku wpis `nbp`. Wstaw własne ścieżki, ale zostaw cudzysłowy. Jeśli masz już sekcję `mcpServers`, dopisz do niej tylko część `"nbp": {…}`, a resztę pliku zostaw bez zmian.

   ```json
   {
     "mcpServers": {
       "nbp": {
         "command": "SCIEZKA_DO_UV",
         "args": ["--directory", "SCIEZKA_DO_PROJEKTU", "run", "server.py"]
       }
     }
   }
   ```

3. Zamknij Claude Desktop całkowicie (Cmd+Q) i uruchom go ponownie.

**Claude Code**

```bash
claude mcp add --scope user --transport stdio nbp -- "SCIEZKA_DO_UV" --directory "SCIEZKA_DO_PROJEKTU" run server.py
```

`--scope user` udostępnia serwer we wszystkich Twoich projektach. Bez tej opcji działa tylko w katalogu, w którym uruchomisz polecenie.

### 8. Sprawdzenie w Claude

- Claude Desktop: przy polu wiadomości kliknij przycisk **Add files, connectors, and more**, potem **Connectors** i **Manage connectors**. Na liście powinien być serwer `nbp` z trzema narzędziami.
- Claude Code: w nowym folderze najpierw uruchom `claude` i potwierdź, że ufasz temu folderowi. Potem `claude mcp list` powinno pokazać `nbp` ze stanem `Connected`. Bez potwierdzenia zobaczysz `Not checked (folder not trusted…)`.

Następnie zapytaj na przykład: „Do jakiego dnia sięgają dane w lokalnej bazie NBP?”.

Jeśli Claude Desktop nie widzi serwera, sprawdź, czy obie ścieżki są pełne. Dzienniki błędów są w `~/Library/Logs/Claude`.

### 9. Późniejsza aktualizacja danych

```bash
uv run python -m nbp_mcp.ladowanie
```

Bez `--od` loader pobiera dane od dnia po ostatniej dacie w bazie. Nie robi tego sam: uruchamiaj polecenie, gdy chcesz mieć świeższe dane.

Po pobraniu nowej wersji projektu (`git pull`) uruchom ponownie polecenia z kroków 3 i 4. Dane w bazie zostaną.

## Narzędzia i widoki

| Narzędzie | Do czego służy | Skąd bierze dane |
|---|---|---|
| `kursy_walut` | bieżące i archiwalne kursy z tabel A, B i C | API NBP |
| `cena_zlota` | bieżące i archiwalne ceny złota | API NBP |
| `query_sql` | analizy w SQL (języku zapytań do baz danych): średnie, zmiany, rankingi | lokalna baza |

NBP publikuje trzy tabele: A (kursy średnie głównych walut, w dni robocze), B (kursy średnie pozostałych walut, zwykle w środy) i C (kursy kupna i sprzedaży, w dni robocze).

Widok to gotowe zestawienie danych, z którego korzysta się w SQL jak z tabeli:

| Widok | Zawartość |
|---|---|
| `v_mid_rate` | kursy średnie z tabel A i B oraz kurs z poprzedniej tabeli tego samego typu |
| `v_bid_ask_rate` | kursy kupna i sprzedaży z tabeli C oraz różnica między nimi |
| `v_gold_price` | cena 1 g złota w złotych i w dolarach oraz kurs użyty do przeliczenia |

Pełny opis kolumn jest w opisie narzędzia `query_sql` w pliku [server.py](server.py).

### Przykładowe zapytania

Średni kurs euro w kolejnych latach:

```sql
SELECT substr(effective_date, 1, 4) AS rok, count(*) AS notowania,
       round(avg(mid), 4) AS sredni_kurs, min(mid) AS minimum, max(mid) AS maksimum
FROM v_mid_rate
WHERE table_type = 'A' AND currency_code = 'EUR' AND effective_date >= '2022-01-01'
GROUP BY rok
ORDER BY rok
```

Ostatnie ceny złota w złotych i w dolarach:

```sql
SELECT effective_date, price, usd_effective_date, usd_mid, round(price_usd, 2) AS price_usd
FROM v_gold_price
ORDER BY effective_date DESC
LIMIT 5
```

Największe zmiany kursu między kolejnymi tabelami A w 2026 r.:

```sql
SELECT effective_date, currency_code, prev_mid, mid,
       round(100 * (mid / prev_mid - 1), 2) AS zmiana_proc
FROM v_mid_rate
WHERE table_type = 'A' AND prev_mid IS NOT NULL
  AND effective_date BETWEEN '2026-01-01' AND '2026-12-31'
ORDER BY abs(mid / prev_mid - 1) DESC
LIMIT 10
```

## Pułapki w danych

- Kursy są zawsze za 1 jednostkę waluty, także dla forinta (HUF) i jena (JPY).
- Dolar amerykański, euro i dolar australijski są do 2004-04-28 w tabelach A i B jednocześnie, więc bez filtra `table_type` liczą się podwójnie.
- Waluta może przejść między tabelami: rubel jest od 2022-03-09 w tabeli B zamiast A.
- W tabeli C `effective_date` to dzień publikacji, a `trading_date` dzień notowania, zwykle poprzedni dzień roboczy.
- W weekendy i święta nie ma notowań.
- Zmiana jednostki waluty daje skok kursu pod tym samym kodem, np. boliwar (VES) 2021-10-13, więc zmiana procentowa przez taką datę nie ma sensu.
- W bazie nie ma kursu ZWR (dolar Zimbabwe) z 2009-02-11 i 2009-02-18, bo NBP podał wtedy 0.
- Ceny złota z 2018-11-12 nie ma w API NBP, choć jest tabela A z tego dnia.

## Najważniejsze decyzje i powody

- **Ponowne ładowanie niczego nie dubluje.** Istniejące wiersze są pomijane, więc po przerwaniu wystarczy powtórzyć to samo polecenie.
- **Puste zamiast zgadywania.** Gdy waluty nie było w poprzedniej tabeli, poprzedni kurs jest pusty. Porównanie ze starszym kursem wyglądałoby na zwykłą zmianę między tabelami.
- **Nietypowe dane są widoczne.** Inna wartość niż w bazie daje ostrzeżenie i niczego nie nadpisuje, a sprzeczne kursy w jednej tabeli zatrzymują ładowanie.
- **Dwie warstwy ochrony `query_sql`.** Baza jest otwierana tylko do odczytu, a osobna kontrola przepuszcza tylko operacje odczytu. Razem blokują zapis i tworzenie trwałych plików. Sam tryb odczytu nie wystarcza, bo niektóre polecenia SQLite tworzą nowe pliki na dysku. Zwykłe funkcje muszą być na liście dozwolonych. Kilka wbudowanych funkcji tabelarycznych SQLite (np. `json_each`) działa mimo braku na liście, ale tylko czyta.
- **Dane zapisuje tylko loader.** Serwer, z którego korzysta Claude, nigdy nie zmienia bazy, a każda odpowiedź `query_sql` z danymi podaje, jaki okres one obejmują, i ostrzega o wykrytych lukach w środku.
- **Cena złota w dolarach według reguły odtworzonej z danych.** Cena NBP odpowiada cenie w dolarach za gram, zaokrąglonej do centa i pomnożonej przez kurs dolara z poprzedniej tabeli A (wynik zaokrąglony do grosza). Reguła pasuje do wszystkich 3526 cen od 2013-01-02 do 2026-12-23, ale nie jest oficjalną metodologią NBP.

## Ograniczenia

- Projekt obejmuje tylko kursy walut (od 2002-01-02) i ceny złota (od 2013-01-02) z API NBP.
- `query_sql` widzi dane tylko do dnia ostatniego ładowania.
- Jedno zapytanie `query_sql` może trwać do 3 sekund i zwrócić do 500 wierszy oraz 20 000 znaków. Nie ma gotowej funkcji mediany.
- Claude może źle zrozumieć pytanie albo wynik. Przy ważnych obliczeniach sprawdź użyte zapytanie i datę danych.

## Testy

```bash
uv run pytest
uv run ruff check
```

Testy nie łączą się z API NBP i nie używają `data/nbp.db`.

## Źródło danych

Źródło: nbp.pl ([API NBP](https://api.nbp.pl/)). Aktualizacja danych na dzień 23.12.2026.

Ta data dotyczy przykładów w tym pliku; dane do nich pobrano 25.12.2026. Zakres danych w Twojej bazie podaje każda odpowiedź `query_sql` z danymi.

**Co projekt przetwarza.** Kursy i ceny złota są takie, jak podaje NBP. Od projektu pochodzą:

- średnie, zmiany i inne obliczenia,
- ceny złota w dolarach,
- scalanie powtórzeń: waluta wpisana kilka razy w jednej tabeli NBP (np. euro na początku 2002 r.) jest pokazywana raz,
- pominięcie w bazie kursów średnich równych 0.

**Jeśli publikujesz wyniki**, sam podaj źródło, datę danych i informację o przetworzeniu oraz sprawdź aktualne zasady NBP: [regulamin serwisu nbp.pl](https://static.nbp.pl/dokumenty/regulaminy/regulamin_nbppl.pdf).

Licencja MIT dotyczy kodu, a nie danych NBP. NBP nie odpowiada za działanie tego projektu ani za jego wyniki.

## Jak powstał

Kod powstał z pomocą Claude Code.

## Licencja

[MIT](LICENSE), © 2026 Mikołaj Karczmarczyk. Licencja dotyczy kodu, a nie danych NBP.
