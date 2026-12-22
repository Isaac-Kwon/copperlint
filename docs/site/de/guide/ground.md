---
translates: 5c81d978eb30
---

# Ground-Planes: Lint, Pour und Refill

Fünf Lint-Regeln der Routing-Stufe beurteilen das Massekupfer eines gerouteten Boards, eine sechste die Leiterbahnen,
die die Grenze einer Partition kreuzen, und zwei Befehle, `copperlint pour`
und `copperlint refill`, schreiben Ground-Pours in eine separate Kopie des Boards. Die Regeln stehen mit allen Parametern in
der [Regelreferenz](../rules/index.md).

## Was die Regeln prüfen

Sie laufen im normalen [Lint](lint.md)-Lauf, sobald das Board Kupfer hat: Zonen für die Ground-Plane-Regeln, Leiterbahnen für `PART-CROSS`. Ohne sie meldet die Regel „nicht anwendbar“. Platzierungsänderungen verschieben kein
Kupfer, deshalb beurteilen die Regeln nur geroutete Boards. Eine Zone, die schraffiert ist oder keine Füllung hat, wird als
unbekannt gemeldet („Zonen in KiCad neu füllen“), nie als sauber: Die Regeln füllen selbst nichts neu.

| Regel | Findet |
| --- | --- |
| `ISLAND` | Pour-Kupfer ohne Pad seines Netzes im eigenen Stück (totes Kupfer) und große Stücke, die durch weniger als zwei Pads, Vias oder Leiterbahnen mit ihrem Netz verbunden sind (schwach). Zonen ohne Netz werden übersprungen. |
| `PLANE-FRAG` | Eine Ground-Plane, die auf einer Lage in mehrere Stücke zerfällt, und lange Strecken fremder Leiterbahnen in einer Ground-Plane auf ihrer eigenen Lage. Stücke verbinden oder die Leiterbahn auf eine Signallage verlegen. |
| `STITCH` | Ground-Pours auf zwei Kupferlagen, die sich überlappen, aber nicht durch genug Vias verbunden sind. Gemeldet werden der von einem verbindenden Via oder Through-Hole-Pin am weitesten entfernte Punkt und die Fläche jenseits des Limits. |
| `EMC-EDGE-STITCH` | Ein fehlender Via-Zaun am Boardrand, wo Ground-Pours auf zwei Lagen den Rand erreichen. |
| `GND-POLICY` | Eine Ground-Plane, die der `ground_policy` einer freigegebenen Partition nicht folgt (siehe unten). |
| `PART-CROSS` | Eine Leiterbahn, die die Grenze einer freigegebenen analogen oder digitalen Partition außerhalb ihrer Kreuzungsfenster kreuzt (siehe unten). Signal-, Versorgungs- und Massenetze werden beurteilt, außer Netzen, die die Fakten als Plane-Netze markieren (ein Ground-Plane-Netz überlässt die Regel `GND-POLICY`), und Netzen ohne Kupfer. |

`EMC-EDGE-STITCH` läuft nur, wenn das Board `max_freq_mhz` (der Abstand ist dann ein Zwanzigstel der Wellenlänge auf FR-4,
`er` 4,2) oder `pitch_mm` angibt; ohne beides meldet die Regel „nicht anwendbar“. `GND-POLICY` braucht eine freigegebene
Partition mit `ground_policy` und einer Region.

Die Schwellen sind heuristische Vorgaben, keine Norm legt sie fest. Beispiele: `ISLAND` nennt ein Stück ab
`weak_min_area_mm2` (20) schwach, wenn es weniger als `min_links` (2) Verbindungen hat; `STITCH` beurteilt gegen ein quadratisches Raster
mit `pitch_mm` (10); `PLANE-FRAG` toleriert `max_cut_mm` (5) fremde Leiterbahn und beurteilt Pours der Außenlagen nur mit
`judge_outer_cuts`. Überschreiben lässt sich wie bei jedem Parameter: für das ganze Board mit `--param RULE.name=value` oder
`rules.<RULE-ID>.params`, für ein Netz mit einem freigegebenen `limits`-Eintrag, siehe [Design Intent](intent.md). Jeder
Befund nennt die Herkunft seines Limits.

## Pour auf einer Kopie

```bash
copperlint pour BOARD -o COPY --net GND [--layers F.Cu,B.Cu|all] [--policy auto|solid|split]
                [--intent INTENT] [--fab FAB] [--stitch-pitch-mm MM] [--no-stitch]
                [--edge-fence --max-freq-mhz F] [--fence-band-mm MM]
                [--split-gap-mm MM] [--bridge-margin-mm MM]
                [--replace] [--no-refill] [--result FILE] [--overwrite-copy]
```

Der Befehl schreibt nie in `BOARD`. `COPY` wird abgelehnt, wenn sie die Eingabe ist, schon existiert (ohne
`--overwrite-copy`) oder in einem privaten Ordner des Repositorys liegt. In der Kopie passiert Folgendes:

1. Pro Pour-Lage kommt eine Zone über den ganzen Boardumriss hinzu, benannt `copperlint:pour:<net>:<layer>` (Standardlagen
   `F.Cu` und `B.Cu`).
2. `kicad-cli` füllt die Zonen auf einer eigenen temporären Kopie neu.
3. Stitching-Vias des Netzes kommen auf ein Raster (`--stitch-pitch-mm`, Standard 10), wo beide Lagen Masse-Füllung mit
   genug Platz haben; danach wird erneut gefüllt.
4. Mit `--edge-fence --max-freq-mhz F` kommt zusätzlich eine Via-Reihe entlang des Boardrands, im Abstand eines Zwanzigstels der
   Wellenlänge bei dieser Frequenz (Standardband `--fence-band-mm` 2).

Eine Lage, die schon eine eigene Zone mit Priorität 0 enthält, wird übersprungen, weil KiCad für überlappende Zonen
verschiedene Prioritäten braucht; das Ergebnis nennt Lage und Grund. Eigene Zonen werden nie verändert, gesperrte Footprints nie
verschoben. `--replace` entfernt zuerst die Zonen, Trennbereiche und Stitching-Vias eines früheren Laufs (und sonst nichts);
ohne diese Option wird eine vorhandene `copperlint:pour:*`-Zone abgelehnt. Gleiche Optionen ergeben eine byteidentische Kopie.

Ohne `kicad-cli` oder mit `--no-refill` werden die Zonen ungefüllt geschrieben, es werden keine Vias gesetzt, und das
Ergebnis sagt es.

```bash
copperlint pour board.kicad_pcb -o board.pour.kicad_pcb --net GND --intent board.intent.yaml \
    --edge-fence --max-freq-mhz 2450
copperlint lint board.pour.kicad_pcb --intent board.intent.yaml --summary
```

Die Kopie in KiCad öffnen, prüfen und übernehmen, was passt. Nur die Zonen einer Kopie neu füllen:

```bash
copperlint refill BOARD -o COPY [--overwrite-copy]
copperlint wire ... --refill
```

`refill` schreibt eine Kopie, in der `kicad-cli pcb drc --refill-zones --save-board` jede Zone neu gefüllt hat;
`wire --refill` tut dasselbe für die verdrahtete Kopie, und die Notiz im Ergebnis nennt die `kicad-cli`-Version.

Exit-Codes von `pour`: `0` in Ordnung, `1` die Kopie hat neue DRC-Befunde gegenüber der Eingabe, `2` Nutzungs- oder
Eingabefehler. `refill` liefert `0` oder `2`.

## Geteilt oder durchgehend: `ground_policy`

Ein freigegebener `partitions`-Eintrag im [Design Intent](intent.md) kann festlegen, wie die Masse mit der Partitionsgrenze
umgeht:

```yaml
partitions:
  - id: ADC_ZONE
    kind: analog
    components: [U_ADC, C_ADC1, C_ADC2]
    boundary_components: [U_ADC]
    ground_policy: split_at_boundary   # oder solid_partitioned
    status: approved
```

Die Region ist das `region_mm`-Polygon des Eintrags oder, ohne dieses, die Hülle der Courtyards seiner `components`.

- `split_at_boundary`: Massekupfer darf die Grenze nur unter den `boundary_components` (ein ADC, ein Isolator) überqueren,
  dem Brückenfenster. `GND-POLICY` meldet mehr als `max_bridge_mm` (0,5) Überquerung anderswo.
- `solid_partitioned`: Die Plane unter der Partition muss mit der Plane ringsum ein Stück sein, ohne einen Schlitz entlang
  der Grenze, der länger als `max_gap_mm` (5) ist.

`pour --policy auto` (Standard) teilt, wenn eine freigegebene Partition `split_at_boundary` verlangt, und gießt sonst
durchgehend; `--policy solid` oder `--policy split` überstimmt das. Die Teilung entsteht mit Copper-Pour-Keepout-Regelbereichen
namens `copperlint:split:*`, `--split-gap-mm` breit (Standard 1), und bleibt `--bridge-margin-mm` (Standard 1) um den Courtyard
jedes Grenzbauteils offen. Hat ein freigegebener `ground_domains`-Eintrag zwei Massenetze, werden beide mit `--net` genannt;
das eigene Massenetz der Partition erhält dann eine eigene Zone über der Partition.

## Eine Partitionsgrenze kreuzen: `PART-CROSS`

Für Leiterbahnen gelten dieselben Fenster wie für die Masse. Ein Netz mit einem Pin in einer analogen oder digitalen
Partition und einem Pin außerhalb darf die Grenze der Partition nur innerhalb von `bridge_margin_mm` (1 mm) um den Courtyard
eines `boundary_components`-Bauteils kreuzen oder, bei einer `solid_partitioned`-Partition, um ein Brückenbauteil eines
freigegebenen `ground_domains`-Eintrags. Bei einer `split_at_boundary`-Partition öffnet sich der Pour nur an den
Grenzbauteilen: Nur sie öffnen ein Fenster, und die Grenze ist die, entlang der der Pour geteilt wird. `PART-CROSS` meldet:

- jede Kreuzung außerhalb der Fenster (Kosten: die Anzahl);
- mehr als `max_crossings` (2) Kreuzungen eines Netzes in den Fenstern, eine Grenze, die sich pro Netz oder pro Partition
  setzen lässt;
- in einer analogen Partition ein Signalnetz, das der Intent nicht als analog markiert und dessen Pins alle an Bauteilen außerhalb jeder Partition liegen, wenn sein Kupfer in die Partition führt: Jede Kreuzung zählt, Fenster entschuldigen sie nicht (Versorgungsnetze solcher Bauteile werden nicht beurteilt);
- bei einer gezeichneten `region_mm`-Grenze oder einer `split_at_boundary`-Partition ein Netz, dessen Pins alle an Bauteilen der Partition (Mitglieder oder Grenzbauteile) liegen, dessen Kupfer aber die Grenze verlässt und zurückkehrt: Auch diese Kreuzungen müssen durch ein Fenster gehen;
- bei einer `split_at_boundary`-Partition ohne `region_mm` ein Netz, das PART-AD als fremd für die Partition behandelt (ein Pin an Bauteilen der anderen Art und keiner an denen dieser Partition, etwa ein digitales Netz zwischen den analogen Bauteilen hindurch), wenn sein Kupfer die Grenze kreuzt, entlang der der Pour geteilt wird: Jede Kreuzung zählt, Fenster entschuldigen sie nicht.

Eine Leiterbahn, die kreuzt und innerhalb von `min_excursion_mm` (0,5) Kupfer zurückkehrt, etwa an einer angeschnittenen
Ecke, zählt nicht. Teilen sich zwei Partitionen eine Grenze, wird eine Kreuzung dort einmal beurteilt, gegen die Fenster
beider, und einmal unter beiden IDs gemeldet. Ist das Netz für eine der beiden fremd (der letzte Fall oben), wird die
Kreuzung einmal als diese fremde Kreuzung gemeldet, nur unter der ID der geteilten Partition: Kein Fenster der anderen
Partition entschuldigt sie.

Überall sonst bleibt ein für die Partition fremdes Netz PART-AD überlassen, das es meldet, wenn es mehr als
`min_net_inside_mm` in der Region von PART-AD verläuft: dem `region_mm`-Polygon oder, ohne ein solches, der Hülle jedes
Clusters der Bauteile der Partition. Bei einer geteilten Partition ohne `region_mm` wird der Pour entlang einer einzigen
Hülle um alle Bauteile geteilt, die weiter ist als die Hüllen der Cluster. Eine fremde Leiterbahn zwischen zwei Clustern
liegt deshalb innerhalb der Teilungsgrenze und außerhalb der Region von PART-AD; darum zählt `PART-CROSS` dort die
Kreuzungen der Teilungsgrenze. Ein fremdes Netz, das zusätzlich durch die Hülle eines Clusters verläuft, erhält von jeder
der beiden Regeln eine Meldung: von PART-AD für die Länge in der Hülle, von `PART-CROSS` für die Kreuzungen der
Teilungsgrenze.

Ein fremdes Netz, das an einem Bauteil innerhalb der Teilungsgrenze endet (ein digitales Bauteil zwischen den analogen
Bauteilen), lässt sich nicht um sie herum verlegen. Die Meldung nennt dann das Bauteil, und die Abhilfe ist, das Bauteil
aus der Grenze heraus zu verschieben oder es zu einem Bauteil der Partition zu machen; neu verlegen allein behebt sie
nicht. Ein gesperrtes Bauteil wird als gesperrt genannt, und Sie verschieben es selbst.

Tragen Sie den Wandler, die Isolatoren und die Bauteile des Versorgungsfilters als `boundary_components` beider Partitionen
ein, die sie verbinden: Jede Leitung, die kreuzen muss, hat dann auf jeder Seite ein Fenster, und ein geteilter Pour öffnet
sich dort ebenfalls. Eine Partition ganz ohne Fenster, die gekreuzt wird, wird einmal als unbekannt gemeldet.

## Die Ergebnisdatei

Neben der Kopie liegt `COPY.pour.json` (oder `--result FILE`) mit `schema: copperlint/pour@0`. Sie listet jede Zone, jeden
Keepout und jedes Via, die der Befehl hinzugefügt hat, die verlangte und die verwendete Pour-Policy, den Zustand von Refill
und Stitching (mit Grund und den abgelehnten Kandidaten-Vias) sowie den Ground-Plane-Lint vorher und nachher (Befunde und
Unbekannte je Regel). Dazu kommen die KiCad-DRC-Änderung gegenüber der ebenso neu gefüllten Eingabe und Notizen. Der Befehl
druckt dasselbe als kurze Zusammenfassung. Stellen, die das Werkzeug nicht erreicht, etwa ein Bauteil-Pad im Weg eines
Stitching-Vias, bleiben als Lint-Befunde zum Beheben stehen. Siehe die [Schemas](../schemas/index.md).

## Grenzen

- Pours werden nur in eine separate Kopie geschrieben. Es gibt keinen Live-Commit von Pours in KiCad; das offene Board
  bleibt unberührt.
- Vorhandene Zonen bleiben, wie sie sind. Eine Lage mit eigener Zone der Priorität 0 wird nicht gegossen.
- `PART-CROSS` misst eine Partition ohne `region_mm` (und ohne geteilte Masse) an der Region von PART-AD: den Hüllen der
  Cluster ihrer Bauteile. Eine Leiterbahn, die zwischen zwei Clustern verläuft, kreuzt diese Grenze ebenfalls, und ein
  fremdes Netz, das zwischen zwei Clustern verläuft, ohne in eine Hülle einzutreten, liegt außerhalb dieser Region, sodass
  keine der beiden Regeln es meldet. Zeichnen Sie `region_mm` für eine Partition, deren Kreuzungen zählen.
- Bei einer `split_at_boundary`-Partition ohne `region_mm` meldet `PART-CROSS` ein fremdes Netz nur dort, wo sein Kupfer
  die Teilungsgrenze kreuzt. Kupfer der anderen Art, das ganz innerhalb dieser Grenze und außerhalb jeder Cluster-Hülle
  liegt (beide Enden an Bauteilen zwischen den Clustern), kreuzt nichts, und PART-AD meldet ein dort platziertes Bauteil
  der anderen Art nicht, sodass keine der beiden Regeln sie meldet. Zeichnen Sie `region_mm` für eine solche Partition:
  PART-AD misst fremdes Kupfer und fremde Bauteile dann an der gezeichneten Grenze.
- Schwellen sowie Raster- und Zaunabstände sind heuristische Vorgaben. Sie sind ein Ausgangspunkt, den man pro Board oder
  pro Netz überschreibt, keine Freigabe.
- Refill und Stitching brauchen `kicad-cli`: `COPPERLINT_KICAD_CLI` setzen, es in den `PATH` legen oder KiCad im
  Standard-Installationsordner lassen.
