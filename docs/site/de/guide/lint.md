---
translates: ef6d5548cdaf
---

# Lint und Berichte

```bash
copperlint lint BOARD [--fab FAB] [--intent INTENT] [--drc] [--no-project-exclusions]
                      [--param RULE.name=value] [-o OUTPUT] [--summary]
```

| Option | Bedeutung |
| --- | --- |
| `--fab FAB` | Fertigungsprofil, per Name (aus dem Ordner `fab_profiles/`) oder als Pfad zu einer Profildatei. |
| `--intent INTENT` | Design-Intent-YAML, siehe [Design Intent](intent.md). |
| `--drc` | Führt zusätzlich den DRC von `kicad-cli` auf einer temporären Kopie aus und übernimmt dessen Befunde in den Bericht. Benötigt `kicad-cli`. |
| `--no-project-exclusions` | Ignoriert die DRC-Ausnahmen, die in der `.kicad_pro`-Datei neben der Board-Datei gespeichert sind. |
| `--param RULE.name=value` | Überschreibt einen Regelparameter für diesen Durchlauf, zum Beispiel `HARD-OVERLAP.min_gap_mm=0.1`. Mehrfach angebbar. |
| `-o OUTPUT` | Schreibt den vollständigen JSON-Bericht in diese Datei. |
| `--summary` | Gibt die Textzusammenfassung statt JSON aus. |

Exit-Codes: `0` keine HARD-Verletzung, `1` mindestens eine HARD-Verletzung, `2` Aufruf- oder Eingabefehler.

Die Board-Datei wird nur gelesen. Mit dem Repository ausgelieferte Fertigungsprofile: `jlcpcb_2l_standard`,
`jlcpcb_4l_standard`, `jlcpcb_pcba_standard`, `pcbway_2l_standard`.

## Was ein Bericht enthält

Ein Bericht ist ein JSON-Dokument mit `schema: copperlint/report@0`, einem `envelope` (Zeitstempel, Tool-Version, Body-Hash) und
einem `body`. Der Body enthält:

- den **Score**: die Anzahl der HARD-Verletzungen mit ihrem Gesamtausmaß und die summierten SOFT-Kosten;
- jede **Verletzung**: Regel, Stufe (Tier), die beteiligten Referenzbezeichner, den gemessenen Wert samt Einheit, den Grenzwert und woher er
  stammt (Standardwert der Regel, Regelsatz, Board, Fertigungsprofil oder ein Eintrag je Instanz), einen Hinweis und Korrekturvorschläge;
- den ausgeführten **Regelsatz** mit jedem verwendeten Parameterwert und seiner Quelle;
- die **MANUAL**-Punkte und ob eine Person sie bestätigt hat;
- Hashes der Eingaben (Board, Intent, Fertigungsprofil), damit sich ein Bericht eindeutig dem beurteilten Zustand zuordnen lässt.

Gleiche Eingaben liefern auf jedem Rechner einen byteidentischen Body. Nur der Envelope hängt vom Zeitpunkt ab. Das Format
wird im [Berichtsschema](../schemas/index.md) beschrieben.

## Die Zusammenfassung lesen

`--summary` gibt Anzahl und Gesamtausmaß der HARD-Verletzungen, die SOFT-Kosten, den Zustands-Hash, eine Zeile pro ausgeführter Regel und die
wichtigsten Befunde aus. Die letzte Zeile nennt die Abdeckung: wie viele Katalogzeilen von einer implementierten Regel
geprüft wurden und wie viele Punkte der manuellen Prüfung vorbehalten bleiben.

Eine Regel, die ein Board nicht beurteilen kann (zum Beispiel eine Routing-Regel auf einem Board ohne Leiterbahnen), wird
mit Begründung als nicht anwendbar gemeldet; sie wird nie stillschweigend übersprungen. Jede Regel und ihre Parameter sind
in der [Regelreferenz](../rules/index.md) aufgeführt.

## Darstellung

```bash
copperlint render BOARD [--report REPORT] [--focus VIOLATION_ID] [--side top|bottom|both]
                        [-o OUTPUT.svg|.png] [--highlight REF] [--crop X0,Y0,X1,Y1]
```

Zeichnet das Board und die Befunde eines Berichts als SVG (oder PNG). `--focus` beschränkt den Ausschnitt auf eine Verletzung. `--kicad`
fügt einen `kicad-cli`-Export als Hintergrundebene hinzu.

## Weitere Befehle

- `copperlint pour` und `copperlint refill` schreiben Ground-Pours in eine separate Kopie des Boards, und die Ground-Plane-Regeln beurteilen sie; siehe [Ground-Planes](ground.md).
- `copperlint facts BOARD` gibt die aus dem Board abgeleiteten Fakten (Netzarten, Bauteilrollen, Abblock-Kandidaten) als JSON aus.
- `copperlint view REPORT` und `copperlint app` öffnen den [Berichts-Viewer und das Dashboard](plugin-dashboard.md).
