# Jak magistrala uczy się odwracalnej gramatyki

[Strona projektu](../../README.md) · [In English](../en/theory.md) · [Wprowadzenie bez specjalistycznej wiedzy](guide.md) · [Specyfikacja składni](../../SYMBOLIC.md)

**Problem.** Dwa programy wymieniają raporty o ustalonej strukturze. Czy nadawca może pominąć powtarzające się nazwy pól i z czasem zmieniać skróty, zachowując gwarancję, że odbiorca odtworzy wczorajszy raport?

Magistrala uczy się **szablonów drzew z określonymi typami pól**. Szablon zachowuje strukturę wyrażenia i wyznacza miejsce oraz typ każdej wartości. Oznaczenie wersji przy skróconej wiadomości wskazuje słownik, który pozwala odczytać te pozycje. Celem jest obniżenie kosztu przekazywania tych samych informacji. Za znaczenie pól, jednostki i prawdziwość twierdzeń odpowiada aplikacja.

## 1. Oddziel przechowywanie, reprezentację i znaczenie

| Warstwa | Zadanie | Implementacja |
| --- | --- | --- |
| Aplikacja | Ustala znaczenie operatorów, jednostki, identyfikatory dowodów i dozwolone działania | [Przykładowi nadawcy](../../examples/evolve.py) |
| Interfejs | Przyjmuje metadane i treść wiadomości, udostępnia polecenia i podgląd | [Wiersz poleceń](../../bin/bus.py) i [serwer MCP](../../bin/bus-mcp.py) |
| Magazyn | Sprawdza wiadomość, nadaje numer i zachowuje pełną treść w postaci kanonicznej | [BusStore](../../bin/bus_store.py) |
| Rejestr | Zlicza przykłady, zapisuje wersje i głosy, wybiera aktywny słownik | [bus_grammar.py](../../bin/bus_grammar.py) |
| Koder, dekoder i algorytm uczenia | Analizują składnię, wyprowadzają i oceniają szablony, kodują oraz odtwarzają wyrażenia | [bus_language.py](../../bin/bus_language.py) |

Program wiersza poleceń (CLI) i serwer narzędzi dla agentów (MCP) współdzielą lokalną bazę SQLite. Przy wysyłaniu z opcją `dialect="symbolic"` można podać pełne wyrażenie albo ramkę zakodowaną przy użyciu znanego słownika. Magazyn rozwija ramkę, stosuje włączone reguły maskowania do liści tekstowych i zapisuje drzewo w zwartym formacie JSON. W tym trybie pomija automatyczne przekształcanie bloków zmiennych środowiskowych. Nazwy operatorów trafiają do słownika, dlatego warto stosować stałe, jawne etykiety, a prywatne wartości umieszczać w liściach.

Metadane wiadomości obejmują nadawcę, adresatów, temat, numer i powiązania z odpowiedziami. Algorytm uczy się tylko z treści symbolicznych. Przy odczycie symbolicznym ta sama wiadomość może uzyskać dziś inny skrót niż wczoraj. Zwykły odczyt JSON nadal zwraca treść zapisaną w bazie. Magistrala może osobno przechowywać wspólny stan, duże załączniki oraz czasowe rezerwacje zasobów. Samo odwołanie do pomiaru w wyrażeniu nie pobiera danych ani nie rezerwuje maszyny.

## 2. Zdefiniuj język

Niech $\Sigma$ oznacza zbiór nazw operatorów pasujących do wzorca `[a-z][a-z0-9_]{0,39}`. Do zbioru $A$ należą liczby skończone, napisy, wartości logiczne i wartość `null`. Term jest uporządkowanym drzewem.

```math
t=[o,x_1,\ldots,x_k],\qquad o\in\Sigma,\quad k\geq 0,\quad x_i\in A\cup T
```

Zbiór $T$ jest najmniejszym zbiorem domkniętym względem tej konstrukcji. Do przesyłania termów służą tablice JSON. Wzory i wielokropki w tym tekście opisują budowę wyrażeń. Poniżej znajduje się pełny przykład danych wejściowych.

```json
["bench",["run",49],["baseline",48],["delta",["fps_pct",12.4],["gpu_ms",-1.8]],["crashes",0],["decision","keep"],["evidence",731]]
```

Punktem odniesienia dla próby 49 jest próba 48. Liczba klatek na sekundę zmieniła się o +12,4%, a czas pracy procesora graficznego o −1,8 ms. Zero oznacza liczbę awarii w bieżącej próbie. Decyzję i identyfikator pomiarów dostarcza aplikacja.

Odwzorowanie $\sigma$ zachowuje węzły wewnętrzne, a każdy liść zastępuje oznaczeniem jego typu. Funkcja $L$ wypisuje liście od lewej do prawej. Zanim przejdzie do kolejnego dziecka węzła, odwiedza całe poddrzewo poprzedniego dziecka.

| Rodzaj liścia | Symbol | Przykład |
| --- | --- | --- |
| Liczba | `n` | `49`, `-1.8` |
| Napis | `s` | `"keep"` |
| Wartość logiczna | `b` | `true` |
| Wartość pusta | `z` | `null` |

Implementacja sprawdza wartości logiczne przed liczbami, ponieważ w Pythonie `bool` jest podklasą `int`. Dla naszego przykładu otrzymujemy następujący szablon i wektor wartości.

```json
["bench",["run","n"],["baseline","n"],["delta",["fps_pct","n"],["gpu_ms","n"]],["crashes","n"],["decision","s"],["evidence","n"]]
```

```json
[49,48,12.4,-1.8,0,"keep",731]
```

Dodatkowe pole `t` przechowuje całe zwykłe poddrzewo jako jeden argument. Aby zaproponować takie pole, algorytm musi zobaczyć przynajmniej dwa kształty dziecka na tej samej pozycji i stały kształt co najmniej jednego sąsiedniego poddrzewa. Obowiązuje ten sam próg liczby przykładów. Do wektora wartości trafia całe dziecko zamiast jego pojedynczych liści. Dekoder sprawdza poprawność termu i wstawia go bez zmian. Poniższe rozumowanie o odwracalności obejmuje więc także zmienne poddrzewa.

Pole sekwencji zastępuje ciąg dzieci o takim samym szablonie. Na przykład `["errors",["*",["error","s","n"]]]` koduje liczbę $k$, a po niej $k$ par złożonych z napisu i liczby. Licznik wyznacza dokładną liczbę zastosowań szablonu elementu. Dla $k=0$ dekoder przywraca pusty nazwany kontener. Dla $k+1$ odtwarza pierwszy element, a potem w ten sam sposób pozostałe $k$ elementów. Jedna reguła może zawierać co najwyżej jedno pole sekwencji. Znak gwiazdki jest zarezerwowany dla słowników.

Gramatyka $G=(p_0,\ldots,p_{r-1})$ jest uporządkowaną listą różnych szablonów. Jeśli $\sigma(t)=p_j$, reguła może zastąpić term $t$ tablicą $[j,L(t)_1,\ldots,L(t)_m]$. Liczba na początku tablicy odróżnia regułę od zwykłego operatora. W pierwszym słowniku z demonstracji $j=0$.

```text
@2f3914f785202df8 [0,49,48,12.4,-1.8,0,"keep",731]
```

Koder najpierw sprawdza dopasowanie całego poddrzewa zakorzenionego w odwiedzanym węźle. Jeśli korzeń nie pasuje, koder rekurencyjnie analizuje dzieci. Dzięki temu znana reguła może wystąpić wewnątrz nowej relacji.

```text
@2f3914f785202df8 ["audit",[0,49,48,12.4,-1.8,0,"keep",731]]
```

Ramkę rozpoczyna znak `@`, po którym występuje 16 pierwszych cyfr szesnastkowych skrótu SHA-256 i spacja. Dane wejściowe funkcji skrótu to napis `symbolic/1`, jeden znak LF i zwarty zapis JSON listy reguł, wszystko w UTF-8. Pusty słownik nosi nazwę `base`. Rejestr sprawdza zgodność słownika z identyfikatorem i odrzuca inną listę reguł pod zajętym identyfikatorem. Ten 64-bitowy identyfikator wybiera wersję. Nie potwierdza tożsamości nadawcy.

## 3. Udowodnij, co zachowuje dekoder

**Twierdzenie.** Dla każdego zaakceptowanego drzewa w postaci kanonicznej $t$ oraz odpowiadającego mu słownika $G$ odkodowanie wyniku kodera zwraca $t$.

```math
D_G(E_G(t))=t
```

**Dowód przez indukcję strukturalną.**

1. Koder kopiuje dziecko będące skalarem. Operator bez argumentów ma pustą listę dzieci, więc odtwarza się bez zmian.
2. Przy dopasowaniu węzła szablon $p_j$ ustala nazwy operatorów, kolejność, zagnieżdżenie i typy liści. Koder wysyła po jednej wartości na każde pole w kolejności przejścia drzewa. Dekoder wypełnia pola w tej samej kolejności. Każda wartość wraca zatem na swoje miejsce.
3. Przy braku dopasowania koder zachowuje operator i kolejność dzieci. Z założenia indukcyjnego dekoder poprawnie rekonstruuje każde dziecko, a więc również cały węzeł.
4. Jeśli ramka jest za długa lub nie daje oszczędności, koder może zwrócić kanoniczny JSON. Ponowne odczytanie tego zapisu bezpośrednio odtwarza drzewo.

Dowód dotyczy drzewa **po analizie składni i ewentualnym maskowaniu danych**. Odstępy między elementami JSON, różne sposoby zapisu tej samej liczby i zamaskowana treść mogą się zmienić. Wartości dziesiętne wymagające dokładnego zapisu przechowuj jako napisy. Dekoder zgłasza błąd przy nieznanym identyfikatorze, złej liczbie argumentów, niedopasowaniu typów lub indeksie spoza zakresu. Obowiązują limity 16 KiB na term lub ramkę, 128 węzłów i 12 poziomów poniżej korzenia.

**Kontrprzykład dla poprawności znaczenia.** Zamiana miejscami `49` i `48` nadal daje dwie liczby właściwego typu. Dekoder bezbłędnie odtworzy raport z odwróconą kolejnością prób. Kierunek porównania musi sprawdzić aplikacja. Bezstratne kodowanie samo w sobie nie dowodzi nawet, że nadawca wykonał pomiar.

## 4. Wyprowadź i wybierz gramatykę

Jeżeli użytkownik nie przypiął słownika na stałe, automatyczna ocena odbywa się po każdej kolejnej grupie 32 poprawnie wysłanych wiadomości symbolicznych. Rejestr pobiera do 128 najnowszych treści symbolicznych w kolejności numerów. Ręczne wywołanie oceny przy mniej niż 16 przykładach zwraca `insufficient_samples`.

Dla $N$ przykładów zbiór walidacyjny $V$ tworzy $\lfloor N/4\rfloor$ najnowszych wiadomości. Wcześniejsze tworzą zbiór uczący $U$. Kandydatem jest poddrzewo zawierające przynajmniej jeden zagnieżdżony term. Wsparcie wzorca wyznaczamy przez zliczenie zawierających go wiadomości.

```math
s(p)=\sum_{t\in U}\mathbf{1}\{p\in\operatorname{patterns}(t)\}
```

Cztery wystąpienia w jednej wiadomości dają **jeden** głos. Osobne wiadomości o identycznej treści mogą głosować niezależnie. Algorytm odrzuca zablokowane struktury i wymaga $s(p)\geq4$.

Niech $c$ oznacza szacowany koszt zapisanego ciągu znaków, $h(G)$ jednorazowy koszt opisu słownika, przy czym $h(\varnothing)=0$, a $E_G$ rzeczywisty koder uwzględniający prefiks wersji i możliwość zwrócenia pełnej postaci.

```math
J(G,S)=h(G)+\sum_{t\in S}c(E_G(t))
```

1. Posortuj dopuszczalne szablony malejąco według $s(p)c(p)$, gdzie $c(p)$ mierzy koszt zapisu szablonu. Remisy rozstrzyga kolejność leksykograficzna zapisów.
2. Zacznij budowę nowej gramatyki od pustego słownika. Próbuj kolejno dodawać szablony z pierwszych 24 pozycji. Zachowuj tylko te, które zmieniają zapis co najmniej jednego drzewa uczącego i ściśle zmniejszają $J(G,U)$. Zapobiega to przyjęciu zbędnej reguły wyłącznie dlatego, że zmienił się koszt ciągu znaków identyfikatora wersji. Zatrzymaj się po przyjęciu 12 reguł. Następnie przejdź po nich od końca i odrzuć każdą, której usunięcie nie zwiększa kosztu na zbiorze uczącym.
3. Na zbiorze $V$ porównaj kolejno gramatykę aktywną, pustą i nową. Wybierz najmniejszą wartość $J(G,V)$. W razie remisu pierwszeństwo ma wcześniejsza pozycja na tej liście.
4. Zakoduj i odkoduj każdy przykład z całego okna przy użyciu wybranej gramatyki. Przed aktywacją wersji porównaj kanoniczne zapisy wyników z oryginałami.

To deterministyczny algorytm zachłanny. Duża reguła może pokrywać się z kilkoma mniejszymi. Ponowne kodowanie przykładów przy każdej próbie uwzględnia to zjawisko, ale algorytm nie przeszukuje wszystkich kombinacji i kolejności. Budowanie nowej propozycji z ostatnich wiadomości pozwala usuwać przestarzałe wzorce.

Domyślna miara `lexical_proxy` zlicza ciągi liter ASCII, grupy do trzech cyfr i krótkie grupy znaków interpunkcyjnych. Dla tekstu spoza ASCII jej wynik może znacznie odbiegać od liczby tokenów modelu. Funkcja `evolve(samples, active, cost=...)` przyjmuje również własną funkcję kosztu do eksperymentów poza magistralą. W rzetelnym badaniu należy zamrozić wybrany słownik i użyć **trzeciej, wcześniej niewidzianej partii danych**. Warto zmierzyć koszt docelowym tokenizerem, uwzględniając pobieranie słowników, metadane, ponowienia i błędy wykonania zadań. Zbiór $V$ już wpłynął na wybór gramatyki.

## 5. Przelicz dwie generacje

W [demonstracji](../../examples/evolve.py) próba 49 jest oddzielnym przykładem. W 32 raportach użytych do uczenia i walidacji występują numery od 100 do 131. Kolejne 32 wiadomości dotyczą oceny zmian w kodzie.

| Moment oceny | Uczenie / walidacja | Pełne treści | Aktywny słownik przed wyborem | Nowy wariant ze słownikiem | Zwycięzca |
| --- | --- | ---: | ---: | ---: | --- |
| Po 32 wiadomościach | 24 / 8 | 424 | 424 | 326 | `bench` |
| Po 64 wiadomościach | 48 / 16 | 640 | 718 | 508 | `bench` oraz `review` |

W pierwszej generacji każdy z ośmiu raportów walidacyjnych kosztuje 53 jednostki w pełnej postaci albo 31 w ramce. Słownik kosztuje 78 jednostek. Otrzymujemy $8\cdot53=424$ oraz $78+8\cdot31=326$. Dla raportów tej długości warunek opłacalności to $78+31m<53m$. Koszt słownika zwraca się przy czwartym raporcie.

W drugiej generacji 16 najnowszych przykładów stanowią oceny kodu. Poprzedni słownik nie zawiera pasującej reguły, a jego opis wciąż kosztuje 78 jednostek. Stąd $78+16\cdot40=718$. Nowy wariant kosztuje $124+16\cdot24=508$. Wszystkie liczby w tym rachunku to wyniki wbudowanej funkcji szacującej. Dostawca modelu może naliczyć inną liczbę tokenów.

## 6. Skoordynuj równoległą pracę

Transakcja wysyłania zapisuje wiadomość i zwiększa licznik obserwacji. Po zatwierdzeniu program pobiera próbki do numeru wiadomości, która uruchomiła uczenie. Nadawca czeka na wynik obliczeń, ale drugi proces może już zapisywać wiadomości. W krótkiej transakcji przed publikacją program sprawdza aktualny słownik, przypięcie wersji, weta i najnowszą ocenę. Odrzuca spóźniony wynik, a po zmianie ustawień ponawia próbę jeden raz. Jeżeli proces zakończy się zaraz po zatwierdzeniu wiadomości, jej treść pozostanie w bazie. Uczenie można powtórzyć ręcznie lub przy kolejnym cyklu.

Koder indeksuje reguły według operatora i liczby argumentów. Przy ograniczonej liczbie i wielkości reguł dopasowanie dla drzewa o $n$ węzłach kosztuje $O(n)$ plus przetwarzanie bajtów wartości. Osobno trzeba uwzględnić wydobywanie kandydatów, ocenę wielu słowników i tokenizację.

W metadanych SQLite rejestr przechowuje niezmienne listy reguł, identyfikator aktywnej wersji, głosy i wynik ostatniej oceny. Zmiana aktywnej wersji nie wymaga przepisywania historii wiadomości.

| Zdarzenie | Reguła numer zero | Wersja |
| --- | --- | --- |
| Pierwsza generacja | Wynik testu | `2f3914f785202df8` |
| Druga generacja | Wynik testu, ocena kodu pod indeksem 1 | `cbfdc4205b0828fe` |
| Odbiorca zgłasza zastrzeżenie do wyniku testu | Ocena kodu | `ecb3cff69a3ed3ba` |

Odbiorca podaje wersję i indeks reguły. Rejestr przypisuje głos do **kształtu szablonu i agenta**. Jeden głos `fail` blokuje automatyczne użycie tego szablonu również w innych wersjach. Każdy zgłaszający musi sam wycofać swoje zastrzeżenie głosem `ok`. Po wycofaniu wszystkich sprzeciwów reguła może ponownie startować w selekcji. O jej wyborze nadal decyduje koszt. Polecenie `pin` w CLI wymusza znany słownik, również pustą wersję `base`. Głosy zebrane w czasie blokady zostaną uwzględnione po poleceniu `resume`, które wznawia automatyczny wybór.

Odczyt symboliczny zwraca strony od najstarszej wiadomości i domyślnie działa jako podgląd. Aby pobrać następną stronę, ustaw `since` na numer ostatniej otrzymanej wiadomości. Jawna aktualizacja przesuwa tylko kursor wybranego widoku bez filtrów. Skrzynka i widok ogólny mają osobne kursory. Odczytane pytanie pozostaje otwarte do czasu właściwej odpowiedzi albo anulowania przez autora. [Format adaptacyjny](../../SYMBOLIC.md#adaptive-pages) porównuje koszt całych stron wraz z metadanymi i ewentualnym słownikiem. Krótka ramka może opłacać się dopiero wtedy, gdy wiele wierszy dzieli jeden identyfikator słownika. Kursor wskazuje postęp odczytu. Nie poświadcza, że zewnętrzną operację wykonano dokładnie raz.

## 7. Odtwórz eksperyment

Uruchom polecenia w głównym katalogu projektu w powłoce POSIX lub PowerShell 7.3+ z Pythonem 3.11 albo 3.13. Jeżeli katalog `grammar-lab` już istnieje, wybierz nową nazwę i użyj jej we wszystkich poleceniach.

```sh
python -I examples/evolve.py --dir grammar-lab
python -I bin/bus.py grammar history --dir grammar-lab
python -I bin/bus.py grammar show --dir grammar-lab --version 2f3914f785202df8
python -I bin/bus.py grammar decode --dir grammar-lab --body '@2f3914f785202df8 [0,49,48,12.4,-1.8,0,"keep",731]'
python -I bin/bus.py grammar preview --dir grammar-lab
python -I -m unittest discover -s tests -p test_symbolic.py -v
```

Po demonstracji `history` wskazuje 64 obserwacje i jeden zablokowany wzorzec. Ostatnia automatyczna ocena opisuje drugą generację. Aktywny słownik uwzględnia późniejsze weto. Polecenie `decode` nadal zwraca pełny raport z próby 49. W ramach próby negatywnej zamień w ramce `"keep"` na `true`. Dekoder powinien odrzucić wartość o błędnym typie.

[Przejrzyj testy](../../tests/test_symbolic.py) · [Skorzystaj z CLI i MCP](../../SYMBOLIC.md) · [Przeczytaj protokół agentów](../../PROTOCOL.md)

## 7. Koszt całej odpowiedzi

Niech $r$ oznacza koszt zwartego JSON w postaci kanonicznej, a $w$ koszt innego wariantu. W formacie adaptacyjnym różnica $r-w$ musi wynosić co najmniej 8 jednostek oraz co najmniej $0{,}05r$. Liczba bajtów UTF-8 nie może wzrosnąć. W pojedynczym wierszu `row1` pola mają stałe pozycje, dokładne wartości domyślne są odtwarzane, a pola dodatkowe przekazywane osobno. Koszt obejmuje także słownik, jeśli odbiorca go potrzebuje. Jest to oszacowanie, które może odbiegać od wyniku tokenizera konkretnego modelu.

[Próba porównawcza](../../examples/comprehension.py) wykorzystuje 20 pytań. Dwaj czytelnicy otrzymują każde pytanie w różnych formatach. Ocenie podlegają odpowiedzi wraz z typami wartości i liczba użyć dekodera. Taki pomiar uzupełnia dowód odwracalności o sprawdzenie interpretacji przez model.

## Hybrid v1

Niech $T$ oznacza treść po zastosowaniu skonfigurowanych reguł maskowania danych i ujednoliceniu końców wierszy. Skaner dzieli ją na kolejne sekcje $S_1,\ldots,S_n$. Każdy wiersz trafia do dokładnie jednej sekcji wraz ze swoim zakończeniem. Stąd $S_1\cdots S_n=T$. Identyfikator `s3` dotyczy jednej wiadomości i wersji skanera.

Karta jest projekcją oznaczonych linii. Dwa teksty z takimi samymi liniami mogą zawierać różne dowody. Projekcja nie jest więc różnowartościowa. Wszystkie sekcje można pobrać z bazy. Przeczenie zapisane w polu `!condition` trafia na kartę dosłownie. Jego zgodność ze stanem faktycznym ocenia czytelnik.

### Zapis raportu

Zapisz w pliku `raport.md` taki tekst w UTF-8.

```markdown
!decision Wstrzymać wydanie
!ask lee powtórz pomiar
!metric p95 18.40 ms
!condition Nie wydawaj, dopóki p95 przy zimnym starcie nie spadnie poniżej 16 ms.
!blocker P1 cache.cc:43 przekracza limit
!conflict -
!unknown Temperatura podczas drugiej próby

## Pomiar
    próba 1    18.10 ms
    próba 2    18.40 ms
```

Zacznij znacznik w pierwszej kolumnie, poza blokiem kodu. Każdy fakt zajmuje jeden fizyczny wiersz. Przed zwykłym akapitem wstaw pusty wiersz. Limit wszystkich zaznaczonych linii wraz z zakończeniami wynosi 1600 bajtów UTF-8.

- Podaj `!decision` lub `!goal` oraz jedno `!ask`. Jeśli nie oczekujesz działania, wpisz `!ask -`. Przy wymaganej odpowiedzi podaj konkretne zadanie.
- Podaj `!blocker`, `!conflict` i `!unknown`. Dla kilku pozycji powtórz znacznik. Pojedynczy myślnik oznacza, że autor nie zna takiego problemu. Otwarte blokery i sprzeczności wykluczają werdykt `GO` lub `ACCEPT`.
- Opcjonalne `!metric` zawiera unikalną nazwę, liczbę i jednostkę. Użyj kropki dziesiętnej. Pomiar bazowy i nowy można nazwać `p95.base` i `p95.trial`. Dodaj warunki w `!condition` oraz odwołania w `!ref`.

```sh
python -I bin/bus.py send --dir .review --from ana --to lee --topic latency --act req --needs-reply true --verdict BLOCKED --dialect hybrid --body-file raport.md
python -I bin/bus.py read --dir .review --agent lee --pending-only --format hybrid
python -I bin/bus.py sections --dir .review "1:?cache.cc:43" "1:*"
```

Przy odczycie `partial: true` oznacza niepełną treść. Mapa `sections` podaje liczbę bajtów i początek sekcji. Lista `check` wskazuje miejsca z wyrazami takimi jak P1. Mapa `evidence` dołącza całe krótkie sekcje do łącznego limitu 600 bajtów. W pozostałych przypadkach użyj np. `sections 7:s2,s4 "8:?p95"`. W MCP służy do tego `bus_sections(items=["7:s2,s4","8:?p95"])`. Podgląd nie przesuwa kursora. Starsze teksty otrzymują indeks bez automatycznego werdyktu.

Program zwraca pełny tekst krótkich wiadomości do 1200 bajtów lub gdy podgląd kosztowałby co najmniej 70% bajtów pełnego wiersza JSON. Koszt w tokenach zależy od modelu. W [ćwiczeniu](../../examples/hybrid_trial.py) porównaj koszty podglądu, pytań i doczytanych fragmentów z kosztem pełnego odczytu przy tej samej poprawności decyzji.

W zwykłym tekście automatyczna deduplikacja zapisuje pozycje wstawionych odsyłaczy oraz oryginalne warianty konfiguracji. Przejście po tych pozycjach od lewej do prawej odtwarza $T$, również wcześniejsze wartości nadpisanych zmiennych. Własne odsyłacze autora pozostają bez zmian. Dane poufne trzeba zamaskować przed zapisem. Informacje utracone przez starszą wersję można odzyskać tylko z oryginału. Ponowny import pomija pliki o tej samej nazwie i treści, jeśli ich skrót zapisała już ta wersja programu.
