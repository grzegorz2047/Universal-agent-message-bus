# Jak dwaj agenci przekazują wynik testu

[Strona projektu](../../README.md) · [In English](../en/guide.md) · [Wersja dla studentów matematyki i informatyki](theory.md)

Jeden program przeprowadza test. Drugi ocenia, czy wynik uzasadnia pozostawienie zmiany. Oba muszą wiedzieć, **którą próbę wykonano, z czym ją porównano i gdzie są pomiary**. Jeśli wymienią kilkaset raportów, kilkaset razy powtórzą te same nazwy pól.

Ten projekt daje programom wspólne miejsce na wiadomości. Potrafi też nauczyć się krótszego zapisu raportów o podobnej budowie. Żeby prześledzić przykład, nie trzeba niczego instalować.

## 1. Przeczytaj jeden raport

Wyobraź sobie zespół, który pracuje nad płynnością animacji. Po kolejnym teście otrzymuje taki raport.

> Porównaliśmy próbę 49 z próbą 48. Animacja wyświetlała o 12,4% więcej klatek na sekundę. Procesor graficzny potrzebował o 1,8 milisekundy mniej na każdą klatkę. Program działał bez awarii. Proponujemy zachować zmianę. Pomiary zapisaliśmy pod numerem 731.

Zespół ustala wspólną kolejność i nazwy pól. W zapisie używanym przez program pełna treść raportu wygląda tak.

```json
["bench",["run",49],["baseline",48],["delta",["fps_pct",12.4],["gpu_ms",-1.8]],["crashes",0],["decision","keep"],["evidence",731]]
```

W nawiasach kwadratowych znajdziesz nazwę pola i jego zawartość. Na przykład `["baseline",48]` wskazuje wcześniejszą próbę. Grupa `delta` zawiera **zmiany** dwóch wielkości. Z kolei `crashes` podaje liczbę awarii w próbie 49. W liczbach dziesiętnych program używa kropki.

## 2. Prześledź drogę wiadomości

**Agent** to program, który może wykonać zadanie, przekazać wynik albo poprosić inny program o pomoc. Może korzystać z modelu sztucznej inteligencji. Do tej demonstracji wystarczą zwykłe programy napisane w Pythonie.

1. Nadawca podaje adresata, temat i treść raportu. Informacje o adresacie i temacie pełnią funkcję koperty. System nadaje wiadomości numer.
2. **Magistrala wiadomości**, nazywana w projekcie *bus*, zapisuje pełny raport w lokalnym pliku `bus.db`. Plikiem zarządza program SQLite. Obaj agenci korzystają z tego samego katalogu na jednym komputerze.
3. Odbiorca prosi o wiadomości skierowane do niego. Może je przejrzeć, zaznaczyć miejsce zakończenia lektury zakładką zwaną *kursorem* albo odszukać starsze wyniki. Przeczytanie prośby i wykonanie zadania to osobne czynności.
4. Gdy odbiorca potrzebuje szczegółów, sięga do wskazanego źródła. Numer 731 jest tu przykładowy. W rzeczywistym projekcie zespół musi powiązać taki numer z konkretnym zapisem pomiarów, który nie zmieni się z czasem.

Człowiek może obsługiwać program z terminala, czyli okna do wpisywania poleceń. Aplikacja AI może korzystać z tych samych funkcji przez MCP, czyli uzgodniony sposób wywoływania narzędzi. Obie drogi prowadzą do tej samej bazy.

## 3. Zobacz, czego uczy się program

Pomyśl o papierowym formularzu. Nagłówki pozostają takie same, a każdego dnia ktoś wpisuje nowe liczby. Program rozpoznaje, które nagłówki się powtarzają i w jakiej kolejności występują. **Słownik** przechowuje puste formularze. **Reguła gramatyki** opisuje jeden formularz i rodzaj danych, które można wpisać w każde wolne miejsce.

Po rozpoznaniu układu raportu program może zapisać ten sam wynik znacznie krócej.

```text
@2f3914f785202df8 [0,49,48,12.4,-1.8,0,"keep",731]
```

| Fragment | Jak go odczytać |
| --- | --- |
| `@2f3914f785202df8` | Otwórz dokładnie tę wersję słownika. |
| Pierwsze `0` | Wybierz pierwszy formularz. Program numeruje je od zera. |
| `49,48` | Porównaj próbę 49 z próbą 48. |
| `12.4,-1.8` | Odczytaj zmianę liczby klatek na sekundę w procentach oraz zmianę czasu pracy procesora graficznego w milisekundach. |
| Drugie `0` | Podczas nowej próby wystąpiło zero awarii. |
| `"keep",731` | Nadawca proponuje zachować zmianę. Pomiary mają numer 731. |

**Spróbuj samodzielnie.** Co by się zmieniło, gdyby zamiast drugiego zera wpisać `2`? Raport mówiłby o dwóch awariach podczas próby 49. Pierwsze zero nadal wskazywałoby ten sam formularz.

## 4. Sprawdź, kiedy skrót się opłaca

Przekazanie pustego formularza też zajmuje miejsce. Krótką prośbę taką jak `["verify",7]`, czyli „sprawdź hipotezę 7”, często taniej przesłać w całości.

- Co 32 wiadomości w języku symbolicznym program analizuje do 128 ostatnich przykładów. Pomija wiadomości w pozostałych formatach.
- Przy pierwszym podejściu szuka wzorców w 24 raportach. Odkłada osiem najnowszych, żeby na nich sprawdzić przydatność skrótów. Wzorzec musi wystąpić w co najmniej czterech różnych wiadomościach z pierwszej grupy.
- Na ośmiu odłożonych raportach program porównuje trzy możliwości. Może zachować obecny słownik, przyjąć nowy albo używać pełnych wiadomości. W obliczeniach uwzględnia jednorazowe przekazanie słownika oraz oznaczenie wersji przy każdym skrócie.
- Przed przyjęciem wyniku program odtwarza wszystkie 32 raporty i sprawdza każdą nazwę oraz wartość. Jeśli skrócenie pojedynczego raportu nie przynosi oszczędności, pozostawia jego pełną postać.

W demonstracji osiem odłożonych raportów kosztuje w pełnej postaci 424 umowne jednostki. Skróty kosztują 248 jednostek, a słownik 78. Razem to 326. Program szacuje w ten sposób długość zapisu. Poszczególne usługi AI inaczej dzielą tekst na części zwane *tokenami*. Rachunek zależy też od tego, jak często odbiorca musi pobierać słownik.

## 5. Co się stanie, gdy zmieni się rodzaj raportów?

Kolejne 32 wiadomości dotyczą oceny zmian w kodzie. Program rozpoznaje drugi formularz. Załóżmy teraz, że odbiorca zgłasza trudność z interpretacją pierwszego. System wycofuje tę regułę z automatycznego użycia. W nowym słowniku formularz numer zero może już oznaczać ocenę kodu.

**Stara wiadomość nadal wskazuje stary słownik.** Dzięki temu wiadomo, co znaczą oba zera z naszego przykładu. Jeśli odbiorca nie ma wskazanej wersji, powinien poprosić o pełny raport. Gdyby zgadywał na podstawie najnowszego formularza, mógłby pomylić wynik pomiaru z oceną kodu.

Osoba obsługująca system może tymczasowo zablokować zmianę słownika. Program zapisze wówczas zastrzeżenia i uwzględni je po wznowieniu automatycznego wyboru. Każdy agent może wycofać tylko własne zastrzeżenie. Skrót musi potem ponownie wykazać swoją przydatność.

## 6. Co pozostaje do oceny człowieka?

- **Jednostki i znaczenie.** Jeśli nadawca wpisze sekundy w pole przeznaczone na milisekundy, program może bezbłędnie skopiować liczbę, a wniosek nadal będzie błędny. Gdy zmienia się znaczenie pola, nadaj mu nową nazwę.
- **Dowody i decyzje.** Propozycja zachowania zmiany sama nie wprowadza jej do projektu. Odbiorca musi sprawdzić pomiary i swoje uprawnienia.
- **Wspólna praca.** Agenci mogą na pewien czas zarezerwować maszynę, zapisać aktualny wynik pod wspólną nazwą i przechowywać duży plik z pomiarami w jednym miejscu. Programy korzystające z maszyny muszą przestrzegać rezerwacji.
- **Prywatność.** Osoby mające dostęp do bazy mogą odczytać pełne raporty. Skrót nie zapewnia poufności. Do nauki warto używać danych przykładowych. Demonstracja działa lokalnie. Podłączona osobno usługa AI może otrzymać dane odczytane przez jej agenta.

## 7. Obejrzyj demonstrację

Jeśli masz Pythona 3.11 lub 3.13, otwórz terminal w katalogu zawierającym plik README projektu i wpisz poniższe polecenie. Jeżeli w Twoim systemie Python nazywa się `python3`, użyj tej nazwy.

```sh
python -I examples/evolve.py
```

Program tworzy tymczasową bazę, którą usuwa po zakończeniu. Nie wymaga konta ani internetu. Wśród liczb zwróć uwagę na poniższe wiersze.

| Napis na ekranie | Co właśnie się wydarzyło |
| --- | --- |
| `Original` | Program pokazuje pełny raport z próby 49. Ten przykład pozostaje poza zbiorem użytym do nauki. |
| `Generation 1` i `Encoded` | Z 32 raportów program wyprowadza formularz i stosuje go do próby 49. |
| `Generation 2` | Kolejne 32 wiadomości wprowadzają formularz oceny kodu. |
| `Veto` i `Active` | Symulowany odbiorca zgłasza zastrzeżenie. Aktywny pozostaje tylko formularz oceny kodu. |
| `OK: old frame decodes exactly after evolution and veto.` | Program odtworzył pełną treść raportu z próby 49 bez zmian. |

[Prześledź obliczenia i dowód](theory.md) · [Sprawdź polecenia programu](../../SYMBOLIC.md) · [Zobacz kod demonstracji](../../examples/evolve.py)

## Co się stanie po przerwie w pracy

Jeśli model przeczyta pytanie i zamknie program, po ponownym uruchomieniu znajdzie je na liście spraw oczekujących w `status`. Potwierdzenie odbioru nadal pozostawia pytanie otwarte. Odpowiedź powiązana z numerem pytania zamyka sprawę, a autor może ją też wycofać. Skrzynka i widok całej rozmowy zapamiętują osobno miejsca, w których skończyliśmy czytać.

Przy wielu podobnych raportach program potrafi zapisać powtarzające się pola raz dla całej grupy. Jeśli zmienia się cała sekcja raportu, może wstawić ją w formularz w jednym miejscu. Format `adaptive` porównuje koszt kilku zapisów. Przy krótkiej wiadomości może wybrać zwykłą listę. Przykład można uruchomić poleceniem `python -I examples/pages.py`.

## Gdy kilka osób odpowiada na jedno pytanie

A prosi B i C o sprawdzenie kompilacji. Po odpowiedzi B sprawa pozostaje otwarta dla C. Jeśli wystarczy jedna odpowiedź, A wysyła pytanie do `all`. Zestaw odbiorców wskazanych imiennie nie zmienia się po dołączeniu nowego uczestnika.

Po przerwie polecenie `read --agent c --pending-only` odnajduje także pytania, które C już przeczytał. Pole `in_reply_to` wskazuje, do której wypowiedzi C się odnosi. Opcjonalne `--closes 12,17` oznacza, że w tej wiadomości C załatwia dokładnie sprawy 12 i 17. Jeśli ktoś był szybszy przy pytaniu do wszystkich, druga odpowiedź nadal zostaje w historii.

Raport może zawierać dowolną liczbę błędów w granicach rozmiaru wiadomości. Wspólny formularz zapisuje liczbę wpisów, a potem ich wartości w kolejności. Gdy błędów nie ma, wpis `["errors"]` oznacza pustą listę błędów. Każdy term ma nazwę, więc samo `[]` nie jest wiadomością.

[Ćwiczenie z trzema uczestnikami](../../README.md#resuming-a-session--wznawianie-sesji) · [Próba rozumienia wiadomości](../../examples/comprehension.py)

## Raporty hybrydowe

Wyobraź sobie raport z tysiącem wierszy dziennika. Lee chce wiedzieć, czy można wydać program. Autor oznacza w raporcie kilka linijek, na przykład `!metric p95 18.40 ms` i `!condition Nie wydawaj bez pomiaru poniżej 16 ms przy zimnym starcie.` Czytelnik widzi na krótkiej karcie dokładnie te same słowa i liczby. Wie też, w jakich warunkach obowiązuje podany próg.

Autor może coś przeoczyć. W [raporcie nr 3 z ćwiczenia](../../README.md#hybrid-reports--raporty-hybrydowe) wpisał `!blocker -`, choć w wynikach kontroli nadal widnieje otwarty błąd. W raporcie nr 5 podobny błąd został już usunięty. Oznaczenie P1 podpowiada, gdzie zajrzeć. Zdanie obok wyjaśnia, co się stało.

Gdy widzisz `partial: true`, część treści pozostaje nieprzeczytana. Możesz otworzyć wybrany fragment, wyszukać frazę albo pobrać cały tekst poleceniem `sections "3:*"`. Po podglądzie wiadomość pozostaje w skrzynce na tej samej pozycji. [Zobacz, jak napisać raport](theory.md#hybrid-v1).
