---
translates: 61afa63023dd
---

# Perché copperlint

## Il problema

Gli agenti di coding sanno già disegnare uno schema elettrico, scegliere i componenti e verificarli con ERC, netlist e SPICE. Il layout PCB
che segue è il punto in cui si fermano. I giudizi che fanno funzionare una scheda sono raramente scritti da qualche parte. Gli ingegneri li hanno
in testa: tieni questo condensatore di disaccoppiamento vicino a quel pin, tieni piccolo l'hot loop, tieni la corrente di ritorno digitale
lontana dall'ingresso dell'ADC, metti il riferimento dove la scheda non si flette. Un'IA a cui si chiede di "fare il layout della scheda" non ha
nulla con cui controllare il proprio lavoro, e nemmeno l'ingegnere che deve rivederlo.

copperlint parte da un'unica tesi: **tutto ciò che un ingegnere giudica nel floorplanning e nel routing può diventare un criterio che una
macchina verifica.** Una volta che questi criteri esistono, il lavoro di layout può essere suddiviso, automatizzato e rivisto.

## Principi

### 1. Il lint è l'unica fonte di verità

Ogni regola di posizionamento e di routing vive nel lint, con un ID stabile, un valore misurato, un limite e la fonte di quel
limite. Nessuna regola esiste solo dentro un solver, un prompt o il ragionamento di un agente. Chiunque o qualunque strumento posizioni i componenti, che sia una
persona, un agente o il solver, viene giudicata dallo stesso report. Un giudizio che una macchina non sa ancora verificare
compare comunque in ogni report come voce MANUAL finché una persona non lo attesta, così nulla viene escluso in silenzio.

### 2. Pianifica con il giudizio, posiziona con il lint

Decidere *di cosa ha bisogno la scheda* e *spostare i componenti finché non lo ottiene* sono lavori diversi, e copperlint li tiene separati:

| | Planner | Placer |
| --- | --- | --- |
| Domanda | Cosa deve valere su questa scheda, e con quale rigore? | Dove va ciascun componente perché valga? |
| Parte da | Schema elettrico, datasheet, application note, gli obiettivi dell'ingegnere | L'intent approvato e il report del lint |
| Output | Design intent: gruppi, ancore, limiti, vincoli, ciascuno con le prove a supporto | Spostamenti, rotazioni, ribaltamenti, come passaggi annullabili |
| Attore tipico | Un agente di coding capace, insieme all'ingegnere | Il placer deterministico, un modello più economico o locale, un agente, una persona |
| Profilo di costo | Poche chiamate, molto ragionamento | Molti piccoli passaggi, feedback rapido |

Il planner è il punto in cui si leggono i datasheet: il datasheet di un convertitore può richiedere una distanza di disaccoppiamento più ridotta del
valore predefinito generale, e il planner la registra come limite per singola istanza con una citazione. I valori predefiniti coprono il caso generale;
il planner li adatta ai componenti reali.

Il placer non ha bisogno di un giudizio proprio, perché il giudizio è già nell'intent approvato e nel lint.
Questo permette di eseguire il ragionamento costoso una sola volta, lasciando il lavoro ripetitivo a qualcosa di economico e
prevedibile, e consente di sostituire un placer con un altro e di confrontarli sullo stesso punteggio.

### 3. L'ingegnere approva; gli strumenti propongono

Agenti, proposer e label miner *propongono* soltanto voci di intent, ciascuna con le prove che la sostengono. Una proposta
non cambia alcun risultato del lint finché una persona non la approva, e un agente non modifica mai una voce approvata. Le modifiche live in KiCad
sono commit che puoi annullare, un passaggio che aggiungerebbe una violazione HARD viene annullato con rollback, i footprint bloccati non vengono mai spostati
e il tuo file della scheda non viene mai scritto direttamente: l'output offline va sempre in una copia separata.

### 4. Numeri onesti

Una segnalazione dice cosa è stato misurato, rispetto a quale limite e da dove proviene quel limite. Un numero privo di fonte verificata
è marcato `(heuristic)` oppure deve essere fornito come input. Un controllo che non riesce a misurare qualcosa segnala un esito sconosciuto
invece di darlo per superato. I report sono deterministici: gli stessi input producono un report identico byte per byte, quindi una variazione nel
report significa sempre una variazione nella scheda o nelle regole.

### 5. Visibile in KiCad, locale sulla tua macchina

La revisione avviene dove si trova la scheda: segnalazioni come overlay in KiCad, dashboard su un secondo schermo, selezione
sincronizzata nei due sensi. Tutto gira sulla tua macchina; i dati della scheda non vanno da nessuna parte, tranne verso un endpoint LLM che hai
configurato tu stesso.

## Come i componenti si collegano ai principi

```text
 datasheets, goals ──> Planner (agent + engineer) ──> design intent (proposed)
                                                          │  engineer approves
                                                          v
 board ──> facts ──> LINT  <── approved intent + fab profile
                      │  score, findings, fixes
                      v
              Placer (solver / agent / person) ──> undoable steps in KiCad, or a separate copy
```

- Il [design intent](guide/intent.md) è l'output del planner e l'approvazione dell'ingegnere; l'[agente planner](guide/planner.md) è quello che lo propone.
- [Lint e report](guide/lint.md) è l'unica fonte di verità.
- Il [placer](guide/placer.md), l'[agente placer](guide/placer-agent.md) e gli
  [strumenti MCP](guide/daemon-mcp.md) sono placer intercambiabili.
- Il [plugin KiCad e la dashboard](guide/plugin-dashboard.md) sono il luogo in cui l'ingegnere osserva e rivede.
- Per provarlo su una scheda, parti dall'[avvio rapido in KiCad](guide/quickstart-kicad.md).
