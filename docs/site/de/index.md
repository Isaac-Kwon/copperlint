---
translates: dda3d5719095
---

# copperlint

copperlint macht aus den Platzierungsregeln, die PCB-Entwickler im Kopf haben, Prüfungen, die eine Maschine ausführen kann.
Es prüft ein KiCad-Board per Lint, meldet jeden Befund mit dem Messwert und dem Grenzwert, gegen den er beurteilt
wurde, und liefert die zugehörigen Werkzeuge: einen deterministischen Placer, eine KiCad-Bridge mit Live-Overlays und einen
MCP-Server, damit Coding-Agenten den Bericht lesen und nach denselben Regeln Änderungen vorschlagen können.

## Einbindung in KiCad

```text
 KiCad board (.kicad_pcb)  --read-only-->  copperlint lint  -->  report (JSON)  -->  viewer / dashboard
        ^                                        |
        | undoable IPC commits                   +--> placer: writes a separate copy of the board
        |                                        +--> .kicad_dru export: managed block of custom rules
 copperlint daemon  <---- MCP (stdio) ---- coding agents
```

- **Lint** liest eine `.kicad_pcb`-Datei und schreibt nie in sie. Der Bericht ist deterministisch: Gleiche Eingaben liefern
  einen byteidentischen Berichtsinhalt.
- **Regeln** sind HARD (ein Fehler, der behoben werden muss) oder SOFT (ein Kostenwert, der gesenkt werden soll), sowie
  MANUAL-Punkte, die eine Beurteilung durch eine Person erfordern und in jedem Bericht als bestätigt oder unbestätigt erscheinen.
  Siehe die [Regelreferenz](rules/index.md).
- **Design Intent** (Entwurfsabsicht) ist eine YAML-Datei, in der der Entwickler festhält,
  was das Board leisten soll (ein Agent trägt es als Vorschlag ein): Gruppen, Anker, Grenzwerte, Randbedingungen. Es werden nur Einträge verwendet, die eine Person
  freigegeben hat. Siehe [Design Intent](guide/intent.md).
- **Live-Änderungen** an einem geöffneten Board laufen als Commits über die IPC-API von KiCad, sodass jeder Schritt ein
  einzelner Undo-Eintrag ist. Offline-Ausgaben werden immer in eine separate Kopie geschrieben. In KiCad oder per Intent gesperrte
  Footprints werden nie verschoben.
- **Alles bleibt auf Ihrem Rechner.** Daemon und Dashboard binden sich an die Loopback-Schnittstelle und benötigen ein
  sitzungsspezifisches Token.

## Installation

copperlint benötigt Python 3.11 oder neuer und wird mit [uv](https://docs.astral.sh/uv/) verwaltet. Im Checkout des
Repositorys:

```bash
uv sync
uv run copperlint --help
```

Der Befehl `lint` benötigt nur die Board-Datei. `lint --drc` benötigt zusätzlich `kicad-cli` im `PATH`.
Die Live-Bridge benötigt ein laufendes KiCad mit aktivierter IPC-API (die Abhängigkeitsgruppe `live`, standardmäßig installiert).

Für Windows wird es außerdem eine [Desktop-App](guide/desktop-app.md) mit Installationsprogramm geben; ihr erstes
Release ist noch nicht veröffentlicht.

## Schnellstart

```bash
uv run copperlint lint path/to/board.kicad_pcb --summary
```

Der Befehl gibt den Score, die Befunde je Regel und die wichtigsten Befunde aus. Der Exit-Code ist `0`, wenn keine HARD-Verletzung
vorliegt, `1` bei mindestens einer und `2` bei einem Aufruf- oder Eingabefehler. Ohne `--summary` wird der vollständige
JSON-Bericht ausgegeben; mit `-o report.json` wird er in eine Datei geschrieben, die Sie im [Berichts-Viewer](demo/index.md) öffnen können.

Verwendung direkt in KiCad (Befunde live, Overlays, ein Coding-Agent an der geöffneten Platine): [Schnellstart: copperlint in KiCad verwenden](guide/quickstart-kicad.md).

Nächste Schritte: [Lint und Berichte](guide/lint.md), danach [Design Intent](guide/intent.md).
