---
translates: b7f69b35c7e5
---

# Layout-Muster

Ein *Layout-Muster* legt fest, dass eine Gruppe von Bauteilen regelmäßig angeordnet ist: acht gleich aufgebaute Kanäle,
ein gespiegeltes Paar, eine Daisy Chain, eine Steckverbinderreihe an einer Kante. Man legt es einmal fest, als Eintrag
unter `layout_patterns` im [Design Intent](intent.md). Mit dem freigegebenen Eintrag erfüllt copperlint zwei Aufgaben:

- Eine SOFT-**Regel** meldet, wo das Board davon abweicht.
- Ein **Generator** berechnet die Positionen, die man mit der Aktion `apply_pattern` übernimmt.

## Der Intent-Eintrag

Jeder Eintrag hat eine `id`, ein `kind`, die üblichen Felder `provenance` und `status` sowie die Felder seines
Mustertyps. Das Beispiel zeigt ein Array mit drei Kanälen, in jeder Spalte je ein Bauteil pro Kanal (`null`: dieser
Kanal hat kein solches Bauteil), und einen zweiten Eintrag für die Daisy Chain über seine Wandler:

```yaml
layout_patterns:
  - id: adc
    kind: array
    status: proposed
    provenance: {by: human}
    roles: [adc, r_in, c_filt]
    channels:
      - {id: CH1, parts: [U1, R1, C1]}
      - {id: CH2, parts: [U2, R2, null]}
      - {id: CH3, parts: [U3, R3, C3]}
    lattice: {pitch_mm: [0, 7.5]}      # one channel to the next; x, y on the board, y points down
  - id: adc_chain
    kind: chain
    status: proposed
    provenance: {by: human}
    links:
      - {from: U1.DOUT, to: U2.DIN}
      - {from: U2.DOUT, to: U3.DIN}
    array: adc                         # the chained parts are the channel leads of that array
```

Jeder Kanal hat ein **Leitbauteil** (lead), das Bauteil in Spalte `lead` (Standard: die erste); es legt fest, wo der
Kanal liegt und wie er ausgerichtet ist. Der **Referenzkanal** (`reference`, Standard: der erste) dient den anderen
als Vorlage. Für mehr als eine Reihe kann `lattice` auch `per_row`, `row_pitch_mm` und `order: serpentine` enthalten.
Das [Intent-Schema](../schemas/index.md) nennt alle Felder.

`copperlint intent check` prüft einen Eintrag auf Fehler, zum Beispiel auf Kanäle ungleicher Länge, eine Kette, die
keinen einzelnen Pfad bildet, oder ein Steckverbinderraster, das nicht zum verknüpften Array passt.

## Freigabe

Für Muster gilt die [übliche Freigabe](intent.md). Regeln, Generatoren und der Placer verwenden nur **freigegebene**
Einträge. Es gibt eine Ausnahme: `apply_pattern` akzeptiert im Probelauf (dry run) auch einen vorgeschlagenen Eintrag,
sodass man vor der Entscheidung sieht, was sich ändern würde. Ein Eintrag, dessen Bauteile sich seit der Freigabe
geändert haben, ist veraltet und wird nicht verwendet.

```bash
copperlint intent approve --intent design_intent.yaml --board board.kicad_pcb --by "Your Name" layout_patterns/adc
```

Ein Agent kann Entwürfe aus der Netzliste und den Schaltplanblättern erstellen: `get_planner_context` mit
`kind: "suggestions"` und `sections: ["layout_patterns"]`, dann `propose_intent`. Vorgeschlagen werden Arrays und
gespiegelte Paare (aus wiederholten Blättern oder identischen Blöcken), Ketten, Widerstands- oder Kondensatorbänke und
Steckverbinderreihen. Die aktuellen Bauteilpositionen werden beim Entwerfen nie ausgelesen. Ein Raster (lattice) ist
nur bekannt, wenn im freigegebenen Intent ein Steckverbinderraster vorgegeben ist; andernfalls trägt eine Person oder
der Planner `lattice` ein.

## Die Muster und ihre Regeln

| `kind` | Legt fest | Regel | `apply_pattern` |
| --- | --- | --- | --- |
| `array` | sich wiederholende Kanäle | [SYM-CHANNEL](../rules/sym-channel.md): jeder Kanal ist eine Kopie der Referenz. [PAT-GRID](../rules/pat-grid.md): Leitbauteile auf dem Raster. [PAT-BLOCK](../rules/pat-block.md): Kanäle greifen nicht ineinander. [PAT-ORDER](../rules/pat-order.md): Kanäle in der richtigen Reihenfolge | setzt alle übrigen Kanäle auf ihren Rasterplatz, angeordnet wie die Referenz; erfordert ein `lattice` |
| `mirror` | zwei Kanäle, einer gespiegelt (`relation: mirror_x` oder `mirror_y`, `axis_mm` optional) | SYM-CHANNEL, PAT-BLOCK; PAT-GRID mit `axis_mm` | spiegelt den Referenzkanal an der Achse oder, ohne Achse, um die aktuelle Position des anderen Leitbauteils |
| `chain` | eine Daisy Chain von Pins | [CHAIN-HOP](../rules/chain-hop.md): gleichmäßige Sprünge in Vorwärtsrichtung | eine Kette mit eigenem `lattice` oder `axis` wird in Verbindungsreihenfolge platziert; bei einer mit einem `array` verknüpften Kette wird nichts verschoben (das Array anwenden) |
| `flow` | Stufen eines Signalwegs und eine `direction` | [FLOW](../rules/flow.md): jede Stufe folgt in Signalrichtung auf die vorherige | schiebt jede Stufe in Signalrichtung über die vorherige hinaus (`gap_mm`, Standard 1.0 mm) |
| `bank` | Bauteile an aufeinanderfolgenden Pins eines IC | [BANK-CROSS](../rules/bank-cross.md): keine gekreuzten Verbindungen, Einhaltung der Pin-Reihenfolge | ordnet sie in einer Reihe parallel zu den Pins an, im Abstand `pitch_mm` oder im Pinraster |
| `edge_rail` | Steckverbinder entlang einer Boardkante | [EDGE-PITCH](../rules/edge-pitch.md): Raster, Flucht und Drehung | richtet sie am ersten Steckverbinder aus, mit gleicher Drehung und im Abstand `pitch_mm` |
| `row` | Bauteile in einer Linie (`axis: x` oder `y`) | [ROW-ALIGN](../rules/row-align.md) | reiht sie ab dem ersten Bauteil mit gleicher Drehung auf, im Abstand `pitch_mm` oder gleichmäßig bis zum letzten |
| `tidy` | Bauteile auf dem Platzierungsraster | [GRID-SNAP](../rules/grid-snap.md) | richtet sie am Raster aus; `rotation: same` vereinheitlicht auch ihre Drehung |
| `rooms` | eine Flächenaufteilung aus Blöcken | keine eigene; [CON-REGION](../rules/con-region.md) nach Freigabe der Bereiche | verschiebt nichts; die Hinweise enthalten je Block einen Keep-in-Eintrag, der noch um eine Quellenangabe ergänzt und an `propose_intent` übergeben werden muss |
| `testpoints` | Testpunkte | [TESTPOINT](../rules/testpoint.md): alle auf einer Seite, mit Mindestabstand (Standard 2.54 mm) | lässt passende liegen und verschiebt die übrigen auf freie Plätze |

Die Musterregeln haben standardmäßig die Priorität P3; `priorities` im Intent hebt sie für Ihr Board an. Die
Standardtoleranzen sind Heuristiken. Ein [Grenzwert](intent.md) für den Eintrag ändert eine Toleranz nur für dieses
Muster, sofern die Regelseite es zulässt:

```yaml
limits:
  - id: adc_pose
    rule: SYM-CHANNEL
    param: max_pose_mm
    value: 0.2
    on: {group: layout_patterns/adc}
    provenance: {by: human}
    status: approved
```

## Ein Muster anwenden

`apply_pattern` ist eine Aktion des MCP-Tools `apply_actions`. Platzieren Sie zuerst die Referenz (den Referenzkanal
oder das erste Bauteil einer Kette, Bank oder Reihe), prüfen Sie das Ergebnis im Probelauf und wenden Sie das Muster
erst danach an:

```json
{"actions": [{"tool": "apply_pattern", "args": {"entry": "adc"}}], "dry_run": true}
```

Das Ergebnis enthält einen Block `pattern`: wie viele Bauteile verschoben werden, welche übersprungen wurden
(`skipped`) und warum, sowie Hinweise. Ohne `dry_run` ist alles ein einziger Schritt, also ein Rückgängig-Schritt in
KiCad, egal wie viele Bauteile verschoben werden. Ein Änderungssatz, der die Anzahl der HARD-Befunde erhöhen würde,
wird wie bei jeder Aktion abgelehnt, sofern Sie es nicht erlauben.

- `channels` beschränkt ein Array oder gespiegeltes Paar auf die genannten Kanäle.
- `conflict`: `skip` (Standard) belässt ein Bauteil an seinem Platz, wenn die Zielposition eine HARD-Regel verletzen
  würde; `move` behält die Zielposition bei und überlässt die Entscheidung der HARD-Prüfung des Schritts.
- Gesperrte (locked), festgehaltene (held) und verankerte (anchored) Bauteile bleiben an ihrem Platz. Ist das
  Leitbauteil eines Kanals in einem Array oder gespiegelten Paar gesperrt, wird der Kanal um dieses herum aufgebaut.
- Ein Aufruf bewegt höchstens 2000 Bauteile.

Wegen übersprungener Bauteile kann ein Kanal nur teilweise angeordnet sein. Prüfen Sie die `skipped`-Liste; die Regeln
melden, was noch abweicht.

## Der Placer und Muster

`run_placer` und `copperlint place` akzeptieren `patterns: rigid` (Standard) oder `off` (`--patterns`). Mit `rigid`
bewegt sich ein freigegebenes Array oder gespiegeltes Paar, dessen Kanäle bereits übereinstimmen (kein
SYM-CHANNEL-Befund), als starrer Körper: Der Placer darf das Ganze verschieben, nicht die Bauteile darin. Die Hinweise
nennen die Einträge, die lose geblieben sind.

Beim [schrittweisen Zusammenbau](assembly.md) wird ein per Mirror-Schritt kopierter Cluster, der `pattern` (einen
Array-Eintrag) und `channel` angibt, auf den Rasterplatz dieses Kanals gesetzt, angeordnet wie der Referenzkanal.

„Übereinstimmen“ heißt, dass jeder Kanal eine Kopie der Referenz ist. Das Raster wird dabei nicht geprüft, gleiche, aber
ungleichmäßig verteilte Kanäle bleiben also so, wie sie sind. Wenden Sie das Muster an, bevor Sie den Placer
starten.

## Was nicht automatisch geschieht

- Nichts wird von selbst angewendet. Ein Befund schlägt `apply_pattern` vor; Sie oder Ihr Agent führen es aus.
- Kein Seitenwechsel. Ein Bauteil auf einer anderen Seite als seine Referenz wird übersprungen; wechseln Sie seine
  Seite in KiCad. Ein gespiegeltes Paar spiegelt Positionen auf derselben Seite; es ist keine beidseitige
  (Clamshell-)Anordnung.
- Für ein Array ohne Raster werden keine Positionen erzeugt: Es fehlt die Angabe, wo die Kanäle liegen sollen.
  SYM-CHANNEL und PAT-BLOCK prüfen es trotzdem, PAT-ORDER ebenfalls, wenn `order_from` eine Richtung vorgibt.
- KiCads *Repeat Layout* wird nicht aufgerufen, und es werden keine Placement-Rule-Areas angelegt.
- Leiterbahnen, Vias, Zonen und Texte im Bestückungsdruck werden nicht kopiert.
- Der Placer sucht kein besseres Raster, und es gibt keine polaren oder abwechselnd gespiegelten Arrays.
- Das Feld `inset_mm` einer Steckverbinderreihe wird akzeptiert, aber nicht verwendet: Der erste Steckverbinder
  bleibt, wo Sie ihn platziert haben.
