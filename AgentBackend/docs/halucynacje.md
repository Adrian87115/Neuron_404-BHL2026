# Jak ograniczyliśmy halucynacje w DroNet

**W skrócie:** agent rozumie poprawnie 99% poleceń operatora (134/135), a w ostatnim pomiarze żadna jego
odpowiedź nie zawierała zmyślonej danej. Na starcie było 91% i pojedyncze zmyślenia. Wynik dotyczy lokalnego
modelu `qwen3.5:9b` na laptopie, bez internetu.

## Zasada: model nie jest źródłem faktów

Fakty pochodzą z bazy danych i z symulatora dronów. Model językowy tylko wybiera narzędzia i streszcza wyniki.

- **Pozycje i incydenty:** współrzędne biorą się z telemetrii dronów, a incydenty z analizy zdjęć zapisanej w
  SQLite. Model nie podaje żadnej pozycji od siebie.
- **Plan działań:** model odwołuje się do incydentów tylko przez numer (`#3`). Tabelę ze współrzędnymi kod
  dokleja prosto z bazy. Każde zalecenie musi mieć cytat `[źródło: plik.md#Sekcja]`, a kod sprawdza, czy taka
  sekcja istnieje w bazie wiedzy. Zgłasza też zalecenia bez cytatu i współrzędne spoza bazy.
- **Alerty i raporty:** powstają z szablonów wypełnianych danymi z bazy, bez udziału modelu. Dzięki temu są
  natychmiastowe i nie mogą niczego wymyślić.

## Pięć warstw ochrony

1. **Stan podany modelowi wprost.** Przed każdą wiadomością model dostaje krótką migawkę z bazy: drony (z
   potoczną nazwą, np. `drone-2 (dwójka)`), granice obszaru lotów, incydenty z ich współrzędnymi i adres mapy.
   Model nie musi zgadywać, bo ma dane.
2. **Narzędzia sprawdzają polecenia.** Nieistniejący dron albo punkt poza obszarem kończy się błędem, a nie
   ruchem drona.
3. **Akcja bez wywołania narzędzia.** Jeśli odpowiedź mówi „skierowałem drona”, a narzędzie nie zostało
   wywołane, kod daje modelowi jedną rundę na faktyczne wywołanie. Pytania („czy mam skierować…?”) się nie
   liczą.
4. **Weryfikator faktów.** Każda precyzyjna liczba (np. współrzędne) i każdy link w odpowiedzi muszą
   występować w migawce stanu albo w wynikach narzędzi. Zaokrąglenie jest dozwolone (52.2247 zamiast
   52.22471), wymyślona wartość nie. Model dostaje jedną rundę poprawki. Jeśli dane nadal się nie zgadzają,
   operator widzi ostrzeżenie: „⚠️ tych danych nie ma w bazie, sprawdź je”.
5. **Krótki prompt i niska temperatura (0.3).** Przy długiej liście zasad model 9B częściej deklarował
   działanie, zamiast wywołać narzędzie.

Warstwy 3 i 4 to zwykły kod, nie prośba do modelu, więc działają za każdym razem.

## Jak to zmierzyliśmy

Zestaw 45 naturalnych poleceń po polsku (`eval/cases.jsonl`): kierunki, incydenty, współrzędne, zdjęcia, plan,
pytania, literówki i potoczne nazwy dronów („wysli dwojke na polnoc”) oraz pułapki („wyślij drona 7”, „wyślij
drony nad Kraków”). Skrypt `scripts/eval_agent.py` puszcza je przez ten sam kod, który działa w JetBrains Air,
i sprawdza każde wywołanie narzędzia: dron, kierunek, incydent, punkt. Każde polecenie szło 3 razy, bo model
nie zawsze odpowiada tak samo.

| Etap | Trafność | Halucynacje, które wykryliśmy |
|---|---|---|
| Start | 91% (41/45) | „Wyślij drony nad Kraków” → drony do centrum obszaru i odpowiedź „skierowano do centrum Krakowa”; „dwójka” czytana jako „dwa drony” |
| Potoczne nazwy dronów, granice obszaru | 97% (131/135) | 1 raz na 3: zmyślony adres mapy (`https://dro.net/dashboard`) i zmyślone współrzędne pożaru (52.238 zamiast 52.22471) |
| Fakty w migawce stanu i weryfikator | **99% (134/135)** | brak: jedyna wpadka to dopytanie operatora o numer incydentu |

Mediana czasu odpowiedzi: 1,8 s na polecenie.

## Ograniczenia

- Weryfikator sprawdza liczby i linki, nie zwykły tekst: nie wyłapie np. błędnej nazwy ulicy.
- Pomiar idzie na stałym, sztucznym stanie (3 drony, 4 incydenty), nie na zapisie prawdziwej akcji.
