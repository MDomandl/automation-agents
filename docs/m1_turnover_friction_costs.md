# M1.70 – Turnover, Friction und Kosten

Grundlage ist D4 im [freigegebenen M1.10-Berechnungsvertrag](https://github.com/MDomandl/agentic-software-development-cookbook/blob/d1e4b0adb33c3916fbf93c85979ed46740400f17/docs/aktien-oop-m1-calculation-contract.md#k4--roh-turnover-cap-und-transaktionskosten).

## Berechnungsreihenfolge

1. BT und RUN bestimmen aus denselben wirksamen Eingaben im gemeinsamen Core
   die Zielgewichte. Die Begrenzung der Anzahl aktiver Namen und ihre
   Normalisierung liegen vor Friction. `weight_round_step` und
   `friction_eps_pct` sind im aktuellen Core inaktiv. Die auf zwei Stellen
   gerundete RUN-Prozentanzeige ist kein Eingang für aktuelle Snapshots.
   Alte Snapshots mit ausschließlich `allocation_pct` behalten diese
   dokumentierte Quelle.
2. Der Core vergleicht je Titel den absoluten Abstand zum Vorbestand.
   Bei einem Abstand strikt unter `friction_eps` übernimmt er zunächst das
   alte Gewicht. Danach normiert er das verbleibende Budget einmal.
   Ein dabei zunächst unterdrückter Titel kann im Endgewicht mitdriften.
   Im RUN-Friction-Dump beschreibt `suppressed_exact` die Entscheidung vor
   der Normalisierung. `weight_after_friction` und `final_weight`
   weisen die beiden Stufen aus. Bei HOLD und SELL läuft der Core nicht.
3. An einem validierten Modell-Ausführungsschluss summiert BT oder RUN
   die absoluten Deltas über die Vereinigung der Titel. Die Division durch
   zwei ergibt Turnover. Gewichtete Cash-Einträge werden einbezogen.
   Kauf- und Verkaufsvorschläge folgen aus den Änderungen der Endgewichte
   und behalten die vorhandene Anzeigetoleranz. Ein Cap ändert keine Position.
   Ausstehende oder wegen fehlender Kurse unbestätigte Ereignisse buchen
   keine Kosten und ersetzen keinen Runner-Snapshot.

## Werte in den Artefakten

| Feld | Bedeutung |
| --- | --- |
| `turnover_raw` | Halbe L1 über die überlieferten Gewichtsvektoren. Der historische BT-Startvektor ist leer. RUN lässt den Wert bei unbekanntem Vorbestand leer. |
| `turnover_eff` | Legacy-Wert `min(turnover_raw, cap)` bei positivem Cap. Bei 0 bleibt der Rohwert. Der historische BT-CSV-Wert `turnover` verwendet dieselbe Konvention. |
| `turnover_d4` | Unbegrenzte halbe L1 auf vollständigen Aktien- und Cash-Gewichten. BT kennt das explizite Modellstartkapital und den modellinternen Flat-Zustand nach SELL als 100 % Cash. Eine bestätigte Liquidation hat diagnostisch ein Cash-Ziel. Ohne vollständiges Budget fehlt der Wert. HOLD bei bekanntem Bestand hat ohne Umschichtung den Wert 0. Legacy-Snapshots sind keine driftend bewerteten Vorhandelsbestände. |
| `cost_d4_estimate` | Hypothetischer Anteil des Vorhandels-NAV aus `turnover_d4 × (cost_bps + slippage_bps) / 10000`. |
| `cost_booked`, BT-CSV `trade_cost` | Im bestehenden BT-Modell einmal am bestätigten Ausführungsschluss belasteter Kostenanteil nach Legacy-Cap. RUN bucht keine Kosten. |

Die Kostenbasis wird im Konfigurationsnachweis mit ihrem Berechnungspfad
ausgewiesen. BT lädt für Kosten weiterhin CLI vor TOML-Root vor Default
10/5 bps. RUN verwendet ohne explizite Programminputs 0/0 bps.
Die alten `[limits]`-Deklarationen aktivieren in den Loadern keine bps.
Die unterschiedlichen Friction-Defaults der Basiskonfigurationen
bleiben sichtbar. Gleiche Eingaben müssen für einen Vergleich ausdrücklich
belegt werden.

## Offene Abnahmegrenze

Bei vollständiger Umschichtung von 60 % und 30 bps ergibt die D4-Formel
0,0018. Der Legacy-BT-Cap 0,20 führt im bisherigen Modell zu 0,0006.
Bei Erstanlage aus 100 % Modell-Cash ergibt dieselbe D4-Formel 0,003.
Die D4-Schätzung ist vom bestehenden Equity-Abzug getrennt.

Die Gebührenfinanzierung und die modellwirksame D4-Kostenbuchung werden
wie freigegeben gemeinsam mit dem bewerteten Bestand in M1.80 entschieden.
Ein Einmalabzug vom Vorhandels-NAV mit anschließender proportionaler
Allokation des Rest-NAV erhält die Zielprozente. Eine Belastung ausschließlich
des Ziel-Cash benötigt bei Vollinvestition eine zusätzliche Regel und
verändert bei Teil-Cash die Endgewichte. Die Endabnahme erfordert außerdem
die bewerteten Vorhandelsbestände und den selbstfinanzierenden Cash/NAV-Pfad
aus M1.80. Die bisherige BT-Kostenbuchung bleibt bis zur Klärung ein
Legacy-Ergebnis. Vollständige BT-/RUN-Ergebnisparität gehört zu M1.90.
