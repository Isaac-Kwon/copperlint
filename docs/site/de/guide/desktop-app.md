---
translates: 0bdd392c87b9
---

# Desktop-App (Windows)

copperlint desktop ist eine Windows-App, die das copperlint-Fenster in einem eigenen Rahmen statt in einem
Browser-Tab zeigt. Sie bringt ihre eigene Kopie von copperlint mit, einschließlich des Hintergrundprogramms (des
Daemons), und braucht daher kein Python. Dialoge und Schaltflächen der App und in KiCad sind englisch und werden hier
so wiedergegeben.

!!! warning "Noch nicht veröffentlicht"
    Das erste Desktop-Release ist noch nicht veröffentlicht. Die App wird auf der
    [Releases-Seite auf GitHub](https://github.com/Isaac-Kwon/copperlint/releases) liegen; bis ein Release dort ein
    Installationsprogramm enthält, verwenden Sie das [KiCad-Plugin](quickstart-kicad.md) oder einen Checkout. Auch der
    KiCad-Teil der App (die Übergabe an die App und die Status-Schaltfläche) ist nicht im Plugin-Paket 0.1.1 enthalten;
    er kommt mit dem nächsten Release.

## Installation

1. Laden Sie von der [Releases-Seite](https://github.com/Isaac-Kwon/copperlint/releases)
   `copperlint_<version>_x64-setup.exe` herunter.
2. Führen Sie die Datei aus. Das Installationsprogramm ist nicht codesigniert, daher meldet Windows SmartScreen *Der
   Computer wurde durch Windows geschützt*. Wählen Sie **Weitere Informationen** (More info) und dann **Trotzdem
   ausführen** (Run anyway). Tun Sie das nur bei einer Datei, die Sie von dieser Seite geladen haben.
3. Die App wird nur für Ihr Konto installiert und braucht keine Administratorrechte. Sie erscheint im Startmenü als
   **copperlint desktop**.

Die App verwendet die WebView2-Runtime von Microsoft, die in Windows 11 enthalten ist. Wo sie fehlt, lädt das
Installationsprogramm sie herunter.

Die App fügt in KiCad keine Schaltfläche hinzu. Installieren Sie dafür zusätzlich das [Plugin](quickstart-kicad.md).

## Wer das Hintergrundprogramm ausführt

Ein Daemon bedient das copperlint-Fenster, die Schaltfläche in KiCad und Coding-Agenten (MCP). Sie wählen, welche Kopie
von copperlint ihn startet:

| Wahl | Der Daemon wird gestartet aus | Die App |
| --- | --- | --- |
| **Desktop-App** (empfohlen) | der mit der App installierten Kopie | startet ihn und zeigt sein Fenster |
| **KiCad-Plugin** | der Python-Umgebung des Plugins in KiCad | zeigt nur sein Fenster |

Sie werden einmal gefragt: von der App beim ersten Start oder, wenn die App installiert ist, beim ersten Druck auf eine
copperlint-Schaltfläche in KiCad. Die Wahl lässt sich jederzeit ändern:

- im copperlint-Fenster: **Settings**, Abschnitt *copperlint daemon*. Passt der laufende Daemon nicht zur neuen Wahl,
  drücken Sie **Stop now**;
- in KiCad: die Schaltfläche **copperlint: status** (unten).

Ein Daemon, der gerade an einem Board arbeitet, wird für einen Wechsel nie beendet: copperlint meldet, dass er
beschäftigt ist, und Sie versuchen es nach Abschluss erneut.

Bei **Desktop-App** übergeben die KiCad-Schaltflächen (außer **copperlint: status**) an die App, die das Fenster öffnet;
es erscheinen weder ein
Browser-Tab noch eine Fortschrittsseite. Bei **KiCad-Plugin** oder ohne die App arbeiten die Schaltflächen wie im
[Schnellstart](quickstart-kicad.md) beschrieben.

### Coding-Agenten (MCP)

MCP-Clients verbinden sich weiterhin mit `copperlint mcp-stdio`. Es nutzt den laufenden Daemon, egal welchen, und
startet den gewählten, wenn keiner läuft; ein früher eingerichteter Client muss nach einem Wechsel also nicht geändert
werden (eine Ausnahme steht unten). (Ein copperlint, das älter als die Desktop-App ist, kennt die Wahl nicht und startet
seinen eigenen Daemon,
wenn keiner läuft.)

Ohne Python-Installation registrieren Sie das mit der App gelieferte Programm. Die Einrichtung für Coding-Agenten im
Fenster erledigt das, wenn der Daemon der App läuft. Von Hand, für Claude Code:

```powershell
claude mcp add copperlint -- "$env:LOCALAPPDATA\copperlint desktop\copperlint\copperlint.exe" mcp-stdio
```

Bei der Wahl **KiCad-Plugin** startet dieses mitgelieferte Programm keinen Daemon: Starten Sie copperlint zuerst aus
KiCad. Werkzeuge und andere Clients beschreibt [Daemon und MCP](daemon-mcp.md).

## Statusfenster in KiCad

Die Schaltfläche **copperlint: status** in der Werkzeugleiste des PCB-Editors öffnet eine kleine Seite in Ihrem
Browser. Sie zeigt, ob der Daemon läuft, wer ihn gestartet hat, sein Programm, Port und Version, die Versionen von
Plugin und App, ob dieses KiCad verbunden ist, wie viele Board-Sitzungen, MCP-Clients und Fenster-Anmeldungen es gibt,
und Ihre Wahl. Mit ihren Schaltflächen öffnen Sie das copperlint-Fenster, wählen oder wechseln, wer den Daemon ausführt,
beenden einen inaktiven Daemon und schließen die Seite. Wird sie etwa 10 Minuten lang nicht angesehen, schließt sie sich
von selbst.

Dieselbe Seite öffnet sich von selbst, wenn ein Knopfdruck zuerst eine Antwort braucht: Es wurde noch nichts gewählt,
der laufende Daemon ist nicht der gewählte, oder Sie haben die Desktop-App gewählt und sie ist nicht installiert.

## Wenn Versionen oder Wahl nicht übereinstimmen

Die App verwendet nie stillschweigend einen Daemon, der nicht zu Ihrer Wahl passt. Sie fragt:

| Situation | Schaltflächen |
| --- | --- |
| Sie haben die Desktop-App gewählt, aber es läuft ein Daemon anderer Herkunft oder Version | **Switch: stop it and start the app's**, **Open it in the browser**, **Quit** |
| Sie haben das KiCad-Plugin gewählt, und dessen Daemon hat eine andere Version als die App | **Open in this app anyway**, **Open in the browser**, **Quit** |
| Sie haben das KiCad-Plugin gewählt, aber der Daemon der App läuft | **Open it anyway**, **Stop it**, **Quit** |
| Sie haben das KiCad-Plugin gewählt, und kein Daemon läuft | **Switch to the desktop app**, **Quit** (danach copperlint aus KiCad starten) |

Ein beschäftigter Daemon wird nicht beendet. Ein Daemon, der älter als diese Funktion ist, kann nicht sagen, ob er
beschäftigt ist, daher fragt die App vor dem Beenden. Ein Fenster, das einen nicht passenden Daemon zeigt, nennt
dessen Version und Herkunft in der Titelleiste.

Mit dem Schließen des letzten Fensters wird die App beendet. Der Daemon läuft bis zum Ende seiner üblichen
Leerlaufzeit weiter. Das Menü **copperlint** der App enthält *Open in the browser*.

## Updates

- Beim Start fragt die App bei GitHub nach, ob es ein neueres Release gibt. Abschalten lässt sich das mit
  *Check for updates on start* im Menü **copperlint**; *Check for updates...* dort prüft auf Wunsch.
- Nichts wird ohne Nachfrage installiert: Sie wählen **Install now** oder **Later**. Ist copperlint in Benutzung,
  können Sie **Update on next start** wählen.
  Bei diesem Start installiert die App es, bevor sie den Daemon startet. Läuft bereits ein Daemon, fragt die App
  zuerst (**Install now** oder **Later**). Ein beschäftigter Daemon wird nie gestoppt.
- Updates sind signiert, und die App lehnt einen Download ab, dessen Signatur nicht passt. Bei einem Build ohne
  Update-Schlüssel sind Updates abgeschaltet.
- Update-Prüfung und Download sind neben dem LLM-Endpunkt, den Sie selbst konfigurieren, die einzigen ausgehenden
  Anfragen der App. Sie enthalten keine Board-Daten.
- Ist ein KI-Coding-Werkzeug mit copperlint verbunden (MCP), nennt die App, was sie schließen muss, und fragt
  vorher. **Ja** schließt diese Verbindungen, danach verbinden Sie das Werkzeug neu; **Nein** ändert nichts. Ein
  stiller Lauf des Installationsprogramms schließt nichts und bricht ab.

Die App aktualisiert nur sich selbst. Das KiCad-Plugin aktualisieren Sie im Plugin and Content Manager von KiCad.

## Speicherorte und Deinstallation

| Ordner | Inhalt |
| --- | --- |
| `%LOCALAPPDATA%\copperlint desktop` | die installierte App und ihre Kopie von copperlint |
| `%LOCALAPPDATA%\copperlint` | Ihre Daten: Einstellungen, die Wahl, wer den Daemon ausführt, Protokolle (`run\desktop.log` für die App) |
| `%LOCALAPPDATA%\dev.isaack.copperlint.desktop` | die Browserdaten des App-Fensters |

Deinstallieren Sie **copperlint desktop** in den Windows-*Einstellungen* unter *Apps*. Entfernt werden die App und ihre
Registrierung; Ihr copperlint-Datenordner und Ihre Boards bleiben erhalten. Ist der Daemon der App beschäftigt, bietet
das Deinstallationsprogramm an, es erneut zu versuchen oder abzubrechen.
Ist ein KI-Coding-Werkzeug mit copperlint verbunden (MCP), fragt das
Deinstallationsprogramm – ebenso wie die Installation über eine frühere Version –, bevor es diese Verbindung schließt.

Hatten Sie **Desktop-App** gewählt, öffnet die KiCad-Schaltfläche danach das Statusfenster; drücken Sie
**Use the KiCad plugin**. Registrieren Sie Coding-Agenten neu, wenn sie auf das Programm im App-Ordner zeigten.

## Eine Einschränkung, die man kennen sollte

Um ein Fenster zu öffnen, startet der Daemon die App (oder Ihren Browser) mit einem Einmal-Anmeldelink auf der
Befehlszeile, der etwa 20 Sekunden gültig ist. Ein anderes Programm, das unter Ihrem Benutzerkonto läuft, könnte ihn
dort
lesen. Eine solche Anmeldung steht im Fenster unter **Logins**; siehe
[wie sich ein Fenster anmeldet](daemon-mcp.md#wie-sich-ein-fenster-anmeldet).
