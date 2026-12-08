---
translates: 0132d4de4797
---

# Agente placer

copperlint separa la [pianificazione dal posizionamento](../philosophy.md): il planner decide di cosa ha bisogno la scheda e lo registra
come design intent approvato, mentre il placer si limita a spostare i componenti finché il report del lint non migliora. Il placer non richiede
giudizio proprio, quindi può essere il [placer deterministico](placer.md), un agente di coding o un piccolo modello locale.
Questa pagina riguarda gli ultimi due: la skill **copperlint-placer** per Claude Code e `copperlint agent-place`, un
harness che permette a un modello più economico o locale di svolgere lo stesso lavoro attraverso una scelta delimitata.

Entrambi passano per gli stessi [daemon e strumenti MCP](daemon-mcp.md), quindi ogni passaggio viene simulato in anteprima, può essere annullato in KiCad
ed è valutato dallo stesso report.

## Claude Code con la skill

Il repository include una skill in `skills/copperlint-placer/SKILL.md`. Insegna il ciclo: collegarsi a una sessione, leggere
il report partendo da ciò che è correggibile, simulare, applicare con `expected_state_hash`, raggruppare i passaggi in una transazione, eseguire
il placer (`run_placer`) quando molti componenti sono lontani dalla posizione giusta, fermarsi secondo criteri chiari e riferire i risultati. Elenca anche le trappole che
hanno fatto perdere più tempo alle esecuzioni precedenti degli agenti.

```bash
# once: give Claude Code the tools and the skill
claude mcp add copperlint -- copperlint mcp-stdio
mkdir -p ~/.claude/skills && cp -r skills/copperlint-placer ~/.claude/skills/
```

Poi chiedi, per esempio: "Place the decoupling caps and clear the HARD findings on this board; the intent is approved."
La skill non modifica mai intent, componenti bloccati o routing, e non scrive mai il tuo file della scheda: le modifiche live sono commit di KiCad che
puoi annullare, e una sessione offline scrive una copia separata.

## Un modello locale o più economico con `agent-place`

```bash
copperlint agent-place BOARD -o COPY [--hybrid] [--provider none|openai|anthropic] [--model NAME]
                       [--endpoint URL] [--api-key-env NAME] [--max-turns N] [--max-tokens N] [--wall-s S]
copperlint agent-place --session s1 [--provider ...]     # attach to a live (or offline) session
```

Il modello non scrive mai una coordinata e non vede mai uno strumento che potrebbe usare male. A ogni turno l'harness legge il report
e mostra al modello uno stato compatto: la chiave del punteggio e le principali segnalazioni correggibili, ciascuna con le correzioni che copperlint
stesso ha elencato.

```text
Turn 1 of 20. Score: HARD 6 (161.6 mm), SOFT 293.549. Lower is better.
Fixes:
[0] GROUP HARD HARD-OUTLINE 161.6 | move_inward C1 dx_mm=-28.501,dy_mm=0.0; move_inward C9 ...; +2 more
[1] HARD HARD-OUTLINE 28.5 | C1 pad copper extends 28.5 mm beyond the board edge. | move_inward C1 ...
[7] SOFT PROX-CRIT 134.425 | Put load cap C2 beside Y1 on the same side ... | place_adjacent C2 target_ref=Y1,...
Reply with {"choose": [indices]} or {"choose": "stop"}.
```

Il modello risponde con il numero di una correzione, un breve elenco (al massimo tre, mai due che spostino lo stesso componente) oppure `stop`.
Qualsiasi altra risposta viene restituita al modello una o due volte con il motivo, poi l'esecuzione termina. Il resto lo fa l'harness:

1. Simula le correzioni scelte. Un passaggio viene applicato solo se la chiave del punteggio migliora, confrontata in quest'ordine: numero
   di HARD, entità HARD, costo SOFT. Un passaggio che aumenterebbe gli HARD viene sempre rifiutato.
2. Applica il passaggio all'interno di una transazione con lo `state_hash` appena letto, ricontrolla il risultato ed esegue il
   rollback se la scheda non è migliore di quanto promesso dalla simulazione.
3. Una correzione rifiutata non viene riproposta finché non viene applicato un passaggio, e l'esecuzione si ferma dopo quattro rifiuti consecutivi.

L'esecuzione si ferma anche quando il modello dice `stop`, quando non resta alcuna correzione (le segnalazioni SOFT sotto `--min-cost`, predefinito 1.0,
non vengono proposte), oppure per un limite di budget: `--max-turns` (20), `--max-tokens` (60000, input più output), `--wall-s` (600).
Il codice di uscita è 1 se restano segnalazioni HARD, altrimenti 0.

### Provider e configurazione

| Provider | Formato di comunicazione | Da usare per |
| --- | --- | --- |
| `none` (alias `mock`) | nessuna rete; sceglie sempre la correzione 0 | test, e la baseline che un modello reale deve battere |
| `openai` | compatibile con OpenAI `POST {endpoint}/chat/completions` | Ollama, LM Studio, vLLM, OpenAI |
| `anthropic` | Anthropic Messages `POST {endpoint}/v1/messages` | modelli Claude |

I flag hanno la precedenza sulle variabili d'ambiente. La chiave API non è mai il valore di un flag né una voce di un file: indichi il **nome**
della variabile d'ambiente che la contiene.

| Flag | Variabile | Predefinito |
| --- | --- | --- |
| `--provider` | `COPPERLINT_AGENT_PROVIDER` | `none` |
| `--endpoint` | `COPPERLINT_AGENT_ENDPOINT` | `http://127.0.0.1:11434/v1` (openai), `https://api.anthropic.com` (anthropic) |
| `--model` | `COPPERLINT_AGENT_MODEL` | obbligatorio per un provider reale |
| `--api-key-env` | `COPPERLINT_AGENT_API_KEY_ENV` | nessuno per openai; `ANTHROPIC_API_KEY` per anthropic |

Esempio con [Ollama](https://ollama.com), dopo `ollama pull qwen2.5:14b-instruct`:

```bash
export COPPERLINT_AGENT_PROVIDER=openai
export COPPERLINT_AGENT_ENDPOINT=http://127.0.0.1:11434/v1
export COPPERLINT_AGENT_MODEL=qwen2.5:14b-instruct
copperlint agent-place my.kicad_pcb -o my.agent.kicad_pcb --max-turns 15
```

LM Studio usa `http://127.0.0.1:1234/v1`; un server vLLM usa la `--port` che gli hai assegnato, con `/v1`. Un modello che
ragiona a lungo può richiedere un valore più alto di `--max-tokens`. Le richieste non sono in streaming; quelle compatibili con OpenAI usano `temperature` pari a 0.

### Modalità ibrida

```bash
copperlint agent-place my.kicad_pcb -o my.agent.kicad_pcb --hybrid --place-mode scratch --seed 1
```

`--hybrid` esegue prima il placer deterministico (lo stesso codice di `copperlint place`; il suo risultato va in
`COPY.place.json`), apre il risultato come sessione e lascia che il modello rifinisca ciò che resta. Usa questa modalità quando la scheda è
ancora lontana dall'essere posizionata: il solver sposta molti componenti a basso costo e al modello restano poche scelte da fare. `--place-mode`,
`--seed` e `--place-budget` configurano il placer. La modalità ibrida richiede un `BOARD` offline.

### Cosa viene inviato e dove

| Dati | Destinazione | Note |
| --- | --- | --- |
| File della scheda, intent, report del lint | il daemon locale (`127.0.0.1`) | come per ogni strumento di copperlint |
| Lo stato mostrato al modello (punteggio, nomi delle regole, reference dei componenti, suggerimenti, testo delle correzioni) | **solo** l'endpoint che hai configurato | stampato su stderr prima dell'esecuzione; un endpoint remoto deve usare https |
| Chiave API | l'endpoint, come header della richiesta | letta dalla variabile che hai indicato; mai registrata nel log né scritta |
| Output | `COPY` e il log, accanto ad essa | la scheda di origine non viene mai scritta; le sessioni live cambiano solo tramite commit di KiCad |

Non viene inviato alcun file della scheda né alcuna netlist: il modello vede l'elenco numerato delle correzioni, non la scheda. Con `--provider none` nulla lascia la macchina.

### Leggere il log

Ogni esecuzione scrive un log JSON Lines accanto alla copia (`COPY.agent.jsonl`, oppure `--log PATH`; per una sessione live il
file predefinito è `copperlint-agent-place.jsonl` nella cartella corrente). È il registro di "cosa è stato inviato".

| Record | Campi |
| --- | --- |
| `run` (primo) | provider, model, endpoint, mode, hybrid, budget |
| `turn` (uno per chiamata al modello) | `turn`, `state_hash`, `score`, `options` (quante correzioni sono state proposte), `sent` (la richiesta: URL, nomi degli header e il corpo JSON esatto), `reply` (il testo del modello), `tokens`, `picks`, `outcome` e, per un passaggio, i punteggi `preview` e `after` |
| `end` (ultimo) | motivo dell'arresto, turni, passaggi applicati e rifiutati, risposte inutilizzabili, token, tempo trascorso, punteggio iniziale e finale, `solver` (hybrid) |

`outcome` è `applied`, `rejected` (con `why`), `invalid` (la risposta non era utilizzabile), `stop` oppure
`provider_error`. Un riepilogo rapido:

```bash
python -c "import json,sys; [print(r['turn'], r['outcome'], r.get('why','')) for r in map(json.loads, open(sys.argv[1])) if r['kind']=='turn']" my.agent.kicad_pcb.agent.jsonl
```

Il log contiene i reference dei componenti e il testo delle regole della tua scheda. Resta sul tuo disco; eliminalo quando hai finito.

## Confrontare le modalità

`scripts/bench_placer_arms.py` esegue tre modalità sulle schede incluse nel repository e su copie "svuotate" (piccoli componenti spostati fuori dal
contorno): il solver da solo, il ciclo da solo e la modalità ibrida. Registra la chiave del punteggio, i passaggi, i turni, i token e il tempo trascorso
in `bench/results/local/placer_arms.jsonl` (ignorato da git) e stampa una tabella. Per impostazione predefinita il provider è `none`,
quindi funziona offline e la modalità del ciclo è la baseline "scegli sempre la correzione 0". Per provare un modello, passa esplicitamente i flag:

```bash
python scripts/bench_placer_arms.py --provider openai --model qwen2.5:14b-instruct
```

Un modello si guadagna il suo posto solo se batte quella baseline sulle stesse schede e con la stessa chiave del punteggio.

## Vedi anche

- [Perché copperlint](../philosophy.md): la separazione tra planner e placer.
- [Placer](placer.md): il placer deterministico.
- [Daemon e MCP](daemon-mcp.md): gli strumenti usati da entrambi i percorsi.
