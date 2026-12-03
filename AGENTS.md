# Arbeitsanweisungen

- `automation-agents` orchestriert BT/RUN. Die Fachlogik gehört in `aktien_oop`. Maßgeblich sind die [Entwicklungsregeln](docs/dev-guidelines.md#architecture-rules) und die [Systemgrenze im Schwester-Checkout](../AiAgents/aktien_oop/docs/architecture.md).
- Bei fachlich relevanten Unklarheiten vor der Implementierung nachfragen. Änderungen auf den Auftrag begrenzen. Pull Requests niemals automatisch mergen.
- Für Paper-Betrieb gelten die [Sicherheitsgrenzen und menschliche Prüfung](docs/paper_runner_workflow.md#sicherheitsgrenzen). Zum Einstieg bei Bedarf [Projektstatus](docs/project-status.md) oder [Testvorgaben](docs/dev-guidelines.md#testing) lesen.
- Kontext nach Aufgabenbezug beschaffen. Große Dokumente abschnittsweise lesen und Such- und Tool-Ausgaben begrenzen. Historische Reports, Daten und Sicherungen nur bei konkretem Aufgabenbezug einbeziehen.
- Vor Session-Wechsel oder Compaction eine kurze Übergabe sichern: Repository und verifizierte Revision, Ziel, relevante Pfade oder Symbole, erledigte Arbeit und Prüfergebnisse, offene Punkte und nächster Schritt.
