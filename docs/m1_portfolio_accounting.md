# M1.80 – Modellbuchhaltung mit synthetischen Kursen

## Kursdaten und freigegebener Umfang

Der vorhandene BT- und RUN-Pfad verwendet tägliche Yahoo-Kurse über
`yfinance`. Beide Aufrufe übergeben `auto_adjust` entsprechend ihrer
Konfiguration. Die Bewertungsmatrizen enthalten anschließend Schlusskurse
je Ticker. Sie belegen weder die Kurswährung je Titel noch eine vollständige
Abdeckung von Dividenden und Splits oder die historische Version eines Kurses.
Die D6-Grenze schützt die Sitzungszuordnung und verhindert die Verwendung
eines noch ausstehenden Tagesabschlusses. Der bestehende M1.50-Nachweis
kennzeichnet historische Anbieterversionen ausdrücklich als ungeprüft.

Yahoo verwendet Splits und Dividenden für die adjustierten Reihen.
`auto_adjust=False` schaltet die Adjustierung durch yfinance aus.
Damit ist weder der Einheitenbezug eines älteren Yahoo-Schlusskurses
noch die Vollständigkeit der Ereignisdaten für den gehaltenen Zeitraum
belegt. Ein Preis auf rückwirkend veränderter Stückbasis kann nicht
mit einem fortgeführten Mengenbestand verrechnet werden. Eine adjustierte
Dividendenwirkung und eine zusätzliche Cashgutschrift könnten sich doppeln.
[Yahoo-Kursmethodik](https://help.yahoo.com/kb/SLN28256.html)
· [Yahoo-Historie](https://help.yahoo.com/kb/finance/historical-prices-adjusted-close-sln2311.html)
· [yfinance-Parameter](https://ranaroussi.github.io/yfinance/reference/api/yfinance.download.html)
· [M1.50-Nachweis](m1_rebalance_timing.md)

Die fachliche Entscheidung lässt BT und RUN für diesen Datenbestand auf
dem bestehenden Legacy-Pfad. Der gemeinsame Kern ist für synthetische
Schlusskurse mit bekannter XNYS-Sitzung und gemeinsamer Währung geprüft.
Eine Datenanbindung muss
vor einer Erweiterung Preisbasis, gemeinsame Währung, Datenverfügbarkeit
und Ereignisabdeckung nachweisen. Der Buchungskern erhebt diese Nachweise
nicht selbst. Die Legacy-Kostenannahmen und M1.60-Diagnose bleiben erhalten.

## Rechenweg des Kerns

- Ein datierter Anfangszustand enthält Mengen und einen Cashbetrag in einer
  expliziten Währung. Eine Erstanlage kann mit beliebigem positivem
  Cashkapital gestartet werden. Gewichtsdaten sind kein Zustandseingang.
- Die Bewertung verwendet `NAV = Cash + Σ(Menge × Schlusskurs)`.
  Die Mengen bleiben zwischen Rebalances konstant. Cash verzinst sich
  standardmäßig mit null. Ein positiver Effektivjahreszins wird pro XNYS-Sitzung
  mit Exponent `1/252` auf den vorhandenen Cashbetrag angewandt. Die
  Ausgangssitzung wird nicht erneut verzinst.
- Der Zielvorschlag wird kopiert und eingefroren. Der synthetische
  Friction-Test speist die bewerteten Signalgewichte in die bestehende
  Friction-Regel ein und vergleicht mit den späteren Ausführungsgewichten.
  Der Buchungskern berechnet das Ziel am Ausführungsschluss nicht neu.
- Bei fälligem Ereignis gelten die validierten Kurse der festgelegten
  D6-Sitzung. D4 verwendet die halbe L1-Differenz der Vorhandels- und
  Zielgewichte einschließlich Cash. Ordergebühr und Slippage verwenden
  getrennte, explizite Basispunktsätze. Nullwerte sind gültig. Der Kern
  modelliert keinen zusätzlichen Spread und verwendet den Schlusskurs
  ohne weiteren Slippage-Aufschlag für die Modellmengen.
- Beide Kosten werden einmal vom Vorhandels-NAV abgezogen. Die Zielgewichte
  werden auf den Rest-NAV angewandt. Kauf- und Verkaufsbeträge ergeben sich
  aus den Mengendeltas. Die Buchung gleicht NAV und Cashfluss ab und erzeugt
  keinen negativen Cashbestand. Nicht repräsentierbare Mengen oder Cashflüsse
  brechen die Buchung ab. HOLD erhält die Mengen. SELL liquidiert in Cash.
- Vor Kursverfügbarkeit entsteht keine Buchung. Der Kern lässt den
  Eingangszustand unverändert und liefert für ein bestätigtes Modellereignis
  einen neuen Zustand. Die Kombination aus Signal- und Ausführungstag
  identifiziert das Modellereignis. Derselbe oder ein älterer
  Ausführungstag wird auf dem fortgeschriebenen Zustand abgewiesen.
  Transaktionale Speicherung und Wiederherstellung aus persistenten
  Snapshots sind Teil einer späteren Anbindung.
