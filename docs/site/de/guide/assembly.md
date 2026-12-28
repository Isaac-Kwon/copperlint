---
translates: f7e26d989bbe
---

# Schrittweiser Zusammenbau großer Boards

Ein Board mit vielen Bauteilen ist für einen einzigen Placer-Lauf zu viel, und ein kleines lokales Modell kommt damit
nicht auf einmal zurecht. Der schrittweise Zusammenbau baut das Board deshalb in Stücken auf: Zuerst werden kleine Gruppen
von Bauteilen platziert, dann werden die Gruppen zusammengesetzt, dann alles, was übrig ist.

## So funktioniert es

- **Ein Plan, vom Kleinsten zum Größten.** Der Plan ist eine Liste von *Clustern*. Die kleinsten sind *Blätter* (leaves):
  ein IC mit den Bauteilen, die eine Platzierungsregel an ihn bindet (seine Entkopplungskondensatoren, Lastkondensatoren,
  der Eingangskondensator, das Rückkopplungsnetzwerk, ESD-Bauteile, Filter). Die Ebenen darüber bildet die Funktion: ein
  Reglerblock, ein analoger Kanal, ein Versorgungsabschnitt. Bauteile, die keine Regel an einen IC bindet, werden nicht in
  ein Blatt gezwungen: Sie werden mit ihrem Block aufgebaut oder zuletzt in einem Füllschritt (fill) platziert.
- **Cluster sind elastisch.** Ein im Stage-Schritt aufgebauter Cluster bewegt sich als Ganzes, aber seine Bauteile dürfen ein wenig von
  ihrem idealen Platz abweichen. Der Spielraum wird pro Cluster festgelegt und wächst von Stufe zu Stufe. Das ist nur eine
  Suchgrenze: Wie weit zu weit ist, entscheidet weiterhin der Lint (zum Beispiel der Abstand des Entkopplungskondensators).
  Ein Kondensator, der wegen einer Lage oder einer Via weiter entfernt sitzen muss, erhält eine vorgeschlagene Grenze pro
  Bauteil, die Sie freigeben.
- **Aufbau neben der Kontur.** Ein Cluster wird zuerst neben der Board-Kontur aufgebaut, wo Platz ist, und dann auf das
  Board gesetzt. Die Ausnahme ist ein Cluster, dessen Hauptbauteil bereits auf dem Board sitzt: Er wird um dieses Bauteil
  herum aufgebaut, wo es steht, und seine übrigen Bauteile auf dem Board bleiben, wo sie sind. Wurden die Bauteile auf dem
  Board zufällig dorthin gesetzt, platziert `placement: untrusted` im Plan jedes bewegliche Bauteil neu und lässt nur
  gesperrte, gehaltene und geroutete Bauteile, wo sie sind (siehe [Planung](planning.md#when-the-parts-sit-anywhere)).
- **Jeder Schritt wird geprüft.** Jeder Schritt ist eine rückgängig zu machende Änderung (ein Undo in KiCad). Würde er die
  Zahl der HARD-Befunde erhöhen, wird er zurückgesetzt. Gesperrte und gehaltene Bauteile werden nie bewegt. Es zählt nur die
  Summe: Ein Schritt, der mehr HARD-Befunde beseitigt, als er hinzufügt, wird trotzdem angewendet. Die Karte nennt dann die
  Befunde, die er hinzufügt (`new_hard_refs`, auch in der Zeile jedes Floor-Kandidaten), und ihre Notiz nennt, wie viele es
  sind; der Protokolleintrag des Schritts trägt `new_hard`, und die Zusammenfassung zählt solche Schritte unter `new_hard`.
- **Verdichten.** Nach dem letzten floor-Schritt und vor dem fill rückt ein compact-Schritt die platzierten Körper näher zusammen (ein im Stage-Schritt aufgebauter Cluster bewegt sich als ein Stück). Jeder Körper, beginnend mit dem am weitesten von der Mitte entfernten, probiert rasterbezogene Schritte zur Mitte der Bauteile auf dem Board und zu den Körpern, mit denen er Pins teilt; ein Schritt bleibt nur, wenn keine HARD-Anzahl und -Größe steigt und das Ziel des Platzierers sinkt. Gesperrte, gehaltene und geroutete Bauteile und andere feste Körper bleiben, wo sie sind, und jeder Körper bleibt in seiner Region. Der Schritt nutzt keine Zufallszahlen und hat ein Arbeitsbudget (`work.compact_budget`, 0 schaltet ihn ab); dasselbe Board, derselbe Plan und derselbe Seed ergeben also weiterhin dasselbe Board. Er wirkt auf das, was PLACE-SPREAD misst (die Hüllfläche um die freien Bauteile gegenüber der Fläche, die sie brauchen); er verspricht nicht, dass die Regel besteht.
- **Geroutete Bauteile bleiben.** Ein Bauteil, auf dessen Pad ein Leiterbahnende oder eine Via liegt, wird von seinem
  Kupfer gehalten: Kein Schritt bewegt es, weil seine Leiterbahnen zurückblieben. Es zählt nur Kupfer des eigenen Netzes
  des Pads, und eine Leiterbahn nur auf der Kupferlage des Pads (eine Via oder ein Through-Hole-Pad umfasst jede Lage).
  Unverbundenes Kupfer oder Kupfer eines anderen Netzes unter einem Pad hält nichts, daher kann ein Bauteil, das ein Schritt darüber
  setzt, in späteren Schritten weiter bewegt werden. Auch Leiterbahnen seiner eigenen Netze halten es nicht, wenn ein
  Schritt das Bauteil auf sie gesetzt hat: Der Lauf hat diesen Kontakt hergestellt, also dürfen spätere Schritte es noch
  bewegen. Ziehen Sie danach eine Leiterbahn zu einem solchen Bauteil oder verschieben Sie es von Hand, hält sein Kupfer es
  wieder fest. Der eigenständige Placer verhält sich genauso (`--move-routed` ist standardmäßig aus). Jede Schrittkarte
  listet die gerouteten Bauteile dieses Schritts, und die Zusammenfassung zählt sie. Anders als beim Placer gibt es im
  schrittweisen Zusammenbau keinen Schalter, sie zu bewegen: Damit der Lauf ein geroutetes Bauteil bewegen darf, löschen Sie
  zuerst seine Leiterbahnen und Vias in KiCad.
- **Ein vollständig geroutetes Board hält früh an.** Halten die Leiterbahnen jedes Bauteil, das der Lauf bewegen könnte
  (jedes Bauteil mit einem Netz, außer gesperrten, gehaltenen und mechanischen), hat kein Schritt etwas zu tun. Der Lauf
  hält dann mit `copper` an, statt leere Schritte zu durchlaufen: Die Karte meldet *N parts stay where their tracks hold
  them; remove those tracks in KiCad to let them move*, `auto` und die Kommandozeile melden `stopped: copper`, und eine
  Schrittantwort wird abgewiesen. Auf einem gerouteten Board ist das der Normalfall. Ein Anchor-Schritt, der noch ein
  Bauteil auf seinen Anker setzen muss, läuft zuerst.

Der Plan ist eine Datei, `copperlint/assembly.yaml`, neben dem Design-Intent. Er ist kein Design-Intent und braucht keine
Freigabe. Das Schreiben des Plans ändert nichts am Board.

## Wer den Plan erstellt

Die Gruppierung kommt von einem Planner, meist einem LLM: Claude Code über MCP oder der KI-Chat in der Rolle *Planner*.
Er liest die Projektdokumente und den Netzlisten-Graphen, prüft die gesamte Gruppierung (Blöcke, Funktionsgruppen, ihre
Mitglieder, die Reihenfolge, Bereiche und Notizen) und schreibt sie dann in einem Aufruf. [Ein großes Board
planen](planning.md) führt Schritt für Schritt durch den Ablauf. Die Automatik erledigt nur die kleinen Teile innerhalb der
Gruppen des Planners: Sie sammelt Entkopplungskondensatoren, Reglerbauteile und Bauteile an dedizierten Pins unter ihrem IC.
Sie verschiebt nie ein Bauteil aus der Gruppe, in die der Planner es gesetzt hat. Bauteile, die in keiner Gruppe aufgeführt sind, bleiben
unzugeordnet und werden als *unassigned* aufgelistet, damit nichts stillschweigend wegfällt.

Ist kein Planner zur Hand (Kommandozeile, Tests), erstellt stattdessen der automatische Proposer den gesamten Plan: ein Blatt
pro IC mit den Bauteilen, die eine Regel an ihn bindet, Blöcke aus freigegebenen Intent-Einträgen und aus den Seiten des
Schaltplans. Ein Schaltplanseiten-Block, der zu groß ist, um als Ganzes aufgebaut zu werden (zu viele Bauteile außerhalb
seiner Blätter oder zu breit für das Board), wird entlang der ICs geteilt, die er enthält; jedes Bauteil wird dem IC zugeordnet,
mit dem es am stärksten verbunden ist, und die Notiz jedes neuen Clusters nennt den Grund.

## Den Plan prüfen (optional)

Sie können den Plan im copperlint-Fenster lesen und als *geprüft* markieren. Der Lauf wartet nie darauf. Sagen Sie einem
Coding-Agenten, er solle ohne Prüfung weitermachen, vermerkt er die Prüfung unter seinem Namen als *übersprungen*. Nur Sie
können *geprüft* setzen. Der Plan zeigt, welches von beiden gilt.

## Mit Claude Code über MCP

Claude Code (oder ein beliebiger MCP-Client) plant und führt den Zusammenbau mit vier Bausteinen aus:

- `get_assembly` liest den Plan: den Vorschlag, den Plan, einen Cluster, den aktuellen Schritt als kleine *Karte*, eine
  Zusammenfassung.
- `propose_assembly` schreibt den Plan. `start: planner` mit `plan` übernimmt die ganze Gruppierung des Planners in einem
  Aufruf (YAML-Text oder ein Objekt; Mitglieder per Referenz). `fill` (standardmäßig an) lässt die Automatik die kleinen
  Blätter innerhalb jeder Gruppe bilden. Die Antwort listet die nicht zugeordneten Bauteile. `start: proposal` schreibt
  stattdessen den automatischen Entwurf. Bearbeitungsoperationen ändern einen Plan später, bis zu 200 in einem Aufruf, als
  eine Folge geprüft: hinzufügen, entfernen (die Mitglieder gehen an den übergeordneten Block), Mitglieder verschieben, in
  einen anderen Cluster einfügen, Schachtelung, Reihenfolge, Bereiche, Spielraum und eine Notiz dazu, warum. Mit `dry_run`
  prüfen Sie, ohne zu schreiben. Übergeben Sie `expected_doc_hash`, damit eine zwischenzeitliche Änderung nicht
  überschrieben wird.
- `assembly_step` beantwortet die aktuelle Karte: annehmen, einen der Kandidaten wählen, wiederholen, teilen, in einen
  anderen Cluster einfügen oder überspringen. `auto` führt die Standardstrategie für eine Anzahl von Schritten aus.
- Der Prompt `assemble_board` (in Claude Code: `/mcp__copperlint__assemble_board`) führt durch alles.

## Die Schritte eines Laufs

Ein Lauf geht den Plan in fester Reihenfolge durch. Jeder Schritt zeigt eine *Karte*: den Schritt, was die Suche gefunden
hat, und die Antworten, die er annimmt.

| Schritt | Aufgabe | Antworten |
| --- | --- | --- |
| anchor | setzt verankerte Bauteile auf ihre Anker und Randstecker an den Board-Rand | annehmen, überspringen |
| stage | baut einen Cluster als ein Stück neben dem Board auf | annehmen, wiederholen, teilen, in einen anderen Cluster einfügen, überspringen |
| floor | bietet Plätze auf dem Board für dieses Stück an | einen Platz wählen, wiederholen, teilen, überspringen |
| compact | rückt die platzierten Körper näher zusammen (einmal, nach dem letzten floor) | annehmen, überspringen |
| fill | platziert die nicht zugeordneten Bauteile | annehmen, wiederholen, überspringen |
| refine | lässt den Placer über das ganze Board laufen, um die Platzierung zu optimieren | annehmen, wiederholen, überspringen |

Stage und floor wiederholen sich für jeden Cluster in der Reihenfolge des Plans. *Wiederholen* (retry) sucht mit einem
anderen Seed erneut, *teilen* (split) halbiert ein Blatt oder löst einen Block in seine Kinder auf, *überspringen* (skip)
überlässt den Cluster dem Füllschritt.

`auto` antwortet mit der Standardstrategie, die kein Modell braucht:

- anchor, compact und refine: annehmen;
- stage: annehmen, wenn der Cluster keinen HARD-Befund hat; sonst einen Block oder einen Cluster mit drei oder mehr
  Bauteilen teilen und den Rest überspringen;
- floor: den ersten Platz wählen, der keinen HARD-Befund hinzufügt; gibt es keinen, einmal wiederholen und dabei
  platzierte Bauteile beiseiteschieben, dann einen Block teilen oder ein Blatt überspringen;
- fill: annehmen oder, wenn er HARD-Befunde hinzufügt, einmal wiederholen, wobei die platzierten Cluster etwas lockerer
  liegen; hat ein Bereich keinen Platz für seine Bauteile, auf Sie warten;
- ein Stage-Schritt eines Blatts oder ein Floor-Schritt, der durch das Arbeitsbudget oder den Sicherheitsstopp vorzeitig
  beendet wurde, wird wiederholt; nach drei fehlgeschlagenen Antworten auf einen Cluster teilt oder überspringt die Strategie nur noch.

Die Reihenfolge, in der die floor-Schritte die Cluster nehmen, ist standardmäßig die des Plans (`place.floor_order: plan`). Mit `place.floor_order: connected` (Planparameter, optional) folgt auf die Cluster mit festgelegtem Seed oder großem Bauteil der Cluster, der die meisten Pins mit dem bereits Platzierten teilt; das verkürzt tendenziell die Netze zwischen den Gruppen (die HPWL-Regel). Der Standard ändert sich nicht, und der Parameter geht nur in den Plan-Hash ein, wenn er gesetzt ist.

`auto` hält an, wenn der Plan erledigt ist, nach der Anzahl der Schritte, die Sie angegeben haben, oder wenn ein Schritt
auf Sie wartet (`stopped: needs_person`) oder Kupfer jedes Bauteil hält (`stopped: copper`).

## Bereiche

Ein Bereich im Plan (eine Ecke, ein Ende einer Kante, ein Band entlang einer Kante oder ein beliebiges Polygon) enthält
die Gruppe, die ihn nennt, und jede Gruppe darunter ([Planung](planning.md#4-give-groups-a-region) zeigt, wie man einen
schreibt). Der Lauf hält in jedem Schritt das Courtyard jedes Bauteils innerhalb seines Bereichs; bei einem Stecker, der
absichtlich über den Board-Rand ragt, wird nur der Teil innerhalb der Bounding-Box des Boards geprüft. Ist ein Bereich zu
klein für das, was er enthält, meldet der Schritt dies, und der Füllschritt wartet auf Sie, statt ein Bauteil außerhalb zu
platzieren. Die Zusammenfassung listet die Bauteile, die außerhalb ihrer Bereiche liegen.

## Platz für Leiterbahnen zwischen Bauteilen

Die Schritte packen Bauteile nicht Courtyard an Courtyard: Sie streben zwischen benachbarten Courtyards die Breite einer
Leiterbahn plus deren Abstand an, damit eine Leiterbahn zwischen den Pads zweier Bauteile hindurchpasst, statt die Lage zu
wechseln. Beide Werte stammen aus der Netzklasse Default des KiCad-Projekts neben dem Board; ohne Projekt sind es 0,4 mm. Das ist eine Vorliebe, kein
Grenzwert: Wo ein Entkopplungskondensator nah an seinem Pin sitzen muss oder das Board voll ist, liegen Bauteile enger.
Der Wert ist der Planparameter `place.part_gap_mm` (0 packt so eng, wie es die HARD-Regeln erlauben). Legt Ihr Intent für
die Regel DFA-SPACE ein `gap_mm` fest, gilt stattdessen dieses. Der [Placer](placer.md) hält
auf dem zusammengebauten Board denselben Abstand ein und schließt den Platz also nicht wieder. Die Lint-Berichte ändern sich nicht: DFA-SPACE selbst
verlangt standardmäßig weiterhin keinen zusätzlichen Abstand.

## Gleiche Eingabe, gleiches Board

Jeder Schritt hat ein *Arbeitsbudget* (work budget): die maximale Anzahl an Kandidatenplatzierungen, die seine Suche ausprobieren darf
(für fill und refine nach der Zahl der Bauteile skaliert). Eine Suche endet, wenn sie fertig ist oder ihr Budget
aufgebraucht ist, nicht wenn eine Zeit abläuft (außer beim Sicherheitsstopp unten). Dasselbe Board, derselbe Plan und
derselbe Seed liefern daher auf jedem Rechner und unter jeder Last dasselbe Board; ein schnellerer Rechner ist nur früher
fertig. Die Budgets sind Plan-Parameter:

| Parameter | Standard | Bedeutung |
| --- | --- | --- |
| `split.stage_budget` | 200000 | Kandidaten, die jeder Placer-Lauf einer stage ausprobieren darf |
| `place.settle_budget` | 50000 | Kandidaten, die jedes Settle eines floor-Kandidaten ausprobieren darf |
| `work.compact_budget` | 20000 | Kandidaten, die der compact-Schritt ausprobieren darf; 0 schaltet den Schritt ab |
| `work.fill_budget` | 400000 | Kandidaten, die fill mindestens ausprobieren darf |
| `work.refine_budget` | 1000000 | Kandidaten, die jeder Placer-Lauf von refine mindestens ausprobieren darf |
| `work.part_budget` | 4000 | die Budgets von fill und refine wachsen bis zu dieser Zahl Kandidaten pro behandeltem Bauteil |
| `split.stage_time_cap_s` | 3600 | Echtzeit-Sicherheitsstopp eines stage- oder floor-Schritts, in Sekunden |

Hinter jedem Schritt sitzt ein *Sicherheitsstopp* nach Echtzeit, der nur eine ausufernde Suche beendet:
`split.stage_time_cap_s` für einen stage- oder floor-Schritt, eine feste Stunde für jeden Placer-Lauf von fill und refine.
Greift er, wendet der Schritt trotzdem das beste gefundene Ergebnis an, aber dieses hängt von Geschwindigkeit und Last des
Rechners ab und ist daher nicht reproduzierbar. Das geschieht nie stillschweigend: Die Karte meldet *stopped by time (not
reproducible)* und hat `time_capped: true`, der Protokolleintrag des Schritts ist markiert, `get_assembly view=summary`
zählt solche Schritte unter `time_capped`, und `auto` listet sie unter `time_capped`. Wiederholen Sie den Schritt; läuft
ein stage- oder floor-Schritt immer wieder in den Sicherheitsstopp, erhöhen Sie `split.stage_time_cap_s`. Bei einem solchen
Schritt hängt auch die Karten-ID vom Ergebnis ab: Wird der Schritt erneut vorbereitet (etwa nachdem Sie eine Änderung
rückgängig gemacht haben), kann die Suche anders enden, und die Karte erhält eine neue ID. Der Chat zeigt sie dann als neue
Karte und weist eine Antwort auf die alte ab.

Eine Plandatei, die vor den Arbeitsbudgets geschrieben wurde, trägt `split.stage_time_cap_s: 30`, damals der normale Stopp
einer stage: der alte Standardwert, in jeden Plan geschrieben, keine Entscheidung. Ein Plan mit genau 30 und ohne
`work`-Gruppe wird daher als Sicherheitsstopp von 3600 s gelesen, und `get_assembly view=summary` meldet das unter `notes`
(*old 30 s stage limit read as the 3600 s safety stop*). Die Plandatei wird nicht neu geschrieben: Sie behält ihre Bytes
und ihren Plan-Hash. Um einen Stopp von 30 s bewusst zu behalten, schreiben Sie auch die `work`-Gruppe (selbst mit ihren
Standardwerten, `{"op": "params", "params": {"work": {}}}`; der Plan behält sie dann) oder einen anderen Wert wie 31.

## Schritte beantworten: der Chat, das Fenster und Sie

Neben Claude Code führen zwei Orte die Schritte aus:

- Die Rolle **Assembler** des [KI-Chats](ai-chat.md#assembler) lässt ein kleines lokales Modell jeweils eine Karte
  beantworten, indem es eine Nummer aus einem kurzen Menü wählt.
- Der Tab **Assembly** des Fensters zeigt den Plan, die aktuelle Karte und ihre Antworten, zeichnet Cluster auf dem
  Board-Bild oder in KiCad und lässt copperlint eine Anzahl von Schritten entscheiden.

Ein Schritt wartet auf eine Person, wenn ein Modell zweimal an ihm gescheitert ist oder wenn ein Bereich keinen Platz für
die Bauteile hat, die er enthält. Weder ein Modell noch die Standardstrategie kann ihn beantworten. Der Chat und der Tab
Assembly zeigen ihn mit einer Schaltfläche pro Antwort, wobei copperlints eigene Wahl hervorgehoben ist; *Let copperlint decide the rest* sendet
diese Wahl als Ihre Antwort und lässt die Strategie weiterlaufen, bis der nächste Schritt Sie braucht. Eine solche Antwort
kann nur eine Person senden, die im copperlint-Fenster angemeldet ist, nie ein MCP-Client oder das Modell des Chats.

Jede Antwort nennt die Karte, auf der sie gegeben wurde (`card_id`). Die Karten-ID ändert sich, wenn sich das Board, der
Plan oder die gehaltenen Bauteile ändern; eine Antwort auf eine Karte, die nicht mehr aktuell ist, wird daher abgewiesen,
und stattdessen wird die aktuelle Karte gezeigt. [KI-Chat](ai-chat.md#a-step-that-waits-for-you) nennt die Einzelheiten
und was das schützt und was nicht.

## Auf der Kommandozeile

```bash
copperlint assemble BOARD.kicad_pcb --out build/assembled
```

Der Befehl arbeitet offline an einer separaten Kopie. Er schreibt nie das Quell-Board und lehnt einen Ausgabeordner ab, der
der eigene Ordner des Boards ist. Er erstellt mit dem Proposer einen Plan, wenn es keinen gibt (oder mit `--propose`), führt
die Standardstrategie aus und schreibt in den Ausgabeordner:

- die platzierte Kopie des Boards;
- den Plan, `copperlint/assembly.yaml`;
- einen kurzen Bericht, `assembly-report.md` und `assembly-report.json`: Schritte, übersprungene Cluster, HARD-Befunde
  vorher und nachher, und Zeit. `time_capped` ist wahr, wenn `--time-cap` den Lauf gestoppt hat oder der Sicherheitsstopp
  eines Schritts ihn vorzeitig beendet hat (`steps.time_capped` zählt diese Schritte); das Ergebnis ist dann nicht
  reproduzierbar.

| Option | Bedeutung |
| --- | --- |
| `--plan PATH` | diesen Plan verwenden (Standard: `copperlint/assembly.yaml` neben dem Board, falls vorhanden) |
| `--propose` | eine Plandatei ignorieren und einen neuen Vorschlag erstellen |
| `--policy default` | die Schrittstrategie (bisher die einzige) |
| `--max-steps N` | nach N Schritten anhalten |
| `--seed N` | Seed des Plans; derselbe Seed liefert dasselbe Ergebnis |
| `--time-cap S` | nach S Sekunden keine neuen Schritte mehr beginnen (das Ergebnis ist dann nicht reproduzierbar) |
| `--intent PATH`, `--fab NAME` | Design-Intent und Fertigerprofil, wie bei `copperlint place` |
| `--candidates N` | das Board auf N Arten zusammenbauen (1 bis 8), jede routen und die am besten routbare behalten (siehe unten) |
| `--candidates-lns` | die Kandidaten mit der Large-Neighbourhood-Suche routen, wie `copperlint route --lns` |
| `--overwrite-copy` | eine vorhandene Ausgabekopie ersetzen |

Der Exit-Code ist 0, wenn kein HARD-Befund ein bewegliches Bauteil betrifft, 1, wenn doch, und 2 bei einem Aufruf- oder
Eingabefehler.

### Mehrere Kandidaten

```bash
copperlint assemble BOARD.kicad_pcb --out build/assembled --candidates 4
```

Der erste Kandidat ist der Zusammenbau, wie er ohne die Option läuft. Für jeden weiteren nimmt copperlint die fertigen
Blöcke des ersten, ordnet sie für kurze Verbindungen neu auf dem Board an (ein kleiner Floorplan, jedes Mal mit einem
anderen Seed) und baut erneut zusammen; jeder Block wird zuerst nahe seinem Platz in diesem Floorplan gesucht. Ein Block
mit einem gesperrten oder verankerten Bauteil oder mit einem Bereich bleibt, wo er ist, und ein Block, der nahe seinem
Platz keine saubere Stelle findet, wird wie gewohnt platziert.

Danach wird jeder Kandidat geroutet. Behalten wird der erste in dieser Reihenfolge: Lauf beendet, wenigste
HARD-Befunde, wenigste offene Verbindungen, niedrigste SOFT-Kosten der gerouteten Kopie. Der gewöhnliche Zusammenbau ist
einer der Kandidaten; das behaltene Board lässt daher bei gleichen Routing-Optionen nie mehr Verbindungen offen als er, es
sei denn, es beseitigt dafür einen HARD-Befund. Der Bericht führt alle auf, und `candidates/0`, `candidates/1`, ... im
Ausgabeordner enthalten die platzierte und die geroutete Kopie jedes Kandidaten.

Das dauert mehrmals so lange wie ein Zusammenbau, weil jeder Kandidat zusammengebaut und geroutet wird; bis zu vier laufen
gleichzeitig. Bewerten Sie mit `--candidates-lns`, wenn Sie mit `--lns` routen werden: Die Reihenfolge kann abweichen.

## Im Ablauf und im Fenster

Die Stufe *Zusammenbauen* des [Ablaufs](flow.md) liegt zwischen der Freigabe des Design-Intents und der ersten
Platzierung. Sie ist auf Boards mit weniger als 80 beweglichen Bauteilen optional und ab 80 *zu tun*, bis jeder Cluster
platziert oder übersprungen ist. Ändern sich in KiCad viele Bauteile auf einmal (zum Beispiel nach *Update PCB from
Schematic*), zeigt das Fenster ein Banner, und copperlint bewegt sie nicht, bis Sie wählen: sie dort halten, wo sie sind,
oder beweglich lassen.
