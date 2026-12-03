# M1.90 · BT-/RUN-Ergebnisparität

## Reproduktion

Python 3.11 aus dem AiAgents-Checkout verwenden. Vor den Tests die Entwicklungsabhängigkeiten synchronisieren.

```powershell
# Aus AiAgents
.venv311/Scripts/python.exe -m pip install -r aktien_oop/requirements-dev.txt

# Aus automation-agents
$env:AI_AGENTS_ROOT = (Resolve-Path ../AiAgents).Path
$env:AKTIEN_OOP_AP2A_PACKAGE = Join-Path $env:AI_AGENTS_ROOT "artifacts/m180-datastore-ap2a/sha256-e05daa9e3b4cb43f630945434632de0dd3e2f1a2d3d1108245c543039af7e14e"
$env:AKTIEN_OOP_BRK_B_FIXTURE = Join-Path $env:AI_AGENTS_ROOT "artifacts/m180-yahoo-qualification"
$env:M180_REFERENCE_DIR = $env:AKTIEN_OOP_BRK_B_FIXTURE
$proof = Join-Path $env:AI_AGENTS_ROOT (".venv311/m190-" + [guid]::NewGuid().ToString("N"))
../AiAgents/.venv311/Scripts/python.exe -B -m pytest tests/unit/scripts tests/unit/infrastructure/storage tests/unit/agents/test_bt_run_agent.py -o addopts="" -q -rs -p no:cacheprovider --basetemp=$proof
```

Die M1.20-Isolation kopiert die gepinnten Pakete und legt die Ergebnisse unter dem frischen Testverzeichnis ab. Pro Profil enthält `m190-evidence.json` die Sollaktion und beide Entscheidungsbundles samt effektiver Konfiguration, Datenbelegen, Vorzustand und Ergebnis. Die Dumps enthalten Scores, Ränge, Selektion und Zielgewichte. `m190-accounting-evidence.json` enthält die sechs bestätigten Modellbewertungen. Ohne eines der lokalen Pakete wird die dafür zuständige Prüfung übersprungen und der entsprechende Nachweis bleibt offen.

## Legacy-Modell mit AP2a

Der BT berechnet pro Profil eine Sequenz. RUN setzt sie aus dem eigenen persistenten Bestand fort. Beide starten explizit mit 100 % synthetischem Cash. Der separate AO-Übergabetest übernimmt einen bestätigten BT-Bestand samt ursprünglichem Signal für den nächsten RUN-Termin. Ein regulär fehlender RUN-Snapshot ist weiterhin unbekannt.

Die Laufkonfiguration legt unter anderem monatliche Cadence, 800 Kalendertage Kursfenster, 260 Sitzungen Mindesthistorie, Score-/Volatilitätsfenster 200/63, angepasstes Strategie-Close, Puffer 3, 9 maximale aktive Titel, Sektorlimit 2, Gap-Schwelle 0,12, Friction 0,0015, Rundung 0,01, Cap 0,20 sowie Gebühren, Slippage und Cash-Zins von null fest. Top K 15, Gate-Policy und Cash-Option stammen aus dem jeweiligen Profil. Bei eingeschaltetem Gate gilt der unveränderte SMA200 auf dem nichtadjustierten `^GSPC`-Close. Kursrollen, Zeitfenster und Preis-Hashes werden je Ereignis geprüft.

| Signal | XNYS-Ausführung | Conservative v1 | Balanced v1 | Offensive v1 |
| --- | --- | --- | --- | --- |
| 31.08.2023 | 01.09.2023 | PROCEED · Cash → A · 1 / 0,20 / 1 | PROCEED · Cash → A · 1 / 0,20 / 1 | PROCEED · Cash → A · 1 / 0,20 / 1 |
| 29.09.2023 | 02.10.2023 | PROCEED · A → A · 0 / 0 / 0 | PROCEED · A → A · 0 / 0 / 0 | PROCEED · A → A · 0 / 0 / 0 |
| 31.10.2023 | 01.11.2023 | SELL · A → Cash · 1 / 0,20 / 1 | HOLD · A → A · 0 / 0 / 0 | PROCEED · A → A · 0 / 0 / 0 |
| 30.11.2023 | 01.12.2023 | PROCEED · Cash → B · 1 / 0,20 / 1 | PROCEED · A → A · 0 / 0 / 0 | PROCEED · A → A · 0 / 0 / 0 |

Die Aktionen sind Soll und Ist für BT und RUN. Die drei Zahlen sind Rohturnover, gedeckelter Legacy-Turnover und D4-Turnover. D4-Kosten sind in allen zwölf Fällen null. Die Gebührenbuchung im Legacy-BT und die RUN-Kostenschätzung haben weiterhin ihre jeweiligen Verträge.

- A enthält AAPL, APD, CAT, CVX, HD, JNJ, JPM, MSFT und PG zu jeweils 1/9.
- B enthält AAPL, AMT, APD, DUK, HD, JPM, MSFT, PG und VZ zu jeweils 1/9.
- Cash bezeichnet ein explizites Zielgewicht von 1,0.

Ereignisdaten, Kursbelege, Zuordnung, Ränge und Selektion werden auf Gleichheit geprüft. Die Toleranz von 1e-12 absolut ohne relative Toleranz für Gewichte, Scores und Raten deckt die CSV-Rundung über Neustarts ab. Vor D6 bleibt der erste RUN-Zustand bytegleich und es findet keine Ausführungspreisabfrage statt. Ab D6 entsteht genau ein bestätigter Snapshot. Die Wiederholung bestätigt ihn nicht erneut.

## Qualifizierte BRK-B-Buchhaltung

`Backtester.run(qualified_accounting=…)` bewertet eine zusammenhängende Sequenz je Sitzung. `Runner.run(qualified_accounting=…)` beobachtet einzelne Sitzungen und führt den jeweils bestätigten Zustand fort. Beide lesen die genehmigten Kurse durch den qualifizierten Reader. Der Test liefert die Modellpläne als Fixture-Eingabe. Es gibt keinen neuen NAV-CLI-Modus. Manifest und Referenzergebnis sind separat per SHA-256 gepinnt. BT und RUN stimmen bei Buchungsobjekten exakt überein. Für den Vergleich mit dem eingefrorenen USD-Referenzergebnis gilt 1e-10 absolut.

| Tag | Ereignis | BRK-B-Stück | Cash USD | NAV USD |
| --- | --- | ---: | ---: | ---: |
| 07.02.2025 | Start | 0 | 10.000,00 | 10.000,00 |
| 10.02.2025 | Einstieg | 13,82478677925 | 3.500,00 | 10.000,00 |
| 11.02.2025 | HOLD | 13,82478677925 | 3.500,00 | 10.033,73247974 |
| 12.02.2025 | Bewertung | 13,82478677925 | 3.500,00 | 10.021,56666738 |
| 13.02.2025 | Bewertung | 13,82478677925 | 3.500,00 | 10.142,67179956 |
| 14.02.2025 | Liquidation | 0 | 10.120,28414722 | 10.120,28414722 |

Bei der Liquidation fallen 6,63022949 USD Gebühr und 3,31511475 USD Slippage an. Die anderen Buchungen haben Kosten null. D6-Pending wird vor jeder Buchung geprüft. AP2a bleibt ein Forschungsdatenstand. Historische Anbieterstände, breite NAV-Qualifikation und Corporate Actions liegen außerhalb dieses Nachweises.
