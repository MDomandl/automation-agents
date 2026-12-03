# Arbeitsanweisungen

- `automation-agents` orchestriert BT/RUN. Die Fachlogik gehört in `aktien_oop`. Maßgeblich sind die [Entwicklungsregeln](docs/dev-guidelines.md#architecture-rules) und die [Systemgrenze im Schwester-Checkout](../AiAgents/aktien_oop/docs/architecture.md).
- Bei fachlich relevanten Unklarheiten vor der Implementierung nachfragen. Änderungen auf den Auftrag begrenzen. Pull Requests niemals automatisch mergen.
- Für Paper-Betrieb gelten die [Sicherheitsgrenzen und menschliche Prüfung](docs/paper_runner_workflow.md#sicherheitsgrenzen). Zum Einstieg bei Bedarf [Projektstatus](docs/project-status.md) oder [Testvorgaben](docs/dev-guidelines.md#testing) lesen.

## Kontext und Übergabe

- Mit bekannten Pfaden, Symbolen und Dokumentabschnitten beginnen. Suchen auf betroffene Verzeichnisse begrenzen, zuerst Treffer statt ganzer Dateien ausgeben und Logs auf Ergebnis und relevante Fehler kürzen. Historische Reports, Daten und Sicherungen nur bei konkretem Aufgabenbezug laden.
- Vor Compaction, Session- oder Agentenwechsel einen kopierbaren Markdown-Block im Chat sichern und ihn beim Wechsel als Startnachricht verwenden. Übergaben normalerweise auf maximal 300 Wörter begrenzen. Komplexe Aufgaben können mehr Platz erfordern.

### Übergabeformat

- Checkout — je betroffenem Repository Name, Worktree-Pfad, Branch, verifizierter HEAD und relevante lokale Änderungen
- Auftrag und Scope — Ziel, Abnahmekriterium, Grenzen und offene Freigaben
- Erledigt — abgeschlossene Schritte und Ergebnisse
- Einstiegspunkte — repo-relative Pfade und Symbole oder Dokumentabschnitte
- Entscheidungen — Beschluss und kurzer Grund
- Verifikation — Test- oder Prüfbefehl, Ergebnis und geprüfter Stand. Ausgelassene Prüfungen mit Grund angeben.
- Offene Findings — Auswirkung, Beleg und gegebenenfalls Blocker
- Nächster Schritt — eine konkrete Aktion mit erwartetem Ergebnis

### Wechsel und Wiederaufnahme

- **Manuelle Compaction:** Am nächsten stabilen Zwischenstand erwägen, wenn alte Analysen oder Logs den Kontext dominieren, der nächste Schritt viel Kontext benötigt oder etwa 150.000 Kontext-Tokens erreicht sind. Die Tokenzahl ist ein experimenteller Richtwert.
- **Neue Session:** Für ein klar abgegrenztes neues Arbeitspaket, einen Checkout-Wechsel oder die Fortsetzung nach einer Unterbrechung.
- **Agentenwechsel:** Für einen unabhängigen Review, eine benötigte Fähigkeit oder wegen der Verfügbarkeit des Clients.
- **Wiederaufnahme:** Die `AGENTS.md` des Ziel-Checkouts verwenden. Falls sie im Startkontext fehlt, gezielt lesen. Branch, HEAD und relevante lokale Änderungen einmal abgleichen. Bei unverändertem Arbeitsstand an den genannten Einstiegspunkten fortsetzen. Eine erneute Bestandsaufnahme entfällt. Bei Abweichungen die betroffenen Diffs, Befunde und Prüfnachweise gezielt prüfen.
- **Schutzvorgaben:** Die Regeln des Ziel-Checkouts und die Schutzvorgaben der Zielsession anwenden. Freigaben und Berechtigungen früherer Sessions vor ihrer Nutzung auf Gültigkeit und Geltungsbereich prüfen.
