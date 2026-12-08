---
translates: 407f30ded649
---

# KiCad-Plugin und Dashboard

## Berichts-Viewer

`copperlint view REPORT.json` öffnet einen gespeicherten Bericht im copperlint-Fenster. Derselbe Viewer läuft ohne Daemon in
Ihrem Browser: Öffnen Sie den Viewer und ziehen Sie einen Bericht hinein. Die [Demo](../demo/index.md) zeigt den Viewer anhand der
eingecheckten Beispiel-Boards. Der Viewer listet die Befunde mit Filtern (Stufe, Regel, Priorität, Referenz) auf und ermöglicht
das Blättern per Tastatur.

## Live-Dashboard

`copperlint app [file]` öffnet das Fenster und verbindet es mit dem copperlint-Daemon. Mit einer `.kicad_pcb`-Datei öffnet der Befehl dieses Board
offline (optional mit `--intent` und `--fab`); bei laufendem KiCad zeigt er eine Live-Sitzung (Score, Befunde,
Schrittverlauf, Overlays, Sperren und Transaktionen).
Die Seite meldet sich über eine einmalig gültige Start-URL an, sodass kein langlebiges Geheimnis in einer URL steht;
`--print-url` gibt eine neue URL aus, statt einen Browser zu öffnen.

## KiCad-Plugin

```bash
copperlint install-plugin [--dest DEST] [--kicad-version VERSION] [--print-dir]
```

kopiert das Plugin in den benutzerspezifischen Plugin-Ordner von KiCad und hinterlegt, wie copperlint gestartet wird. Das
Plugin fügt im PCB-Editor Aktionen zur Werkzeugleiste hinzu:

| Aktion | Funktion |
| --- | --- |
| copperlint: start session | Verbindet copperlint mit dieser KiCad-Instanz und öffnet das copperlint-Fenster. |
| copperlint: lint now | Liest das Board neu ein und führt alle Platzierungsregeln aus. |
| show window | Öffnet das copperlint-Fenster für die laufende Sitzung. |
| clear overlays | Entfernt die copperlint-Markierungen vom Board. |

Overlays werden über die IPC-API auf einer von Ihnen gewählten Lage gezeichnet; sie lassen sich jederzeit entfernen, und
copperlint aktiviert oder deaktiviert keine Lagen und benennt sie nie um. Änderungen am Board sind KiCad-Commits, sodass Undo wie
gewohnt funktioniert; ein Schritt, der die Anzahl der HARD-Verletzungen erhöhen würde, wird zurückgesetzt.
