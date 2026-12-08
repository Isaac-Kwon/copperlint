---
translates: 7ec2dad76064
---

# Placer

```bash
copperlint place BOARD -o COPY [--mode improve|readjust|scratch] [--seed SEED] [--budget N]
                 [--fab FAB] [--intent INTENT] [--anneal] [--move-routed] [--keep-routing]
                 [--result RESULT] [--moves MOVES] [--overwrite-copy]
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
| `--result` | Ergebnisdatei (Standard `<COPY>.place.json`, `schema: copperlint/place@0`). |
| `--moves` | Schreibt das Protokoll der akzeptierten Verschiebungen als JSON Lines. |

In KiCad oder per Intent gesperrte Footprints werden nie verschoben. Der Befehl gibt eine Zusammenfassung aus und endet mit
dem Exit-Code `1`, wenn HARD-Verletzungen verbleiben, sonst mit `0` und bei einem Eingabefehler mit `2`.

Der Modus `scratch` bei einem gerouteten Board macht das Routing ungültig. Daher entfernt er ausschließlich in der Kopie die
Leiterbahnen, Vias und Zonenfüllungen (Zonenumrisse bleiben erhalten) jedes Netzes mit einem verschobenen Bauteil und die
Ergebnisdatei listet je Netz auf, was entfernt wurde (`body.routing`). Das Lint-Ergebnis der Kopie entspricht dann dem, was die
Suche bewertet hat. `BOARD` wird nie verändert.
