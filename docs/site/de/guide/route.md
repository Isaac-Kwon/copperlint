---
translates: 900b4d1e9b1f
---

# Eine Kopie routen

`copperlint route` routet ein Board mit Leiterbahnen, Vias und Ground-Pours. Der Befehl arbeitet offline: Er liest das
Board und schreibt eine separate Kopie. Es gibt keinen Befehl, der das Routing auf ein in KiCad geöffnetes Board anwendet.

```bash
copperlint route BOARD.kicad_pcb -o build/routed.kicad_pcb --lint --verify-drc
```

Vorhandene Leiterbahnen, Vias und Zonen bleiben erhalten; der Router fügt nur Elemente hinzu. Die Füllung einer Zone, die als Innenlagen-Plane dient, wird beim Neufüllen der Kopie neu berechnet. Pour-Zonen eines früheren copperlint-Laufs werden wiederverwendet, nicht doppelt angelegt. Dasselbe Board, dieselben
Optionen und derselbe Intent ergeben dieselben Elemente mit denselben IDs.

## Was geschrieben wird

| Datei | Inhalt |
| --- | --- |
| die Kopie (`-o`) | das Board mit den neuen Zonen, Leiterbahnen und Vias |
| `<Kopie>.route.json` | das Ergebnis im Format [`copperlint/route@0`](../schemas/route.schema.json); `--result` nennt eine andere Datei |
| `<Kopie-Stamm>.kicad_dru` | Design-Regeln für Pads, die ihren Pour anders anbinden als die eigene Einstellung der Zone; nur bei Bedarf geschrieben |

Der Befehl verweigert das Schreiben über das Eingabe-Board, das Ersetzen einer vorhandenen Kopie ohne
`--overwrite-copy` und einen Kopienamen, der die `.kicad_dru` des Eingabe-Boards teilen würde. Die Ergebnisdatei darf
keine Datei des Projekts des Eingabe-Boards sein. Die `.kicad_dru` und die Projektdatei des Eingabe-Boards werden nicht
neben die Kopie kopiert.

## Welche Netze, und wie

Geroutet werden nur Netze mit mindestens zwei Pads. Der Geltungsbereich ist, in dieser Reihenfolge:

1. `--nets`, eine Liste von Netznamen oder `all`;
2. sonst die Netze, die in den freigegebenen `routing`-Einträgen des [Design-Intents](intent.md) genannt sind;
3. sonst, wenn es keinen solchen Eintrag gibt, alle Netze.

Ein Netz wird entweder mit **Leiterbahnen** verbunden oder **gepourt**. Masse-Netze werden gepourt, und `--pour` nennt weitere Netze. Bei einem Board mit vier oder mehr Kupferlagen sucht der Router zuerst nach Innenlagen-Planes: ein genehmigter Eintrag `routing.planes`, die großen Innenlagen-Zonen des Boards selbst oder der Standardaufbau Signal/Masse/Versorgung/Signal. Masse- und Versorgungsnetze mit einer Plane liegen auf dieser Plane, jedes Pad bekommt ein Fanout-Via, und die Ergebnisdatei listet sie unter `planes`. Hat ein Masse-Netz keine Plane, wird es mit Leiterbahnen geroutet, außer `--pour` oder `--pour-layers` nennt es. Ein Routing-Eintrag kann die Methode eines Netzes festlegen (`trace`, `pour` oder `auto`). Bei `auto`
wird auch ein Versorgungsnetz gepourt, wenn das Board vier oder mehr Kupferlagen hat und der Eintrag dem Netz Lagen
zuweist. Eine Kupferlage trägt den Pour genau eines Netzes; ein Netz, das keine freie Pour-Lage findet, wird mit
Leiterbahnen geroutet, und ein Hinweis meldet das. Die Standard-Pour-Lage ist die letzte Kupferlage; `--pour-layers`
oder das Feld `layers` des Eintrags wählen andere.

Leiterbahnen verlaufen unter 0 und 90 Grad sowie diagonal, auf einem aus den Regeln abgeleiteten Raster. Ihre Breite ist
die Breite der Netzklasse oder der `width_mm` des Routing-Eintrags und wird vergrößert, wenn der Intent der Netzklasse
einen maximalen Strom gibt (IPC-2221). Vias erhalten die Größe der Netzklasse, innerhalb des minimalen Bohrdurchmessers
und des minimalen Restrings des Fertigungsprofils. Differentielle Paare werden nicht als Paare geroutet, und Längen
werden nicht angeglichen.

## Pad-Anbindungen

Jedes Pad eines gepourten Netzes auf einer Pour-Lage erhält eine Thermal-Relief. Ein freiliegendes Pad wird massiv
angebunden. Ein Routing-Eintrag kann für ein Netz eine andere Anbindung verlangen (`thermal` oder `solid`) oder für ein
einzelnes Pad (`thermal`, `solid` oder `none`), gegebenenfalls mit einer Speichenbreite. Ein Pad ohne Kupfer auf einer
Pour-Lage wird durch eine Leiterbahn angebunden und führt über ein Via zur Ebene. Eine massive Anbindung aus einem
Eintrag wird nur verwendet, wenn der Eintrag freigegeben ist.

Bei kleinen Bauteilen mit zwei Pads sagt der Router das Kupfer an beiden Pads voraus. Wenn die beiden Seiten zu stark
abweichen, verbreitert er die dünne Leiterbahn am Pad oder verengt die Speichen dieses Bauteils, um das Risiko des
Tombstoning zu senken. Die Ergebnisdatei und die ausgegebene Zusammenfassung listen, was getan wurde.

## Routing-Einträge im Design-Intent

```yaml
routing:
  - id: main
    status: approved
    rationale: Ground on the bottom layer, supply tracks wider.
    scope: {nets: all, exclude_nets: [NC_TEST]}
    layers: [F.Cu, B.Cu]          # track layers
    nets:
      - {net: GND, method: pour}
      - {net: VIN, width_mm: 0.6, critical: true}
    joins:
      - {pad: J1.4, join: solid, reason: carries the return current}
    params: {grid_pitch_mm: 0.1}
```

Kritische Netze sowie Takt- und kritische Netzklassen werden vor den anderen geroutet. `params` akzeptiert außerdem
`via_cost`, `iterations` und `budget`. Zwei freigegebene Einträge, die einem Netz eine unterschiedliche Methode oder
unterschiedliche Lagen geben, sind ein Fehler. `--include-proposed` verwendet auch vorgeschlagene Einträge, erzeugt aus
ihnen aber nie eine massive Anbindung. Das [Intent-Schema](../schemas/intent.schema.json) enthält alle Felder.

## Partitionszonen

Mit freigegebenen `partitions` im Design-Intent kann der Router jedes Netz aus den Partitionen heraushalten, die ihm
fremd sind, so gelesen, wie der Lint sie liest: die Region, die `PART-AD` misst, und die Körper der Wandler, Referenzen
und analogen Grenzbauteile, die `AN-DIG-UNDER` schützt.

- `--zones wall` sperrt diese Zellen für die fremden Netze. Hat eine Verbindung keinen anderen Weg, oder erschöpft die
  Suche danach ihre Grenze pro Suche, wird sie noch einmal durch die Wand geroutet; eine ummauerte Verbindung ohne Weg
  drumherum wird also ohne ihre Wände geroutet. Ein aufgebrauchtes Einheitenbudget kann weiterhin eine offen lassen,
  wie ohne Zonen, und selten kann ein Via eines früheren Pfads desselben Netzes den Via-Platz einer späteren
  Verbindung sperren, wie jeder Kostenterm. Das Ergebnis zählt sie in
  `stats.zone_relaxed` und listet sie mit ihrem Netz unter `partition_zones.relaxed`.
- `--zones cost` berechnet stattdessen für jeden Schritt in eine solche Zelle einen Preis (`zone_mult` in den Routing-`params`,
  in Tausendsteln eines Grundschritts).
- `--zones off` routet ohne Zonen. Ohne die Option entscheidet der Routing-Parameter `zone_mode`; sein Standard ist
  `off`.

Hat der Pfad einer Verbindung einen Zonenpreis bezahlt (auch bei den Paaren, die nur im Modus `wall` einen Preis erhalten) oder einen Preis für eine Lücke in der Bezugsebene, und reicht das bepreiste Gebiet über das Suchfenster hinaus, wird die Verbindung noch einmal in einem größeren Fenster gesucht, das diese Zonen und die Lückenzellen enthält; so kann sie um ein bepreistes Gebiet herumgehen, wenn das weniger kostet. Der neue Pfad wird nur behalten, wenn er echt billiger ist.

Manche Paare erhalten auch im Modus `wall` nur einen Preis, zum Beispiel ein Netz mit einem Pad in der Partition. Das
Ergebnis listet sie mit dem Grund unter `partition_zones.cost_only`, und die Zusammenfassung gibt sie aus. Gepourte
Netze erhalten weder Wand noch Preis, und die Zonen liegen nur auf den Leiterbahnlagen. Ein Netz, dessen eigenes
`max_under_mm` für einen geschützten Körper von dem des Körpers abweicht (ein freigegebener `limits`-Eintrag), erhält
an diesem Körper weder Wand noch Preis, weil die Zone nur eine Toleranz kennt; eine Notiz im Ergebnis nennt es. Ein
Routing-Eintrag kann mit `terms` die Wände und Preise einer Regel für die Netze seines Geltungsbereichs abschalten (zum
Beispiel `terms: {PART-CROSS: off}`): das wirkt für `PART-AD`, `AN-DIG-UNDER`, `PART-CROSS` und die
Referenzlagen-Regeln `RET-PATH`, `RET-VIA` und `STACK-REF`, und bei einem Schalter für jede andere Regel warnt die
Intent-Prüfung. Ein Board ohne Partitionen baut
keine Zone, sein Ergebnis ist also dasselbe wie mit `--zones off`. Hat ein Board Partitionen, aber es entsteht keine
Zone (zum Beispiel ist `PART-AD` aus), sagt eine Notiz im Ergebnis, warum.

Solange `PART-CROSS` läuft, werden die Netze, die die Regel beurteilt, auch vom Grenzband außerhalb der
Querungsfenster ferngehalten: Netze, die eine Partitionsgrenze queren müssen (Signal-, Versorgungs- und
Masseleiterbahnen; gegossene Netze bleiben außen vor), die Netze, die auf einer Partition mit gezeichneter
`region_mm`-Kontur oder geteilter Masse bleiben, und auf einer analogen Partition die Signalnetze von Bauteilen
außerhalb jeder Partition, die dort kein Fenster bekommen. Auf einer Partition mit geteilter Masse ohne `region_mm`
folgt das Band der Kontur der Fläche, an der die Regel misst. Das Band wird mit der Geometrie der Regel selbst
geschnitten und öffnet sich nur dort, wo eine Leiterbahn die Region in einem Fenster dieser Partition verlässt. Ein
abgesperrtes Netz ohne Verbindung unter `partition_zones.relaxed` macht deshalb keine Querung, die die Regel außerhalb
der Fenster meldet (die Suche sieht die Mittellinien der Leiterbahnen zwischen Rasterpunkten, nicht die kurze
Verbindung vom Raster zu einem Pad). Wo zwei Partitionen eine Kontur teilen, zählt eine Querung dort einmal. Ein Netz,
das beide Partitionen beurteilen, darf das gemeinsame Stück an einem Fenster jeder der beiden Partitionen queren, weil
die Regel dort beide gelten lässt: sein Band steht als `<Partitions-ID>:shared` im Ergebnis und öffnet sich an den
Fenstern beider Partitionen, wo die beiden Konturen auf einer Geraden liegen und die Regionen auf verschiedenen Seiten.
Eine Partition mit mehreren solchen Nachbarn bekommt ein Band für jede Gruppe von Nachbarn, die dieselben Netze
beurteilen; es steht als `<Partitions-ID>:shared:<Nachbar-IDs, mit + verbunden>` im Ergebnis und öffnet sich nur an
den eigenen Fenstern der Partition und an den Fenstern dieser Nachbarn.
Ein Netz, das nur eine der beiden Partitionen beurteilt, bleibt bei den Fenstern dieser Partition. Die Suche zählt Querungen wie die Regel (ein kurzer Ausflug innerhalb von
`min_excursion_mm` zählt nicht), über das gesamte Kupfer eines Netzes zusammen, und lässt eine Stelle aus, die sie
nicht sicher beurteilen kann (neben einem Fenster, an einer Ecke der Kontur, die eine Leiterbahn schneidet, neben
einem kurzen Ende eines Pfades), sodass sie nie mehr zählt, als die Regel für dasselbe Kupfer melden würde. Das Band selbst bleibt auch dort geschlossen, wo ein kurzer Ausflug nicht
zählen würde. Querungen in den Fenstern über `max_crossings` hinaus werden nicht bepreist. `zone_wall_min_speed`
betrifft diese Netze nicht: Querende Netze und die eigenen Netze einer Partition werden unabhängig von ihrer
Geschwindigkeit abgesperrt, und nur fremde Netze und die Netze von Bauteilen außerhalb jeder Partition werden darunter
stattdessen bepreist. Ein querendes Netz, dessen nächstes Fenster weit abseits seines Weges liegt (der Weg hindurch
mehr als dreimal so lang wie der gerade Weg zwischen seinen Pads innen und außen und mehr als 10 mm länger), wird
stattdessen auf dem Band bepreist, und das Ergebnis listet es mit dem Grund `far_window`. Eine Zone, deren Band kein
Fenster öffnet, bepreist ihre querenden Netze mit dem Grund `no_window`. Ein abgesperrtes Netz, das der erste
Durchgang offen lässt, wird zuerst noch einmal allein mit seinen Zonen gesucht. Eine Verbindung, die nur an einem Fenster queren kann, wird zu den Fenstern hin gesucht, und mit
Zonen sucht eine Verhandlungsiteration nur die Netze neu, die einen Konflikt halten oder deren Suchbereich ein anderes
Netz verlassen hat.

### Wer ausweicht

Wo die Zonen noch zwei Netze dieselben Zellen wollen lassen, sagt `--yield` (oder der Routing-Parameter
`yield_by_speed`), welches ausweicht, nach dem Geschwindigkeitsrang jedes Netzes (quiet, slow, medium, fast):

- `analog_first` (Standard): Ruhige Netze weichen nie aus. Das sind die analogen, Referenz-, Hi-Z-, Guard-, Masse-
  und Versorgungsnetze, die Netze zwischen einem Quarz und seinem IC und jedes Netz, das der Plan als analog
  kennzeichnet (eine Sensorkette, ein symmetrisches Paar, ein analoger oder Referenz-Pin eines Wandlers, eine
  Netzklasse analog oder sensitive), unabhängig von ihrer Geschwindigkeit. Digitale Netze weichen aus, das
  langsamere zuerst, sodass ein schnelles Netz am wenigsten abknickt.
- `faster`: Das schnelle Netz weicht zuerst aus; ruhige Netze nie.
- `slower`: Das ruhige Netz weicht zuerst aus; schnelle Netze nie.
- `off`: Keines wird bevorzugt.

Ein Netz, das nie ausweicht, wird nie dafür ausgewählt, seine Wände für ein anderes Netz aufzugeben. Hat es gar
keinen Umweg, routen es die gelockerte Wiederholung oder das erneute Routen ohne Zonen trotzdem durch seine Wände,
und die Routing-Hinweise sagen das. Sonst wird es bevorzugt, ohne dass ihm der kürzere Weg zugesichert ist: Eine geteilte Zelle kostet es weniger als die anderen, eine
Rip-up-Runde routet es vor den gescheiterten Netzen, die ausweichen dürfen, und bleibt es offen, nimmt die Suche es
zuerst. Hat das andere Netz keinen Umweg, kann es sich trotzdem bewegen. Die Netze werden in der Reihenfolge des
Plans festgeschrieben; der Routing-Parameter `yield_commit_order: quiet_first` schreibt die Netze, die nie
ausweichen, in ihrer Gruppe zuerst fest.

Mit `--zones wall` wird, wenn die überbelegten Zellen nicht mehr weniger werden, ein ummauertes Netz, das ausweichen
darf und dessen Weg mehr als drei Iterationen in Folge überbelegte Zellen auf oder neben seiner Wand belegt hat,
durch seine Wände geroutet (das in der Reihenfolge vorderste;
bei Gleichstand das im Plan spätere).
Hat der Preis einer geteilten Zelle seine Obergrenze erreicht, endet die Verhandlung nach sechs Iterationen zu
diesem Preis, in denen die überbelegten Zellen nicht weniger wurden und kein Netz ausgewichen ist, außer ein
ummauertes Netz, das ausweichen darf, hat ein bis drei Iterationen in Folge überbelegte Zellen auf oder neben seiner
Wand belegt, denn es kann noch ausweichen. Der Durchgang nach der Verhandlung, der jedes Netz frei von den Netzen
vor ihm routet, löst die noch geteilten Zellen auf.
Ein ummauertes Netz mit einer offenen Verbindung wird noch einmal ohne seine
Zonen geroutet, außer wenn die Nachgabe-Reihenfolge aus ist (`--yield off` oder `yield_by_speed: off`; dieser Schritt gehört zum Nachgeben; die oben beschriebene Suche mit den
Zonen läuft unabhängig von `--yield`). Das Ergebnis listet solche Verbindungen unter `partition_zones.relaxed` mit der Ursache `yield` oder
`unzoned`, und `partition_zones.per_net` zählt sie pro Netz mit dem Rang des Netzes, seinem Faktor und dem Grund für
den Rang; `params.costs` enthält den Faktor jedes Rangs. Die Reihenfolge wirkt nur, wenn eine Zone gebaut wird.

### Umwege, die ihre Referenzebene behalten

Ein Netz, das um eine Zone geschickt wird, kann verlieren, was seinen alten Weg gut machte: die Ebene darunter,
eine Rückführungsvia nahe seinem Lagenwechsel. Ist eine Zone gebaut, lässt `--detour-reference on` (Standard;
auch der Routing-Parameter `detour_reference`) die schnellen und mittleren Netze in der Suche dafür zahlen, mit
dem, was der Lint dafür melden würde:

- eine Leiterbahn über einer Lücke oder Trennung in der Ebene einer Nachbarlage, für die Netze, die `RET-PATH`
  beurteilt. Die Ebene ist der Umriss der Zonen der Ebenennetze auf der Lage neben der Leiterbahn (die der Platine
  und die eigenen des Routers), gezählt, wenn er mindestens `min_ref_coverage` der Platine bedeckt; die Grenze
  zwischen zwei Ebenennetzen zählt als Lücke. Wie in der Regel ist eine Lücke zwischen zwei getrennten Stücken der
  Ebene eine Trennung und kostet immer; eine Aussparung in einem Stück kostet erst ab `min_void_run_mm`, und die
  Länge innerhalb von `escape_mm` um die Enden und Vias der Leiterbahn wird nicht gezählt.
- eine Via zwischen zwei Lagen, die beide eine Referenz haben und keine teilen, weit von einer Rückführungsvia
  eines Masse- oder Ebenennetzes (`max_return_via_mm`, `min_return_vias`), für die Netze, die `RET-VIA` beurteilt.
  Durchgehende Vias und Durchsteck-Pads dieser Netze zählen als Rückführung, ebenso die Ebenenvias des Routers.
- eine Via auf eine Leiterbahnlage ohne Referenzebene, für die Netze, die `STACK-REF` beurteilt. Dies ist nur ein
  Preis: Die Regel meldet eine Kosten pro Lage, nicht pro Netz. Hat keine Leiterbahnlage eine Ebene, wird er nicht
  gebaut.

Gewicht und Parameter jeder Regel gelten wie im Lint-Lauf, und eine abgeschaltete Regel trägt nichts bei. Nichts
wird gesperrt: Ein Netz nimmt die Lücke weiterhin, wenn jeder andere Weg mehr kostet. Langsame und ruhige Netze,
gegossene Netze und ein Netz mit einem eigenen Grenzwert für eine dieser Regeln erhalten dafür keinen Preis. Das
Ergebnis listet die bepreisten Netze je Term unter `partition_zones.detour_reference`. Die Preise schätzen, was
der Lint melden würde: Der Umriss ist nicht die Füllung, daher bleiben Antipads, der Raum um Pads und die
Leiterbahnen auf der Ebenenlage, die ihre Füllung schneiden, ungesehen. Prüfen Sie den Lint der neu gefüllten
Kopie. `--detour-reference off` routet wie zuvor.

## Zonen und `kicad-cli`

Der Router plant die Pour-Zonen, füllt sie aber nicht. Wenn `kicad-cli` gefunden wird, werden die Zonen der Kopie neu
gefüllt (auf einer temporären Kopie von copperlints eigener), ein auf zwei oder mehr Lagen gepourtes Netz erhält
Stitching-Vias, neue hängende Leiterbahnen und Vias werden entfernt, und die Verbindungen jedes Netzes werden auf dem
neu gefüllten Board gezählt.

Ohne `kicad-cli` oder mit `--no-refill` werden die Zonen ungefüllt geschrieben, und gepourte Netze werden als
`poured_unverified` gemeldet: Füllen Sie die Kopie in KiCad neu (Taste B) und prüfen Sie sie.

## Das Ergebnis lesen

Der Befehl gibt aus, wie viele Verbindungen geroutet wurden, die Pad-Anbindungen, jedes Netz, das nicht vollständig ist,
und für jede offene Verbindung die beiden Pins und einen Grund (zum Beispiel `blocked: no path on the grid`,
`no drop via within 2 mm` oder `budget`). Lesen Sie auch die Hinweise am Ende.

- `--lint` prüft Eingabe und Kopie und gibt HARD-Befunde und SOFT-Kosten für beide aus, mit den Zählern von
  `ROUTE-OPEN`, `ROUTE-VIA` und `TOMBSTONE`.
- `--verify-drc` führt den KiCad-DRC auf beiden aus und meldet neue Befunde. Dafür wird `kicad-cli` benötigt.

Der Exit-Code ist 2 bei einem Bedienungs- oder Eingabefehler, 1, wenn `--verify-drc` neue DRC-Befunde findet, und sonst
0. **Ein Exit-Code von 0 bedeutet nicht, dass alle Netze geroutet sind**: Prüfen Sie die Zusammenfassung oder die
Ergebnisdatei.

Der Router kann eine Verbindung schließen, obwohl dadurch eine HARD-Regel verletzt wird, etwa ein längerer Pfad als die Längengrenze erlaubt. Jeder so geschlossene HARD-Befund steht unter `force_closed` in der Ergebnisdatei, ein Eintrag je Befund und geroutetem Netz mit der Zahl seiner Verbindungen, und wird in der Zusammenfassung als `FORCE-CLOSED` ausgegeben; `counts.force_closed` und der Tab **Variants** zählen diese Einträge. Der Lint-Bericht der Kopie enthält den Befund.

Die Ergebnisdatei listet außerdem unter `needs_sim` die gekoppelten Abschnitte, die `MS-DIG-AWAY`, `MS-CLK-ADC` und `NOISE-3W` durchlassen, weil sie innerhalb ihres Grenzwerts liegen, aber nahe daran (höchstens `sim_margin_ratio`, Standard 20 %, darunter), oder, auf einem Netz, dessen freigegebener `net_signals`-Eintrag das Victim als nicht tolerant kennzeichnet, weil sie `sim_margin_ratio` (Standard 20 %) des Grenzwerts erreichen. Ein gekoppelter Abschnitt unter diesem Anteil wird auch auf einem empfindlichen Netz nicht aufgelistet. Der Lint beurteilt sie nicht: Prüfen Sie sie in einer Schaltungssimulation. Die Zusammenfassung gibt sie als `NEEDS SIMULATION` aus. Die Liste verwendet die Standardparameter der Regeln (der Befehl route kennt kein `--param`); ein Lint mit geänderten Parametern kann daher andere Abschnitte auflisten. Sie dient nur der Information und ändert nie einen Befund oder einen Kostenwert.

## Optionen

| Option | Bedeutung |
| --- | --- |
| `-o`, `--out PATH` | die neue Board-Kopie (erforderlich) |
| `--nets all\|NET[,NET...]` | zu routende Netze; kann wiederholt werden |
| `--pour NET[,NET...]` | diese Netze zusätzlich pouren |
| `--pour-layers LAYER[,...]` | Pour-Lagen (Standard: die letzte Kupferlage) |
| `--layers LAYER[,...]` | Leiterbahn-Lagen (Standard: die Lagen der Routing-Einträge, sonst alle Kupferlagen außer den Innenlagen-Planes, es sei denn, der Lagenaufbau markiert eine Lage als `mixed`) |
| `--include-proposed` | auch vorgeschlagene Routing-Einträge verwenden |
| `--zones off\|cost\|wall` | Partitionszonen (Standard: `zone_mode` des Intents, sonst `off`) |
| `--yield analog_first\|faster\|slower\|off` | wer ausweicht, wo die Zonen einen Konflikt lassen (Standard: `yield_by_speed` des Intents, sonst `analog_first`) |
| `--detour-reference on\|off` | mit Zonen zahlen schnelle und mittlere Netze die Referenzebenen-Kosten ihres Wegs (Standard: `detour_reference` des Intents, sonst `on`) |
| `--refill`, `--no-refill` | Zonen der Kopie mit `kicad-cli` neu füllen (Standard: an, wenn es gefunden wird) |
| `--verify-drc` | DRC von Eingabe und Kopie vergleichen |
| `--lint` | vor und nach dem Routing prüfen |
| `--pitch MM` | Rasterabstand, mindestens 0.05 (Standard: aus den Regeln) |
| `--lns` | sucht die offenen Netze mit einer Large-Neighbourhood-Suche und lässt den Kernel erneut auf Kupfer laufen, das die exakte Prüfung ablehnt (Standard: aus) |
| `--units N`, `--budget N` | Obergrenze für Arbeitseinheiten (Suchexpansionen), auf die Router-Stufen verteilt; beide Namen sind dieselbe Option (Standard: keine) |
| `--seed N` | Startwert der Large-Neighbourhood-Suche, wirkt also nur mit `--lns`; wird auch im Ergebnis vermerkt |
| `--fab NAME`, `--intent PATH` | Fertigungsprofil und Design-Intent |
| `--result PATH` | Ergebnisdatei |
| `--overwrite-copy` | eine vorhandene Ausgabe-Kopie ersetzen |
