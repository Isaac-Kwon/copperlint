---
translates: 11c0d743fe8a
---

# Daemon e MCP per agenti di coding

Il daemon è un unico processo per utente. Gestisce le sessioni delle schede (live, offline o solo report), monitora i file,
esegue i job (DRC, checkpoint con intervento umano) ed espone sia la dashboard sia il server MCP.

```bash
copperlint serve [--port PORT] [--detach] [--idle-exit MIN] [--launch-url-on-console]
copperlint status      # shows the running daemon, never the token
copperlint stop
```

## Sicurezza

Il daemon resta in ascolto solo sull'interfaccia di loopback. Le richieste devono includere un bearer token per sessione
(oppure il cookie di login di una finestra di copperlint), e le intestazioni Host e Origin vengono verificate. I dati della
scheda non vengono mai inviati all'esterno; l'unico traffico in uscita consentito è verso un endpoint LLM che hai
configurato tu stesso.

Le azioni di una persona (approvare l'intent, rispondere a un passo dell'assemblaggio, i pulsanti di esecuzione della chat,
rilasciare gli hold) accettano solo l'accesso di una finestra, mai il bearer token. Questo tiene fuori i client MCP e i
modelli della chat.

### Come accede una finestra

Il daemon apre da sé la finestra, nel tuo browser o nell'[app desktop](desktop-app.md), con un link monouso che vale una volta, per circa 20 secondi.
`copperlint app`, `copperlint view` e il pulsante di KiCad chiedono soltanto una finestra al daemon; la risposta dice se ne
ha aperta una, mai il link. Un programma che ha il bearer token (un agente di coding, uno script) può quindi far comparire
una finestra, ma non ottiene un accesso. Il daemon apre al massimo una finestra ogni 2 secondi e sei al minuto.

Ogni finestra aperta mostra un avviso quando un altro browser accede (*New window login 3fa2c1d0, 14:02*), con *Sign out*.
**Logins** nell'intestazione della finestra (tasto `a`) elenca gli accessi attivi: da dove arriva ciascuno (aperto da
copperlint, link per un altro browser, link dalla console del daemon), quando è iniziato, quando è stato visto l'ultima
volta e quante azioni come persona ha compiuto. *Sign out* chiude subito un accesso: la sua richiesta successiva viene
rifiutata e il suo flusso di eventi si chiude. Un link aperto una seconda volta mostra *This link was already used*; il
primo accesso resta, quindi controlla l'elenco.

Per far accedere un altro browser (entrambi i modi sono per te, non per un agente):

- *Link for another browser* in **Logins** crea un link monouso, valido due minuti, e lo mostra in quella finestra.
- `copperlint serve --launch-url-on-console` esegue il daemon in primo piano in un terminale e vi stampa il link di ogni
  finestra invece di aprire un browser; `copperlint status` e un avviso nella finestra lo indicano. Un daemon in background
  (`--detach`, o uno avviato da `copperlint app`) rifiuta questa opzione.

`copperlint app --print-url` e `--no-browser` sono stati rimossi: un link stampato è un accesso per chi ha eseguito il
comando.

Cosa questo non impedisce: un programma che gira con il tuo utente su questa macchina può ancora intervenire. Può leggere il
link dalla riga di comando del browser mentre questo si avvia, prendere il cookie del browser o eseguire una copia modificata
del daemon. Un accesso del genere compare comunque in **Logins** e nel log del daemon, che registra ogni finestra aperta e
ogni accesso con un breve id di accesso (mai il codice, il token, il cookie o il valore CSRF). Il registro dei passi del
piano conserva quell'id su ogni risposta dell'assemblaggio data come persona.

## MCP

`copperlint mcp-stdio` comunica tramite MCP su stdio e fa da proxy verso il daemon (avviandolo, a meno che non sia indicato `--no-start`). Stampa la
configurazione per il tuo client con:

```bash
copperlint mcp-config          # Claude Code command and generic JSON
copperlint mcp-config --http   # direct HTTP configuration with the current token
```

Per Claude Code: `claude mcp add copperlint -- copperlint mcp-stdio`. Se `copperlint` non è nel tuo `PATH`, registra
invece il comando stampato da `copperlint mcp-config`; eseguilo nell'ambiente di copperlint (per esempio
`uv run copperlint mcp-config`) in modo che indichi il Python di quell'ambiente.

### Quando il comando `claude` non viene trovato

`/mcp` dentro Claude Code ricollega, abilita o disabilita i server già registrati; non può aggiungerne uno. Se il terminale
non trova `claude` (per esempio quando usi solo l'estensione di VS Code), usa uno di questi due metodi:

- **La CLI dentro l'estensione di VS Code.** L'estensione contiene il programma `claude` nella sua cartella, sotto
  `resources/native-binary/`. Su Windows, con la cartella della versione più recente dell'estensione:

  ```powershell
  & "$env:USERPROFILE\.vscode\extensions\anthropic.claude-code-<version>-win32-x64\resources\native-binary\claude.exe" mcp add copperlint -- <command printed by copperlint mcp-config>
  ```

  Così il server viene registrato solo per questa cartella di progetto e per il tuo account (l'ambito predefinito `local`
  di Claude Code).

- **Un file `.mcp.json`** nella cartella del progetto, con il JSON generico stampato da `copperlint mcp-config`. All'avvio
  della sessione successiva Claude Code chiede una volta se consentire il server. Il file contiene un percorso valido solo
  sul tuo computer, quindi non farne il commit.

Poi avvia una nuova sessione di Claude Code, oppure scegli copperlint in `/mcp` e ricollegalo. `/mcp` elenca il server e
il suo stato.

Il server offre 28 strumenti:

| Gruppo | Strumenti |
| --- | --- |
| Sessioni | `list_sessions`, `open_session`, `get_board_summary` |
| Lettura | `get_lint_report` (`violation`: una violazione completa), `get_components`, `get_pins`, `get_placement_map`, `get_facts`, `get_board_digest`, `get_project_docs`, `get_netgraph` |
| Modifica | `apply_actions` (`dry_run`: solo anteprima), `apply_fix`, `transaction` (`op`: begin, commit, rollback, revert) |
| KiCad | `overlays` (`op`: render, clear), `select_in_kicad`, `export_copy` |
| Flusso e job | `get_flow`, `run_placer`, `run_drc`, `get_job`, `cancel_job`, `request_human_checkpoint` |
| Pianificazione | `get_planner_context`, `propose_intent`, `get_assembly`, `assembly_step`, `propose_assembly` |

Gli strumenti che differivano solo per un argomento sono diventati un unico strumento con quell'argomento. I vecchi nomi
(`get_violation`, `preview_actions`, `begin`, `commit`, `rollback`, `revert_to`, `render_overlays`, `clear_overlays`) non sono più elencati,
ma una chiamata con uno di essi funziona ancora con i vecchi argomenti, quindi prompt e script salvati continuano a funzionare.

<a id="stage-tool-sets"></a>

### Insiemi di strumenti per fase

Un modello sceglie meglio da un elenco breve. copperlint può dare a un client MCP solo gli strumenti di una fase: gli
strumenti comuni (`list_sessions`, `open_session`, `get_board_summary`, `get_flow`, `get_job`, `cancel_job`,
`request_human_checkpoint`, `select_in_kicad`) più quelli del suo profilo.

| Profilo | Aggiunge agli strumenti comuni | `tools/list` |
| --- | --- | --- |
| `planner` | `get_lint_report`, `get_components`, `get_pins`, `get_facts`, `get_board_digest`, `get_project_docs`, `get_netgraph`, `get_planner_context`, `propose_intent`, `get_assembly`, `propose_assembly` | 19 strumenti, 19.7 kB |
| `placer` | `get_lint_report`, `get_components`, `get_pins`, `get_facts`, `get_placement_map`, `get_assembly`, `apply_actions`, `apply_fix`, `transaction`, `overlays`, `run_placer`, `run_drc`, `export_copy` | 21 strumenti, 18.3 kB |
| `assembly` | `get_lint_report`, `get_components`, `get_assembly`, `assembly_step`, `propose_assembly`, `overlays`, `export_copy` | 15 strumenti, 15.7 kB |
| `all` (predefinito) | tutti gli strumenti | 28 strumenti, 29.3 kB |

La skill `copperlint-planner` richiede `planner`, `copperlint-placer` richiede `placer`, il prompt `assemble_board`
richiede `assembly` e `copperlint-flow` richiede `all` (oppure `dynamic`, vedi sotto).

Gli insiemi di strumenti per fase sono disattivati finché non li attivi: *Settings* nella finestra di copperlint,
*Stage tool sets for coding agents*, oppure `stage_profiles` nella sezione `[mcp]` di `config.toml`.

- `off` (predefinito): ogni client vede tutti gli strumenti. Un client che chiede un profilo riceve comunque tutti gli
  strumenti; le istruzioni del server lo dicono e il log del daemon lo dice una volta.
- `connect`: un client chiede il suo profilo quando si connette. Senza profilo riceve `all`.
- `dynamic`: come `connect`, e un client che non chiede alcun profilo segue la fase del flusso della sua scheda:
  `planner` fino alla fase approve, `planner` e `assembly` nella fase assemble, `placer` dalla fase place in poi e su
  una scheda finita. Quando la fase cambia, la risposta successiva del server a quel client inizia con
  `notifications/tools/list_changed`, inviata come breve flusso di eventi prima della risposta; nessun flusso resta
  aperto. Un client che accetta solo JSON vede il nuovo elenco al suo prossimo `tools/list`. Solo questi client
  ricevono `tools.listChanged: true` nelle capacità del server.

Un client chiede un profilo così:

```bash
claude mcp add copperlint-planner -- copperlint mcp-stdio --profile planner
copperlint mcp-config --profile placer          # lo stesso per altri client
```

Via HTTP è `/mcp?profile=planner`, oppure l'intestazione `Copperlint-Profile: planner`. Un profilo sconosciuto viene
rifiutato alla connessione. La chiamata di uno strumento fuori dall'elenco viene rifiutata con l'errore
`not_in_profile`, che nomina l'insieme di strumenti del client, quello che contiene lo strumento e come connettersi per
averlo (`--profile placer`, oppure `all` per tutti gli strumenti). Un vecchio nome di strumento segue lo strumento che è
diventato: `begin` è una chiamata di `transaction`, quindi fa parte di `placer`. Un'impostazione modificata vale per i
client che si connettono dopo.

La finestra salva le sue *Settings* in `settings.json` nella cartella dati del daemon. Un valore salvato lì prevale
sulla stessa chiave in `config.toml`:

```toml
[mcp]
stage_profiles = "connect"   # off | connect | dynamic

[chat]
stage_tools = true           # gli insiemi di strumenti della chat IA, vedi chat IA
```

`GET /api/v1/settings` elenca le impostazioni e `POST /api/v1/settings` con `{"values": {"mcp.stage_profiles":
"dynamic"}}` le modifica; entrambe accettano solo l'accesso della finestra.

Gli agenti ottimizzano solo ciò che il report misura. `apply_actions` con `dry_run: true` è una simulazione (dry run) con il
punteggio prima e dopo; senza, `apply_actions` applica un passaggio (una voce di annullamento in KiCad) e rifiuta un insieme
di azioni che farebbe aumentare il numero di violazioni HARD, salvo indicazione contraria; `transaction` `commit` esegue il
rollback dell'intera transazione se il numero di violazioni HARD è aumentato. I footprint bloccati o trattenuti non vengono mai
spostati; una sessione offline scrive solo in una nuova cartella tramite `export_copy`.

Gli strumenti di pianificazione appartengono all'[agente planner](planner.md): `get_planner_context` restituisce i componenti, i datasheet e
le questioni aperte, mentre `propose_intent` scrive voci corredate di citazioni con `status: proposed`, che non cambiano alcun risultato del lint finché una
persona non le approva. `get_project_docs`, `get_netgraph` e `propose_assembly` servono a costruire il piano di assemblaggio
di una scheda grande; vedi [pianificare una scheda grande](planning.md).

## Varianti e mappa a colori

`run_placer` con `variants` (da 2 a 8) crea quel numero di candidati di piazzamento per la scheda, o per un gruppo con
l'ambito `cluster`. Nulla viene applicato. Si leggono con `get_assembly` e `kind: variants`: prima la tabella dell'ordine,
poi gli spostamenti di ogni candidato a pagine. La persona confronta e sceglie nella finestra (vedi le
[varianti di piazzamento](variants.md)). Un agente non sceglie e non invia gli spostamenti di un candidato con `apply_actions`. Può avviare, elencare e mostrare
i candidati e indicare alla persona la finestra, dove solo la persona sceglie. Le anteprime di instradamento girano
su una copia e non vengono mai applicate.

La mappa a colori **Where can it go?** è una funzione della finestra, una domanda di sola lettura al daemon su una parte.
Non muove nulla. Un agente può porre la stessa domanda con `get_placement_map` (profilo del piazzatore). Vedi [piazzare un gruppo a mano](hand.md#where-can-it-go).

## Prompt e skill

`get_flow` dice a che punto è la scheda tra lo schema e la scheda piazzata e come fare la fase successiva;
`run_placer` esegue il placer sulla scheda aperta come un unico passaggio annullabile. Vedi
[dallo schema alla scheda piazzata](flow.md).

I job girano in background. `get_job` accetta `wait_s` (da 0 a 60): la chiamata si blocca finché lo stato o la fase del job cambia o il tempo scade; un job del placer in corso restituisce `progress` (fase, candidati usati, secondi trascorsi), così un agente attende invece di fare polling. `cancel_job` ferma un job del placer in corso al successivo controllo del budget; nulla viene applicato e lo stato è `cancelled`. `run_placer` accetta `time_cap_s` (da 1 a 600, predefinito 120): al limite viene applicato il miglior piazzamento ottenuto e il risultato indica `time_capped`. Senza `mode` esegue scratch se più della metà dei componenti mobili è fuori dal contorno della scheda, altrimenti improve, e il risultato dice quale e perché. `get_lint_report` con `view: "summary"` risponde in meno di 1 kB (conteggi per livello e regola, componenti fuori dal contorno, i dieci componenti con più rilievi); un `cursor` non accetta altri argomenti: per cambiare un filtro si riparte senza cursore.

Il server offre anche quattro prompt MCP. Un prompt è un modello di testo che indica all'agente quali strumenti chiamare e in quale
ordine; di per sé non esegue nulla. In Claude Code compaiono come slash command del server.

| Prompt | Cosa fa |
| --- | --- |
| `zero_to_placing` | Orchestratore: porta la scheda attraverso le fasi a partire dal punto in cui si trova e si ferma dove decidi tu. Vedi [dallo schema alla scheda piazzata](flow.md). |
| `plan_board` | Planner: legge i componenti e i datasheet e propone un design intent con citazioni, da sottoporre alla tua approvazione. Vedi [agente planner](planner.md). |
| `assemble_board` | Assembler: esegue il piano di assemblaggio di una scheda grande un cluster alla volta; modifica il piano solo dividendo, unendo o saltando cluster. Vedi [assemblaggio a stadi](assembly.md). |
| `place_board` | Placer: corregge le violazioni segnalate dal lint con piccoli passaggi annullabili; richiede un design intent approvato. Vedi [agente placer](placer-agent.md). |

Tutti accettano gli argomenti `session_id`, `board_path` e `focus`, tutti facoltativi; `zero_to_placing` accetta
anche `plan_path`, un piano creato altrove da unire come voci proposte.

Per fornire a Claude Code gli stessi flussi di lavoro come skill, copia le skill del repository nella tua cartella delle skill:

```bash
copperlint install-skills              # copies skills/* to ~/.claude/skills
copperlint install-skills --print-dir  # shows the folder and exits
copperlint install-skills --force      # overwrite the files of skills that already exist
```

Le skill non vengono installate con il pacchetto. Esegui `copperlint install-skills` una volta
(`uv run copperlint install-skills` nell'ambiente di copperlint) e di nuovo con `--force` dopo un aggiornamento per avere
le nuove versioni. Claude Code legge la cartella delle skill all'avvio di una sessione, quindi dopo l'installazione apri
una nuova sessione; `copperlint-flow`, `copperlint-planner` e `copperlint-placer` compaiono allora tra le sue skill. Le
skill chiamano il server MCP, quindi registra anche quello (vedi sopra).
