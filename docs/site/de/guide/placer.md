---
translates: ee70551df8df
---

# Placer

```bash
copperlint place BOARD -o COPY [--mode improve|readjust|scratch] [--seed SEED] [--budget N]
                 [--fab FAB] [--intent INTENT] [--anneal] [--move-routed] [--keep-routing]
                 [--split-edge-tabs] [--result RESULT] [--moves MOVES] [--overwrite-copy]
```

Der Placer ist für einen gegebenen Seed deterministisch. Er optimiert genau die Kenngrößen, die der Lint meldet (das HARD-Ausmaß
und die gewichteten SOFT-Kosten), mit demselben Evaluator wie die Regeln. Er schreibt nie in `BOARD`: Das Ergebnis wird in die
separate Datei `COPY` geschrieben; diese wird abgelehnt, wenn sie mit der Eingabedatei identisch ist oder bereits existiert (außer mit `--overwrite-copy`).

| Option | Bedeutung |
| --- | --- |
| `--mode` | `improve` (Standard), `readjust` oder `scratch`; siehe `copperlint place --help`. |
| `--seed` | Zufalls-Seed. Gleiche Eingaben und gleicher Seed liefern dasselbe Ergebnis. |
| `--budget` | Obergrenze für Kandidatenbewertungen (Standard 2000000). |
| `--anneal` | Fügt eine Annealing-Stufe hinzu (standardmäßig deaktiviert). |
| `--move-routed` | Verschiebt auch Bauteile mit angeschlossenem Kupfer. Standardmäßig deaktiviert (im Modus `scratch` implizit aktiv). |
| `--keep-routing` | Modus `scratch` bei einem gerouteten Board: behält die alten Leiterbahnen, Vias und Zonenfüllungen in der Kopie bei. Benötigt `--move-routed`. |
| `--split-edge-tabs` | Nur in der Kopie: trennt die Platinenkante zwischen den beiden Enden jeder Randlasche, die auf ihr sitzt, sodass die Lasche den Umriss in KiCad schließt. `body.edge_splits` listet, was getrennt wurde. |
| `--result` | Ergebnisdatei (Standard `<COPY>.place.json`, `schema: copperlint/place@0`). |
| `--moves` | Schreibt das Protokoll der akzeptierten Verschiebungen als JSON Lines. |

In KiCad oder per Intent gesperrte Footprints werden nie verschoben. Der Befehl gibt eine Zusammenfassung aus und endet mit
dem Exit-Code `1`, wenn HARD-Verletzungen verbleiben, sonst mit `0` und bei einem Eingabefehler mit `2`.

Der Modus `scratch` bei einem gerouteten Board macht das Routing ungültig. Daher entfernt er ausschließlich in der Kopie die
Leiterbahnen, Vias und Zonenfüllungen (Zonenumrisse bleiben erhalten) jedes Netzes mit einem verschobenen Bauteil und die
Ergebnisdatei listet je Netz auf, was entfernt wurde (`body.routing`). Das Lint-Ergebnis der Kopie entspricht dann dem, was die
Suche bewertet hat. `BOARD` wird nie verändert.

Randsteckverbinder: Ein Footprint mit einer eigenen offenen Edge.Cuts-Kette (die Kontaktlasche eines
Platinensteckverbinders oder eine Buchse, um die die Platinenkante eine Kerbe bildet) wird als Randlasche dieses Bauteils
gelesen, nicht als offener Umriss. So lässt sich auch ein Board lesen, dessen Bauteile noch nicht platziert sind.
HARD-EDGE-TAB verlangt beide Enden der Kette auf der Platinenkante und die Lasche nach außen gerichtet (eine Kerbe, also
eine Kette ohne Pad darin, zeigt nach innen). Vor den anderen Stufen setzt der Placer jedes solche Bauteil, das nicht
auf der Kante sitzt, auf die nächste gerade Kante, die passt, richtig gedreht, und lässt es dort. KiCad braucht außerdem
die Platinenkante zwischen den Laschenenden getrennt: `--split-edge-tabs` erledigt das in der Kopie. In einer
Live-Sitzung ändert copperlint den Umriss nicht; trennen Sie die Kante in KiCad.

## Was die Suche bepreist

Auf einem Board, das noch kein Kupfer hat, bepreist der Platzierer auch die Routing-Regeln, sodass seine Entscheidungen die Kosten des Routens der platzierten Netze berücksichtigen, zusätzlich zu Platzierungsregeln wie HPWL (die gewichtete Halbumfangslänge der Nicht-Plane-Netze) und PLACE-SPREAD (die platzierten Bauteile bleiben kompakt, unabhängig von der Konturgröße). Auf einem Board mit Leiterbahnen ist das Kupfer schon da, und nichts ändert sich. Nach der Suche rückt ein Verdichtungsschritt die platzierten Bauteile näher zusammen: Er bewegt ein Bauteil oder eine gebundene Gruppe nur dann zu den anderen, wenn kein HARD-Befund hinzukommt und die Kosten sinken, und lässt gesperrte, gehaltene und geroutete Bauteile in Ruhe. Er ist wie der Rest des Platzierers deterministisch. Weder die Bepreisung noch das Verdichten garantieren, dass HPWL oder PLACE-SPREAD sauber ist; der Lint-Bericht sagt, was bleibt.
