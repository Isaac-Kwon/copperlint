---
translates: 223fd30cf867
---

# Planner-Agent

copperlint trennt die Layout-Arbeit in *Planen* und *Platzieren* (siehe [Warum copperlint](../philosophy.md)). Der Planner
ist der Agent, der entscheidet, was das Board braucht: Er liest die Schaltplan-Fakten und die Datenblätter und schreibt
[Design Intent](intent.md), den eine Person freigibt. Der Placer, der Bauteile verschiebt, kommt später und arbeitet mit
dem, was Sie freigegeben haben.

## Was der Planner tut

1. Öffnet das Board (offline, er schreibt nie in Ihre Datei) und liest die Bauteile, die gespeicherten Datenblätter, Entwürfe
   der Proposer und die Regeln, die etwas nicht beurteilen konnten.
2. Wählt die kritischen Bauteile aus: Wandler, Spannungsreferenzen, Regler, Taktquellen, Steckverbinder, empfindliche Analogschaltungen.
3. Bittet Sie, das Datenblatt jedes dieser Bauteile hinzuzufügen, und liest dann die Layout-Seiten.
4. Macht aus den Hinweisen Einträge: Gruppen, Anker, Grenzwerte und Randbedingungen pro Bauteil sowie die Mixed-Signal-Abschnitte
   (`data_converters`, `references`, `ground_domains`, `clocks`, `regulators`, ...). Jeder Grenzwert hat eine
   Quellenangabe: das Dokument, die Seite und ein von dort kopiertes Zitat. copperlint prüft, ob das Zitat auf der Seite steht
   und die Zahl enthält, und lehnt den Eintrag andernfalls ab.
5. Schreibt sie als `status: proposed` und sagt Ihnen, welche Sie zuerst freigeben sollten und warum.

Er gibt nie frei, ändert nie einen freigegebenen Eintrag, verschiebt nie ein Bauteil und lädt nie Dokumente herunter. Ein Wert,
den das Datenblatt nicht nennt, bleibt eine Frage an Sie oder wird mit `(heuristic)` gekennzeichnet, wo er nur eine strukturelle
Entscheidung ist; die Standardwerte der Regeln bleiben in der Zwischenzeit in Kraft.

Auf einem großen Board (80 oder mehr bewegliche Bauteile) schreibt der Planner auch den Montageplan: welche Bauteile zusammen
aufgebaut werden, in welcher Reihenfolge und wo auf dem Board sie liegen. Siehe [Ein großes Board planen](planning.md).

## Den Skill installieren

Das Repository liefert einen Skill für Claude Code mit (andere Agenten können dieselben Dateien lesen). Am einfachsten: Öffnen Sie im
copperlint-Fenster den Tab **Agents**, drücken Sie *Connect a coding agent* und dann *Install the skills* und *Add copperlint
to Claude Code*. Im Terminal installieren Sie ihn in Ihrem Skills-Ordner:

```bash
copperlint install-skills            # copies skills/* to ~/.claude/skills
copperlint install-skills --print-dir
copperlint install-skills --dest DIR --force   # --force overwrites the files of a skill that exists
```

Ein vorhandener Skill wird übersprungen, außer Sie geben `--force` an. Der Skill heißt
`copperlint-planner`; er wird bei Anfragen wie „plan this board“, „propose design intent“ oder „read the
datasheet for layout limits“ ausgelöst.

## Claude Code verbinden

Der Tab Agents des Fensters erledigt das mit einem Knopf (siehe oben). Im Terminal:

```bash
claude mcp add copperlint -- copperlint mcp-stdio
```

`copperlint mcp-config` gibt die Konfiguration für andere Clients aus. Der Server bietet die Planner-Tools
(`get_planner_context`, `propose_intent`) und den Prompt `plan_board`, der die Argumente `session_id`,
`board_path` und `focus` akzeptiert. In Claude Code erscheint `plan_board` als Slash-Befehl des Servers. Siehe
[Daemon und MCP](daemon-mcp.md).

## Ein erster Prompt

Bei geschlossenem oder geöffnetem KiCad, im Ordner Ihres Projekts:

```text
Plan this board with copperlint: board.kicad_pcb. Start with the ADC and its reference.
List the critical parts and which datasheets you need; I will add them.
```

oder verwenden Sie den Prompt: `/mcp__copperlint__plan_board` mit `board_path` und `focus`. Fügen Sie jedes Datenblatt hinzu, wenn
danach gefragt wird: Drücken Sie im Tab Flow des Fensters *Add datasheets*, dann neben dem Bauteil *Add its PDF*, und wählen Sie die
heruntergeladene Datei. Im Terminal:

```bash
copperlint documents add ads1115.pdf --mpn ADS1115
```

## Wie ein guter Vorschlag aussieht

- Wenige Einträge, jeder mit einer Begründung. Ein mit Quelle belegter Grenzwert weicht aus einem genannten Grund vom Regel-Standard ab.
- Jeder Grenzwert und jede Randbedingung hat `citations` mit einer Seitenangabe und einem Zitat, die Sie öffnen und nachlesen können.
- Rollen (Wandler-Pins, Spannungsreferenz, Masse-Domänen, Taktquellen) folgen der Pin-Tabelle des Datenblatts, nicht nur den
  Netznamen.
- Vermutungen sind mit `(heuristic)` gekennzeichnet; fehlende Zahlen werden als erforderliche Eingabe aufgelistet, statt erfunden zu werden.
- Die Schlussmeldung nennt, was zuerst freizugeben ist, was unsicher ist und was fehlt.

## Prüfen und freigeben

Der Vorschlag ist eine Datei, standardmäßig `copperlint/design_intent.yaml` neben dem Board. Vorgeschlagene Einträge ändern kein
Lint-Ergebnis. Im Tab Flow des Fensters zeigt *Review and approve the plan* jeden vorgeschlagenen Eintrag mit seiner Begründung,
den zitierten Seiten und dem, was die Prüfung gefunden hat; haken Sie an, womit Sie einverstanden sind, und drücken Sie *Approve
selected*. Im Terminal:

```bash
copperlint intent check   --intent copperlint/design_intent.yaml --board board.kicad_pcb
copperlint documents cited --intent copperlint/design_intent.yaml --board board.kicad_pcb
copperlint intent approve --intent copperlint/design_intent.yaml --board board.kicad_pcb \
    --by "Your Name" limits/U1_REF_DECAP groups/BUCK
```

`documents cited` listet auf, welche Einträge welche Seiten zitieren, sodass Sie die Seite öffnen und das Zitat lesen können.
Geben Sie frei, womit Sie einverstanden sind; bearbeiten oder löschen Sie den Rest in der Datei. Sobald Einträge freigegeben
sind, starten Sie den Placer (den Prompt `place_board`, die MCP-Schleife oder `copperlint place`), und der Bericht beurteilt das
Board anhand dieser Einträge.

Eine vollständige Sitzung mit echter Tool-Ausgabe liegt im Repository unter `examples/planner/`.
