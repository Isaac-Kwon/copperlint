---
translates: 61afa63023dd
---

# Warum copperlint

## Das Problem

Coding-Agenten können bereits einen Schaltplan zeichnen, Bauteile auswählen und sie mit ERC, Netzlisten und SPICE prüfen. Beim
anschließenden PCB-Layout geraten sie ins Stocken. Die Urteile, die ein Board funktionieren lassen, sind selten aufgeschrieben.
Entwickler tragen sie im Kopf: diesen Entkopplungskondensator an jenen Pin setzen, die heiße Schleife (Hot Loop) klein halten, den digitalen
Rückstrom vom ADC-Eingang fernhalten, die Referenz dorthin setzen, wo sich das Board nicht verbiegt. Ein KI-Agent, der „das Board
layouten“ soll, hat nichts, womit er seine Arbeit prüfen kann – und der Entwickler, der sie prüfen muss, ebenso wenig.

copperlint geht von einer These aus: **Alles, was ein Entwickler beim Floorplanning und Routing beurteilt, kann zu einem
Kriterium werden, das eine Maschine prüft.** Sobald diese Kriterien existieren, lässt sich die Layout-Arbeit aufteilen,
automatisieren und prüfen.

## Prinzipien

### 1. Der Lint ist die einzige Quelle der Wahrheit

Jede Platzierungs- und Routing-Regel lebt im Lint, mit stabiler ID, einem Messwert, einem Grenzwert und der Quelle dieses
Grenzwerts. Keine Regel existiert nur in einem Solver, einem Prompt oder den Überlegungen eines Agenten. Ganz gleich, wer oder was die Bauteile
platziert – eine Person, ein Agent oder der Solver –, wird am selben Bericht gemessen. Ein Urteil, das eine Maschine noch nicht prüfen
kann, erscheint trotzdem in jedem Bericht als MANUAL-Punkt, bis eine Person es bestätigt; so bleibt nichts stillschweigend außen vor.

### 2. Mit Urteilsvermögen planen, mit dem Lint platzieren

*Was das Board braucht* festzulegen und *Bauteile zu verschieben, bis es das hat*, sind verschiedene Aufgaben, und copperlint hält
sie getrennt:

| | Planner | Placer |
| --- | --- | --- |
| Frage | Was muss auf diesem Board gelten, und wie streng? | Wohin kommt jedes Bauteil, damit es gilt? |
| Arbeitsgrundlage | Schaltplan, Datenblätter, Applikationsschriften, die Ziele des Entwicklers | Der freigegebene Intent und der Lint-Bericht |
| Ergebnis | Design Intent: Gruppen, Anker, Grenzwerte, Randbedingungen, jeweils mit Beleg | Verschiebungen, Drehungen, Seitenwechsel als rückgängig machbare Schritte |
| Typischer Akteur | Ein leistungsfähiger Coding-Agent mit dem Entwickler | Der deterministische Placer, ein günstigeres oder lokales Modell, ein Agent, eine Person |
| Kostenprofil | Wenige Aufrufe, viel Überlegung | Viele kleine Schritte, schnelles Feedback |

Der Planner liest die Datenblätter: Das Datenblatt eines Wandlers kann einen kürzeren Entkopplungsabstand verlangen als der
allgemeine Standardwert, und der Planner hält das als Grenzwert pro Instanz mit Quellenangabe fest. Die Standardwerte decken den
allgemeinen Fall ab; der Planner passt sie an die realen Bauteile an.

Der Placer braucht kein eigenes Urteilsvermögen, weil das Urteil bereits im freigegebenen Intent und im Lint steckt. So findet das
aufwendige Nachdenken einmal statt, während die wiederkehrende Arbeit von etwas Günstigem und Vorhersagbarem erledigt wird – und Sie
können einen Placer durch einen anderen ersetzen und beide am selben Score vergleichen.

### 3. Der Entwickler gibt frei; die Tools schlagen vor

Agenten, Proposer und der Label-Miner *schlagen* Intent-Einträge nur *vor*, jeweils mit dem zugehörigen Beleg. Ein Vorschlag ändert
kein Lint-Ergebnis, bis eine Person ihn freigibt, und ein Agent ändert nie einen freigegebenen Eintrag. Live-Änderungen in KiCad
sind Commits, die Sie rückgängig machen können; ein Schritt, der eine HARD-Verletzung hinzufügen würde, wird zurückgesetzt,
gesperrte Footprints werden nie verschoben, und Ihre Board-Datei wird nie direkt geschrieben: Offline-Ausgaben gehen immer in
eine separate Kopie.

### 4. Ehrliche Zahlen

Ein Befund nennt, was gemessen wurde, gegen welchen Grenzwert und woher der Grenzwert stammt. Eine Zahl ohne geprüfte Quelle wird
mit `(heuristic)` gekennzeichnet oder muss als Eingabe angegeben werden. Eine Prüfung, die etwas nicht messen kann, meldet ein
„unbekannt“, statt es durchzuwinken. Berichte sind deterministisch: Gleiche Eingaben liefern einen byteidentischen Bericht, sodass
eine Änderung im Bericht immer eine Änderung am Board oder an den Regeln bedeutet.

### 5. Sichtbar in KiCad, lokal auf Ihrem Rechner

Die Prüfung findet dort statt, wo das Board ist: Befunde als Overlays in KiCad, das Dashboard auf einem zweiten Bildschirm, die
Auswahl in beide Richtungen synchronisiert. Alles läuft auf Ihrem Rechner; Board-Daten gehen nirgendwohin außer an einen
LLM-Endpunkt, den Sie selbst konfiguriert haben.

## Wie die Bausteine den Prinzipien zugeordnet sind

```text
 datasheets, goals ──> Planner (agent + engineer) ──> design intent (proposed)
                                                          │  engineer approves
                                                          v
 board ──> facts ──> LINT  <── approved intent + fab profile
                      │  score, findings, fixes
                      v
              Placer (solver / agent / person) ──> undoable steps in KiCad, or a separate copy
```

- [Design Intent](guide/intent.md) ist das Ergebnis des Planners und wird vom Entwickler freigegeben; der
  [Planner-Agent](guide/planner.md) ist derjenige, der ihn vorschlägt.
- [Lint und Berichte](guide/lint.md) sind die einzige Quelle der Wahrheit.
- Der [Placer](guide/placer.md), der [Placer-Agent](guide/placer-agent.md) und die
  [MCP-Tools](guide/daemon-mcp.md) sind austauschbare Placer.
- Das [KiCad-Plugin und Dashboard](guide/plugin-dashboard.md) ist der Ort, an dem der Entwickler zusieht und prüft.
- Zum Ausprobieren an einem Board beginnen Sie mit dem [Schnellstart in KiCad](guide/quickstart-kicad.md).
