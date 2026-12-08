---
translates: 5e1348041021
---

# Daemon und MCP für Coding-Agenten

Pro Benutzer läuft ein Daemon-Prozess. Er verwaltet die Board-Sitzungen (live, offline oder nur Bericht), überwacht die Dateien,
führt Jobs aus (DRC, manuelle Checkpoints) und stellt sowohl das Dashboard als auch den MCP-Server bereit.

```bash
copperlint serve [--port PORT] [--detach] [--idle-exit MIN]
copperlint status      # shows the running daemon, never the token
copperlint stop
```

## Sicherheit

Der Daemon bindet sich ausschließlich an die Loopback-Schnittstelle. Anfragen benötigen ein sitzungsbezogenes Bearer-Token (oder
ein Login-Cookie, das über einen Einmal-Startcode bezogen wird); die Header Host und Origin werden geprüft. Board-Daten werden
nirgendwohin gesendet; ausgehender Datenverkehr ist nur zu einem LLM-Endpunkt erlaubt, den Sie selbst konfiguriert haben.

## MCP

`copperlint mcp-stdio` spricht MCP über stdio und leitet Anfragen an den Daemon weiter (und startet ihn, sofern nicht `--no-start`
gesetzt ist). Die Konfiguration für Ihren Client geben Sie so aus:

```bash
copperlint mcp-config          # Claude Code command and generic JSON
copperlint mcp-config --http   # direct HTTP configuration with the current token
```

Für Claude Code: `claude mcp add copperlint -- copperlint mcp-stdio`.

Der Server bietet 25 Tools:

| Gruppe | Tools |
| --- | --- |
| Sitzungen | `list_sessions`, `open_session`, `get_board_summary` |
| Lesen | `get_lint_report`, `get_violation`, `get_components`, `get_facts` |
| Ändern | `preview_actions`, `apply_actions`, `apply_fix`, `begin`, `commit`, `rollback`, `revert_to` |
| KiCad | `render_overlays`, `clear_overlays`, `select_in_kicad`, `export_copy` |
| Ablauf und Jobs | `get_flow`, `run_placer`, `run_drc`, `get_job`, `request_human_checkpoint` |
| Planung | `get_planner_context`, `propose_intent` |

Agenten optimieren nur, was der Bericht misst. `preview_actions` ist ein Probelauf mit dem Score vor und nach der Änderung;
`apply_actions` führt einen Schritt aus (ein Undo-Eintrag in KiCad) und lehnt einen Satz von Aktionen ab, der die Anzahl der HARD-Verletzungen erhöhen
würde, sofern nicht anders angegeben; `commit` rollt die gesamte Transaktion zurück, wenn die Anzahl der HARD-Verletzungen
gestiegen ist. Gesperrte und fixierte Footprints werden nie verschoben, und eine Offline-Sitzung schreibt ausschließlich über
`export_copy` in einen neuen Ordner.

Die Planungs-Tools gehören zum [Planner-Agenten](planner.md): `get_planner_context` liefert die Bauteile, Datenblätter und
offenen Fragen, und `propose_intent` schreibt belegte Einträge mit `status: proposed`, die das Lint-Ergebnis nicht ändern, bis
eine Person sie freigibt.

## Prompts und Skills

`get_flow` sagt, wo das Board zwischen Schaltplan und platzierter Platine steht und wie die nächste Stufe geht;
`run_placer` führt den Placer auf dem geöffneten Board als einen rückgängig machbaren Schritt aus. Siehe
[Vom Schaltplan zur platzierten Platine](flow.md).

Der Server bietet außerdem drei MCP-Prompts. Ein Prompt ist eine Textvorlage, die dem Agenten sagt, welche Tools er in welcher
Reihenfolge aufrufen soll; er führt selbst nichts aus. In Claude Code erscheinen sie als Slash-Befehle des Servers.

| Prompt | Funktion |
| --- | --- |
| `zero_to_placing` | Orchestrator: führt das Board ab dem erreichten Stand durch die Stufen und hält dort an, wo Sie entscheiden. Siehe [Vom Schaltplan zur platzierten Platine](flow.md). |
| `plan_board` | Planner: liest die Bauteile und Datenblätter und schlägt belegten Design Intent zur Freigabe durch Sie vor. Siehe [Planner-Agent](planner.md). |
| `place_board` | Placer: behebt den Lint-Bericht in kleinen, rückgängig machbaren Schritten; benötigt freigegebenen Intent. Siehe [Placer-Agent](placer-agent.md). |

Alle akzeptieren die Argumente `session_id`, `board_path` und `focus`, alle optional; `zero_to_placing` akzeptiert
außerdem `plan_path`, einen anderswo erstellten Plan, der als vorgeschlagene Einträge eingefügt wird.

Damit Claude Code dieselben Abläufe als Skills kennt, kopieren Sie die Skills des Repositorys in Ihren Skills-Ordner:

```bash
copperlint install-skills              # copies skills/* to ~/.claude/skills
copperlint install-skills --print-dir  # shows the folder and exits
copperlint install-skills --force      # overwrite the files of skills that already exist
```
