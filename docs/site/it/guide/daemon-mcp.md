---
translates: 31d5d0b97b11
---

# Daemon e MCP per agenti di coding

Il daemon è un unico processo per utente. Gestisce le sessioni delle schede (live, offline o solo report), monitora i file,
esegue i job (DRC, checkpoint con intervento umano) e espone sia la dashboard sia il server MCP.

```bash
copperlint serve [--port PORT] [--detach] [--idle-exit MIN]
copperlint status      # shows the running daemon, never the token
copperlint stop
```

## Sicurezza

Il daemon resta in ascolto solo sull'interfaccia di loopback. Le richieste devono includere un bearer token per sessione (oppure un cookie di login ottenuto
da un codice di avvio monouso), e le intestazioni Host e Origin vengono verificate. I dati della scheda non vengono mai inviati all'esterno; l'unico
traffico in uscita consentito è verso un endpoint LLM che hai configurato tu stesso.

## MCP

`copperlint mcp-stdio` comunica in MCP su stdio e fa da proxy verso il daemon (avviandolo, salvo `--no-start`). Stampa la
configurazione per il tuo client con:

```bash
copperlint mcp-config          # Claude Code command and generic JSON
copperlint mcp-config --http   # direct HTTP configuration with the current token
```

Per Claude Code: `claude mcp add copperlint -- copperlint mcp-stdio`.

Il server offre 21 strumenti:

| Gruppo | Strumenti |
| --- | --- |
| Sessioni | `list_sessions`, `open_session`, `get_board_summary` |
| Lettura | `get_lint_report`, `get_violation`, `get_components`, `get_facts` |
| Modifica | `preview_actions`, `apply_actions`, `apply_fix`, `begin`, `commit`, `rollback`, `revert_to` |
| KiCad | `render_overlays`, `clear_overlays`, `select_in_kicad`, `export_copy` |
| Job | `run_drc`, `get_job`, `request_human_checkpoint` |

Gli agenti ottimizzano solo ciò che il report misura. `preview_actions` è una simulazione (dry run) con il punteggio prima e dopo;
`apply_actions` applica un passaggio (una voce di annullamento in KiCad) e rifiuta un insieme di azioni che farebbe aumentare il numero di violazioni HARD, salvo
indicazione contraria; `commit` esegue il rollback dell'intera transazione se il numero di violazioni HARD è aumentato. I footprint bloccati o trattenuti non vengono mai
spostati; una sessione offline scrive solo in una nuova cartella tramite `export_copy`.
