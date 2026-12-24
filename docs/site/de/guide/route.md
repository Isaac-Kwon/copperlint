---
translates: 2ce44098d746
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
| `--refill`, `--no-refill` | Zonen der Kopie mit `kicad-cli` neu füllen (Standard: an, wenn es gefunden wird) |
| `--verify-drc` | DRC von Eingabe und Kopie vergleichen |
| `--lint` | vor und nach dem Routing prüfen |
| `--pitch MM` | Rasterabstand, mindestens 0.05 (Standard: aus den Regeln) |
| `--budget N` | Obergrenze für Suchexpansionen (Standard: keine) |
| `--seed N` | nur im Ergebnis vermerkt; ändert das Routing nicht |
| `--fab NAME`, `--intent PATH` | Fertigungsprofil und Design-Intent |
| `--result PATH` | Ergebnisdatei |
| `--overwrite-copy` | eine vorhandene Ausgabe-Kopie ersetzen |
