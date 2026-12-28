---
translates: f7e26d989bbe
---

# Assemblaggio a stadi di schede grandi

Una scheda con molti componenti è troppo per una sola esecuzione del placer, e un piccolo modello locale non riesce a
gestirla in un colpo solo. L'assemblaggio a stadi costruisce invece la scheda a pezzi: prima si piazzano piccoli gruppi di
componenti, poi i gruppi vengono messi insieme, infine tutto ciò che resta.

## Come funziona

- **Un piano, dal più piccolo al più grande.** Il piano è un elenco di *cluster*. I più piccoli sono le *foglie*: un IC
  con i componenti che una regola di piazzamento gli lega (condensatori di disaccoppiamento, condensatori di carico,
  condensatore di ingresso, rete di retroazione, componenti ESD, filtri). I livelli superiori seguono la funzione circuitale: un
  blocco regolatore, un canale analogico, una sezione di alimentazione. I componenti che nessuna regola lega a un IC non
  vengono forzati in una foglia: si costruiscono con il loro blocco, oppure si piazzano per ultimi, in un passo di fill.
- **I corpi sono elastici.** Un cluster in lavorazione si sposta come un unico pezzo, ma i suoi componenti possono
  scostarsi un poco dalla posizione ideale. Il margine si imposta per cluster e cresce stadio dopo stadio. È solo un
  limite della ricerca: quanto è troppo lontano lo decide sempre il lint (per esempio la distanza del condensatore di
  disaccoppiamento). Un condensatore che deve stare più lontano per un piano di rame o un via riceve una proposta di limite per singolo componente, che spetta a te approvare.
- **Allestimento accanto al contorno.** Un cluster viene prima costruito accanto al contorno della scheda, dove c'è
  spazio, e poi messo sulla scheda. L'eccezione è un cluster il cui componente principale è già sulla scheda: viene
  costruito attorno a quel componente dove si trova, e i suoi altri componenti già sulla scheda restano dove sono. Quando
  i componenti sulla scheda sono stati messi lì a caso, `placement: untrusted` nel piano piazza di nuovo ogni componente
  mobile, lasciando al loro posto solo quelli bloccati, trattenuti e sbrogliati (vedi
  [pianificazione](planning.md#when-the-parts-sit-anywhere)).
- **Ogni passo viene controllato.** Ogni passo è una modifica annullabile (un solo annullamento in KiCad). Se fa aumentare il numero di violazioni HARD, viene annullato. I componenti bloccati e trattenuti non vengono mai spostati.
  Conta solo il totale, quindi un passo che elimina più violazioni HARD di quante ne aggiunga viene applicato comunque. La
  scheda nomina allora le violazioni che aggiunge (`new_hard_refs`, anche nella riga di ogni candidato di floor) e la sua
  nota dice quante sono; la voce del registro del passo riporta `new_hard`, e il riepilogo conta tali passi sotto
  `new_hard`.
- **Compattazione.** Dopo l'ultimo passo floor e prima del fill, un passo compact avvicina tra loro i corpi piazzati (un cluster in lavorazione si sposta come un blocco unico). Ogni corpo, a partire dal più lontano dal centro, prova passi allineati alla griglia verso il centro dei componenti sulla scheda e verso i corpi con cui condivide dei pin; un passo viene tenuto solo se nessun conteggio o grandezza HARD sale e l'obiettivo del placer scende. I componenti bloccati, trattenuti e sbrogliati e gli altri corpi fissi restano dove sono, e ogni corpo resta nella sua regione. Non usa numeri casuali e ha un budget di lavoro (`work.compact_budget`, 0 disattiva il passo), quindi la stessa scheda, lo stesso piano e lo stesso seed danno ancora la stessa scheda. Lavora su ciò che misura PLACE-SPREAD (l'area dell'involucro attorno ai componenti liberi rispetto all'area di cui hanno bisogno); non promette che la regola sia rispettata.
- **I componenti sbrogliati restano.** Un componente con un'estremità di pista o un via su uno dei suoi pad è trattenuto
  dal suo rame: nessun passo lo sposta, perché le sue piste resterebbero indietro. Conta solo il rame della net del pad
  stesso, e una pista solo sullo stesso strato di rame del pad (un via o un pad passante attraversa tutti gli strati). Rame non assegnato, o rame di un'altra net, sotto un pad non trattiene nulla, quindi un componente che un passo mette sopra di esso
  può ancora spostarsi nei passi successivi. Nemmeno le piste delle sue stesse net lo trattengono quando è stato un passo
  a mettere il componente su di esse: quel contatto l'ha creato l'esecuzione, quindi i passi successivi possono ancora
  spostarlo. Una pista che tracci in seguito verso un tale componente, o uno spostamento a mano, fa sì che il suo rame lo
  trattenga di nuovo. Il placer autonomo si comporta allo stesso modo (`--move-routed` è disattivato per impostazione
  predefinita). La card di ogni passo elenca i componenti sbrogliati di quel passo, e il riepilogo li conta. A differenza
  del placer, l'assemblaggio a stadi non prevede un'opzione per spostarli: per lasciare che l'esecuzione sposti un
  componente sbrogliato, cancella prima le sue piste e i suoi via in KiCad.
- **Una scheda completamente sbrogliata si ferma in anticipo.** Quando le piste trattengono ogni componente che
  l'esecuzione potrebbe spostare (ogni componente con una net, esclusi quelli bloccati, trattenuti e meccanici), nessun
  passo ha qualcosa da fare. L'esecuzione si ferma con `copper` invece di attraversare passi vuoti: la card dice *N parts
  stay where their tracks hold them; remove those tracks in KiCad to let them move*, `auto` e la riga di comando
  riportano `stopped: copper`, e una risposta a un passo viene rifiutata. Su una scheda sbrogliata è il caso consueto. Un
  passo anchor che ha ancora un componente da mettere sul suo ancoraggio viene eseguito per primo.

Il piano è un file, `copperlint/assembly.yaml`, accanto al design intent. Non è design intent e non richiede
approvazione. Scrivere il piano non cambia nulla sulla scheda.

## Chi fa il piano

Il raggruppamento viene da un planner, di solito un LLM: Claude Code tramite MCP, oppure la chat IA nel ruolo *Planner*.
Legge i documenti del progetto e il grafo delle net, controlla l'intero raggruppamento (blocchi, gruppi funzionali, i loro
membri, l'ordine, le regioni e le note) e poi lo scrive in una sola chiamata. [Pianificare una scheda grande](planning.md)
lo percorre passo per passo. L'automazione gestisce solo i piccoli raggruppamenti interni ai gruppi del planner: raccoglie sotto il loro IC
i condensatori di disaccoppiamento, i componenti del regolatore e i componenti sui pin dedicati. Non sposta mai un
componente fuori dal gruppo in cui l'ha messo il planner. I componenti non inclusi in alcun gruppo restano non assegnati e sono elencati come *unassigned*, così nulla viene scartato in silenzio.

Quando non c'è un planner a disposizione (riga di comando, test), la proposta automatica fa l'intero piano: una foglia per
ogni IC con i componenti che una regola gli lega, e blocchi ricavati dalle voci di intent approvate e dai fogli dello
schema. Un blocco ricavato da un foglio dello schema troppo grande per essere costruito come un unico pezzo (troppi componenti fuori dalle sue
foglie, o troppo ampio per la scheda) viene suddiviso in base agli IC che contiene; ogni componente va con l'IC a cui è
collegato di più, e la nota di ogni nuovo cluster ne spiega il motivo.

## Rivedere il piano (facoltativo)

Puoi leggere il piano e segnarlo come *reviewed* nella finestra di copperlint. L'esecuzione non aspetta mai questo
passaggio. Se dici a un agente di coding di andare avanti senza revisione, questo registra la revisione come *skipped* con
il proprio nome. Solo tu puoi impostare *reviewed*. Il piano mostra quale dei due stati è.

## Con Claude Code tramite MCP

Claude Code (o qualsiasi client MCP) pianifica ed esegue l'assemblaggio con quattro elementi:

- `get_assembly` legge il piano: la proposta, il piano, un cluster, il passo corrente come una piccola *card*, un
  riepilogo.
- `propose_assembly` scrive il piano. `start: planner` con `plan` accetta in una sola chiamata l'intero raggruppamento del
  planner (testo YAML o un oggetto; membri indicati tramite designatore di riferimento). `fill` (attivo per impostazione predefinita) lascia che
  l'automazione formi le piccole foglie dentro ogni gruppo. La risposta elenca i componenti non assegnati. `start:
  proposal` scrive invece la bozza automatica. Le operazioni di modifica cambiano un piano in un secondo momento, fino a
  200 in una chiamata, controllate come un'unica sequenza: aggiungere, rimuovere (i membri passano al blocco padre),
  spostare membri, unire a un altro cluster, annidamento, ordine, regioni, margine e una nota sul perché. Usa `dry_run` per
  controllare senza scrivere. Passa `expected_doc_hash` perché una modifica fatta nel frattempo non venga sovrascritta.
- `assembly_step` risponde alla card corrente: accettare, scegliere uno dei candidati, riprovare, dividere, unire a un
  altro cluster o saltare. `auto` esegue la politica predefinita per un certo numero di passi.
- Il prompt `assemble_board` (in Claude Code: `/mcp__copperlint__assemble_board`) percorre tutto questo.

## I passi di un'esecuzione

Un'esecuzione percorre il piano in un ordine fisso. Ogni passo mostra una *card*: il passo, ciò che la ricerca ha
trovato e le risposte che accetta.

| Passo | Fa | Risposte |
| --- | --- | --- |
| anchor | mette i componenti ancorati sui loro ancoraggi e i connettori di bordo sul bordo della scheda | accettare, saltare |
| stage | costruisce un cluster come un unico pezzo accanto alla scheda | accettare, riprovare, dividere, unire a un altro cluster, saltare |
| floor | offre posizioni sulla scheda per quel pezzo | scegliere una posizione, riprovare, dividere, saltare |
| compact | avvicina tra loro i corpi piazzati (una volta, dopo l'ultimo floor) | accettare, saltare |
| fill | piazza i componenti non assegnati | accettare, riprovare, saltare |
| refine | esegue il placer sull'intera scheda per rifinirla | accettare, riprovare, saltare |

Stage e floor si ripetono per ogni cluster nell'ordine del piano. *Retry* cerca di nuovo con un altro seed, *split*
dimezza una foglia o scioglie un blocco nei suoi figli, *skip* lascia il cluster al fill.

`auto` risponde con la politica predefinita, che non richiede alcun modello:

- anchor, compact e refine: accettare;
- stage: accettare quando il cluster non ha violazioni HARD; altrimenti dividere un blocco o un cluster di tre o più
  componenti, e saltare gli altri;
- floor: scegliere la prima posizione che non aggiunge violazioni HARD; se non ce n'è, riprovare una volta spingendo da
  parte i componenti già piazzati, poi dividere un blocco o saltare una foglia;
- fill: accettare, oppure riprovare una volta allentando leggermente i cluster già piazzati quando aggiunge violazioni HARD;
  quando una regione non ha spazio per i suoi componenti, attendere te;
- lo stage di una foglia o un floor interrotto dal suo budget di lavoro o dall'arresto di sicurezza viene riprovato; dopo
  tre risposte fallite su un cluster, la politica può solo dividere o saltare.

L'ordine in cui i passi floor prendono i cluster è per impostazione predefinita quello del piano (`place.floor_order: plan`). Con `place.floor_order: connected` (parametro del piano, facoltativo), dopo i cluster con un seed fissato o un componente grande viene quello che condivide più pin con ciò che è già piazzato; di solito accorcia i net tra i gruppi (la regola HPWL). Il valore predefinito non cambia e il parametro entra nell'hash del piano solo quando è impostato.

`auto` si ferma quando il piano è finito, dopo il numero di passi che hai indicato, oppure quando un passo attende te
(`stopped: needs_person`) o quando il rame trattiene ogni componente (`stopped: copper`).

## Regioni

Una regione nel piano (un angolo, un'estremità di un bordo, una fascia lungo un bordo o un poligono qualsiasi) contiene il
gruppo che la nomina e ogni gruppo sotto di esso ([pianificazione](planning.md#4-give-groups-a-region) mostra come
scriverne una). L'esecuzione tiene il courtyard di ogni componente dentro la sua regione in ogni passo; per un connettore
che sporge di proposito dal bordo della scheda viene controllata solo la parte che sta dentro il bounding box della scheda.
Quando una regione è troppo piccola per ciò che contiene, il passo lo dice e il fill attende te invece di piazzare un
componente fuori. Il riepilogo elenca i componenti che stanno fuori dalle loro regioni.

## Spazio per le piste tra i componenti

I passi non stipano i componenti courtyard contro courtyard: tra courtyard vicini puntano alla larghezza di una
pista più il suo isolamento, così una pista passa tra le piazzole di due componenti invece di cambiare layer. I due valori
vengono dalla classe di net Default del progetto KiCad accanto alla scheda; senza progetto lo spazio è di 0,4 mm. È una preferenza, non un limite: dove un condensatore di
disaccoppiamento deve stare vicino al suo pin, o la scheda è piena, i componenti finiscono più vicini. Il valore è il
parametro di piano `place.part_gap_mm` (0 stipa quanto consentono le regole HARD). Se il tuo intento imposta un `gap_mm`
per la regola DFA-SPACE, si usa quello. Il [placer](placer.md) mantiene lo stesso spazio
sulla scheda assemblata e quindi non richiude il posto. I report di lint non cambiano: DFA-SPACE di per sé continua a non chiedere
alcuno spazio aggiuntivo per impostazione predefinita.

## Stessi input, stessa scheda

Ogni passo ha un *budget di lavoro*: il massimo di piazzamenti candidati che la sua ricerca può provare (scalato in base
al numero di componenti per il fill e il refine). Una ricerca termina quando ha finito o quando il suo budget è esaurito,
non quando scade un tempo (salvo l'arresto di sicurezza qui sotto). La stessa scheda, lo stesso piano e lo stesso seed
danno quindi la stessa scheda su qualsiasi macchina e con qualsiasi carico; una macchina più veloce ci arriva solo prima. I
budget sono parametri del piano:

| Parametro | Predefinito | Significato |
| --- | --- | --- |
| `split.stage_budget` | 200000 | candidati che ogni esecuzione del placer di uno stage può provare |
| `place.settle_budget` | 50000 | candidati che ogni assestamento di un candidato di floor può provare |
| `work.compact_budget` | 20000 | candidati che il passo compact può provare; 0 disattiva il passo |
| `work.fill_budget` | 400000 | candidati che il fill può provare, come minimo |
| `work.refine_budget` | 1000000 | candidati che ogni esecuzione del placer del refine può provare, come minimo |
| `work.part_budget` | 4000 | i budget di fill e refine crescono fino a questo numero di candidati per componente trattato |
| `split.stage_time_cap_s` | 3600 | arresto di sicurezza a tempo effettivo (wall-clock) di un passo stage o floor, in secondi |

Dietro ogni passo c'è un *arresto di sicurezza* a tempo effettivo (wall-clock) che ferma soltanto una ricerca andata fuori strada:
`split.stage_time_cap_s` per un passo stage o floor, un'ora fissa per ogni esecuzione del placer di fill e refine. Quando
scatta, il passo applica comunque il miglior risultato trovato, ma quel risultato dipende dalla velocità e dal carico della
macchina, quindi non è riproducibile. Non avviene mai in silenzio: la scheda dice *stopped by time (not reproducible)* e ha
`time_capped: true`, la voce del registro del passo è contrassegnata, `get_assembly view=summary` conta tali passi sotto
`time_capped`, e `auto` li elenca sotto `time_capped`. Riprova il passo; se un passo stage o floor continua a toccare
l'arresto di sicurezza, alza `split.stage_time_cap_s`. Per un passo così anche l'id della card dipende dal risultato: se
il passo viene preparato di nuovo (per esempio dopo che annulli una modifica), la ricerca può finire in modo diverso e la card riceve un nuovo id, quindi la chat la mostra come una card nuova e rifiuta una risposta alla vecchia.

Un file di piano scritto prima dei budget di lavoro contiene `split.stage_time_cap_s: 30`, che allora era l'arresto normale
dello stage: il vecchio valore predefinito, scritto in ogni piano, non una scelta. Un piano con esattamente 30 e senza
gruppo `work` viene quindi letto come l'arresto di sicurezza da 3600 s, e `get_assembly view=summary` lo dice sotto `notes`
(*old 30 s stage limit read as the 3600 s safety stop*). Il file del piano non viene riscritto: mantiene i suoi byte e il
suo hash del piano. Per tenere di proposito un arresto a 30 s, scrivi anche il gruppo `work` (pure con i valori
predefiniti, `{"op": "params", "params": {"work": {}}}`; il piano lo conserva allora) oppure un altro valore, come 31.

## Rispondere ai passi: la chat, la finestra e tu

Oltre a Claude Code, esistono altri due modi per eseguire i passi:

- Il ruolo **Assembler** della [chat IA](ai-chat.md#assembler) lascia che un piccolo modello locale risponda a una scheda
  alla volta scegliendo un numero da un breve menu.
- Il tab **Assembly** della finestra mostra il piano, la card corrente e le relative risposte, disegna i cluster
  sull'immagine della scheda o in KiCad, e lascia che sia copperlint a decidere un certo numero di passi.

Un passo attende una persona quando un modello ha fallito su di esso due volte, oppure quando una regione non ha spazio per
i componenti che contiene. Né un modello né la politica predefinita possono rispondere. La chat e il tab Assembly lo
mostrano con un pulsante per risposta, con la scelta di copperlint evidenziata; *Let copperlint decide the rest* invia
quella scelta come tua risposta e lascia proseguire la politica fino al passo successivo che ha bisogno di te. Solo una
persona che ha fatto l'accesso alla finestra di copperlint può inviare una risposta del genere, mai un client MCP né il
modello della chat.

Ogni risposta indica la card su cui è stata data (`card_id`). L'ID della card cambia quando cambiano la scheda PCB, il piano o i componenti trattenuti, quindi una risposta a una card non più attuale viene rifiutata e viene mostrata al suo posto quella corrente. La [chat IA](ai-chat.md#a-step-that-waits-for-you) ne dà i dettagli e spiega da che cosa questo
protegge e da che cosa no.

## Da riga di comando

```bash
copperlint assemble BOARD.kicad_pcb --out build/assembled
```

Il comando lavora offline su una copia separata. Non scrive mai la scheda di origine e rifiuta una cartella di output che
sia la cartella della scheda stessa. Crea un piano con il proposer quando non ce n'è (o con `--propose`), esegue la
politica predefinita e scrive nella cartella di output:

- la copia piazzata della scheda;
- il piano, `copperlint/assembly.yaml`;
- un breve report, `assembly-report.md` e `assembly-report.json`: passi, cluster saltati, violazioni HARD prima e dopo, e
  tempo. `time_capped` è true quando `--time-cap` ha fermato l'esecuzione o l'arresto di sicurezza di un passo l'ha
  interrotta (`steps.time_capped` conta quei passi); il risultato non è allora riproducibile.

| Opzione | Significato |
| --- | --- |
| `--plan PATH` | usa questo piano (predefinito: `copperlint/assembly.yaml` accanto alla scheda, se c'è) |
| `--propose` | ignora qualsiasi file di piano e crea una nuova proposta |
| `--policy default` | la politica dei passi (finora l'unica) |
| `--max-steps N` | si ferma dopo N passi |
| `--seed N` | seed del piano; lo stesso seed dà lo stesso risultato |
| `--time-cap S` | smette di avviare nuovi passi dopo S secondi (il risultato non è allora riproducibile) |
| `--intent PATH`, `--fab NAME` | design intent e profilo del fornitore, come per `copperlint place` |
| `--candidates N` | assembla la scheda in N modi (da 1 a 8), sbroglia ciascuno e tiene quello che si sbroglia meglio (vedi sotto) |
| `--candidates-lns` | sbroglia i candidati con la ricerca a grande vicinato, come `copperlint route --lns` |
| `--overwrite-copy` | sostituisce una copia di output esistente |

Il codice di uscita è 0 quando nessuna violazione HARD riguarda un componente mobile, 1 quando ne è presente almeno una, e 2 per un
errore di utilizzo o di input.

### Più candidati

```bash
copperlint assemble BOARD.kicad_pcb --out build/assembled --candidates 4
```

Il primo candidato è l'assemblaggio così come viene eseguito senza l'opzione. Per ciascuno degli altri, copperlint prende i
blocchi finiti del primo, li dispone di nuovo sulla scheda per avere collegamenti corti (un piccolo floorplan, ogni volta con
un seme diverso) e assembla di nuovo cercando prima ogni blocco vicino al suo posto in quel floorplan. Un blocco con un
componente bloccato o ancorato, o con una regione, resta dov'è; un blocco che non trova un sito pulito vicino al suo posto
viene piazzato come al solito.

Ogni candidato viene poi sbrogliato. Viene tenuto il primo in quest'ordine: esecuzione finita, meno violazioni HARD, meno
connessioni aperte, costo SOFT più basso della copia sbrogliata. L'assemblaggio ordinario è uno dei candidati, quindi con le
stesse opzioni di sbroglio la scheda tenuta non lascia mai aperte più connessioni di quello, a meno che elimini una violazione
HARD. Il rapporto li elenca tutti, e `candidates/0`, `candidates/1`, ... nella cartella di output contengono la copia piazzata
e la copia sbrogliata di ciascuno.

Richiede più volte il tempo di un assemblaggio, perché ogni candidato viene assemblato e sbrogliato; fino a quattro sono
eseguiti insieme. Giudica con `--candidates-lns` se poi userai `--lns`: l'ordine può cambiare.

## Nel flusso e nella finestra

La fase *assemble* del [flusso](flow.md) sta tra l'approvazione del design intent e il primo piazzamento. È facoltativa
sulle schede con meno di 80 componenti mobili e *todo* da 80 in su, finché ogni cluster non è piazzato o saltato. Quando
molti componenti cambiano in KiCad insieme (per esempio dopo *Update PCB from Schematic*), la finestra mostra un banner e
copperlint non li sposta finché non scegli: tenerli dove sono, oppure lasciarli mobili.
