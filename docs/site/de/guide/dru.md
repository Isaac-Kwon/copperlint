---
translates: b127d9bed565
---

# Benutzerdefinierte KiCad-Regeln (`.kicad_dru`)

```bash
copperlint dru BOARD [--intent INTENT] [--fab FAB] [--copper-oz OZ] [--delta-t C]
                [--write | --in-place | --out OUT] [--force-block] [--check] [--quiet]
```

Kompiliert den freigegebenen Intent und das Fertigungsprofil in benutzerdefinierte KiCad-Entwurfsregeln, sodass der DRC von KiCad selbst
durchsetzt, was der Entwickler freigegeben hat. Standardmäßig wird der verwaltete Block ausgegeben.

- `--write` schreibt `<board stem>.copperlint.kicad_dru` neben die Board-Datei.
- `--in-place` legt zuerst ein Backup an und bearbeitet `<board stem>.kicad_dru` zwischen den copperlint-Markierungen. Text außerhalb
  der Markierungen wird nie angetastet; ein von Hand bearbeiteter Block bleibt erhalten, es sei denn, Sie übergeben `--force-block`.
- `--out OUT` schreibt eine Regeldatei an einen anderen Ort (per Markierungen zusammengeführt, falls sie existiert).
- `--check` führt `kicad-cli pcb drc` auf einer temporären Kopie mit den Regeln und einer Canary-Regel aus und meldet, ob
  KiCad die gesamte Datei geladen hat (`kicad-cli` verwirft eine Regeldatei mit Syntaxfehler stillschweigend).

Gibt eine freigegebene Netzklasse eine `voltage_v` an, enthält der Block zusätzlich spannungsabhängige Abstände zwischen Netzen nach der Abstandstabelle von IPC-2221B: Innenlagen sowie Außenlagen unbeschichtet oder mit der Beschichtung aus den freigegebenen Parametern der Regel `HV-SPACE`. Die Lint-Regel HV-SPACE nutzt dieselbe Tabelle. Das sind funktionale Abstände, keine Kriech- oder Luftstrecken für die Sicherheit.

`--copper-oz` und `--delta-t` legen die Kupferdicke und die Temperaturerhöhung fest, die für stromabhängig berechnete
Leiterbahnbreiten verwendet werden. Die Dateien `.kicad_pcb` und `.kicad_pro` werden nie verändert. Exit-Codes: `0`
erfolgreich, `1` die Prüfung ergab, dass die Regeln nicht geladen wurden, `2` Aufruf- oder Eingabefehler.
