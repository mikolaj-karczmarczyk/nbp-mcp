# Zasady pracy w tym projekcie

- Repozytorium jest na GitHubie, ale git push i każdą publikację wykonuje wyłącznie autor, nigdy Claude. Commity też robi autor.
- Tryb pracy: najpierw plan, potem diff do akceptacji, potem testy. Nie commituj.
- Refaktoryzacja i nowe funkcje to osobne zmiany.

## Zakres
- Projekt obejmuje wyłącznie Web API NBP (api.nbp.pl): kursy walut (tabele A, B, C) i ceny złota.
- Inne źródła danych (np. stopy procentowe, RCN) nie należą do tego projektu.

## Zasady NBP
- Podstawa: regulamin serwisu nbp.pl (https://static.nbp.pl/dokumenty/regulaminy/regulamin_nbppl.pdf), stosowany ostrożnościowo
  także do API. Nie wiadomo, czy je obejmuje, więc nie pisz, że projekt jest „zgodny z regulaminem” ani że NBP wyraził zgodę.
- Źródło „nbp.pl”, data danych i informacja o przetworzeniu: README, sekcja „Źródło danych”. Nowe przykłady w README = nowa
  data danych i data pobrania w tej sekcji. Próbki prawdziwych danych w tests/ mają komentarz „Źródło: nbp.pl” z datą.
- Opisy projektu (README po polsku i angielsku, description w pyproject.toml): „nieoficjalny / unofficial”. Bez logo NBP
  i bez sugestii poparcia. Pełna nazwa banku tylko tam, gdzie wyjaśnia skrót lub źródło.
- Nie przeciążaj serwisu: narzędzia MCP wysyłają najwyżej 4 zapytania naraz w jednym wywołaniu (klient.KlientNarzedzi,
  MAKS_ZAPYTAN_NARAZ), loader jedno po drugim z pauzą. Nowe zapytania narzędzi tylko przez KlientNarzedzi.

## Architektura
- server.py (katalog główny): punkt wejścia serwera MCP (stdio), tylko definicje narzędzi, ich opisy i obsługa błędów. Nie przenoś bez uzgodnienia.
- Opis każdego narzędzia MCP ma mieć poniżej 4096 znaków (pilnuje tego test). Claude Code ucina dłuższy opis, gdy ładuje
  narzędzie od razu, a Claude nie widzi wtedy końcówki; przy ładowaniu przez wyszukiwanie narzędzi limit to 16 384.
  Liczą się też wcięcia docstringa. Najważniejsze rzeczy na początku, pułapek w danych nie usuwaj.
- src/nbp_mcp/: kod biblioteczny (klient API, baza danych, loader).
  - klient.py: zapytania do API, podział zakresów dat, ujednolicanie odpowiedzi. BladPrzejsciowy (sieć, 5xx) = błąd wart ponowienia;
    ponawia tylko loader, narzędzia MCP nie.
  - notowania.py: pobieranie dla narzędzi MCP – wybór /rates albo /tables, scalenie odpowiedzi i powtórzonych kodów, uwagi o brakujących walutach.
    Zasady w sekcji „kursy_walut”.
    klient.pobierz i klient.pobierz_wiele wołane przez moduł klient (testy podmieniają klient.pobierz).
  - walidacja.py: sprawdzanie parametrów narzędzi MCP (tabela, daty, okres, kody walut).
  - formatowanie.py: teksty odpowiedzi narzędzi MCP (listy, podsumowania, komunikaty o braku danych, wynik query_sql).
  - zapytania.py: wykonanie zapytania dla query_sql – strażnik, limity, opisy błędów. Zasady w sekcji „query_sql”.
  - ciaglosc.py: ostrzezenie_o_lukach(db) – jedyne sprawdzenie luk w środku danych, wspólne dla query_sql i loadera.
    Zasady w sekcji „Luki w danych”.
  - schemat.sql: schemat bazy (tabele: CREATE TABLE IF NOT EXISTS, widoki: DROP + CREATE), czytany przez importlib.resources (jest w wheelu).
  - baza.py: polacz(sciezka, tylko_odczyt=False) – zawsze PRAGMA foreign_keys = ON, tryb tylko do odczytu przez URI mode=ro;
    utworz_baze(sciezka) – idempotentne (katalog, schemat, dim_date 2001-01-01…2035-12-31).
    `uv run python -m nbp_mcp.baza` tworzy data/nbp.db. W istniejącej bazie dodaje brakujące tabele
    i odświeża widoki; istniejących tabel nie migruje do nowego schematu.
  - ladowanie.py: loader CLI, `uv run python -m nbp_mcp.ladowanie [--od RRRR-MM-DD] [--do RRRR-MM-DD] [--zrodla A,B,C,zloto]`.
    Zasady w sekcji „Loader”.
- httpx2 (klient HTTP) jest jawną zależnością w pyproject.toml, nie tylko pośrednio przez mcp.
- Zapis do bazy: strukturę i dim_date tworzy wyłącznie baza.py, dane NBP zapisuje wyłącznie loader CLI.
  Serwer MCP nigdy nie zapisuje – narzędzia mają dostęp tylko do odczytu (mode=ro).
- Nazwy w kodzie Pythona po polsku; zasada nazw angielskich dotyczy tylko bazy danych.

## Fakty o API NBP (sprawdzone na prawdziwych danych)
- Tabele A i C do 2004-04-30 nie mają nazwy waluty (pola "currency"); od 2004-05-04 mają. Tabela B ma ją także w 2002 r.
  Bez nazwy klient zwraca currency = None. Nagłówek jednej waluty i podsumowania biorą ostatnią znaną nazwę z wyniku,
  sam kod tylko, gdy nie ma jej żaden wiersz. Waluty grupuje się zawsze po kodzie, nigdy po nazwie.
- Kod waluty może się powtórzyć w jednej tabeli (wpis na kraj): EUR w A i C 2–5 razy, do 2002-02-28; w tabeli B z 2002 r. np. XOF 7 razy.
  W całej historii (do 2026-12-25) kursy powtórzeń są identyczne. Dotyczy /tables; /rates zwraca jeden wpis (sprawdzone dla EUR z 2002-01-02).
  klient.z_tabel zwraca wszystkie wpisy; scala je klient.scal_powtorzenia, wspólna dla loadera i narzędzi MCP (notowania.py),
  w narzędziach przed filtrowaniem walut i progiem 200 wierszy. Różne kursy = BladNBP: przerwany przebieg loadera albo tekst błędu z narzędzia.
- Pierwsza tabela C (publikacja 2002-01-02) ma datę notowania 2001-12-31 – dlatego dim_date zaczyna się w 2001 r.
- Ta sama waluta może być jednocześnie w tabelach A i B, np. USD w 2002 r. Nazwy mogą się różnić: w B „dolar USA”,
  w A „dolar amerykański” (dopiero od 2004-05-04).
- ZWR ma kurs 0.0000 w tabelach 6/B/NBP/2009 (2009-02-11) i 7/B/NBP/2009 (2009-02-18): hiperinflacja zeszła poniżej dokładności
  zapisu NBP. Od 2009-02-25 kurs skacze do 0.043749 pod tym samym kodem, więc zmian procentowych ZWR przez tę datę nie wolno liczyć.
  W bazie tych dwóch zer nie ma: lag() porównałby skok z ostatnim niezerowym kursem (prev_mid jest wtedy puste).
- Brak ceny złota z 2018-11-12, choć tabela A z tego dnia jest: to brak w API, nie błąd ładowania.
- Cena złota = round(X * kurs USD z poprzedniej tabeli A, 2), gdzie X to cena w USD za gram zaokrąglona do centa.
  Reguła odtworzona z danych (3526 z 3526 cen do 2026-12-23; inne przesunięcia kursu ok. 27%, czyli przypadek), a nie oficjalna
  metodologia NBP. Liczy się poprzednia tabela A, nie poprzedni dzień z ceną złota: cena z 2018-11-13 używa kursu z 2018-11-12.
  Sprawdzenie w SQL wymaga tolerancji: abs(round(price_usd, 2) * usd_mid - price) <= 0.005 + 1e-9 (błąd zapisu REAL).

- /rates/{tabela}/{kod} bez dat i z /last/N zwraca ostatnie notowania waluty, nawet sprzed lat (RUB w A: 2022-03-08, DEM w A: 2001-12-31).
- /last/N: najwyżej 255 w /rates i cenach złota, w /tables tylko 67 (A i C) albo 14 (B). Więcej = 400.
- Limity 367 dni, 255, 67 i 14 są zmierzone (ostatnio w grudniu 2026 r.), dokumentacja NBP podaje tylko 93 dni.
  NBP liczy różnicę dat, więc przechodzi 368 dni liczonych włącznie, a w /tables 94. Stałe 367 i 93 w klient.py
  liczą dni włącznie, czyli mają dzień zapasu.

## kursy_walut
- Stare notowanie nie może wyglądać na bieżące. Waluta jest bieżąca, gdy ma kurs w najnowszej tabeli swojego typu z API;
  o tym decyduje data tej tabeli, nigdy próg dni.
  - Bieżący kurs (bez dat i ostatnie): zawsze z /tables. Waluty spoza najnowszej tabeli: komunikat z datą ostatniego
    notowania (z /rates) i wskazaniem innych tabel, bez wartości kursu.
  - ostatnie=N: notowania zostają, a linia „UWAGA: poniższe kursy … nie są bieżące” stoi nad nimi. Najnowsza tabela
    jest pobierana przed kursami, żeby publikacja między zapytaniami nie dała fałszywej uwagi.
  - Zapytania z datami: bez tej kontroli.
  - Błąd zapytania pomocniczego o datę ostatniego notowania nie odbiera kursów pozostałych walut.
- ostatnie ponad limit /tables (klient.LIMIT_OSTATNIE_TABLES: A i C 67, B 14) jest odrzucane przed zapytaniem do API,
  gdy kursy idą przez /tables: tabela C, kilka walut, cała tabela.
- Odpowiedź 200, która nie jest poprawnym JSON = BladNBP (nie BladPrzejsciowy, więc loader jej nie ponawia).
- 403 i 429 mają własne komunikaty (klient.KOMUNIKATY_HTTP), wspólne dla narzędzi i loadera. To BladNBP: loader ich nie ponawia.

## Błędy narzędzi MCP
- Zły parametr, awaria API, brak bazy i odrzucony SQL: BladNBP albo BladZapytania, które server.py zamienia na ToolError
  (isError: true). Nigdy nie zwracaj błędu jako zwykłego tekstu.
- SDK dodaje przed polskim komunikatem „Error executing tool <nazwa>: ”. Przy ToolError nie da się tego wyłączyć.
- Zwykła odpowiedź (isError: false): brak publikacji i każde inne 404 z NBP (BrakDanych) oraz waluta spoza tabeli.

## Luki w danych
- A, B, C: numery tabel w roku są kolejne, a rok zaczyna się od numeru 1. Na przełomie roku liczy się też odstęp w dniach
  (MAKS_ODSTEP_DNI), bo sam numer 1 nie pokazuje, że brakuje końcówki poprzedniego roku.
  Ograniczenie: brak najwyżej 4 ostatnich tabel roku w A i C albo jednej w B nie jest zgłaszany.
- Złoto nie ma numerów: luka = ponad 7 dni między cenami (w historii najwyżej 6). Pojedynczy brak, np. 2018-11-12,
  nie jest zgłaszany, krótka luka po błędnym ładowaniu też nie.
- Dane mogą zaczynać się i kończyć w dowolnym dniu – to nie luka; zakres podaje nagłówek query_sql.
- Zalecane --od to początek najstarszego źródła, a nie początek luki: po przerwanym pełnym ładowaniu pozostałe źródła
  mogą zaczynać się za późno.
- Na pełnej bazie ma być zero ostrzeżeń. Sprawdzenie obejmuje całą bazę przy każdym query_sql i w każdym podsumowaniu loadera.

## Baza danych (SQLite)
- Plik: data/nbp.db, poza gitem. Zawiera prawdziwe dane: nie usuwaj go i nie twórz od nowa bez wyraźnej zgody użytkownika
  (także przy zmianie schematu). Testy tylko na bazie w tmp_path.
- Nazwy tabel i kolumn po angielsku, snake_case.
- Prefiksy: dim_ (wymiary), fact_ (fakty), meta_ (metadane), v_ (widoki), stg_ (staging).
- Nazwy kolumn według pól JSON API NBP w snake_case (np. effectiveDate → effective_date), z wyjątkami tam, gdzie nazwa z API
  jest niejednoznaczna lub polska: table → table_type, no → table_no, currency → name (w widokach currency_name),
  code → currency_code (poza dim_currency), data → date, cena → price.
- Widoki nie zawierają danych: schemat.sql odtwarza je przy każdym utworz_baze (DROP VIEW IF EXISTS + CREATE VIEW,
  wszystkie w jednej transakcji – po błędzie zostają stare). Zmiana widoku = zmiana w schemat.sql i ponowne `python -m nbp_mcp.baza`.
  Tabele: wyłącznie CREATE TABLE IF NOT EXISTS; schemat.sql nigdy ich nie usuwa.
- v_mid_rate.prev_effective_date, prev_mid: data i kurs z poprzedniej tabeli tego samego typu, a nie z poprzedniego
  notowania waluty. Puste prev_mid = waluty nie było w poprzedniej tabeli (pierwsze notowanie, luka, przejście między A i B).
  Od lag() po (typ tabeli, waluta) różni się w całej historii tylko w 5 wierszach tabeli B, zawsze przez lukę: BYR 2002-09-10,
  ZWD 2006-10-31, ZWR 2009-02-25, ZWL 2020-01-08, RUB 2022-03-09.
- prev_* w v_mid_rate to podzapytania, a nie LEFT JOIN, więc są liczone tylko na żądanie. Kursy walut A względem USD i EUR
  (widok złączony z samym sobą) trwają 0,14 zamiast 0,50 s, a 8 naraz 0,37 s zamiast przerwania po 3 s.
  Koszt: sortowanie całego widoku ze wszystkimi kolumnami i bez LIMIT trwa 0,37 s, ale 8 naraz przekracza limit.
- CROSS JOIN w v_mid_rate ustala w SQLite kolejność złączeń: najpierw nagłówki tabel, potem kursy. Bez niego kursy
  walut A na każdy dzień kalendarza (złączenie z dim_date) przekraczają limit 3 s; z nim trwają 0,03 s.
- v_gold_price: usd_mid to kurs z poprzedniej tabeli A, price_usd = price / usd_mid celowo bez zaokrąglenia (rozkład zmiany
  ceny na złoto w USD i USD/PLN sumuje się wtedy dokładnie). Kolumny USD są puste, gdy w bazie nie ma tabeli A z dnia ceny:
  inaczej złoto załadowane dalej niż tabela A dostałoby po cichu starszy kurs. Widok czyta wprost z tabel,
  nie przez v_mid_rate, bo tak jest szybciej.
- W widokach są fakty i definicje. Okres, waluta, rodzaj stopy zwrotu, próg i wnioski należą do badacza – poza kodem.
- Tabele STRICT, daty jako TEXT 'YYYY-MM-DD', PRAGMA foreign_keys = ON przy każdym połączeniu.
- Ładowanie idempotentne: klucze naturalne UNIQUE + INSERT … ON CONFLICT (<klucz naturalny>) DO NOTHING – zawsze z jawnym celem konfliktu.
  Pominięte ma być tylko ponowne wstawienie tego samego klucza naturalnego; naruszenie każdego innego ograniczenia
  (np. UNIQUE (table_type, effective_date)) to błąd, którego loader nie wycisza.
- Schemat nie wymusza typu tabeli dla faktów (fact_mid_rate → tabele A/B, fact_bid_ask_rate → tabela C) – pilnuje tego loader.
- Daty obowiązywania walut wyliczane z faktów, nieprzechowywane; dim_currency.successor_code wskazuje walutę następczą.
- dim_currency: następczyni (successor_code) musi istnieć przed walutą, która na nią wskazuje (np. EUR przed SKK).
- dim_currency.name_effective_date: data publikacji, z której pochodzi nazwa. NULL = nazwa nieznana, name zawiera wtedy kod
  (bez daty umownej; schemat tej reguły nie wymusza).
- meta_load.rows_inserted / rows_skipped: nagłówki tabel + fakty, bez dim_currency.

## Loader
- Fragment = jedno zapytanie = jedna transakcja, sekwencyjnie i chronologicznie. Liczniki w meta_load są aktualizowane w transakcji
  fragmentu, więc zgadzają się z danymi także po nagłym przerwaniu.
- Wiersz meta_load 'running' i status końcowy ('ok' / 'error') to osobne transakcje; status zapisuje się także po Ctrl+C.
  Asynchroniczne jest tylko samo zapytanie (runner.run), pętla i zapis nie – żeby Ctrl+C docierał jako KeyboardInterrupt.
- Błąd we fragmencie N zostawia fragmenty 1…N−1. Wznowienie = to samo polecenie jeszcze raz; istniejące wiersze są pomijane.
- Błędy zakresu dat sprawdzane są na starcie dla wszystkich źródeł naraz, bez wiersza w meta_load.
- Pominięta tabela z inną datą lub typem niż w bazie = błąd (inaczej dwie tabele zlałyby się w jedną).
  Pominięty fakt z inną wartością = ostrzeżenie, bez nadpisywania.
- Kurs średni (A, B) równy dokładnie 0: fakt nie jest zapisywany (CHECK mid > 0 zostaje), tylko ostrzeżenie i osobna liczba
  w podsumowaniu, poza rows_inserted i rows_skipped. Kurs ujemny, zero w tabeli C i w cenie złota = błąd przebiegu.
- Decimal → float tylko w jednym miejscu (_na_float), przed zapisem i przed porównaniem – inaczej fałszywe różnice.
- Powtórzony kod w jednej tabeli: scalany przed zapisem (klient.scal_powtorzenia), żeby ON CONFLICT nie ukrył powtórzeń
  w rows_skipped. O zgodności decydują tylko kursy (różne = błąd); nazwa: pierwsza niepusta.
  Liczba usuniętych jest w podsumowaniu przebiegu.
- Nazwa waluty (SCD typ 1, jedyny upsert z DO UPDATE): wygrywa nazwa z najnowszej publikacji, więc uzupełnianie wstecz
  jej nie cofa. Brak nazwy w API nie kasuje znanej.
- successor_code: mapa NASTEPCZYNIE, tylko przejścia na euro. Ustawiany na starcie przebiegu (waluty z bazy – wpis dodany później
  do mapy działa też dla walut, których NBP już nie publikuje) i przy zapisie każdego fragmentu (waluty z fragmentu).
- Bez --od: tryb przyrostowy, każde źródło od swojej ostatniej daty + 1 dzień do --do albo dziś. Start późniejszy niż koniec =
  źródło aktualne: zero zapytań i to nie błąd. Puste źródło = błąd. Nie wypełnia luk sprzed ostatniej daty – do tego służy --od.
- Historia: A, B, C od 2002-01-02, złoto od 2013-01-02. --od sprzed historii i --do z przyszłości są przycinane z komunikatem.
  Błąd: cały zakres przed historią, --od z przyszłości albo późniejsze niż --do.
- 404 dla fragmentu do 14 dni = brak publikacji, 0 wierszy (dawniej tabela B wychodziła co około dwa tygodnie); dłuższy = błąd.

## query_sql
- Zapis blokują dwie niezależne warstwy, obie muszą zostać: połączenie mode=ro i strażnik (authorizer: tylko operacje odczytu,
  rekurencja i zwykłe funkcje z listy DOZWOLONE_FUNKCJE). Samo mode=ro przepuszcza ATTACH i VACUUM INTO, które tworzą pliki na dysku.
  - Blokowane są zapis i tworzenie trwałych plików. Duże sortowanie może na czas zapytania użyć plików tymczasowych SQLite.
  - Lista nie obejmuje wbudowanych funkcji tabelarycznych: json_each, json_tree i dbstat działają, ale tylko czytają.
    Przechodzi też EXPLAIN SELECT; EXPLAIN polecenia zapisującego jest odrzucany.
- Limity (stałe w zapytania.py, wartość wyświetlana w formatowanie.py): 3 s, 500 wierszy, 20 000 znaków tabeli,
  1000 znaków wyświetlanej wartości, 10 000 bajtów wartości w obliczeniach, wzorzec LIKE/GLOB 50,
  100 kolumn, 10 000 znaków SQL, 256 MB pamięci SQLite.
  - Czas krótszy niż 5 s, które loader czeka na bazę zablokowaną odczytem.
  - SQLite sprawdza czas tylko między krokami (tu co 1000), nie w trakcie funkcji ani długiego wyrażenia. Limit czasu działa więc
    tylko razem z limitami wartości, wzorca i długości SQL. Przy wartościach do 100 000 bajtów pojedyncze zapytania trwały minuty.
    Częstszy pomiar (co 100) spowalniał równoległe zapytania tak, że zwykłe analizy przekraczały limit.
  - DOZWOLONE_FUNKCJE to lista dozwolonych, nie zakazanych: median, percentile*, trim i jsonb_patch omijały limit czasu.
    Nową funkcję dopisuj dopiero po zmierzeniu najgorszego przypadku.
  - Cały wiersz trafia do pamięci – stąd limit kolumn. Pamięć SQLite ogranicza PRAGMA hard_heap_limit, wspólnie dla całego
    procesu; przekroczenie moduł sqlite3 zgłasza jako MemoryError, także w zapytaniu działającym obok kosztownego.
- Wiersze są formatowane w trakcie pobierania; po przekroczeniu limitu pobieranie się kończy, a wynik mówi, że jest ucięty.
- Tekst w cudzysłowie to wyłącznie nazwa (DQS wyłączone): literówka w nazwie kolumny daje błąd, a nie cichy tekst.
- Każda odpowiedź podaje początek i koniec danych każdego źródła, liczone z faktów i nagłówków, nie z dim_date,
  oraz ostrzeżenie o lukach w środku.
- Błędy to BladZapytania: gotowy tekst dla modelu, ze wskazówką lub listą widoków.
- Zmiana widoku v_ albo limitu wymaga zmiany opisu narzędzia w server.py (pilnuje tego test).

## Stan etapów
- Etapy 0, 1, 2, 3 i 4 zakończone. Pełna historia w data/nbp.db: A, B, C od 2002-01-02, złoto od 2013-01-02.
- Sprawdzone na całej historii do 2026-12-25:
  - hipoteza UNIQUE (table_type, effective_date) potwierdzona,
  - ponowne ładowanie tabeli A i części B nie wstawiło żadnego wiersza,
  - numeracja tabel A, B i C jest ciągła w każdym roku (liczba tabel = najwyższy numer).
- Etap 3: narzędzie query_sql i widok v_gold_price.
- Etap 4: kurs z poprzedniej tabeli w v_mid_rate i cena złota w USD w v_gold_price.
- README.md i LICENSE (MIT) gotowe. Instrukcja z README sprawdzona w czystym klonie (macOS, 2026-12-26),
  bez ładowania pełnej historii i bez okna Claude Desktop.

## Testy
- pytest (uv run pytest). Każda zmiana z testami.
- tests/test_readme.py wycina bloki ```sql z README.md i uruchamia je na próbce: zmiana zapytania w README = zmiana
  oczekiwanego wyniku w teście. Przykładowe wyniki w README (bloki ```text) pochodzą z data/nbp.db; test pilnuje tylko formatu
  ich nagłówka, nie wartości.
- Błąd narzędzia odbieraj w testach przez conftest.tresc_bledu: nie przechodzi, gdy ten sam tekst jest zwykłą odpowiedzią.
  tests/test_mcp.py sprawdza isError przez klienta MCP w pamięci.
- Fałszywe API (tests/conftest.py) pilnuje limitów prawdziwego: długości zakresu i /last/N. Numeruje tabele dniem roku,
  więc loader na jego danych słusznie zgłasza luki.
- Styl: uv run ruff check – ma być bez uwag. Domyślne reguły ruff w wersji ustalonej w pyproject.toml.
