---
translates: 1da386e0fe6e
---

# Schnellstart: copperlint in KiCad verwenden

Diese Seite führt einen Weg von der frischen Installation bis hierhin: Sie ziehen in KiCad ein Bauteil und sehen, wie sich der
copperlint-Score ändert; danach lassen Sie einen Coding-Agenten auf demselben geöffneten Board Bauteile verschieben, wobei Sie jeden
Schritt rückgängig machen können.
Die anderen Seiten beschreiben die Befehle einzeln; diese hier bringt sie in eine Reihenfolge. Für ein neues Board mit
fertigem Schaltplan listet [Vom Schaltplan zur platzierten Platine](flow.md) die Stufen auf, und der Tab Flow im Fenster
zeigt die nächste.

## Was live ist und wofür man einen Button braucht

| Was | Verhalten |
| --- | --- |
| Ein Bauteil in KiCad verschieben, drehen oder auf die andere Seite wechseln | **Automatisch.** copperlint fragt KiCad zyklisch ab (es gibt keine Änderungsereignisse) und führt ein neues Lint aus, sobald sich die Änderung beruhigt hat: bei einem kleinen Board etwa ein bis zwei Sekunden, bei einem großen länger. Während Sie ziehen, lehnt KiCad Anfragen ab, daher aktualisiert sich nichts, bis Sie das Bauteil ablegen. |
| Ein Bauteil hinzufügen oder löschen, ein Bauteil sperren | **Automatisch**, wird aber nur durch ein langsameres vollständiges Neueinlesen bemerkt (höchstens alle 10 Sekunden). |
| Leiterbahnen, Vias, Zonen, Platinenkontur, Netze | **Automatisch**, etwas langsamer als Bauteilverschiebungen: bei einem kleinen Board etwa 3 bis 5 Sekunden, nachdem Sie die Bearbeitung beenden (die Prüfung läuft alle 2 Sekunden und wartet, bis sich die Änderung beruhigt hat), bei einem großen länger. copperlint liest das Board-Modell erneut ein und führt ein neues Lint aus; der Score wird bis dahin als *provisional* (vorläufig) angezeigt. Es prüft nur, solange das copperlint-Fenster sichtbar oder ein Agent aktiv ist, nie während KiCad beschäftigt ist (Ziehen, Dialog), und es staffelt seine Prüfungen proportional zu ihrem Aufwand (bis zu 30 Sekunden bei einem sehr großen Board). |
| Pad-Änderungen, ein in einem Footprint umbenanntes Netz | Werden nicht eigenständig überwacht. Klicken Sie auf *Lint now* (Taste `l`); das Board-Modell wird außerdem etwa alle 30 Sekunden im Hintergrund neu eingelesen, solange das Fenster sichtbar oder ein Agent aktiv ist. |
| Overlay-Markierungen in KiCad | **Auf Anforderung gezeichnet.** Nach einem Agentenschritt aktualisieren sie sich selbst, wenn sie eingeschaltet waren. Nach *Ihren* Änderungen werden sie nicht neu gezeichnet: Das Fenster markiert sie als *stale* (veraltet), bis Sie auf *Refresh overlays* klicken. Eine Option im Tab Controls, *Redraw overlays after my edits*, zeichnet sie für Sie neu (standardmäßig aus, siehe Schritt 7). |
| Auswahl | **In beide Richtungen.** Vom Fenster nach KiCad sofort; die Auswahl in KiCad wird etwa viermal pro Sekunde abgefragt, solange das copperlint-Fenster sichtbar ist. |
| Design-Intent-Datei | Wird innerhalb von etwa zwei Sekunden nach dem Speichern übernommen. |
| Änderungen durch Agenten | **Sofort** und rückgängig machbar: Jeder Schritt ist ein KiCad-Commit. |

copperlint liest das in KiCad geöffnete Board, nicht die Datei auf der Festplatte; Sie müssen also nicht speichern, um Befunde zu sehen.

## Installation über den Plugin and Content Manager von KiCad

Das ist der kürzeste Weg: kein Terminal, kein `uv`, kein Checkout. Sie benötigen KiCad **10.0** und für die erste Installation eine Internetverbindung.

1. Öffnen Sie im KiCad-Projektmanager den **Plugin and Content Manager** (das Paket-Symbol in der oberen Werkzeugleiste) und klicken Sie
   dann oben rechts auf **Manage...**, um die Liste der Repositories zu bearbeiten.
2. Fügen Sie ein Repository hinzu: Klicken Sie auf **+**, fügen Sie die folgende Adresse ein und klicken Sie auf **Save**. Wählen Sie dann
   oben im Manager in der Repository-Auswahl **copperlint**.

    ```text
    https://isaac-kwon.github.io/copperlint/pcm/repository.json
    ```

3. Wählen Sie auf dem Tab **Plugins** den Eintrag **copperlint**, klicken Sie auf **Install** und dann **Apply Pending Changes**.
4. Wenn KiCad fragt *„This plugin requires the KiCad API, which is currently disabled ... Would you like to enable it?“*, antworten Sie
   mit **Yes**. (Haben Sie mit **No** geantwortet, aktivieren Sie *Preferences > Plugins > Enable KiCad API* selbst, wie in Schritt 2 unten.)
5. KiCad erstellt nun eine eigene Python-Umgebung für das Plugin. Das dauert einige Sekunden und zeigt nichts an; danach erscheint der
   Button **copperlint: start session** in der oberen Werkzeugleiste des PCB-Editors. Fehlt er noch, warten Sie kurz und öffnen Sie den
   PCB-Editor erneut.
6. Öffnen Sie Ihr Board im PCB-Editor und klicken Sie auf den Button. Sofort öffnet sich eine copperlint-Seite in Ihrem Browser und hakt
   jeden Schritt ab, sobald er läuft. Beim ersten Mal lädt sie copperlint und `kicad-python` in die Umgebung des Plugins (etwa 100 MB
   Python-Pakete, ein bis zwei Minuten) und zeigt den Fortschritt von pip. Danach startet sie das Hintergrundprogramm von copperlint und
   verbindet sich mit diesem KiCad, und dieselbe Seite wird zum copperlint-Fenster. Spätere Klicks überspringen den Download.

Haben Sie stattdessen aus einer `.zip`-Datei installiert (*Install from File...* im Manager), sind die Schritte ab Schritt 3 gleich.
Zum Aktualisieren öffnen Sie den Manager und klicken auf **Update**, sobald er eine neue Version anzeigt. Erscheint der Button nach einem
Update nicht oder bewirkt nichts, klicken Sie in *Preferences > PCB Editor > Plugins* mit der rechten Maustaste auf die copperlint-Aktion
und wählen **Recreate Plugin Environment**. Unter Linux verwendet KiCad für diese Umgebung das erste `python3` in Ihrem `PATH` (es benötigt das
Modul `venv`); unter Windows und macOS verwendet KiCad sein eigenes Python.

Haben Sie Version 0.1.0 installiert? Deinstallieren Sie sie zuerst im Manager und installieren Sie dann die neue Version: Die
Paketkennung hat sich geändert, daher sieht KiCad ein anderes Paket und aktualisiert nicht direkt. Version 0.1.0 wurde in
KiCad nie geladen, es geht also nichts verloren.

Verwenden Sie entweder diese Installation oder die Entwickler-Variante unten, nicht beide: Beide registrieren ein Plugin namens `copperlint`.

## Entwickler-Variante: Installation aus einem Checkout

Die Schritte 1 bis 3 unten installieren aus einem Checkout des Repositorys mit `uv`. Wenn Sie den Plugin and Content Manager verwendet haben, springen Sie zu Schritt 4.

## 1. copperlint installieren

Sie benötigen Python 3.11 oder neuer und [uv](https://docs.astral.sh/uv/). Aus einem Checkout des Repositorys:

```bash
uv sync
uv run copperlint --help
```

`uv sync` installiert auch `kicad-python`, den Client für die IPC-API von KiCad. Lassen Sie den Checkout, wo er ist: Schritt 3 hält
den Pfad dieser Python-Umgebung fest, damit KiCad copperlint später starten kann.

## 2. Die API in KiCad aktivieren

Sie benötigen KiCad **10.0**. copperlint ist mit 10.0.4 (Windows) und 10.0.8 (Linux-Container) getestet; KiCad 9 wird nicht unterstützt.

1. Öffnen Sie in KiCad *Preferences > Preferences...* und wählen Sie die Seite **Plugins**.
2. Setzen Sie den Haken bei **Enable KiCad API**.
3. Stellen Sie auf derselben Seite sicher, dass ein **Python interpreter** gewählt ist (*Detect Automatically* findet einen). Ohne ihn
   meldet KiCad „external Python plugins will not be available“, und der copperlint-Werkzeugleisten-Button erscheint nie.
4. Starten Sie KiCad neu. Wir haben nicht geprüft, ob KiCad seinen API-Server ohne Neustart startet; starten Sie KiCad daher sicherheitshalber neu.

Die Einstellung wird als `api.enable_server` in `kicad_common.json` gespeichert (unter Windows in `%APPDATA%\kicad\10.0\`).

## 3. Das Plugin installieren

```bash
uv run copperlint install-plugin
```

Der Befehl kopiert das Plugin in den benutzerspezifischen Plugin-Ordner von KiCad (nur einen Ordner namens `copperlint`, und nur wenn er von uns stammt),
schreibt eine `launcher.json`, die festhält, wie copperlint gestartet wird, und gibt den Ordner aus. Um den Ordner ohne Installation anzuzeigen:
`uv run copperlint install-plugin --print-dir`.

| System | Plugin-Ordner |
| --- | --- |
| Windows | `Documents\KiCad\10.0\plugins` (folgt einem verschobenen Dokumente-Ordner) |
| macOS | `~/Documents/KiCad/10.0/plugins` |
| Linux | `$XDG_DATA_HOME/kicad/10.0/plugins`, sonst `~/.local/share/kicad/10.0/plugins` |

Für einen anderen Ordner (eine Flatpak-Installation, ein portables KiCad) verwenden Sie `--dest FOLDER`; für eine andere KiCad-Version `--kicad-version`.

KiCad durchsucht den Ordner beim Start. War KiCad bereits gestartet, starten Sie es neu oder verwenden Sie *Tools > External Plugins >
Refresh Plugins*. Im **PCB-Editor** (nicht im Projektmanager) erscheint dann ein Button **copperlint: start session** in der
oberen Werkzeugleiste. Das Plugin registriert außerdem *lint now*, *show window* und *clear overlays*, allerdings ohne Werkzeugleisten-Buttons; dieselben
Funktionen gibt es im copperlint-Fenster.

## 4. Ihr Board öffnen

Öffnen Sie das Projekt und dann den PCB-Editor (`.kicad_pcb`). Sonst ist nichts nötig: kein Speichern, kein Export. Lassen Sie
das Board für den Rest der Anleitung geöffnet.

## 5. Die Sitzung starten

Klicken Sie auf **copperlint: start session**. Hinter dem Button geschieht Folgendes:

1. KiCad startet ein kleines Skript, in dessen Umgebung die Adresse des eigenen API-Sockets steht.
2. Das Skript startet den copperlint-Daemon im Hintergrund, falls er nicht läuft (nur Loopback, ein zufälliger Port, ein Token,
   das Ihren Rechner nie verlässt), und bittet ihn um eine Live-Sitzung auf diesem KiCad.
3. Der Daemon verbindet sich, liest das Board, führt den vollständigen Lint aus und öffnet das copperlint-Fenster über einen
   Einmal-Link in Ihrem Browser.

Das erste Lint dauert einige Sekunden (länger bei Boards mit Hunderten von Bauteilen). Die Kopfzeile des Fensters zeigt die
Verbindung (*Connected*), den Score (Anzahl HARD, gesamtes HARD-Ausmaß, SOFT-Kosten) und einen Trend.

!!! note "Kein Button, oder Sie bevorzugen ein Terminal"
    Führen Sie `uv run copperlint app` aus. Klicken Sie im Fenster auf **Open...**: Es listet die laufenden KiCad-Fenster mit dem Board-Namen auf;
    klicken Sie auf **Attach**. Das benötigt das Plugin nicht.

## 6. Die Befunde und die Overlays lesen

Das Fenster hat links die Befundliste (Filter für Stufe, Regel, Priorität und Referenz), in der Mitte das Board-Bild
und rechts Tabs für das Detail eines Befunds, das Aktionsprotokoll, den Verlauf, die Steuerung und die Agenten.

- Drücken Sie `Enter` oder `s` bei einem Befund, klicken Sie auf *Select in KiCad* oder klicken Sie im Board-Bild auf ein Bauteil: Die Bauteile des Befunds werden
  **in KiCad ausgewählt, und die Ansicht zoomt darauf**. Das Kontrollkästchen *Follow row in KiCad* wählt die Bauteile beim Durchlaufen der Liste aus,
  ohne zu zoomen.
- Umgekehrt wählen Sie Bauteile in KiCad aus, und die Liste markiert die Befunde, an denen sie beteiligt sind; *Only parts selected in KiCad*
  filtert die Liste darauf.

So sehen Sie Markierungen auf dem Board selbst:

1. Aktivieren Sie in KiCad eine Benutzerlage: *File > Board Setup > Board Editor Layers*, haken Sie zum Beispiel `User.1` an. copperlint
   aktiviert, deaktiviert oder benennt nie Lagen um, und eine deaktivierte Lage zeigt stillschweigend nichts an.
2. Öffnen Sie im Fenster den Tab **Controls**, geben Sie die Lage unter *Overlays > Layer* ein (die Liste bietet die aktivierten an;
   `User.N`, `Dwgs.User`, `Cmts.User`, `Eco1.User` und `Eco2.User` sind erlaubt) und klicken Sie auf *Set layer*.
   Überspringen Sie das, schlägt copperlint die erste aktivierte `User.N` (oder `Eco1.User`) in diesem Feld vor und verwendet sie, wenn Sie auf **Overlays** klicken; die erscheinende Meldung nennt die verwendete Lage. Ist keine davon aktiviert, fordert es Sie auf, in KiCad eine zu aktivieren.
   Ein Agent erhält diesen Standard nie: Ihm wird gesagt, er solle Sie fragen.
3. Klicken Sie auf **Overlays** in der Board-Leiste (oder *Refresh overlays*).

KiCad zeigt nun auf dieser Lage bei jedem Befund einen Kreis: Radius 1,0 mm für einen HARD-Befund und 0,6 mm für einen SOFT-Befund, 0,1 mm
Linienbreite, höchstens die ersten 50 Befunde. Es sind gewöhnliche Grafikelemente auf der Lage, in einem einzigen rückgängig machbaren KiCad-Commit erzeugt,
und sie werden **mit dem Board gespeichert, wenn Sie speichern**. Solange Markierungen existieren, zeigt das Fenster über dem Board-Bild einen roten Hinweis
darauf, und die Plugin-Aktionen *start session* und *show window* zeigen ein Warnfenster. Verwenden Sie *Clear overlays* (ein Button im
Tab Controls und der Button **Overlays** in der Board-Leiste, wenn sie eingeschaltet sind), bevor Sie ein Board speichern, das Sie weitergeben.

## 7. Etwas beheben und die Aktualisierung beobachten

Ziehen Sie in KiCad ein Bauteil mit einem Befund an eine bessere Stelle und legen Sie es ab. Nach einem Moment zeigt die Kopfzeile einen vorläufigen Score
(als *provisional* gekennzeichnet, aus dem verschobenen Bauteil berechnet), dann den exakten; der Trendpfeil dreht sich, und die Befundliste
und der Tab Verlauf werden aktualisiert. Waren die Overlays eingeschaltet, sind sie als veraltet markiert: Klicken Sie auf *Refresh overlays*.

Änderungen an Leiterbahnen, Vias, Zonen, der Kontur und den Netzen werden auf dieselbe Weise bemerkt, wenige Sekunden nachdem Sie aufhören (das Aktionsprotokoll im Fenster sagt
„you edited copper or the outline“); *Lint now* ist nicht nötig.

**Redraw overlays after my edits** (Tab Controls, standardmäßig aus) zeichnet angezeigte Overlays neu, sobald Sie etwa 3
Sekunden lang nichts geändert haben, höchstens alle 10 Sekunden. Es ist aus, weil jedes Neuzeichnen ein weiterer Eintrag in der Undo-Liste von KiCad ist: Ist es an, macht `Strg+Z` nach
einer Änderung zuerst das Neuzeichnen rückgängig, nicht Ihre Änderung, und das Neuzeichnen leert die Redo-Liste von KiCad. Schalten Sie es nur ein, wenn Sie das akzeptieren.

Gut zu wissen:

- Bauteile, die Sie selbst verschieben, werden für den Rest der Sitzung **fixiert (held)**: copperlint verschiebt sie später nicht, und ein Agent kann es auch nicht.
  *Release holds* gibt sie wieder frei.
- Ein in KiCad geöffneter modaler Dialog (zum Beispiel die Footprint-Eigenschaften) lässt KiCad Lese- und Schreibzugriffe ablehnen; copperlint
  zeigt *busy*, wartet und reiht ein, was Sie angefordert haben.
- Änderungen an Pads oder Netznamen innerhalb eines Footprints werden nicht überwacht; klicken Sie danach auf *Lint now*.

## 8. Design Intent und ein Fab-Profil anhängen

Intent und Fab-Profil werden **beim Erstellen der Sitzung** anhand des Dateipfads angehängt, nicht über die Werkzeugleiste.

- **Intent:** copperlint liest `<board folder>/copperlint/design_intent.yaml`. Die Datei wird alle zwei Sekunden auf Änderungen geprüft, sodass
  das Speichern ein neues Lint auslöst; auch eine nach Sitzungsbeginn erstellte Datei wird übernommen. Nur Einträge mit `status: approved`
  ändern das Ergebnis; ein Agent schreibt nur `proposed`-Einträge, und Sie geben sie frei (eine Handlung einer Person). Öffnen Sie im Fenster den Tab **Flow** und drücken Sie *Review and approve the plan*: Haken Sie
  die Einträge an, mit denen Sie einverstanden sind, und drücken Sie *Approve selected* (siehe [Im Fenster prüfen und
  freigeben](flow.md#review-and-approve-in-the-window)). Im Terminal:

  ```bash
  uv run copperlint intent check   --intent path/to/copperlint/design_intent.yaml --board path/to/board.kicad_pcb
  uv run copperlint intent approve --intent path/to/copperlint/design_intent.yaml --board path/to/board.kicad_pcb --by "Your Name" --all-proposed
  ```

- **Fab-Profil:** Drücken Sie im Tab **Flow** *Choose a fab profile* und wählen Sie den Prozess Ihres Board-Herstellers;
  copperlint schreibt ihn als `project.fab_profile` in die Intent-Datei. Von Hand nennen Sie dort ein Profil aus dem Ordner
  `fab_profiles/` (zum Beispiel `jlcpcb_4l_standard`). Ein Agent kann für eine noch nicht geöffnete Live-Sitzung auch `fab` an `open_session` übergeben.

Die Datei selbst beschreibt [Design Intent](intent.md).

## 9. Claude Code am geöffneten Board arbeiten lassen

Registrieren Sie den MCP-Server einmalig. Ohne Terminal: Öffnen Sie im copperlint-Fenster den Tab **Agents** und drücken Sie
*Connect a coding agent*. *Add copperlint to Claude Code* führt Claude Codes eigenes `claude mcp add` für Sie aus (für jedes
Projekt, mit dem vollen Pfad des Python, das copperlint ausführt), und *Install the skills* kopiert die copperlint-Skills nach
`~/.claude/skills`. Starten Sie danach eine neue Claude-Code-Sitzung. Claude Code selbst muss installiert sein; für einen
anderen MCP-Client zeigt der Dialog die Konfiguration zum Kopieren.

Stattdessen im Terminal führen Sie ihn über `uv` aus, damit er die Umgebung aus Schritt 1 findet (verwenden Sie Ihren eigenen Pfad):

```bash
claude mcp add copperlint -- uv run --directory /path/to/copperlint copperlint mcp-stdio
```

`copperlint mcp-config` gibt das für Sie aus: das kurze `copperlint mcp-stdio`, wenn `copperlint` in Ihrem `PATH` liegt, sonst die
Form mit dem vollständigen Pfad des ausführenden Python (`<python> -m copperlint mcp-stdio`), für Claude Code und als generisches JSON. Führen Sie es
in der Umgebung aus Schritt 1 aus (`uv run copperlint mcp-config`), damit der Pfad das Python dieser Umgebung ist.
Der stdio-Befehl spricht mit demselben Daemon, den der Werkzeugleisten-Button gestartet hat, und startet ihn bei Bedarf.
Findet Ihr Terminal `claude` nicht, oder möchten Sie auch die copperlint-Skills in Claude Code, lesen Sie
[Daemon und MCP](daemon-mcp.md) (Abschnitte *Wenn der Befehl `claude` nicht gefunden wird* und *Prompts und Skills*).

Starten Sie zuerst die Sitzung in KiCad (Schritt 5) und fragen Sie dann Claude Code, zum Beispiel:

> Use copperlint. Call `list_sessions` and work in the live session that is listed (do not open a new one). Get the lint
> report, fix the HARD findings first with `apply_actions` (a dry run first), and tell me what you changed.

Was Sie sehen:

- Jedes `apply_actions` ist **ein KiCad-Commit mit dem Namen `copperlint: ...`**: Bauteile bewegen sich auf Ihrem Bildschirm, und Edit > Undo hat pro Schritt
  einen Eintrag. Die Tabs Aktionsprotokoll und Verlauf im Fenster listen jeden Schritt mit dem Score danach auf.
- Ein Schritt, der die Anzahl der HARD-Befunde erhöhen würde, wird **abgelehnt, bevor sich etwas bewegt**. Gruppiert ein Agent Schritte in
  einer `transaction` (begin, dann commit) und ist die HARD-Anzahl am Ende höher, setzt copperlint die ganze Gruppe mit einem weiteren
  Kompensations-Commit zurück (sodass dieses Zurücksetzen selbst ein Undo-Eintrag ist).
- Gesperrte Footprints (in KiCad oder per Intent gesperrt) und von Hand verschobene Bauteile werden nie verschoben.
- Grenzen: 50 Schritte pro Transaktion und 1000 pro Agentensitzung; nach 5 nicht verbessernden Schritten oder 3 Rollbacks
  sind die Schreibzugriffe des Agenten gestoppt, bis Sie auf *Resume agents* klicken.
- Der Tab **Controls** hat *Pause agents*, *Commit agent work* und *Roll back agent work*; der Tab Agents zeigt seine Aufrufe.

## 10. Rückgängig machen

Drücken Sie in KiCad `Strg+Z` (macht den letzten Schritt rückgängig, der auch der des Agenten sein kann). copperlint bemerkt, dass das Board auf einen
früheren Zustand zurückgegangen ist, und teilt das dem Agenten bei seinem nächsten Schreibzugriff mit („revert detected“); dieser muss das Board dann neu einlesen, bevor er
fortfährt. *Revert to checkpoint* im Tab Controls geht mehrere Schritte auf einmal zurück.

## 11. Beenden

- *Clear overlays* (Fenster oder, falls hinzugefügt, die Werkzeugleisten-Aktion) entfernt die Markierungen vom Board.
- Das Schließen des Browser-Tabs beendet nichts. *Close session* im Tab Controls beendet die Sitzung; das Board bleibt, wie es ist.
- *Stop copperlint* im Tab Controls (zweimal drücken) beendet den Daemon, ebenso `uv run copperlint stop`. Andernfalls beendet er sich nach 60 Minuten ohne geöffnetes Fenster, laufenden
  Job oder offene Transaktion selbst. Wird KiCad zuerst geschlossen, verbindet sich die Sitzung neu, sobald KiCad wieder läuft (mit 2 bis 10 Sekunden Wartezeit zwischen den Versuchen).
- `uv run copperlint status` zeigt, ob ein Daemon läuft, und seine Sitzungen.

## Fehlerbehebung

| Problem | Ursache und Lösung |
| --- | --- |
| Kein **copperlint**-Button nach der Installation über den Plugin and Content Manager | KiCad richtet noch die Python-Umgebung des Plugins ein (einige Sekunden), oder die API ist aus. Warten Sie und öffnen Sie den PCB-Editor erneut; fehlt der Button weiterhin, verwenden Sie *Recreate Plugin Environment* (siehe oben). Unter Linux muss `python3` mit dem Modul `venv` im `PATH` liegen. |
| Die copperlint-Seite meldet, dass die Installation fehlgeschlagen ist | Kein Netz, ein Proxy, oder GitHub ist nicht erreichbar. *Details* auf der Seite zeigt die Ausgabe von pip. Beheben Sie die Verbindung und klicken Sie erneut auf den Button: Die Installation wird wiederholt. |
| Kein **copperlint**-Button im PCB-Editor (Entwickler-Installation) | Der Plugin-Ordner ist nicht der, den KiCad liest (prüfen Sie mit `install-plugin --print-dir`), KiCad wurde nicht neu gestartet oder aktualisiert (*Tools > External Plugins > Refresh Plugins*), in *Preferences > Plugins* ist kein Python-Interpreter gewählt, oder Sie befinden sich im Projektmanager statt im PCB-Editor. |
| Ein Klick auf den Button bewirkt nichts | Normalerweise öffnet sich sofort eine copperlint-Seite im Browser. Öffnet sich keine, nennt das Fehlerfenster (Windows) oder stderr von KiCad das Problem. Ein häufiges: Der Checkout oder seine `.venv` wurde nach `install-plugin` verschoben oder neu aufgebaut; führen Sie `install-plugin` erneut aus. |
| „Cannot connect to KiCad“ oder *No running KiCad ... found* im Dialog Open | Die API ist aus (Schritt 2) oder KiCad wurde nach dem Einschalten nicht neu gestartet. Ein KiCad ohne geöffnetes Board oder ein noch ladendes antwortet noch nicht. Bei einem Flatpak-KiCad liegen Plugin-Ordner und Socket unter `~/.var/app/org.kicad.KiCad/` (verwenden Sie `--dest` für den Ordner). |
| Mehrere KiCad-Fenster | Der Werkzeugleisten-Button verwendet immer das KiCad, in dem er geklickt wurde. Der Dialog **Open...** listet jede erreichbare Instanz auf. Unter **Windows hat nur das zuerst gestartete KiCad einen API-Endpunkt**; die anderen lassen sich nicht anhängen. Unter Linux und macOS hat jede Instanz ihren eigenen Socket. |
| Befunde ändern sich nach einer Änderung nicht | Bauteilverschiebungen, Drehungen, Seitenwechsel, Leiterbahnen, Vias, Zonen, die Kontur und Netzlisten werden eigenständig verfolgt (Kupfer einige Sekunden später). Pad-Änderungen nicht: Klicken Sie auf *Lint now*. Kupfer wird nur geprüft, solange das copperlint-Fenster sichtbar ist. Zeigt die Statusanzeige *busy*, ist ein KiCad-Dialog oder ein Ziehvorgang aktiv. |
| Overlays bleiben stehen, sind veraltet oder fehlen | Die Overlay-Lage ist im Board-Setup von KiCad nicht aktiviert, in Controls wurde keine Lage gesetzt, oder die Markierungen sind nach Änderungen veraltet: *Refresh overlays*. *Clear overlays* entfernt jede von copperlint erzeugte Markierung; es sind normale Kreise, sodass auch `Strg+Z` funktioniert. |
| Das Fenster meldet *Login expired* oder *Daemon stopped* | Der Daemon wurde neu gestartet oder gestoppt. Klicken Sie erneut auf den Werkzeugleisten-Button oder führen Sie `uv run copperlint app` aus. |
| Port belegt oder „another process holds the daemon lock“ | Standardmäßig nimmt der Daemon einen beliebigen freien Port, ein Konflikt entsteht also nur mit einem festen `--port`. Führen Sie `uv run copperlint status` aus; zeigt es einen Daemon, `copperlint stop`. Zeigt es keinen, der Fehler bleibt aber bestehen, beenden Sie den verwaisten `copperlint`-Python-Prozess im Task-Manager. |
| Der Agent hat eine zweite Sitzung für dieselbe KiCad-Instanz geöffnet | Sollte nicht vorkommen: `open_session` für live ohne Socket liefert die vom Plugin geöffnete Sitzung (oder die eine Live-Sitzung, wenn es genau eine gibt). Führen Sie mehrere KiCad-Instanzen aus, muss der Agent `kicad_socket` übergeben. |

## Unterschiede zwischen den Systemen

| | Windows | macOS | Linux |
| --- | --- | --- | --- |
| Plugin-Ordner | `Documents\KiCad\10.0\plugins` | `~/Documents/KiCad/10.0/plugins` | `~/.local/share/kicad/10.0/plugins` |
| KiCad-API-Endpunkt | Named Pipe, nur die erste Instanz | Unix-Socket `/tmp/kicad/api.sock`, dann `api-<pid>.sock` | wie macOS (Flatpak: unter `~/.var/app/org.kicad.KiCad/`) |
| Fehlermeldung vom Button | Meldungsfenster | nur stderr | nur stderr |
| Daemon-Dateien | `%LOCALAPPDATA%\copperlint` | `~/.cache/copperlint/run`, `~/.local/share/copperlint` | `$XDG_RUNTIME_DIR/copperlint`, `~/.local/share/copperlint` |

## Was geprüft wurde

Die Bridge (Schritte 5 bis 7 und 9: Lesen, Verschieben, ein Undo-Eintrag pro Schritt, Benutzerverschiebungen werden zu Holds, Erkennung von Undo) wurde mit
KiCad 10.0.8 in einem Container getestet. Die Plugin-Skripte und die Verarbeitung der Werkzeugleisten-Aktionen durch den Daemon sind durch Tests mit einem
simulierten KiCad abgedeckt. Der Werkzeugleisten-Button selbst und die Installation über den Plugin and Content Manager sind auf einem echten Desktop-KiCad noch nicht bestätigt, und auf macOS wurde nichts ausgeführt (die Pfade folgen der KiCad-Konvention): Erscheint der Button nicht, verwenden Sie
`copperlint app` und **Attach**, und melden Sie es bitte.
