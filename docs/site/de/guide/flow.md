---
translates: 8521f8155252
---

# Vom Schaltplan zur platzierten Platine

Ihr Schaltplan ist fertig, und Sie möchten ein platziertes Board. copperlint führt das Board durch zehn Stufen, von den
Bauteilen des Schaltplans bis zu einer Platzierung, die KiCads DRC besteht, und zeigt jederzeit, welche Stufe als Nächstes
kommt und wie sie geht: in KiCad, im copperlint-Fenster, auf der Kommandozeile oder über einen Coding-Agenten. Jede Stufe, die bei Ihnen liegt, hat im copperlint-Fenster einen Knopf; ein
Terminal brauchen Sie nie. Die Befehle gibt es für alle, die lieber eines benutzen.

Sie können bei jeder Stufe beginnen. Der Status einer Stufe wird aus dem gelesen, was vorhanden ist (das Board, die
[Intent-Datei](intent.md), der Dokumentenspeicher, der letzte Lint und DRC), nie aus einem Protokoll dessen, was gelaufen
ist. Ein Plan, den ein anderer Planner geschrieben hat, von Hand platzierte Bauteile, eine letzte Woche gezeichnete
Kontur: All das zählt genauso wie hier geleistete Arbeit.

## Die Stufen

| # | Stufe | Erledigt, wenn | Wer sie erledigt |
| --- | --- | --- | --- |
| 1 | Bauteile aus dem Schaltplan | das Board hat Bauteile und Netze | Sie, in KiCad: Tools > Update PCB from Schematic (F8) |
| 2 | Board-Kontur | es gibt eine geschlossene Edge.Cuts-Kontur | Sie, in KiCad |
| 3 | Fertigerprofil (optional) | die Intent-Datei nennt `project.fab_profile` | Sie: *Choose a fab profile* im Fenster |
| 4 | Datenblätter (optional) | jede IC-Bauteilgruppe hat ein gespeichertes Datenblatt | Sie: *Add datasheets* im Fenster |
| 5 | Plan | die Intent-Datei hat Einträge | der [Planner-Agent](planner.md) oder ein anderswo erstellter Plan |
| 6 | Plan freigeben | kein vorgeschlagener Eintrag ist übrig und die Datei hat keine Fehler | **nur Sie**: *Review and approve the plan* im Fenster |
| 7 | Erste Platzierung | jedes bewegliche Bauteil liegt auf dem Board, jeder Randstecker an seinem Rand | der [Placer](placer.md) |
| 8 | HARD-Befunde beseitigen | der Lint-Bericht hat keinen HARD-Befund | der Placer, der [Placer-Agent](placer-agent.md) oder Sie |
| 9 | Randstecker | die Kontur läuft um jede Steckerzunge herum | Sie, in KiCad (offline: eine platzierte Kopie) |
| 10 | DRC-Prüfung | KiCads DRC besteht für diese Platzierung | copperlint startet `kicad-cli` |

Jeder Status ist einer von: *erledigt*, *zu tun*, *optional* (lohnt sich, aber nichts wartet darauf), *wartend* (eine
frühere Stufe, die sie braucht, ist nicht erledigt; der Ablauf sagt, welche) oder *übersprungen*. Die **aktuelle** Stufe
ist die erste, die zu tun ist oder wartet. Ist keine mehr übrig, ist das Board platziert und geprüft, und als Nächstes kommt
das Routing in KiCad.

Neue Bauteile dürfen nach der Aktualisierung aus dem Schaltplan irgendwo neben dem Board liegen: Die erste Platzierung setzt
sie darauf. Ein Randstecker, dessen Footprint eine eigene Edge.Cuts-Zunge trägt (eine PCIe- oder M.2-Kartenkante), wird mit
nach außen zeigender Zunge an den Board-Rand gesetzt.

## Wo Sie es sehen

**Im copperlint-Fenster.** Der Tab **Flow** listet die Stufen mit ihrem Status; die aktuelle ist aufgeklappt. Eine Zeile
unter der Kopfleiste nennt auf jedem Tab die nächste Stufe. Knöpfe erledigen, was das Fenster in einer Stufe selbst kann: ein
Fertigerprofil wählen, Datenblätter hinzufügen, einen Plan importieren, den Plan prüfen und freigeben, den Placer und den DRC
starten. Schritte in KiCad und in einem Coding-Agenten sind in Worten beschrieben (ein Prompt hat einen Knopf zum Kopieren);
die Terminal-Befehle sind unter *Other ways* eingeklappt. Tragen Sie einmal oberhalb der Liste Ihren Namen ein: Er wird bei
jedem Überspringen und jeder Freigabe festgehalten.

**Auf der Kommandozeile.**

```bash
copperlint flow BOARD.kicad_pcb            # wo das Board steht und wie die nächste Stufe geht
copperlint flow BOARD.kicad_pcb --drc      # zusätzlich KiCads DRC für die letzte Stufe ausführen
copperlint flow BOARD.kicad_pcb --json     # dasselbe als JSON (Schema copperlint/flow@0)
```

```text
  [done]  1. Parts from the schematic
              41 parts, 27 nets.
  [done]  2. Board outline
              The board has a closed Edge.Cuts outline.
  [opt ]  3. Fab profile
              No fab profile: the rule defaults are used for clearances.
  ...
> [todo]  5. Plan (design intent)
              No design intent yet: the placer would follow the rule defaults only.
  [wait]  6. Approve the plan
              Nothing to approve yet.
  ...
Next: Plan (design intent)
  - Plan with a coding agent:
      In Claude Code: /mcp__copperlint__plan_board (the copperlint-planner skill). It writes
      proposed entries only.
  - Import a plan made elsewhere:
      copperlint intent propose-merge --intent copperlint/design_intent.yaml --board BOARD.kicad_pcb
        --from PLAN.yaml --write
  - or skip it: copperlint flow BOARD.kicad_pcb --skip plan --by NAME
```

**Über einen Coding-Agenten.** Das MCP-Tool `get_flow` liefert dieselben Stufen (ohne die Knöpfe des Fensters), und
`run_placer` startet den Placer. Der Prompt `zero_to_placing` (in Claude Code: `/mcp__copperlint__zero_to_placing`) führt
einen Agenten ab dem erreichten Stand durch die Stufen und hält dort an, wo Sie entscheiden: Er gibt nie Intent frei und
überspringt nie eine Stufe. Der Skill `copperlint-flow` vermittelt dasselbe. Um Claude Code zu verbinden, öffnen Sie den Tab **Agents** des Fensters und
drücken *Connect a coding agent*: Ein Knopf fügt copperlint zu Claude Code hinzu, ein anderer installiert die Skills (im
Terminal: `claude mcp add` und `copperlint install-skills`, siehe [Planner](planner.md)).

## In der Mitte beginnen

**Ein Plan von einem anderen Planner.** Jedes Werkzeug, das eine `copperlint/intent@0`-Datei schreibt, kann den Plan
erstellen. Holen Sie ihn als vorgeschlagene Einträge herein und geben Sie dann frei, was Sie für richtig halten. Im Fenster: *Import a plan file* in der Plan-Stufe fragt nach der
YAML-Datei, zeigt, was sich ändern würde, und schreibt sie, wenn Sie *Bring the plan in* drücken; danach *Review and approve
the plan*. Im Terminal:

```bash
copperlint intent propose-merge --board BOARD.kicad_pcb --from PLAN.yaml          # zeigen, was sich ändert
copperlint intent propose-merge --board BOARD.kicad_pcb --from PLAN.yaml --write  # zusammenführen
copperlint intent approve --board BOARD.kicad_pcb --by "IHR NAME" groups/BUCK anchors/J1
```

Auf dem Weg herein wird nichts freigegeben: Die Zusammenführung übernimmt Einträge mit `status: proposed` und weist mit
Begründung jeden Eintrag ab, der bereits freigegeben ankommt oder einen freigegebenen ändern würde. Der Prompt
`zero_to_placing` nimmt den Pfad des Plans als `plan_path` und führt ihn in der Plan-Stufe zusammen.

**Ein von Hand platziertes Board.** Die erste Platzierung ist erledigt, sobald jedes bewegliche Bauteil auf dem Board liegt;
der Ablauf geht mit den HARD-Befunden weiter.

**Ohne eine Stufe weitermachen.** Fertigerprofil, Datenblätter, Plan, Freigabe, Randstecker und DRC-Prüfung lassen sich
überspringen; Bauteile, Kontur, Platzierung und HARD-Befunde nicht. Überspringen ist die Handlung einer Person und hält fest,
wer und wann: Drücken Sie im Fenster *Skip this stage* oder gehen Sie im Terminal so vor:

```bash
copperlint flow BOARD.kicad_pcb --skip plan --by "IHR NAME" --note "die Regel-Standardwerte reichen hier"
copperlint flow BOARD.kicad_pcb --unskip plan
```

Übersprungene Stufen stehen in `copperlint/flow.yaml` neben dem Board (Schema `copperlint/flow-state@0`). Eine
Agenten-Sitzung kann diese Datei nicht schreiben. Eine erledigte Stufe bleibt erledigt, egal was in der Datei steht.

<a id="review-and-approve-in-the-window"></a>

## Im Fenster prüfen und freigeben

*Review and approve the plan* (Stufe 6) listet jeden vorgeschlagenen Eintrag mit der Begründung seines Urhebers, den
Datenblattseiten, die er zitiert (mit dem zitierten Text), und dem, was die Prüfung der Datei gefunden hat. Haken Sie die
Einträge an, mit denen Sie einverstanden sind, und drücken Sie *Approve selected*, oder drücken Sie zweimal *Approve all
without errors*. Ein Eintrag mit einem Fehler lässt sich erst freigeben, wenn der Fehler behoben ist; einer, mit dem Sie nicht
einverstanden sind, kann vorgeschlagen bleiben, wo er keine Wirkung hat. Jede Freigabe hält Ihren Namen fest und wird an das
Freigabeprotokoll neben der Intent-Datei (`design_intent.approvals.jsonl`) angehängt, genau wie bei
`copperlint intent approve`.

Freigeben, das Fertigerprofil wählen, einen Plan importieren und Datenblätter hinzufügen nimmt nur der eigene Login des
Fensters an. Ein Coding-Agent, der den Daemon mit seinem Token erreicht, wird abgewiesen.

*Add datasheets* listet die wichtigen Bauteile mit und ohne gespeichertes Datenblatt. Laden Sie die PDF in Ihrem Browser
herunter, drücken Sie neben dem Bauteil *Add its PDF* und wählen Sie die Datei: Die Bauteilnummer wird ausgefüllt. copperlint
lädt selbst nie etwas herunter.

## Der Placer aus dem Fenster oder von einem Agenten

**Run the placer** (Tab Flow, oder `run_placer` für einen Agenten) arbeitet auf dem Board, wie es in KiCad offen ist, und
sendet das Ergebnis als einen Schritt: ein KiCad-Commit, mit einem Strg+Z rückgängig zu machen. Der Modus *scratch* platziert
jedes bewegliche Bauteil neu (die erste Platzierung); *improve* behält die Platzierung und senkt ihre Kosten.

- Gesperrte Bauteile, gehaltene Bauteile (die Sie in dieser Sitzung verschoben haben) und Bauteile mit angeschlossenem Kupfer
  bleiben, wo sie sind. Ein geroutetes Board hat daher wenig zu bewegen; das Job-Ergebnis zählt die festgehaltenen Bauteile
  und den Grund (`frozen`).
- Bauteile, die Sie neben dem Board abgelegt haben (wie nach einer Aktualisierung aus dem Schaltplan), sind nur geparkt,
  nicht gehalten: Der Platzierer platziert sie, und danach darf auch ein Agent sie bewegen.
- Der Schritt wird wie jeder andere geprüft: Würde er die Zahl der HARD-Befunde erhöhen, wird er zurückgesetzt.
- Ändert sich das Board, während der Placer läuft, wird nichts angewendet, und der Job sagt das; starten Sie ihn erneut.

Auf der Kommandozeile schreibt `copperlint place BOARD -o COPY --mode scratch` stattdessen eine platzierte Kopie; siehe
[Placer](placer.md).

## Randstecker

Die Zunge eines Kartenrand-Steckers fügt Board-Material außerhalb der Kontur hinzu, daher braucht KiCad den Board-Rand
zwischen den beiden Enden der Zunge aufgetrennt. Sobald der Stecker am Rand sitzt, nennt die Stufe Randstecker diese Enden in
Board-Koordinaten: Teilen Sie dort in KiCad die Edge.Cuts-Linie und löschen Sie das Stück dazwischen. Offline erledigt
`copperlint place ... --split-edge-tabs` das in der platzierten Kopie.
