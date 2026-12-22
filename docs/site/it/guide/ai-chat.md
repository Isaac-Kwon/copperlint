---
translates: b73bd58b32a7
---

# Chat IA nella finestra

La finestra di copperlint ha un tab **AI chat** nella barra laterale. Scegli un modello (Ollama sul tuo computer, LM
Studio, l'API di Claude, OpenAI, Gemini, OpenRouter o qualsiasi server compatibile con OpenAI) e ci parli della scheda
aperta. Il modello lavora sulla scheda con gli stessi [strumenti MCP](daemon-mcp.md) che usa Claude Code, quindi può
leggere il report del lint, vedere l'anteprima e applicare correzioni, eseguire il [placer](placer.md), pianificare
l'intent o percorrere il [flusso](flow.md), a seconda del ruolo che gli assegni.

È il parente conversazionale di [`copperlint agent-place`](placer-agent.md): `agent-place` lascia che un modello scelga da
un elenco numerato di correzioni, mentre la chat dà al modello gli strumenti veri e propri. I piccoli modelli locali
funzionano meglio con `agent-place`; i modelli che chiamano bene gli strumenti (Qwen 3, Llama 3.1 e successivi, Claude,
GPT) funzionano bene nella chat.

## Avviare una chat

1. Apri una scheda nella finestra (il pulsante copperlint della barra degli strumenti in KiCad, oppure *Open...*).
2. Apri il tab **AI chat** (tasto `7`).
3. Sotto *Model and role*, scegli il servizio. L'endpoint si compila da solo; cambialo se il tuo server gira altrove.
4. Per un servizio in hosting, incolla la chiave API, oppure indica il nome di una variabile d'ambiente che la contiene (la
   legge il daemon; impostala prima che il daemon si avvii).
5. Premi *Load models* (finché non lo fai non viene richiesto nulla; un server irraggiungibile mostra il motivo sotto il
   modulo) e scegline uno, oppure scrivine il nome.
6. Scegli il ruolo e premi *Start chat*.

Poi scrivi. `Invio` invia, `Maiusc+Invio` aggiunge una riga; l'Invio che chiude una composizione di input coreano o
giapponese non invia. I pulsanti sopra la casella inviano richieste comuni: correggere le violazioni HARD, spiegare la
violazione peggiore, eseguire il placer e rifinire, oppure chiedere a che punto è la scheda nel flusso.

Ogni chiamata a uno strumento compare come una riga con il suo risultato: il punteggio prima e dopo per un passo, oppure
l'errore. Apri una riga per vedere gli argomenti e il risultato completo. *Stop* termina il turno del modello dopo la
richiesta in corso; *End* chiude la chat.

### Esecuzioni del placer e del DRC

Quando il modello avvia il placer o il DRC di KiCad, è la chat stessa ad aspettare il job. Il modello non viene
interpellato di nuovo finché il job non è finito, quindi un'esecuzione lunga costa una richiesta, non una per ogni
controllo. La chat mostra una riga di avanzamento (`job-3 (place): running, legalise 3/5, 42 s`) che si aggiorna mentre il
job gira, e il modello riceve solo il risultato finale. Il tempo passato ad aspettare non conta nei 20 minuti di un
messaggio; un messaggio può attendere i job per un totale di 30 minuti, e per un'esecuzione del placer si attende il suo
limite di tempo più un minuto.

Un'esecuzione del placer da una chat ha un limite di tempo: il campo di configurazione *Job time cap (s)* (da 10 a 600,
predefinito 120). Un modello che chiede un limite più lungo ottiene quello della chat, e il risultato lo dice. Allo scadere del limite il
miglior piazzamento ottenuto finora viene applicato come un unico passo annullabile.

La riga di un job nella chat termina con il suo stato finale (done, failed, cancelled, oppure fermato al limite di tempo).

*Stop* mentre un job gira annulla un job del placer: nulla di esso viene applicato, e la chat dice quale job è stato
annullato. Anche il modello può annullare un job del placer.

## Servizi

| Servizio | Formato di scambio | Endpoint | Chiave |
| --- | --- | --- | --- |
| Ollama | `/api/chat` proprio di Ollama | `http://127.0.0.1:11434` | nessuna |
| Ollama su un altro computer | `/api/chat` proprio di Ollama | il suo indirizzo Tailscale o LAN, porta 11434 | nessuna |
| LM Studio | compatibile con OpenAI | `http://127.0.0.1:1234/v1` | nessuna |
| Claude API | Anthropic Messages | `https://api.anthropic.com` | `ANTHROPIC_API_KEY` |
| OpenAI | compatibile con OpenAI | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| Gemini | compatibile con OpenAI | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` |
| OpenRouter | compatibile con OpenAI | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| NVIDIA API | compatibile con OpenAI | `https://integrate.api.nvidia.com/v1` | `NVIDIA_API_KEY` |
| Altro | compatibile con OpenAI | vLLM, server llama.cpp, un secondo Ollama su un altro computer (`/v1`) | facoltativa |
| Modello decisionale OpenRouter | Decisions (`POST /decisions`) | `https://openrouter.ai/api/alpha` | `OPENROUTER_API_KEY` |
| Modello decisionale dell'API NVIDIA | Decisions (`POST /decisions`) | `https://integrate.api.nvidia.com/v1` | `NVIDIA_API_KEY` |
| Altro server di modelli decisionali | Decisions (`POST /decisions`) | il suo URL di base | facoltativa |

I servizi di modelli decisionali rispondono solo ai passi dell'assembler (vedi [sotto](#un-modello-decisionale-per-i-passi)).

L'API NVIDIA ferma una risposta a 1024 token se la richiesta non dice altro, quindi la chat vi invia `max_tokens`: il
budget della risposta più 8192 per un modello che ragiona. Se un modello rifiuta quel numero, la richiesta parte
un'altra volta con il solo budget.

Per Ollama, *Context length* imposta `num_ctx` per ogni richiesta (predefinito 16384). L'elenco degli strumenti e il prompt
di sistema ne occupano circa 4000, e i risultati degli strumenti si accumulano in fretta, quindi non scendere sotto 8192.
Quando una conversazione supera il contesto, vengono scartati per primi i risultati degli strumenti più vecchi e al modello
viene detto di richiamare lo strumento.

I modelli di ragionamento (per esempio Qwen3 o DeepSeek-R1 su Ollama) possono esaurire tutto lo spazio della risposta nel
ragionamento senza scrivere alcuna risposta. Ogni richiesta lascia spazio al ragionamento oltre alla risposta, e una risposta
che risulta comunque troncata viene segnalata come errore. Il campo di configurazione *Thinking: Off* (impostazione `think:
false`; il predefinito è quello del modello) chiede a Ollama di non ragionare affatto. Un server o un modello che rifiuta
l'impostazione (HTTP 400 che nomina `think`) riceve la richiesta ancora una volta senza di essa, e la chat prosegue senza
l'impostazione.

## Un modello su un altro computer

I dati della scheda verso un altro computer devono essere cifrati lungo il percorso, oppure devi dichiarare che la rete è
fidata:

| Endpoint | Accettato | Perché |
| --- | --- | --- |
| questo computer (`127.0.0.1`, `localhost`) | sempre | nulla lascia il computer |
| un peer Tailscale: `100.64.0.0/10`, `fd7a:115c:a1e0::/48`, un nome `*.ts.net`, o un nome MagicDNS breve (`gpu-box`) che si risolve solo in indirizzi della tailnet | anche via http | Tailscale cifra il traffico (WireGuard) |
| qualsiasi host via https | sempre | |
| qualsiasi altro host via http in chiaro (un indirizzo LAN, un nome pubblico) | solo con *Allow plain http to this server* spuntato | i dati viaggerebbero in chiaro |

`copperlint agent-place` segue le stesse regole; l'opzione per consentire http è `--allow-http`. Le richieste Tailscale, LAN e
loopback non passano mai da un proxy di sistema, che non potrebbe raggiungerle.

Per usare Ollama su un altro computer della tua tailnet:

1. Su quel computer, fai in modo che Ollama ascolti oltre se stesso: imposta `OLLAMA_HOST=0.0.0.0` (Windows: una variabile
   d'ambiente utente, poi esci da Ollama e riavvialo dall'area di notifica; servizio Linux: `systemctl edit ollama`,
   aggiungi `Environment="OLLAMA_HOST=0.0.0.0"`, riavvia). Per impostazione predefinita Ollama risponde solo su
   `127.0.0.1`, e la chat segnala allora una connessione rifiutata.
2. Nella chat, scegli *Ollama on another machine* e inserisci `http://100.x.y.z:11434` (l'indirizzo Tailscale del
   computer, `tailscale ip -4`) oppure `http://gpu-box.your-tailnet.ts.net:11434`.
3. *Load models*, scegline uno, avvia la chat. La prima riga della chat dice che i dati della scheda passano sulla tua
   tailnet.

Un firewall su quel computer deve consentire la porta 11434 dalla tailnet. Controlla da questo computer con
`curl http://100.x.y.z:11434/api/tags`.

## Ruoli

| Ruolo | Strumenti | Usalo per |
| --- | --- | --- |
| Placer | lettura, anteprima, applicazione, transazioni, revert, eseguire il placer e il DRC, overlay | correggere il report del lint a piccoli passi |
| Planner | lettura, anteprima, contesto del planner, proporre intent, leggere e proporre il piano di assemblaggio | trasformare i datasheet in intent proposto e corredato di citazioni, o abbozzare un piano di assemblaggio |
| Assembler | leggere il piano di assemblaggio, rispondere ai suoi passi, selezionare in KiCad | costruire una scheda grande passo per passo con un piccolo modello locale |
| Flow | tutti gli strumenti (con gli insiemi per fase: quelli della fase corrente della scheda) | portare una scheda dallo schema alla scheda piazzata, fase per fase |
| Ask only | lettura, anteprima, selezionare in KiCad | fare domande sulla scheda; nulla cambia |

Ogni ruolo parte dal prompt MCP corrispondente (`place_board`, `plan_board`, `zero_to_placing`) e dalle note sugli
strumenti del server. A questo si aggiungono le *Standing instructions*, per esempio «Tieni il front end analogico a
sinistra di U4». Una chat su un report salvato è sempre *Ask only*.

### Insiemi di strumenti per fase

<a id="stage-tool-sets"></a>

Con *AI chat: offer each role only the tools of its stage* attivo (*Settings* nella finestra, oppure `stage_tools` nella
sezione `[chat]` di `config.toml`; attivo per impostazione predefinita), a ogni ruolo vengono offerti solo gli strumenti
della sua fase, entro ciò che il ruolo può fare. Gli insiemi di strumenti per fase sono i [profili](daemon-mcp.md#stage-tool-sets)
del server MCP.

| Ruolo | Strumenti per fase attivi | Strumenti per fase disattivati |
| --- | --- | --- |
| Placer | 15 strumenti (`placer`) | 15 strumenti |
| Planner | 15 strumenti (`planner`: senza anteprima) | 16 strumenti |
| Assembler | 6 strumenti (`assembly`) | 6 strumenti |
| Flow | gli strumenti della fase corrente del flusso della scheda: 17 in una fase planner, 19 in una fase placer, 20 in assemble | 26 strumenti |
| Ask only | 8 strumenti (nessuna fase) | 8 strumenti |

Il ruolo Flow segue la scheda: quando una fase è finita, la richiesta successiva al modello offre gli strumenti della fase
seguente, e la chat lo dice. Uno strumento non offerto viene rifiutato con un messaggio che indica la sua fase.
Disattivato: a ogni ruolo viene offerto ogni strumento che può usare. Una modifica vale dal messaggio successivo.

<a id="a-model-per-flow-stage"></a>

### Un modello per fase del flusso

*Model per flow stage* nella configurazione della chat dà a una fase del flusso un proprio servizio e un proprio
modello: per esempio un modello grande per `plan` e uno piccolo su un'altra macchina per `assemble`. Il daemon
salva la tabella (l'impostazione `chat.stage_models` in `settings.json`; solo la finestra può cambiarla), che vale
dalla richiesta successiva al modello.

| Ruolo della chat | Modello usato |
| --- | --- |
| Flow, Ask only | il modello della fase attuale del flusso della scheda |
| Planner | la fase attuale se è tra `parts` e `approve`, altrimenti `plan` |
| Assembler | il modello di `assemble`, scelto all'avvio della chat |
| Placer | la fase attuale se è tra `place` e `check`, altrimenti `place` |

Una fase senza modello, una scheda finita o una chat avviata con *Use the model set for the board's flow stage*
disattivato usa il modello proprio della chat. Una chat planner mantiene il modello di `plan` mentre la scheda è a
`assemble`, così il piccolo modello dei passi non scrive mai il piano di assemblaggio. Ogni cambio aggiunge un
avviso che indica il modello, l'endpoint e come vi arrivano i dati della scheda, e *What was sent* registra la fase
e il modello di ogni richiesta.

Nella tabella non viene salvata alcuna chiave API. Una fase sullo stesso servizio e sullo stesso endpoint della chat
usa la chiave inserita per la chat; ogni altra fase legge la variabile della chiave del proprio servizio, per
esempio `ANTHROPIC_API_KEY`. Il valore in `settings.json` è così:

```json
"chat.stage_models": {
  "plan": {"provider": "anthropic", "model": "claude-sonnet-5-5", "api_key_env": "ANTHROPIC_API_KEY"},
  "assemble": {"provider": "ollama", "endpoint": "http://100.101.102.103:11434", "model": "qwen3:4b", "num_ctx": 8192}
}
```

Un modello decisionale può essere solo il modello di `assemble`. Se quella fase ha un modello decisionale, una chat di
flusso o di sole domande tiene il proprio modello finché la scheda è in `assemble`, perché un modello decisionale non
sa conversare.

Claude Code e gli altri client MCP scelgono il proprio modello; la tabella vale per la chat nella finestra.

<a id="assembler"></a>

### Assembler

Il ruolo assembler esegue un passo alla volta il piano di assemblaggio a stadi di una scheda grande, così che un piccolo
modello locale (basta un contesto di 8-16 k) possa farlo. Ogni passo è un messaggio nuovo: un breve riepilogo del piano, il
passo (il cluster, i suoi componenti, le sue net, il risultato dello stage) e un elenco numerato di opzioni come accettare,
riprovare, dividere o saltare. Il modello risponde con un numero, per esempio `{"choose": [0]}`. L'opzione contrassegnata
`(default)` è quella che sceglierebbe la politica di copperlint; disattiva quel contrassegno con *show default* per misurare
il solo modello.

- Una risposta che non si riesce a leggere viene richiesta una seconda volta; dopo, risponde al passo la politica
  predefinita.
- Dopo cinque risposte inutilizzabili di fila, o tre errori del provider di fila, la politica predefinita di copperlint
  esegue i passi rimanenti. *Let the model answer again* restituisce l'esecuzione al modello.
- Un passo che fa aumentare il conteggio HARD viene annullato, con lo stesso meccanismo di ogni altro passo. Dopo due passi falliti su un cluster, o
  quando il piano chiede una persona, la chat seleziona i componenti in KiCad e attende (vedi sotto).
- Se il piano cambia durante un'esecuzione (l'ha modificato Claude Code, o tu), la chat dice che cosa è cambiato e prosegue
  con il nuovo piano.
- Scrivi «20 steps» nel messaggio per fermarti dopo quel numero di passi. Il piano conserva i suoi progressi.
- Ogni passo invia circa 2 kB all'endpoint del modello: riferimenti dei componenti, valori, package, fino a 6 nomi di net,
  punteggi e posizioni candidate di un cluster, e il riepilogo del piano. La chat lo dice quando un'esecuzione inizia, e
  *What was sent* elenca ogni richiesta con il suo passo.

<a id="a-step-that-waits-for-you"></a>

#### Un modello decisionale per i passi

Un modello decisionale, come pplx-decider di Perplexity, non scrive testo. Riceve una domanda e un insieme fisso di
risposte e restituisce una probabilità per ciascuna. È proprio la forma di un passo dell'assembler: il passo è la
domanda e le sue opzioni numerate sono le risposte. Scegli *OpenRouter decision model (assembler only)* come servizio (o come
servizio della fase `assemble`) e il ruolo Assembler. *Load models* elenca i modelli decisionali offerti da
OpenRouter; `perplexity/pplx-decider-v1.2` è già inserito. *NVIDIA API decision model (assembler only)* funziona allo stesso modo
con `perplexity-ai/pplx-decider-v1.3` (solo testo); il suo *Load models* tiene i modelli NVIDIA che servono `/decisions`.

- Ogni passo è una sola richiesta: le istruzioni (come scegliere, senza il formato di risposta), il testo del passo e
  le opzioni. La risposta è l'opzione scelta, la probabilità di ogni opzione e una confidenza. Non c'è testo da
  leggere, quindi nessuna seconda richiesta.
- *Lowest confidence* (da 0 a 1, predefinita 0) lascia un passo alla politica predefinita di copperlint quando la
  confidenza del modello è più bassa. Il registro dei passi segna un passo così come `policy:unsure`, con le
  probabilità del modello come risposta.
- Un errore, una domanda rifiutata o un'opzione che non è nel menu contano come una risposta inutilizzabile.
- Un modello decisionale non può chiamare strumenti né conversare. La finestra lo offre solo per il ruolo Assembler e
  per la fase `assemble`, e il daemon lo rifiuta in ogni altro caso.

*Other decision model server (assembler only)* accetta qualsiasi server che risponda a `POST {endpoint}/decisions` nel formato
di OpenRouter, per esempio un modello decisionale su un computer della tua tailnet. Il suo *Load models* legge
`GET {endpoint}/models`. `python -m copperlint.chat.asm_eval replay --provider decisions` misura un modello
decisionale su passi registrati, con `--min-confidence` per la stessa soglia.

#### Un passo che attende te

Il piano riserva un passo a una persona quando ha fallito lì troppe volte, oppure quando una regione non ha spazio per i
componenti di un cluster. Il modello e la politica di copperlint non possono rispondere a un passo del genere; solo tu
puoi. La chat mostra il passo con un pulsante per opzione (accettare, un candidato, riprovare, dividere, saltare), con la
scelta di copperlint evidenziata. Un clic invia la tua risposta e l'esecuzione prosegue. *Let copperlint decide this step*
invia la scelta di copperlint come tua risposta; *Let copperlint decide the rest* fa lo stesso, poi la politica risponde ai
passi successivi fino al prossimo che ha bisogno di te. Il tab Assembly offre le stesse risposte, più *Take copperlint's
pick*.

Che cosa impedisce a un agente di rispondere al posto tuo, e che cosa no:

- La tua risposta va dalla finestra direttamente alla route dei passi del daemon, che accetta solo l'accesso della finestra
  (il suo cookie con il suo valore CSRF) e registra la risposta come `human:ui` con sorgente `person`. Una richiesta che
  porta il bearer token viene lì rifiutata, e lo strumento MCP `assembly_step` rifiuta la sorgente `person`. Questo regge
  contro i client MCP e i modelli della chat che restano dentro i loro strumenti.
- Non regge del tutto contro un programma che gira con il tuo utente su questo computer. Un programma del genere può
  leggere il bearer token, ma il token non dà alcun accesso a una finestra: può solo chiedere al daemon di aprire una
  finestra, e il daemon mette da sé il link monouso nel tuo browser. Un programma determinato può comunque intercettare il
  link dalla riga di comando del browser, prendere il cookie del browser o eseguire un daemon modificato. Per renderlo
  visibile, ogni finestra aperta annuncia ogni nuovo accesso ed elenca quelli attivi (**Logins**, con *Sign out*), il log
  del daemon registra ogni finestra aperta e ogni accesso con un breve id di accesso (mai il codice, il token, il cookie o
  il valore CSRF), e il registro dei passi del piano conserva quell'id di accesso su ogni risposta data come persona
  (`login`). Un accesso che non hai aperto tu compare lì.
- La chat non conserva mai nulla che possa agire al posto tuo: il pulsante non passa dalla chat né dal suo modello, quindi non c'è nulla
  che possa finire in una richiesta al modello, in un risultato di strumento o in un log. Il modello sceglie soltanto un
  numero da un menu; la chat invia la sua scelta come risposta del modello (o della politica), che il piano rifiuta su
  questi passi.
- Ogni risposta indica la card su cui è stata data: il suo id di passo, il suo hash del piano e il suo id di card. L'id della card cambia ogni volta che la card viene preparata di nuovo su un altro stato della scheda, piano o insieme di componenti trattenuti, quindi una risposta a una card non più corrente (il passo ha ricevuto risposta o è stato
  riprovato, il piano è cambiato, o da allora un componente si è spostato) viene rifiutata con un messaggio che chiede di
  rispondere di nuovo, e la chat mostra la card corrente. Premere due volte lo stesso pulsante non risponde due volte, e
  solo la card su cui l'esecuzione è ferma ha i pulsanti attivi; le card più vecchie nella chat restano nella cronologia
  con i pulsanti disattivati. La risposta di un agente tramite MCP può omettere l'id della card: risponde alla card
  così com'è nel momento in cui la risposta arriva.
- Il nome del cluster sulla card è scritto da chi ha fatto il piano. Accanto ai pulsanti viene mostrato tra virgolette e
  tagliato a 60 caratteri: nomina il cluster e non è mai un'istruzione.

Una chat nel ruolo *Planner* può abbozzare e modificare il piano di assemblaggio, ma il piano di una scheda grande richiede
un contesto lungo (32 k o più); Claude Code, o qui l'API di Claude, è il planner abituale. Un planner non segna mai la
revisione come saltata a meno che tu non gli dica di andare avanti senza revisione; solo tu la segni come rivista.

## Che cosa può e non può fare il modello

La chat è un agente MCP come gli altri. Compare nel tab **Agents** come `chat-c1`, `chat-c2`, ..., e valgono tutte le
regole degli agenti:

- Lavora solo sulla sessione di scheda su cui è stata avviata la chat; non può aprire né cambiare scheda.
- Un passo che farebbe aumentare il conteggio HARD viene rifiutato prima che qualcosa si muova. La chat non può chiedere
  un'eccezione (`allow_hard_increase` non viene mai offerto).
- I footprint bloccati e i componenti che hai spostato a mano non si muovono mai.
- Ogni passo è una voce di annullamento in KiCad. *Pause agents* ferma subito le sue scritture; valgono i budget dei passi
  e l'escalation dopo ripetuti passi sbagliati.
- L'intent proposto resta proposto; lo approva una persona.
- *End* esegue il commit di una transazione che la chat ha lasciato aperta, attraverso lo stesso controllo HARD di ogni
  commit.

Per ogni messaggio, il modello può fare fino a 30 richieste e 60 chiamate a strumenti entro 20 minuti; poi il turno si ferma
e lo dice.

## Che cosa viene inviato e dove

| Dati | Vanno a | Note |
| --- | --- | --- |
| I tuoi messaggi, i risultati degli strumenti (riferimenti dei componenti, posizioni, violazioni, suggerimenti, citazioni dai datasheet che il planner legge) | **solo** l'endpoint che hai scelto | la configurazione dice quando non è questo computer, e la chat inizia con un avviso che dice come (Tailscale, https o http in chiaro) |
| Chiave API | l'endpoint, come intestazione della richiesta | tenuta nella memoria del daemon fino alla fine della chat, oppure letta dalla variabile che hai indicato; mai mostrata, registrata o scritta; il browser non la memorizza |
| Servizio, endpoint, modello, ruolo, lunghezza del contesto, istruzioni | la memoria locale del tuo browser | così la chat successiva parte con essi |
| Il modello per fase del flusso (servizio, endpoint, modello, lunghezza del contesto, nome della variabile della chiave) | `settings.json` nella cartella dati del daemon | nessun testo di chiave |
| Passo dell'assembler per un modello decisionale (istruzioni, testo del passo, opzioni) | **solo** l'endpoint del modello decisionale | gli stessi dati del passo inviati a un modello di chat, circa 2 kB per passo |

*What was sent* mostra le ultime 30 richieste della chat esattamente come sono partite: l'URL, i nomi delle intestazioni (non
i loro valori), il corpo JSON e la sua dimensione in byte. La chat tiene anche un totale cumulativo di tutto ciò che ha inviato:
il numero di richieste, i byte, i token in ingresso e in uscita, l'endpoint e come viene raggiunto (`egress` nel riepilogo
della chat). Nulla viene scritto su disco; la conversazione finisce con la chat o con il daemon.

## L'API della chat

La finestra usa questi endpoint del [daemon](daemon-mcp.md); può usarli anche uno script che possiede il bearer token del
daemon, tranne quelli contrassegnati *window only*: sono azioni di una persona e accettano solo l'accesso della finestra,
non il bearer token. Questo tiene fuori i client MCP e i modelli della chat; un programma che gira con il tuo utente può
comunque aprire un proprio accesso alla finestra (vedi [sopra](#a-step-that-waits-for-you)), cosa che il log del daemon
registra.

| Metodo e percorso | Fa |
| --- | --- |
| `POST /api/v1/chat/models` | elenca i modelli di un servizio (`provider`, `endpoint`, campi della chiave) |
| `GET /api/v1/chat/presets` | i servizi che la finestra offre, i ruoli e le fasi del flusso |
| `POST /api/v1/sessions/{sid}/chats` | avvia una chat: `provider` (`ollama`, `openai`, `anthropic`), `model`, `endpoint`, `api_key` o `api_key_env`, `role`, `num_ctx`, `job_cap_s`, `think` (Ollama: `false` chiede di non ragionare; il ruolo assembler invia `false` salvo diversa indicazione), `instructions`, `allow_http`, `stage_models` (`false`: sempre il modello proprio della chat); assembler: `show_default`, `answer_mode`, `max_steps` |
| `GET /api/v1/chats?session=s1` | le chat di una sessione |
| `GET /api/v1/chats/{cid}?after=N` | la chat e i suoi elementi dall'elemento N (`user`, `assistant`, `tool`, `notice`) |
| `POST /api/v1/chats/{cid}/messages` | invia `{"text": ...}`; il turno gira in background (202) |
| `POST /api/v1/chats/{cid}/stop` | ferma il turno in corso |
| `GET /api/v1/chats/{cid}/sent` | le ultime richieste come inviate |
| `POST /api/v1/chats/{cid}/run` | window only: i pulsanti di esecuzione, `{"action": "resume" \| "decide" \| "decide_rest" \| "policy" \| "model" \| "refresh"}`; `refresh` mostra la card corrente dopo che la risposta a una card non aggiornata è stata rifiutata |
| `POST /api/v1/sessions/{sid}/assembly/step` | window only: la tua risposta a un passo, `{answer, step_id, expected_card, index?, into?, expected_plan_hash?}`; `expected_card` è il `card_id` della card ed è obbligatorio per un singolo passo (non per `auto`) |
| `DELETE /api/v1/chats/{cid}` | termina la chat |

Il flusso di eventi invia un evento `chat` ogni volta che cambiano gli elementi o lo stato di una chat.
