---
translates: 1fd5b023467e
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
Der Daemon öffnet die Seite selbst in Ihrem Browser, über einen Einmal-Link, der einmal und etwa 20 Sekunden lang
gilt, sodass weder ein langlebiges Geheimnis noch der Link in die Ausgabe des Befehls gelangt. Um einen anderen Browser
anzumelden, verwenden Sie **Logins**, *Link for another browser* in einem offenen Fenster, oder starten Sie den Daemon mit
`copperlint serve --launch-url-on-console` (siehe [Sicherheit](daemon-mcp.md#sicherheit)).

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

Overlays werden über die IPC-API auf einer von Ihnen gewählten Lage gezeichnet (ohne Auswahl schlägt das Fenster die erste
aktivierte `User.N`-Lage oder `Eco1.User` vor und gibt an, welche sie verwendet hat); sie lassen sich jederzeit entfernen, und
copperlint aktiviert oder deaktiviert keine Lagen und benennt sie nie um.
Sie sind normale Board-Elemente und werden mit dem Board gespeichert: Solange Overlays vorhanden sind, zeigt das Fenster einen
Hinweis, und die Aktionen *start session* und *show window* zeigen ein Warnfenster; entfernen Sie die Overlays daher vor dem Speichern.
Das Fenster führt nach Änderungen an Bauteilen, Leiterbahnen, Vias, Zonen, der Platinenkontur und Netzen selbstständig ein neues
Lint aus, solange es sichtbar ist; angezeigte Overlays werden nach Ihren Änderungen nur dann neu gezeichnet, wenn Sie im
Tab Controls *Redraw overlays after my edits* aktivieren (das fügt pro Neuzeichnen einen Undo-Eintrag hinzu). Der Tab Flow zeigt, wo das Board zwischen Schaltplan und platzierter Platine steht ([Vom Schaltplan zur platzierten Platine](flow.md)), und eine Zeile unter der Kopfleiste nennt die nächste Stufe. Seine Knöpfe erledigen die Stufen, die bei Ihnen liegen, ohne Terminal: ein Fertigerprofil wählen, Datenblätter hinzufügen, einen Plan importieren sowie ihn prüfen und freigeben. Der Tab Agents verbindet Claude Code mit copperlint und installiert die Skills. Änderungen am Board sind
KiCad-Commits, sodass Undo wie gewohnt funktioniert; ein Schritt, der die Anzahl der HARD-Verletzungen erhöhen würde, wird
zurückgesetzt.
