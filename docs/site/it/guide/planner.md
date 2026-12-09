---
translates: 223fd30cf867
---

# Agente planner

copperlint separa il lavoro di layout in *pianificazione* e *posizionamento* (vedi [perché copperlint](../philosophy.md)). Il planner
è l'agente che decide di cosa ha bisogno la scheda: legge i dati dello schema elettrico e i datasheet, e scrive il
[design intent](intent.md) che una persona approva. Il placer, che sposta i componenti, interviene dopo e lavora a partire da
ciò che hai approvato.

## Cosa fa il planner

1. Apre la scheda (offline, non scrive mai il tuo file) e legge i componenti, i datasheet archiviati, le bozze
   dei proposer e le regole che non sono riuscite a valutare qualcosa.
2. Individua i componenti critici: convertitori, riferimenti, regolatori, clock, connettori, parti analogiche sensibili.
3. Ti chiede di aggiungere il datasheet di ciascuno, poi legge le pagine dedicate al layout.
4. Trasforma le indicazioni in voci: gruppi, ancore, limiti e vincoli per singolo componente, e le sezioni mixed-signal
   (`data_converters`, `references`, `ground_domains`, `clocks`, `regulators`, ...). Ogni limite riporta una
   citazione: il documento, la pagina e un estratto copiato da esso. copperlint verifica che l'estratto sia presente nella pagina
   e contenga il numero, altrimenti rifiuta la voce.
5. Le scrive come `status: proposed` e ti dice quali approvare per prime e perché.

Non approva mai, non modifica mai una voce approvata, non sposta mai un componente e non scarica mai documenti. Un valore
che il datasheet non fornisce resta una domanda per te, oppure è contrassegnato come `(heuristic)` quando è solo una scelta
strutturale; nel frattempo restano in vigore i valori predefiniti delle regole.

Su una scheda grande (80 o più componenti mobili) il planner scrive anche il piano di assemblaggio: quali componenti vanno assemblati
insieme, in quale ordine e dove vanno piazzati sulla scheda. Vedi [pianificare una scheda grande](planning.md).

## Installare la skill

Il repository include una skill per Claude Code (altri agenti possono leggere gli stessi file). Il modo più semplice: nella
finestra di copperlint apri la scheda **Agents**, premi *Connect a coding agent* e poi *Install the skills* e *Add
copperlint to Claude Code*. Da terminale, installala nella tua cartella delle skill:

```bash
copperlint install-skills            # copies skills/* to ~/.claude/skills
copperlint install-skills --print-dir
copperlint install-skills --dest DIR --force   # --force overwrites the files of a skill that exists
```

Una skill già presente viene saltata, a meno che tu non passi `--force`. La skill si chiama
`copperlint-planner` e si attiva con richieste come "plan this board", "propose design intent" o "read the
datasheet for layout limits".

## Collegare Claude Code

La scheda Agents della finestra lo fa con un pulsante (vedi sopra). Da terminale:

```bash
claude mcp add copperlint -- copperlint mcp-stdio
```

`copperlint mcp-config` stampa la configurazione per altri client. Il server offre gli strumenti del planner
(`get_planner_context`, `propose_intent`) e il prompt `plan_board`, che accetta gli argomenti `session_id`,
`board_path` e `focus`. In Claude Code `plan_board` compare come slash command del server.
Vedi [daemon e MCP](daemon-mcp.md).

## Un primo prompt

Con KiCad chiuso o aperto, nella cartella del tuo progetto:

```text
Plan this board with copperlint: board.kicad_pcb. Start with the ADC and its reference.
List the critical parts and which datasheets you need; I will add them.
```

oppure usa il prompt: `/mcp__copperlint__plan_board` con `board_path` e `focus`. Aggiungi ogni datasheet quando richiesto: nella scheda Flow della
finestra premi *Add datasheets*, poi *Add its PDF* accanto al componente e scegli il file che hai scaricato. Da terminale:

```bash
copperlint documents add ads1115.pdf --mpn ADS1115
```

## Come si presenta una buona proposta

- Poche voci, ciascuna con una motivazione. Un limite citato differisce dal valore predefinito della regola per un motivo dichiarato.
- Ogni limite e vincolo ha `citations` con una pagina e un estratto che puoi aprire e leggere.
- I ruoli (pin del convertitore, riferimento, domini di massa, clock) seguono la tabella dei pin del datasheet, non solo i nomi
  dei net.
- Le ipotesi sono contrassegnate come `(heuristic)`; i numeri mancanti sono elencati come input richiesto invece di essere inventati.
- Il messaggio finale indica cosa approvare per primo, cosa è incerto e cosa manca.

## Revisione e approvazione

La proposta è un file, per impostazione predefinita `copperlint/design_intent.yaml` accanto alla scheda. Le voci proposte non cambiano alcun
risultato del lint. Nella scheda Flow della finestra, *Review and approve the plan* mostra ogni voce proposta con il suo
motivo, le pagine che cita e ciò che il controllo ha trovato; spunta ciò su cui sei d'accordo e premi *Approve selected*.
Da terminale:

```bash
copperlint intent check   --intent copperlint/design_intent.yaml --board board.kicad_pcb
copperlint documents cited --intent copperlint/design_intent.yaml --board board.kicad_pcb
copperlint intent approve --intent copperlint/design_intent.yaml --board board.kicad_pcb \
    --by "Your Name" limits/U1_REF_DECAP groups/BUCK
```

`documents cited` elenca quali voci citano quali pagine, così puoi aprire la pagina e leggere l'estratto. Approva
ciò con cui sei d'accordo; modifica o elimina il resto nel file. Una volta approvate le voci, esegui il placer (il
prompt `place_board`, il ciclo MCP o `copperlint place`), e il report valuta la scheda rispetto ad esse.

Una sessione completa con l'output reale degli strumenti si trova in `examples/planner/` nel repository.
