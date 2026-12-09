---
translates: ca899dc4bb08
---

# Dallo schema alla scheda piazzata

Lo schema è finito e vuoi una scheda piazzata. copperlint porta la scheda attraverso undici fasi, dai componenti dello schema
fino a un piazzamento che supera il DRC di KiCad, e mostra in ogni momento quale fase viene dopo e come farla: in KiCad,
nella finestra di copperlint, da riga di comando o tramite un agente di coding. Ogni fase che spetta a te ha un pulsante
nella finestra di copperlint; non ti serve mai un terminale. I comandi ci sono per chi preferisce usarlo.

Puoi iniziare da qualsiasi fase. Lo stato di una fase si legge da ciò che c'è (la scheda, il
[file di intent](intent.md), l'archivio dei documenti, l'ultimo lint e l'ultimo DRC), mai da un registro di ciò che è stato
eseguito. Un piano scritto da un altro planner, componenti piazzati a mano, un contorno disegnato la settimana scorsa: tutto
conta come il lavoro fatto qui.

## Le fasi

| # | Fase | Completata quando | Chi la fa |
| --- | --- | --- | --- |
| 1 | Componenti dallo schema | la scheda ha componenti e net | tu, in KiCad: Tools > Update PCB from Schematic (F8) |
| 2 | Contorno della scheda | c'è un contorno Edge.Cuts chiuso | tu, in KiCad |
| 3 | Profilo del fornitore (facoltativo) | il file di intent indica `project.fab_profile` | tu: *Choose a fab profile* nella finestra |
| 4 | Datasheet (facoltativo) | ogni gruppo di componenti con un IC ha un datasheet archiviato | tu: *Add datasheets* nella finestra |
| 5 | Piano | il file di intent ha delle voci | l'[agente planner](planner.md), o un piano fatto altrove |
| 6 | Approvare il piano | non resta nessuna voce proposta e il file non ha errori | **solo tu**: *Review and approve the plan* nella finestra |
| 7 | Assemblare a stadi (schede grandi) | ogni cluster del piano di assemblaggio è piazzato o saltato (facoltativa sotto gli 80 componenti mobili) | un agente di coding o la chat, da un piano creato da un [planner LLM](planning.md) |
| 8 | Primo piazzamento | ogni componente mobile è sulla scheda, ogni connettore di bordo sul lato previsto | il [placer](placer.md) |
| 9 | Eliminare le violazioni HARD | il report di lint non ha violazioni HARD | il placer, l'[agente placer](placer-agent.md), o tu |
| 10 | Connettori di bordo | il contorno gira attorno a ogni linguetta dei connettori di bordo | tu, in KiCad (offline: una copia piazzata) |
| 11 | Controllo DRC | il DRC di KiCad passa su questo piazzamento | copperlint esegue `kicad-cli` |

Ogni stato è uno tra: *completata*, *da fare*, *facoltativa* (utile, ma niente la aspetta), *in attesa* (una fase
precedente di cui ha bisogno non è completata; il flusso dice quale) o *saltata*. La fase **corrente** è la prima da fare o
in attesa. Quando non ne resta nessuna, la scheda è piazzata e controllata, e poi viene lo sbroglio in KiCad.

Dopo l'aggiornamento dallo schema, i componenti nuovi possono stare ovunque accanto alla scheda: il primo piazzamento li
mette sopra. Un connettore di bordo la cui impronta porta una propria linguetta Edge.Cuts (un bordo di scheda PCIe o M.2)
viene messo sul bordo della scheda con la linguetta rivolta verso l'esterno.

## Schede grandi: assemblare a passi

Una scheda con 80 o più componenti mobili (soglia euristica; la imposta `params.assemble_min_parts` nel piano di assemblaggio) è troppo per una sola esecuzione del placer, e un piccolo modello locale non vi trova appigli. La fase *assemblare* la costruisce invece a pezzi. Sta tra l'approvazione e il primo piazzamento ed è *facoltativa* su una scheda piccola («Small board: place it directly»).

1. **Piano.** Un planner LLM (Claude Code via MCP, oppure la chat IA nel ruolo *Planner*) legge i documenti del progetto e il grafo della netlist, raggruppa i componenti per funzione, assegna ai gruppi le loro regioni e scrive il piano con `propose_assembly` in `copperlint/assembly.yaml`, accanto al file di intent. copperlint aggiunge poi ai gruppi del planner i piccoli componenti di supporto (condensatori di disaccoppiamento, componenti del regolatore). [Pianificare una scheda grande](planning.md) illustra questa fase passo per passo. Senza un planner, la proposta automatica (`start: proposal`, oppure *Make a plan from the proposal* nel tab Assembly della finestra) scrive una bozza. Il piano non è un intent di progetto e non richiede approvazione; scriverlo non tocca mai il file della scheda.
2. **Revisione (facoltativa).** Puoi leggere il piano e segnarlo come rivisto nella finestra. Se dici all'agente di andare avanti senza revisione, registra la revisione come *saltata* con il proprio nome. Solo tu imposti *rivisto*. L'esecuzione non aspetta né l'uno né l'altro.
3. **Esecuzione.** Il prompt `assemble_board` (in Claude Code: `/mcp__copperlint__assemble_board`) esegue il piano un cluster (gruppo di componenti) alla volta: `get_assembly` mostra il passo corrente come una piccola card, `assembly_step` risponde (accettare, scegliere un candidato, riprovare, dividere, unire a un altro cluster o saltare; `auto` applica la politica predefinita). Il ruolo *Assembler* della chat e il tab Assembly della finestra eseguono gli stessi passi. Ogni passo applicato è un'operazione annullabile in KiCad, controllato come gli altri rispetto al conteggio HARD. I cluster vengono costruiti accanto al contorno della scheda e poi piazzati sulla scheda.

La fase è conclusa quando ogni cluster è piazzato o saltato; il primo piazzamento di solito non ha più nulla da fare. Come le fasi facoltative, può essere saltata. La pagina [Assemblaggio a stadi](assembly.md) spiega il piano, gli strumenti MCP e `copperlint assemble` da riga di comando.

## Dove vederlo

**Nella finestra di copperlint.** La scheda **Flow** elenca le fasi con il loro stato; quella corrente è aperta. Una riga
sotto l'intestazione indica la fase successiva, in qualsiasi scheda. I pulsanti fanno il lavoro di ogni fase che la finestra
sa fare: scegliere un profilo del fornitore, aggiungere datasheet, importare un piano, rivedere e approvare il piano,
eseguire il placer e il DRC. I passaggi in KiCad e in un agente di coding sono descritti a parole (un prompt ha un
pulsante Copia); i comandi da terminale sono raccolti sotto *Other ways*. Scrivi una volta il tuo nome sopra l'elenco:
viene registrato con ogni salto e con ogni approvazione.

**Da riga di comando.**

```bash
copperlint flow BOARD.kicad_pcb            # a che punto è la scheda e come fare la fase successiva
copperlint flow BOARD.kicad_pcb --drc      # esegue anche il DRC di KiCad per l'ultima fase
copperlint flow BOARD.kicad_pcb --json     # lo stesso in JSON (schema copperlint/flow@0)
```

```text
  [done]  1. Parts from the schematic
              41 parts, 27 nets.
  [done]  2. Board outline
              The board has a closed Edge.Cuts outline.
  [opt ]  3. Fab profile
              No fab profile: the rule defaults are used for clearances.
  ...
> [todo]  5. Plan (design intent)
              No design intent yet: the placer would follow the rule defaults only.
  [wait]  6. Approve the plan
              Nothing to approve yet.
  ...
Next: Plan (design intent)
  - Plan with a coding agent:
      In Claude Code: /mcp__copperlint__plan_board (the copperlint-planner skill). It writes
      proposed entries only.
  - Import a plan made elsewhere:
      copperlint intent propose-merge --intent copperlint/design_intent.yaml --board BOARD.kicad_pcb
        --from PLAN.yaml --write
  - or skip it: copperlint flow BOARD.kicad_pcb --skip plan --by NAME
```

**Tramite un agente di coding.** Lo strumento MCP `get_flow` restituisce le stesse fasi (senza i pulsanti della finestra), e
`run_placer` esegue il placer. Il prompt `zero_to_placing` (in Claude Code: `/mcp__copperlint__zero_to_placing`) guida un
agente attraverso le fasi a partire dal punto in cui si trova la scheda, e si ferma dove decidi tu: non approva mai l'intent
e non salta mai una fase. La skill `copperlint-flow` insegna lo stesso. Per collegare Claude Code apri la scheda **Agents**
della finestra e premi *Connect a coding agent*: un pulsante aggiunge copperlint a Claude Code, un altro installa le
skill (da terminale: `claude mcp add` e `copperlint install-skills`, vedi [planner](planner.md)).

## Iniziare a metà

**Un piano da un altro planner.** Qualsiasi strumento che scrive un file `copperlint/intent@0` può fare il piano. Importalo
come voci proposte, poi approva ciò su cui sei d'accordo. Nella finestra: *Import a plan file* della fase Piano chiede il
file YAML, mostra cosa cambierebbe e lo scrive quando premi *Bring the plan in*; poi *Review and approve the plan*. Da
terminale:

```bash
copperlint intent propose-merge --board BOARD.kicad_pcb --from PLAN.yaml          # vedere cosa cambia
copperlint intent propose-merge --board BOARD.kicad_pcb --from PLAN.yaml --write  # unire
copperlint intent approve --board BOARD.kicad_pcb --by "IL TUO NOME" groups/BUCK anchors/J1
```

Nulla viene approvato all'ingresso: l'unione prende le voci marcate `status: proposed` e rifiuta, con il motivo, ogni voce
che arriva già approvata o che cambierebbe una voce approvata. Il prompt `zero_to_placing` riceve il percorso del piano come
`plan_path` e fa l'unione nella fase del piano.

**Una scheda piazzata a mano.** Il primo piazzamento è completato quando ogni componente mobile è sulla scheda; il flusso
prosegue con le violazioni HARD.

**Andare avanti senza una fase.** Profilo del fornitore, datasheet, piano, approvazione, assemblaggio, connettori di bordo e controllo DRC
si possono saltare; componenti, contorno, piazzamento e violazioni HARD no. Saltare è un'azione di una persona e registra chi
e quando: premi *Skip this stage* nella finestra, oppure da terminale:

```bash
copperlint flow BOARD.kicad_pcb --skip plan --by "IL TUO NOME" --note "qui bastano i valori predefiniti delle regole"
copperlint flow BOARD.kicad_pcb --unskip plan
```

Le fasi saltate sono conservate in `copperlint/flow.yaml` accanto alla scheda (schema `copperlint/flow-state@0`). Una sessione
di agente non può scrivere questo file. Una fase completata resta completata qualunque cosa dica il file.

## Rivedere e approvare nella finestra

*Review and approve the plan* (fase 6) elenca ogni voce proposta con il motivo indicato dal suo autore, le pagine del
datasheet che cita (con il testo citato) e ciò che il controllo del file ha trovato. Spunta le voci su cui sei d'accordo e
premi *Approve selected*, oppure premi due volte *Approve all without errors*. Una voce con un errore non si può approvare
finché non è corretta; una voce su cui non sei d'accordo può restare proposta, dove non ha alcun effetto. Ogni
approvazione registra il tuo nome ed è aggiunta al registro delle approvazioni accanto al file di intent
(`design_intent.approvals.jsonl`), esattamente come fa `copperlint intent approve`.

Approvare, scegliere il profilo del fornitore, importare un piano e aggiungere datasheet sono accettati solo dall'accesso
della finestra stessa, mai con il token del daemon. Così un agente di coding che lavora tramite MCP o il token viene
rifiutato, e il token non dà alcun accesso alla finestra: il daemon apre le finestre da sé. Non ferma del tutto un
programma che gira con il tuo utente, che può ancora intervenire sul browser o sul daemon; ogni accesso compare
nell'elenco **Logins** della finestra e nel log del daemon (vedi [Sicurezza](daemon-mcp.md#sicurezza)).

*Add datasheets* elenca i componenti chiave con e senza datasheet archiviato. Scarica il PDF nel browser, premi *Add its
PDF* accanto al componente e scegli il file: il numero di parte viene compilato. copperlint non scarica mai nulla da solo.

## Il placer dalla finestra o da un agente

**Run the placer** (scheda Flow, o `run_placer` per un agente) lavora sulla scheda così com'è in KiCad e invia il risultato
come un unico passaggio: un commit di KiCad, annullato con un solo Ctrl+Z. La modalità *scratch* piazza da capo ogni
componente mobile (il primo piazzamento); *improve* mantiene il piazzamento e ne riduce il costo.

- I componenti bloccati, quelli trattenuti (che hai spostato in questa sessione) e quelli con rame collegato restano dove
  sono. Una scheda sbrogliata ha quindi poco da spostare; il risultato del job conta i componenti tenuti fermi e il motivo
  (`frozen`).
- I componenti lasciati accanto alla scheda (come dopo un aggiornamento dallo schema) sono solo parcheggiati, non
  trattenuti: il placer li piazza, e da quel momento anche un agente può spostarli.
- Il passaggio è controllato come ogni altro: se aumentasse il numero di violazioni HARD, viene annullato.
- Se la scheda cambia mentre il placer lavora, non viene applicato nulla e il job lo segnala; eseguilo di nuovo.

Da riga di comando, `copperlint place BOARD -o COPY --mode scratch` scrive invece una copia piazzata; vedi
[placer](placer.md).

## Connettori di bordo

La linguetta di un connettore di bordo scheda aggiunge materiale fuori dal contorno, quindi KiCad ha bisogno che il bordo
della scheda sia tagliato tra le due estremità della linguetta. Una volta che il connettore è sul bordo, la fase dei
connettori di bordo indica quelle estremità in coordinate della scheda: in KiCad dividi lì la linea Edge.Cuts e cancella il
tratto tra le due. Offline, `copperlint place ... --split-edge-tabs` lo fa nella copia piazzata.
