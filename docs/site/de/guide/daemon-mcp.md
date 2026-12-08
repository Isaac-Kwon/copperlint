---
translates: 31d5d0b97b11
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

Der Server bietet 21 Tools:

| Gruppe | Tools |
| --- | --- |
| Sitzungen | `list_sessions`, `open_session`, `get_board_summary` |
| Lesen | `get_lint_report`, `get_violation`, `get_components`, `get_facts` |
| Ändern | `preview_actions`, `apply_actions`, `apply_fix`, `begin`, `commit`, `rollback`, `revert_to` |
| KiCad | `render_overlays`, `clear_overlays`, `select_in_kicad`, `export_copy` |
| Jobs | `run_drc`, `get_job`, `request_human_checkpoint` |

Agenten optimieren nur, was der Bericht misst. `preview_actions` ist ein Probelauf mit dem Score vor und nach der Änderung;
`apply_actions` führt einen Schritt aus (ein Undo-Eintrag in KiCad) und lehnt einen Satz von Aktionen ab, der die Anzahl der HARD-Verletzungen erhöhen
würde, sofern nicht anders angegeben; `commit` rollt die gesamte Transaktion zurück, wenn die Anzahl der HARD-Verletzungen
gestiegen ist. Gesperrte und fixierte Footprints werden nie verschoben, und eine Offline-Sitzung schreibt ausschließlich über
`export_copy` in einen neuen Ordner.
