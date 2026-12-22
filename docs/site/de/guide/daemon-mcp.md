---
translates: 11c0d743fe8a
---

# Daemon und MCP für Coding-Agenten

Pro Benutzer läuft ein Daemon-Prozess. Er verwaltet die Board-Sitzungen (live, offline oder nur Bericht), überwacht die Dateien,
führt Jobs aus (DRC, manuelle Checkpoints) und stellt sowohl das Dashboard als auch den MCP-Server bereit.

```bash
copperlint serve [--port PORT] [--detach] [--idle-exit MIN] [--launch-url-on-console]
copperlint status      # shows the running daemon, never the token
copperlint stop
```

## Sicherheit

Der Daemon bindet sich ausschließlich an die Loopback-Schnittstelle. Anfragen benötigen ein sitzungsbezogenes Bearer-Token (oder
das Login-Cookie eines copperlint-Fensters); die Header Host und Origin werden geprüft. Board-Daten werden nirgendwohin
gesendet; ausgehender Datenverkehr ist nur zu einem LLM-Endpunkt erlaubt, den Sie selbst konfiguriert haben.

Handlungen einer Person (Intent freigeben, einen Assembly-Schritt beantworten, die Lauf-Schaltflächen des Chats, Holds
freigeben) nehmen nur den Login eines Fensters an, nie das Bearer-Token. Das hält MCP-Clients und Chat-Modelle fern.

### Wie sich ein Fenster anmeldet

Der Daemon öffnet das Fenster selbst, in Ihrem Browser oder in der [Desktop-App](desktop-app.md), mit einem Einmal-Link, der einmal und etwa 20 Sekunden lang gilt.
`copperlint app`, `copperlint view` und die KiCad-Schaltfläche bitten den Daemon nur um ein Fenster; die Antwort sagt, ob
er eines geöffnet hat, nie den Link. Ein Programm mit dem Bearer-Token (ein Coding-Agent, ein Skript) kann also ein Fenster
erscheinen lassen, bekommt aber keinen Login. Der Daemon öffnet höchstens ein Fenster alle 2 Sekunden und sechs pro Minute.

Jedes offene Fenster zeigt einen Hinweis, wenn sich ein anderer Browser anmeldet (*New window login 3fa2c1d0, 14:02*), mit
*Sign out*. **Logins** in der Kopfzeile des Fensters (Taste `a`) listet die aktiven Logins: wie jeder zustande kam (von
copperlint geöffnet, Link für einen anderen Browser, Link von der Daemon-Konsole), wann er begann, wann er zuletzt gesehen
wurde und wie viele Handlungen als Person er ausgeführt hat. *Sign out* beendet einen Login sofort: Seine nächste Anfrage
wird abgewiesen, und sein Ereignisstrom wird geschlossen. Ein zum zweiten Mal geöffneter Link zeigt *This link was already
used*; der erste Login bleibt bestehen, prüfen Sie also die Liste.

Um einen anderen Browser anzumelden (beides ist für Sie gedacht, nicht für einen Agenten):

- *Link for another browser* in **Logins** erzeugt einen Einmal-Link, zwei Minuten gültig, und zeigt ihn in diesem Fenster.
- `copperlint serve --launch-url-on-console` führt den Daemon im Vordergrund eines Terminals aus und gibt dort den Link
  jedes Fensters aus, statt einen Browser zu öffnen; `copperlint status` und ein Hinweis im Fenster zeigen das an. Ein
  Daemon im Hintergrund (`--detach` oder einer, den `copperlint app` gestartet hat) lehnt diese Option ab.

`copperlint app --print-url` und `--no-browser` wurden entfernt: Ein ausgegebener Link ist ein Login für das, was den Befehl
ausgeführt hat.

Was das nicht verhindert: Ein Programm, das unter Ihrem Benutzer auf diesem Rechner läuft, kann weiterhin eingreifen. Es kann
den Link von der Befehlszeile des Browsers lesen, während dieser startet, das Cookie des Browsers nehmen oder eine veränderte
Kopie des Daemons ausführen. Ein solcher Login erscheint trotzdem in **Logins** und im Daemon-Log, das jedes geöffnete
Fenster und jeden Login mit einer kurzen Login-ID festhält (nie den Code, das Token, das Cookie oder den CSRF-Wert). Das
Schrittprotokoll des Plans vermerkt diese ID bei jeder Assembly-Antwort, die als Person gegeben wurde.

## MCP

`copperlint mcp-stdio` spricht MCP über stdio und leitet Anfragen an den Daemon weiter (und startet ihn, sofern nicht `--no-start`
gesetzt ist). Die Konfiguration für Ihren Client geben Sie so aus:

```bash
copperlint mcp-config          # Claude Code command and generic JSON
copperlint mcp-config --http   # direct HTTP configuration with the current token
```

Für Claude Code: `claude mcp add copperlint -- copperlint mcp-stdio`. Liegt `copperlint` nicht in Ihrem `PATH`,
registrieren Sie stattdessen den Befehl, den `copperlint mcp-config` ausgibt; führen Sie ihn in der Umgebung von
copperlint aus (zum Beispiel `uv run copperlint mcp-config`), damit er das Python dieser Umgebung nennt.

### Wenn der Befehl `claude` nicht gefunden wird

`/mcp` in Claude Code verbindet bereits registrierte Server neu, aktiviert oder deaktiviert sie; einen neuen Server kann es
nicht hinzufügen. Findet Ihr Terminal `claude` nicht (zum Beispiel, wenn Sie nur die VS-Code-Erweiterung nutzen), nehmen
Sie einen dieser beiden Wege:

- **Die CLI in der VS-Code-Erweiterung.** Die Erweiterung enthält das Programm `claude` in ihrem Ordner unter
  `resources/native-binary/`. Unter Windows, mit dem Ordner der neuesten Version der Erweiterung:

  ```powershell
  & "$env:USERPROFILE\.vscode\extensions\anthropic.claude-code-<version>-win32-x64\resources\native-binary\claude.exe" mcp add copperlint -- <command printed by copperlint mcp-config>
  ```

  Damit wird der Server nur für diesen Projektordner und Ihr Konto registriert (der Standardbereich `local` von Claude
  Code).

- **Eine Datei `.mcp.json`** im Projektordner mit dem allgemeinen JSON, das `copperlint mcp-config` ausgibt. Beim Start
  der nächsten Sitzung fragt Claude Code einmal, ob der Server erlaubt werden soll. Die Datei enthält einen Pfad, der nur
  auf Ihrem Rechner gilt; committen Sie sie daher nicht.

Starten Sie danach eine neue Claude-Code-Sitzung, oder wählen Sie copperlint in `/mcp` und verbinden Sie es neu. `/mcp`
listet den Server und seinen Zustand.

Der Server bietet 28 Tools:

| Gruppe | Tools |
| --- | --- |
| Sitzungen | `list_sessions`, `open_session`, `get_board_summary` |
| Lesen | `get_lint_report` (`violation`: ein Befund vollständig), `get_components`, `get_pins`, `get_placement_map`, `get_facts`, `get_board_digest`, `get_project_docs`, `get_netgraph` |
| Ändern | `apply_actions` (`dry_run`: nur Vorschau), `apply_fix`, `transaction` (`op`: begin, commit, rollback, revert) |
| KiCad | `overlays` (`op`: render, clear), `select_in_kicad`, `export_copy` |
| Ablauf und Jobs | `get_flow`, `run_placer`, `run_drc`, `get_job`, `cancel_job`, `request_human_checkpoint` |
| Planung | `get_planner_context`, `propose_intent`, `get_assembly`, `assembly_step`, `propose_assembly` |

Tools, die sich nur in einem Argument unterschieden, sind ein Tool mit diesem Argument. Die alten Namen
(`get_violation`, `preview_actions`, `begin`, `commit`, `rollback`, `revert_to`, `render_overlays`, `clear_overlays`) stehen nicht mehr in der Liste,
ein Aufruf mit ihnen funktioniert aber weiter mit den alten Argumenten, sodass gespeicherte Prompts und Skripte weiterlaufen.

<a id="stage-tool-sets"></a>

### Werkzeugsätze nach Stufe

Ein Modell wählt aus einer kurzen Liste besser. copperlint kann einem MCP-Client nur die Tools einer Stufe geben: die
gemeinsamen Tools (`list_sessions`, `open_session`, `get_board_summary`, `get_flow`, `get_job`, `cancel_job`,
`request_human_checkpoint`, `select_in_kicad`) und dazu die seines Profils.

| Profil | Zusätzlich zu den gemeinsamen Tools | `tools/list` |
| --- | --- | --- |
| `planner` | `get_lint_report`, `get_components`, `get_pins`, `get_facts`, `get_board_digest`, `get_project_docs`, `get_netgraph`, `get_planner_context`, `propose_intent`, `get_assembly`, `propose_assembly` | 19 Tools, 19.7 kB |
| `placer` | `get_lint_report`, `get_components`, `get_pins`, `get_facts`, `get_placement_map`, `get_assembly`, `apply_actions`, `apply_fix`, `transaction`, `overlays`, `run_placer`, `run_drc`, `export_copy` | 21 Tools, 18.3 kB |
| `assembly` | `get_lint_report`, `get_components`, `get_assembly`, `assembly_step`, `propose_assembly`, `overlays`, `export_copy` | 15 Tools, 15.7 kB |
| `all` (Standard) | alle Tools | 28 Tools, 29.3 kB |

Der Skill `copperlint-planner` braucht `planner`, `copperlint-placer` braucht `placer`, der Prompt `assemble_board`
braucht `assembly`, und `copperlint-flow` braucht `all` (oder `dynamic`, siehe unten).

Werkzeugsätze nach Stufe sind aus, bis Sie sie einschalten: *Settings* im copperlint-Fenster, *Stage tool sets for
coding agents*, oder `stage_profiles` im Abschnitt `[mcp]` der `config.toml`.

- `off` (Standard): Jeder Client sieht jedes Tool. Ein Client, der ein Profil verlangt, bekommt trotzdem alle Tools;
  die Anweisungen des Servers sagen das, und das Daemon-Log sagt es einmal.
- `connect`: Ein Client verlangt sein Profil beim Verbinden. Ohne Profil bekommt er `all`.
- `dynamic`: wie `connect`, und ein Client ohne Profil folgt der Flow-Phase seiner Platine: `planner` bis zur Phase
  approve, `planner` und `assembly` in der Phase assemble, `placer` ab der Phase place und auf einer fertigen Platine.
  Wechselt die Phase, beginnt die nächste Antwort des Servers an diesen Client mit
  `notifications/tools/list_changed`, als kurzer Event-Stream vor der Antwort; kein Stream bleibt offen. Ein Client,
  der nur JSON annimmt, sieht die neue Liste bei seinem nächsten `tools/list`. Nur diese Clients bekommen
  `tools.listChanged: true` in den Fähigkeiten des Servers.

So verlangt ein Client ein Profil:

```bash
claude mcp add copperlint-planner -- copperlint mcp-stdio --profile planner
copperlint mcp-config --profile placer          # dasselbe für andere Clients
```

Über HTTP ist es `/mcp?profile=planner` oder der Header `Copperlint-Profile: planner`. Ein unbekanntes Profil wird
beim Verbinden abgelehnt. Der Aufruf eines Tools außerhalb der Liste wird mit dem Fehler `not_in_profile` abgelehnt;
er nennt den Werkzeugsatz des Clients, den Satz, der das Tool enthält, und wie man sich dafür verbindet
(`--profile placer`, oder `all` für alle Tools). Ein alter Tool-Name folgt dem Tool, zu dem er wurde: `begin` ist ein
Aufruf von `transaction` und gehört damit zu `placer`. Eine geänderte Einstellung gilt für Clients, die sich danach
verbinden.

Das Fenster speichert seine *Settings* in `settings.json` im Datenordner des Daemons. Ein dort gespeicherter Wert hat
Vorrang vor demselben Schlüssel in der `config.toml`:

```toml
[mcp]
stage_profiles = "connect"   # off | connect | dynamic

[chat]
stage_tools = true           # die Werkzeugsätze des KI-Chats, siehe KI-Chat
```

`GET /api/v1/settings` listet die Einstellungen, `POST /api/v1/settings` mit `{"values": {"mcp.stage_profiles":
"dynamic"}}` ändert sie; beide nehmen nur die Anmeldung des Fensters an.

Agenten optimieren nur, was der Bericht misst. `apply_actions` mit `dry_run: true` ist ein Probelauf mit dem Score vor und
nach der Änderung; ohne es führt `apply_actions` einen Schritt aus (ein Undo-Eintrag in KiCad) und lehnt einen Satz von
Aktionen ab, der die Anzahl der HARD-Verletzungen erhöhen würde, sofern nicht anders angegeben; `transaction` `commit` rollt
die gesamte Transaktion zurück, wenn die Anzahl der HARD-Verletzungen gestiegen ist. Gesperrte und fixierte Footprints werden nie verschoben, und eine Offline-Sitzung schreibt ausschließlich über
`export_copy` in einen neuen Ordner.

Die Planungs-Tools gehören zum [Planner-Agenten](planner.md): `get_planner_context` liefert die Bauteile, Datenblätter und
offenen Fragen, und `propose_intent` schreibt belegte Einträge mit `status: proposed`, die das Lint-Ergebnis nicht ändern, bis
eine Person sie freigibt. `get_project_docs`, `get_netgraph` und `propose_assembly` dienen dazu, den Montageplan eines großen
Boards zu erstellen; siehe [Ein großes Board planen](planning.md).

## Varianten und Farbkarte

`run_placer` mit `variants` (2 bis 8) erzeugt so viele Platzierungskandidaten für die Platine oder, mit dem Bereich
`cluster`, für eine Gruppe. Nichts wird angewendet. Gelesen werden sie mit `get_assembly` und `kind: variants`: zuerst die
Rangtabelle, dann die Verschiebungen jedes Kandidaten seitenweise. Die Person vergleicht und wählt im Fenster (siehe
[Platzierungsvarianten](variants.md)). Ein Agent wählt nicht und sendet die Verschiebungen eines Kandidaten nicht über `apply_actions`. Er kann Kandidaten
starten, auflisten und zeigen und die Person auf das Fenster verweisen, wo nur die Person wählt. Routing-Vorschauen laufen auf
einer Kopie und werden nie angewendet.

Die Farbkarte **Where can it go?** ist eine Fensterfunktion, eine lesende Frage an den Daemon zu einem Bauteil. Sie
bewegt nichts. Ein Agent kann dieselbe Frage mit `get_placement_map` (Platzierer-Profil) stellen. Siehe
[Eine Gruppe von Hand platzieren](hand.md#where-can-it-go).

## Prompts und Skills

`get_flow` sagt, wo das Board zwischen Schaltplan und platzierter Platine steht und wie die nächste Stufe geht;
`run_placer` führt den Placer auf dem geöffneten Board als einen rückgängig machbaren Schritt aus. Siehe
[Vom Schaltplan zur platzierten Platine](flow.md).

Jobs laufen im Hintergrund. `get_job` nimmt `wait_s` (0 bis 60): Der Aufruf blockiert, bis sich Status oder Stufe des Jobs ändert oder die Zeit abgelaufen ist; ein laufender Placer-Job liefert `progress` (Stufe, verbrauchte Kandidaten, vergangene Sekunden), sodass ein Agent wartet, statt zu pollen. `cancel_job` stoppt einen laufenden Placer-Job bei der nächsten Budgetprüfung; nichts wird angewendet, der Status ist `cancelled`. `run_placer` nimmt `time_cap_s` (1 bis 600, Standard 120): Bei Erreichen wird die bisher beste Platzierung angewendet und das Ergebnis meldet `time_capped`. Ohne `mode` läuft scratch, wenn mehr als die Hälfte der beweglichen Teile außerhalb des Boardumrisses liegt, sonst improve; das Ergebnis nennt Modus und Grund. `get_lint_report` mit `view: "summary"` antwortet in unter 1 kB (Zähler nach Tier und Regel, Teile außerhalb des Umrisses, die zehn Teile mit den meisten Befunden); ein `cursor` nimmt kein weiteres Argument an, Filter ändert man, indem man ohne Cursor neu beginnt.

Der Server bietet außerdem vier MCP-Prompts. Ein Prompt ist eine Textvorlage, die dem Agenten sagt, welche Tools er in welcher
Reihenfolge aufrufen soll; er führt selbst nichts aus. In Claude Code erscheinen sie als Slash-Befehle des Servers.

| Prompt | Funktion |
| --- | --- |
| `zero_to_placing` | Orchestrator: führt das Board ab dem erreichten Stand durch die Stufen und hält dort an, wo Sie entscheiden. Siehe [Vom Schaltplan zur platzierten Platine](flow.md). |
| `plan_board` | Planner: liest die Bauteile und Datenblätter und schlägt mit Quellen belegten Design-Intent zur Freigabe vor. Siehe [Planner-Agent](planner.md). |
| `assemble_board` | Executor: arbeitet den Montageplan eines großen Boards Cluster für Cluster ab; den Plan ändert er nur durch Teilen, Zusammenführen und Überspringen. Siehe [Schrittweiser Zusammenbau](assembly.md). |
| `place_board` | Placer: behebt die Befunde des Lint-Berichts in kleinen Schritten, die sich rückgängig machen lassen; benötigt freigegebenen Intent. Siehe [Placer-Agent](placer-agent.md). |

Alle akzeptieren die Argumente `session_id`, `board_path` und `focus`, alle optional; `zero_to_placing` akzeptiert
außerdem `plan_path`, einen anderswo erstellten Plan, der als vorgeschlagene Einträge eingefügt wird.

Damit Claude Code dieselben Abläufe als Skills kennt, kopieren Sie die Skills des Repositorys in Ihren Skills-Ordner:

```bash
copperlint install-skills              # copies skills/* to ~/.claude/skills
copperlint install-skills --print-dir  # shows the folder and exits
copperlint install-skills --force      # overwrite the files of skills that already exist
```

Die Skills werden nicht mit dem Paket installiert. Führen Sie `copperlint install-skills` einmal aus
(`uv run copperlint install-skills` in der Umgebung von copperlint) und nach einem Update erneut mit `--force`, um die
neuen Versionen zu erhalten. Claude Code liest den Skills-Ordner beim Start einer Sitzung; öffnen Sie nach der
Installation also eine neue Sitzung. Dann erscheinen `copperlint-flow`, `copperlint-planner` und `copperlint-placer`
unter seinen Skills. Die Skills rufen den MCP-Server auf; registrieren Sie ihn daher ebenfalls (siehe oben).
