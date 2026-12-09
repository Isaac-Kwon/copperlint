---
translates: 176c981f4903
---

# Ein großes Board mit einem LLM planen

Ein Board mit 80 oder mehr beweglichen Bauteilen wird in Schritten platziert: Der [schrittweise Zusammenbau](assembly.md)
setzt zuerst kleine Bauteilgruppen, dann die Blöcke, die aus ihnen bestehen, und zuletzt den Rest. Welche Bauteile eine
Gruppe bilden, in welcher Reihenfolge die Gruppen aufs Board kommen und wohin sie gehören, ist der *Montageplan*. Ein
LLM-Planner schreibt ihn: Claude Code (oder ein anderer Coding-Agent) über MCP oder der KI-Chat im copperlint-Fenster in
der Rolle *Planner*. Diese Seite zeigt, wie der Planner dabei vorgeht, damit Sie wissen, was Sie anfordern und was Sie
prüfen sollten.

Der Plan ist eine Datei, `copperlint/assembly.yaml`. Er ist kein [Design Intent](intent.md): Er braucht keine Freigabe,
ändert kein Lint-Ergebnis und schreibt nie in die Board-Datei. Er sagt dem Zusammenbau-Lauf nur, wo er suchen soll. Ob ein
Bauteil zu weit von seinem IC entfernt liegt, beurteilt weiterhin der Lint.

## Bevor Sie beginnen

- **Claude Code.** Verbinden Sie es und installieren Sie die Skills (siehe [Daemon und MCP](daemon-mcp.md)). Der Skill
  `copperlint-planner` folgt dem unten beschriebenen Ablauf. Sind die [Werkzeugsätze nach Stufe](daemon-mcp.md#stage-tool-sets)
  aktiv, verbinden Sie Claude Code mit dem Profil `planner`.
- **Der Chat im Fenster.** Wählen Sie die Rolle *Planner* (siehe [KI-Chat](ai-chat.md)). Der Plan eines großen Boards
  braucht einen langen Kontext (32 k Token oder mehr); ein gehostetes Modell wie die Claude API schafft das besser als ein
  kleines lokales Modell.
- **Ihre Dokumente.** Legen Sie die Entwurfsnotizen, die README und die Datenblätter der wichtigsten Bauteile in den
  Projektordner (oder fügen Sie die Datenblätter mit *Add datasheets* hinzu). Der Planner liest sie; je mehr er darüber
  weiß, wofür jedes Bauteil da ist, desto besser wird die Gruppierung.

Eine erste Anfrage kann so kurz sein:

```text
Make the assembly plan for board.kicad_pcb with copperlint. Read the project notes first.
The input BNCs are on the right edge and the USB connector is on the left edge.
```

## Der Ablauf

Der Planner gruppiert die Bauteile nach den Dokumenten und der Netzliste, nie nach ihrer aktuellen Lage. Liegen die
Bauteile zufällig verstreut (etwa nach *Update PCB from Schematic*), sagen Sie es ihm: siehe [Wenn die Bauteile irgendwo
liegen](#when-the-parts-sit-anywhere).

### 1. Die Projektdokumente lesen

`get_project_docs` liest die Dokumente im Projektordner des Boards: Markdown-, Text-, reStructuredText-, AsciiDoc-,
HTML- und PDF-Dateien (für PDF-Text wird das Paket `pypdf` gebraucht). Ohne Argumente listet es sie auf. `query` durchsucht
sie und liefert die passenden Abschnitte, `section` liest einen Abschnitt, und `path` liest eine Datei oder filtert die
Liste nach einem Muster wie `docs/*.md`. Versteckte Ordner, Backup-Ordner und alles unter einem Ordner `private` werden nie
aufgelistet oder gelesen. Die Dateien werden auf Ihrem Rechner gelesen; nur was das Tool zurückgibt, geht an das Modell des
Planners.

Die Suche ist reiner Textabgleich, deshalb sucht der Planner in der Sprache der Dokumente (etwa „decoupling“ und
„디커플링“) und liest die gefundenen Abschnitte statt ganzer Dateien. Hat ein Agent beim Entwurf der Schaltung geholfen,
weiß er schon, wofür jedes Bauteil da ist, und sollte das nutzen.

### 2. Den Netzlisten-Graphen lesen

`get_netgraph` zeigt die Netzliste als Gruppen von Bauteilen, ohne die Bauteilpositionen zu lesen:

| Ansicht | Zeigt |
| --- | --- |
| `summary` | die Schaltplanhierarchie, die Versorgungsschienen mit ihrem Fan-out, die geltenden Grenzwerte, die Board-Größe und das Begrenzungsrechteck des Boards `box_mm` |
| `text` | pro Schaltplanblatt jedes Hauptbauteil (ein IC oder Steckverbinder) mit seinen zugehörigen Bauteilen: Entkopplungskondensatoren nach Schiene und Pin, Reglerbauteile, den Quarz, Pull-ups, in Reihe geschaltete Bauteile, Klemmschaltungen; dazu seine Verbindungen zu anderen Hauptbauteilen. `~medium` und `~low` kennzeichnen eine Vermutung |
| `clusters` | vorgeschlagene Gruppen stark verbundener Hauptbauteile, ein Ausgangspunkt zum Benennen und Bearbeiten |
| `blocks` | denselben Graphen für die Verbindungen zwischen den Gruppen des Planners |
| `check` | die Planprüfung (Schritt 6) |

### 3. Nach Funktion gruppieren

Der Planner schreibt einen *Block* pro Funktion: einen Kanal, einen Wandler mit Referenz und Treiber, eine Stromversorgung,
einen Steckverbinder mit seinem Schutz. Blöcke können kleinere Gruppen enthalten. Eine Gruppe ohne Gruppen darunter ist ein
*Blatt* (leaf), meist ein IC mit den zugehörigen Bauteilen. Halten Sie den Baum flach: Zwei oder drei Ebenen genügen,
wenn die Funktion nicht mehr verlangt.

Der Lauf baut jedes Blatt als ein Stück auf, dann jeden Block aus seinen Blättern, und setzt jeden Block der obersten Ebene
als ein starres Stück aufs Board. Ein Block der obersten Ebene muss also aufs Board passen; ist er zu breit, macht man seine
Unterblöcke zu Blöcken der obersten Ebene und hält sie in `order` (der Reihenfolge, in der der Lauf sie setzt)
nebeneinander.

Der Planner muss nicht jedes kleine Bauteil benennen. Er legt die Hilfsbauteile einer Funktion (Kondensatoren, Widerstände)
in die eigenen `members` des Blocks, und das *Fill* verschiebt sie ins richtige Blatt (Schritt 7). Jedes Bauteil gehört in
eine Gruppe oder mit Begründung in `unassigned_ok` (ein Montageloch, ein Logo). Bauteile, die weder einer Gruppe noch `unassigned_ok` zugeordnet sind, werden als
*unassigned* gemeldet und zuletzt platziert.

<a id="4-give-groups-a-region"></a>

### 4. Gruppen einen Bereich zuweisen

Ein Bereich (region) ist eine Fläche des Boards für eine Gruppe: eine Ecke, ein Streifen an einer Kante, ein Band entlang
einer ganzen Kante oder ein beliebiges Polygon. Ein Bereich begrenzt die Gruppe, der er zugewiesen ist, sowie alle ihre Untergruppen: Der
Lauf hält das Courtyard jedes Bauteils in jedem Schritt darin. Bereiche werden vom Rechteck um den Board-Umriss aus
gemessen, in KiCads Koordinaten in mm (y wächst nach unten, `top` ist also die Kante, die Sie in KiCad oben sehen).

| Form | Fläche |
| --- | --- |
| `corner: top_left`, `width_mm`, `depth_mm` | ein Rechteck in dieser Ecke (auch `top_right`, `bottom_left`, `bottom_right`) |
| `edge: bottom`, `at: left`, `length_mm`, `depth_mm` | ein Rechteck entlang einer Kante, an einem ihrer Enden beginnend |
| `edge_band: {edge: right, depth_mm: 40}` | ein 40 mm tiefes Band entlang der ganzen Kante; `from_pct` und `to_pct` beschränken es auf einen Abschnitt der Kante |
| `polygon_mm: [[x, y], ...]` | ein beliebiges Polygon |

Der Planner setzt Bereiche nur nach dem, was Sie über den Floorplan sagen (welcher Steckverbinder an welche Kante kommt, wo
der Analogteil liegt); Board-Flächen erfindet er nicht. Darin hält er Analog und Digital getrennt und setzt einen Wandler an
die Grenze zwischen beiden. Ein Bereich muss groß genug für das sein, was er aufnimmt; die Planprüfung meldet, wenn er es
nicht ist.

### 5. Einen wiederholten Kanal einmal schreiben

Ein Board mit zwei oder mehr gleichen Kanälen hat jedes Bauteil mehrfach. Der Planner schreibt den ersten Kanal vollständig
und deklariert die übrigen als *Spiegel* (mirror): `{id: ch2, mirror: {of: ch1}}`. copperlint findet das passende Bauteil
jedes Mitglieds: standardmäßig dasselbe Symbol in einer anderen Instanz desselben hierarchischen Schaltplanblatts; sonst über einen
Referenzversatz (`offset: 100` macht aus `R301` dann `R401`) oder eine explizite `map`. Ein Bauteil ohne Entsprechung wird
mit Namen als Fehler gemeldet, und der Bericht von `propose_assembly` listet alle Paare auf, sodass Sie sie prüfen können.

### 6. Den Plan prüfen

Mit `view: check` und dem Plan aufgerufen, meldet `get_netgraph` für jede Gruppe ihre Größe, ihre Fläche (als Anteil des
Boards oder ihres Bereichs) und wie stark sie mit den anderen Gruppen verbunden ist (das Schnittgewicht der Netze), und markiert,
was falsch sein könnte:

| Markierung | Bedeutet |
| --- | --- |
| `parts>N` | ein Blatt mit mehr Bauteilen, als der Lauf in einem Stück gut aufbaut |
| `own>N` | ein Block mit zu vielen eigenen Bauteilen außerhalb jedes Blatts |
| `wide` | ein Block der obersten Ebene, der breiter ist, als das Board zulässt |
| `over_region` | die Gruppen in einem Bereich brauchen mehr Fläche, als er hat |
| `misplaced` | ein Bauteil, das stärker an eine andere Gruppe gebunden ist als an die eigene |
| `apart` | ein Bauteil in einer anderen Gruppe als der IC, zu dem es gehört |
| `lone`, `deep` | ein Blatt mit nur einem Bauteil; ein tieferer Baum als nötig |

Die Prüfung ist ein Hinweis, keine Sperre. Stützen die Dokumente eine Entscheidung, die die Prüfung markiert, behält der
Planner sie bei und gibt den Grund an: ein `reason` am Mitglied oder eine Zeile `ack: C12 reason` in der Notiz der Gruppe.
Die Prüfung zählt sie dann als bestätigt.

### 7. Den Plan vorschlagen

`propose_assembly` mit `start: planner` und dem Plan schreibt `copperlint/assembly.yaml` in einem Aufruf. Der Planner
sendet den Aufruf zuerst mit `dry_run: true`: Die Antwort listet auf einmal alle Probleme des Plans, die nicht zugeordneten
Bauteile sowie einen Bericht darüber auf, was das Fill getan hat. Nachdem er die Probleme behoben hat, sendet er denselben Aufruf
ohne `dry_run`.

Das *Fill* (standardmäßig an) bildet die kleinen Blätter innerhalb der Gruppen des Planners: Es stellt Entkopplungskondensatoren,
Ein- und Ausgangsbauteile von Reglern und Bauteile an dedizierten Pins zu ihrem IC. Es arbeitet nur innerhalb einer Gruppe und
nimmt nie ein Bauteil aus der Gruppe, in die der Planner es gesetzt hat. Mit `fill: graph` fügt es außerdem die Bauteile
hinzu, die der Netzlisten-Graph einem IC zuordnet, wenn es sich sicher genug ist (keine `~low`-Vermutung) und das
Blatt Platz hat.

### 8. Notizen hinterlassen statt zu warten

Wo die Dokumente nichts sagen (welche Kante, die Reihenfolge der Steckverbinder, ein scheinbar fehlendes Bauteil), hält der
Planner nicht an, um zu fragen. Er trifft die wahrscheinlichste Wahl und schreibt sie in die `note` der Gruppe, so markiert,
dass Sie sie finden:

| Markierung | Für |
| --- | --- |
| `assume: ...` | eine getroffene Wahl, mit Begründung |
| `ask: ...` | eine Frage an Sie |
| `change: ...` | eine Änderung, die er nicht selbst machen kann, etwa ein Bauteil, das im Schaltplan fehlt |
| `ack: REF reason` | eine Warnung der Prüfung, die er mit Absicht beibehält |

Die Planprüfung listet jede Zeile mit `assume:`, `ask:` und `change:` auf. Lesen Sie sie vor dem Lauf, oder beantworten Sie
sie und lassen Sie den Planner den Plan anpassen.

### 9. Übergeben und starten

Der Planner schließt mit einer kurzen Zusammenfassung: die Datei, die Gruppen, seine Annahmen und Fragen. Den Plan im
Fenster zu prüfen ist optional, und der Lauf wartet nie darauf. Starten Sie den Lauf mit dem Prompt `assemble_board`, der
Rolle *Assembler* des Chats oder dem Tab Assembly des Fensters (siehe [Schrittweiser Zusammenbau](assembly.md)). Spätere
Änderungen laufen über Bearbeitungsoperationen von `propose_assembly`, bis zu 200 in einem Aufruf, gemeinsam geprüft: Es
werden alle angewendet oder keine.

## Ein Beispiel

Eine Skizze für einen ausgedachten Datenlogger mit zwei Kanälen: ein USB-Steckverbinder an der linken Kante, zwei gleiche
analoge Eingangskanäle mit BNC-Buchsen an der rechten Kante, eine Stromversorgung in der Ecke unten links und ein
Mikrocontroller mit Quarz. Der Floorplan (Kanten und Ecke) stammt von Ihnen; die Referenzen sind für das Beispiel
erfunden.

```yaml
order: [usb, power, ch1, ch2, mcu]
regions:
  - {id: usb_edge, domain: digital, edge: left, at: top, length_mm: 30, depth_mm: 15}
  - {id: power_corner, domain: power, corner: bottom_left, width_mm: 40, depth_mm: 25}
  - {id: analog_in, domain: analog, edge_band: {edge: right, depth_mm: 40}}
groups:
  - id: usb
    label: USB input and protection
    region: usb_edge
    members: [J1, U5, R1, R2]
  - id: power
    label: Power
    kind: power
    domain: power
    region: power_corner
    note: "assume: the LDO is fed from the buck, so the buck goes first (no supply tree in the notes)"
    members: [L1, C20, C21, C22, C23]
    children:
      - {id: buck, seed: U2, members: [U2]}
      - {id: ldo, seed: U3, members: [U3]}
  - id: ch1
    label: Channel 1
    domain: analog
    region: analog_in
    note: "ask: which BNC is channel 1 on the front panel?"
    members: [R30, R31, R32, C30, C31, C32]
    children:
      - {id: ch1_amp, seed: U10, members: [U10, J10]}
      - {id: ch1_adc, seed: U11, members: [U11]}
  - id: ch2
    mirror: {of: ch1, rename: {"Channel 1": "Channel 2"}}
    region: analog_in
  - id: mcu
    label: Microcontroller
    domain: digital
    members: [U1, Y1, C40, C41, C42]
unassigned_ok: [{ref: MH1, reason: mounting hole}]
```

`ch2` kopiert `ch1` und dessen Blätter (`ch2_amp`, `ch2_adc`) mit den Bauteilen der zweiten Instanz des Kanal-Schaltplanblatts. Die
Kondensatoren und Widerstände in den `members` jedes Blocks wandern ins Blatt des zugehörigen IC, sobald das Fill läuft.

<a id="when-the-parts-sit-anywhere"></a>

## Wenn die Bauteile irgendwo liegen

Wurden die Bauteile auf dem Board zufällig verteilt (frisch aus *Update PCB from Schematic* oder eine Platzierung, die Sie
nicht behalten wollen), sagen Sie es dem Planner. Er setzt dann `params: {placement: untrusted}` im Plan. Der Lauf setzt
danach jedes bewegliche Bauteil neu neben das Board, egal wo es gerade liegt, statt ein Blatt um ein Bauteil aufzubauen, das
schon auf dem Board liegt. Gesperrte Bauteile, von Ihnen fixierte Bauteile (in dieser Sitzung von Hand verschoben) und
Bauteile, die durch ihre Leiterbahnen fixiert sind, bewegen sich nie.

Der Standard, `trusted`, belässt Bauteile, die schon auf dem Board liegen, wo sie sind, und baut ihre Blätter um sie herum
auf: richtig für ein Board, das Sie teilweise von Hand platziert haben.
