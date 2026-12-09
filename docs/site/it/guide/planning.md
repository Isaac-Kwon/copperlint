---
translates: 176c981f4903
---

# Pianificare una scheda grande con un LLM

Una scheda con 80 o più componenti mobili viene piazzata a passi: l'[assemblaggio a stadi](assembly.md) piazza prima piccoli
gruppi di componenti, poi i blocchi che ne risultano, poi il resto. Il *piano di assemblaggio* definisce quali componenti formano un gruppo, in quale ordine i gruppi vengono piazzati e dove
si collocano sulla scheda. Lo scrive un planner LLM: Claude Code (o un
altro agente di coding) via MCP, oppure la chat IA nella finestra di copperlint nel ruolo *Planner*. Questa pagina
illustra come procede il planner, così sai cosa chiedere e cosa controllare.

Il piano è un file, `copperlint/assembly.yaml`. Non è [design intent](intent.md): non richiede approvazione, non cambia
alcun risultato del lint e non scrive mai il file della scheda. Indica solo all'assemblaggio dove cercare. Se un
componente è troppo lontano dal suo IC lo giudica sempre il lint.

## Prima di iniziare

- **Claude Code.** Collegalo e installa le skill (vedi [daemon e MCP](daemon-mcp.md)). La skill
  `copperlint-planner` segue la procedura qui sotto. Se gli [insiemi di strumenti per fase](daemon-mcp.md#stage-tool-sets)
  sono attivi, collega Claude Code con il profilo `planner`.
- **La chat nella finestra.** Scegli il ruolo *Planner* (vedi [chat IA](ai-chat.md)). Il piano di una scheda grande richiede
  un contesto lungo (32 k token o più); un modello ospitato come l'API di Claude se la cava meglio di un piccolo modello
  locale.
- **I tuoi documenti.** Metti le note di progetto, il README e i datasheet dei componenti principali nella cartella del
  progetto (oppure aggiungi i datasheet con *Add datasheets*). Il planner li legge: più sa a cosa serve ogni componente,
  meglio raggruppa.

Una prima richiesta può essere breve così:

```text
Make the assembly plan for board.kicad_pcb with copperlint. Read the project notes first.
The input BNCs are on the right edge and the USB connector is on the left edge.
```

## La procedura

Il planner raggruppa i componenti in base ai documenti e alla netlist, mai in base a dove si trovano ora. Se i componenti
sono sparsi a caso (come dopo *Update PCB from Schematic*), diglielo: vedi [quando i componenti sono posizionati a caso](#when-the-parts-sit-anywhere).

### 1. Leggere i documenti del progetto

`get_project_docs` legge i documenti nella cartella del progetto della scheda: file Markdown, di testo, reStructuredText,
AsciiDoc, HTML e PDF (per il testo dei PDF serve il pacchetto `pypdf`). Chiamato senza argomenti li elenca. `query` esegue
una ricerca al loro interno e restituisce le sezioni trovate, `section` legge una sezione, e `path` legge un singolo file oppure filtra
l'elenco con un pattern come `docs/*.md`. Le cartelle nascoste, quelle di backup e tutto ciò che sta in una cartella
`private` non vengono mai elencati né letti. I file sono letti sul tuo computer; al modello del planner arriva solo ciò
che lo strumento restituisce.

La ricerca è una semplice corrispondenza di testo, perciò il planner cerca nella lingua dei documenti (per esempio sia
"decoupling" sia "디커플링") e legge le sezioni trovate invece dei file interi. Se un agente ha aiutato a progettare il
circuito, sa già a cosa serve ogni componente e dovrebbe usare questa conoscenza.

### 2. Leggere il grafo della netlist

`get_netgraph` mostra la netlist come gruppi di componenti, senza leggere le posizioni dei componenti:

| Vista | Mostra |
| --- | --- |
| `summary` | l'albero dei fogli, le linee di alimentazione con il loro fan-out, i limiti in vigore, la dimensione della scheda e il riquadro del contorno `box_mm` |
| `text` | per ogni foglio, ogni componente master (un IC o un connettore) con i componenti di supporto associati: condensatori di disaccoppiamento per linea e pin, componenti del regolatore, il quarzo, pull-up, componenti in serie, clamp; e i suoi collegamenti ad altri master. `~medium` e `~low` indicano una stima |
| `clusters` | gruppi suggeriti di master fortemente collegati, un punto di partenza a cui dare un nome e da correggere |
| `blocks` | lo stesso grafo tra i gruppi del planner |
| `check` | il controllo del piano (passo 6) |

### 3. Raggruppare per funzione

Il planner scrive un *blocco* per funzione: un canale, un convertitore con il suo riferimento di tensione e il driver, una sezione di
alimentazione, un connettore con la sua protezione. I blocchi possono contenere gruppi più piccoli. Un gruppo senza
gruppi sotto di sé è una *foglia*, di solito un IC con i componenti di supporto associati. L'albero va tenuto poco profondo: due o
tre livelli bastano, a meno che la funzione non ne richieda di più.

L'assemblaggio costruisce ogni foglia come un unico pezzo, poi ogni blocco dalle sue foglie, e mette ogni blocco di primo
livello sulla scheda come un unico pezzo rigido. Un blocco di primo livello deve quindi entrare nella scheda; se è troppo
largo, si promuovono i suoi sottoblocchi a blocchi di primo livello e li si tiene vicini in `order` (l'ordine in cui l'assemblaggio li
piazza).

Il planner non deve elencare ogni piccolo componente. Mette i componenti di supporto di una funzione (condensatori,
resistenze) nei `members` del blocco, e il *fill* li sposta nella foglia giusta (passo 7). Ogni componente dovrebbe stare
in un gruppo o comparire in `unassigned_ok` con un motivo (un foro di fissaggio, un logo). I componenti che non rientrano in nessuna delle due categorie vengono segnalati come *unassigned* e piazzati per ultimi.

<a id="4-give-groups-a-region"></a>

### 4. Dare una regione ai gruppi

Una regione è un'area della scheda per un gruppo: un angolo, un tratto lungo un bordo, una fascia lungo un intero bordo o un
poligono qualsiasi. Una regione vincola il gruppo che la richiama e tutti i gruppi sotto di esso: l'assemblaggio tiene il
courtyard di ogni componente al suo interno in ogni passo. Le regioni si misurano dal riquadro attorno al contorno della
scheda, nelle coordinate di KiCad in mm (y cresce verso il basso, quindi `top` è il bordo che in KiCad vedi in alto).

| Forma | Area |
| --- | --- |
| `corner: top_left`, `width_mm`, `depth_mm` | un riquadro in quell'angolo (anche `top_right`, `bottom_left`, `bottom_right`) |
| `edge: bottom`, `at: left`, `length_mm`, `depth_mm` | un riquadro lungo un bordo, a partire da una sua estremità |
| `edge_band: {edge: right, depth_mm: 40}` | una fascia profonda 40 mm lungo l'intero bordo; `from_pct` e `to_pct` la limitano a un tratto del bordo |
| `polygon_mm: [[x, y], ...]` | un poligono qualsiasi |

Il planner imposta le regioni solo in base a ciò che dici sul floorplan (quale connettore va su quale bordo, dove sta la
sezione analogica); non inventa aree della scheda. Entro questo limite tiene separati analogico e digitale e mette un
convertitore al confine tra i due. Una regione deve essere abbastanza grande per ciò che contiene; il controllo del piano
dice quando non lo è.

### 5. Scrivere una volta un canale ripetuto

Una scheda con due o più canali identici ha ogni componente più volte. Il planner scrive per esteso il primo canale e
dichiara gli altri come *mirror*: `{id: ch2, mirror: {of: ch1}}`. copperlint trova il componente corrispondente di ogni
membro: per impostazione predefinita lo stesso simbolo in un'altra istanza dello stesso foglio gerarchico; altrimenti
tramite un offset sui designatori di riferimento (`offset: 100` trasforma `R301` in `R401`) o una `map` esplicita. Un componente
senza corrispondenza viene segnalato come errore per nome, e il report di `propose_assembly` elenca ogni coppia, così puoi
controllarle.

### 6. Controllare il piano

Chiamato con `view: check` e il piano, `get_netgraph` riporta per ogni gruppo la dimensione, l'area (come frazione della
scheda o della sua regione) e quanto è collegato agli altri gruppi (il peso delle net tagliate), e segnala ciò che può
essere sbagliato:

| Segnalazione | Significa |
| --- | --- |
| `parts>N` | una foglia con più componenti di quanti l'assemblaggio ne costruisca bene in un solo pezzo |
| `own>N` | un blocco con troppi componenti propri, fuori da ogni foglia |
| `wide` | un blocco di primo livello più largo di quanto la scheda consenta |
| `over_region` | i gruppi in una regione richiedono più area di quella disponibile |
| `misplaced` | un componente legato più strettamente a un altro gruppo che al proprio |
| `apart` | un componente inserito in un gruppo diverso da quello dell'IC a cui è associato |
| `lone`, `deep` | una foglia con un solo componente; un albero più profondo del necessario |

Il controllo è un suggerimento, non un vincolo bloccante. Quando i documenti sostengono una scelta che il controllo segnala, il planner
la mantiene e ne dà il motivo: un `reason` sul membro, oppure una riga `ack: C12 reason` nella nota del gruppo. Il
controllo la conta allora come riconosciuta.

### 7. Proporre il piano

`propose_assembly` con `start: planner` e il piano scrive `copperlint/assembly.yaml` in una sola chiamata. Il planner
invia prima la chiamata con `dry_run: true`: la risposta elenca tutti i problemi del piano in una volta, i componenti non
assegnati e un report di ciò che ha fatto il fill. Dopo aver corretto i problemi, invia la stessa chiamata senza
`dry_run`.

Il *fill* (attivo per impostazione predefinita) forma le piccole foglie dentro i gruppi del planner: mette con il loro IC i
condensatori di disaccoppiamento, i componenti di ingresso e uscita del regolatore e i componenti su pin dedicati.
Lavora solo dentro un gruppo e non sposta mai un componente fuori dal gruppo in cui lo ha messo il planner. Con
`fill: graph` aggiunge anche i componenti che il grafo della netlist indica come associati a un IC, quando ne è
abbastanza sicuro (non una stima `~low`) e la foglia ha spazio.

### 8. Lasciare note invece di aspettare

Dove i documenti non dicono nulla (quale bordo, l'ordine dei connettori, un componente che sembra mancare), il planner non
si ferma a chiedere. Sceglie l'opzione più probabile e la scrive nella `note` del gruppo, con un marcatore che permette di
ritrovarla:

| Marcatore | Per |
| --- | --- |
| `assume: ...` | una scelta fatta, con il motivo |
| `ask: ...` | una domanda per te |
| `change: ...` | una modifica che non può fare da solo, come un componente da aggiungere allo schema |
| `ack: REF reason` | un avviso del controllo che mantiene di proposito |

Il controllo del piano elenca ogni riga `assume:`, `ask:` e `change:`. Leggile prima di avviare l'assemblaggio, oppure rispondi e
lascia che il planner corregga il piano.

### 9. Consegnare ed eseguire

Il planner chiude con un breve riepilogo: il file, i gruppi, le sue ipotesi e le sue domande. Rivedere il piano nella
finestra è facoltativo e l'assemblaggio non lo aspetta mai. Avvia l'assemblaggio con il prompt `assemble_board`, il ruolo
*Assembler* della chat o la scheda Assembly della finestra (vedi [assemblaggio a stadi](assembly.md)). Le modifiche
successive passano per le operazioni di modifica di `propose_assembly`, fino a 200 in una chiamata, controllate insieme:
si applicano tutte o nessuna.

## Un esempio

Uno schizzo per un data logger a due canali inventato: un connettore USB sul bordo sinistro, due canali analogici di
ingresso identici con connettori BNC sul bordo destro, una sezione di alimentazione nell'angolo in basso a sinistra e un
microcontrollore con il suo quarzo. Il floorplan (bordi e angolo) è definito dal progettista; i riferimenti sono inventati per
l'esempio.

```yaml
order: [usb, power, ch1, ch2, mcu]
regions:
  - {id: usb_edge, domain: digital, edge: left, at: top, length_mm: 30, depth_mm: 15}
  - {id: power_corner, domain: power, corner: bottom_left, width_mm: 40, depth_mm: 25}
  - {id: analog_in, domain: analog, edge_band: {edge: right, depth_mm: 40}}
groups:
  - id: usb
    label: USB input and protection
    region: usb_edge
    members: [J1, U5, R1, R2]
  - id: power
    label: Power
    kind: power
    domain: power
    region: power_corner
    note: "assume: the LDO is fed from the buck, so the buck goes first (no supply tree in the notes)"
    members: [L1, C20, C21, C22, C23]
    children:
      - {id: buck, seed: U2, members: [U2]}
      - {id: ldo, seed: U3, members: [U3]}
  - id: ch1
    label: Channel 1
    domain: analog
    region: analog_in
    note: "ask: which BNC is channel 1 on the front panel?"
    members: [R30, R31, R32, C30, C31, C32]
    children:
      - {id: ch1_amp, seed: U10, members: [U10, J10]}
      - {id: ch1_adc, seed: U11, members: [U11]}
  - id: ch2
    mirror: {of: ch1, rename: {"Channel 1": "Channel 2"}}
    region: analog_in
  - id: mcu
    label: Microcontroller
    domain: digital
    members: [U1, Y1, C40, C41, C42]
unassigned_ok: [{ref: MH1, reason: mounting hole}]
```

`ch2` copia `ch1` e le sue foglie (`ch2_amp`, `ch2_adc`) con i componenti della seconda istanza del foglio del canale. I
condensatori e le resistenze nei `members` di ciascun blocco finiscono, quando il fill viene eseguito, nella foglia
dell'IC a cui sono associati.

<a id="when-the-parts-sit-anywhere"></a>

## Quando i componenti sono posizionati a caso

Se i componenti sulla scheda sono stati messi a caso (appena usciti da *Update PCB from Schematic*, o un piazzamento che non
vuoi conservare), segnalalo al planner, che imposterà `params: {placement: untrusted}` nel piano. L'assemblaggio piazza
allora ogni componente mobile da capo accanto alla scheda, ovunque si trovi adesso, invece di costruire una foglia attorno
a un componente già sulla scheda. I componenti bloccati, quelli che trattieni (spostati a mano in questa sessione) e quelli
trattenuti dalle loro piste non si muovono mai.

L'impostazione predefinita, `trusted`, lascia dove sono i componenti già sulla scheda e costruisce le loro foglie attorno
a essi: giusta per una scheda che hai piazzato in parte a mano.
