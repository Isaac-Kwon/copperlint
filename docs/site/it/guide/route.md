---
translates: 900b4d1e9b1f
---

# Routing di una copia

`copperlint route` esegue il routing di una scheda con piste, via e pour di massa. Funziona offline: legge la scheda e scrive
una copia separata. Non esiste un comando che applichi il routing a una scheda aperta in KiCad.

```bash
copperlint route BOARD.kicad_pcb -o build/routed.kicad_pcb --lint --verify-drc
```

Le piste, i via e le zone già presenti restano; il router aggiunge soltanto elementi. Il riempimento di una zona che funge da piano interno viene ricalcolato quando la copia viene riempita di nuovo. Le zone di pour di un'esecuzione precedente di copperlint vengono riutilizzate, non aggiunte due volte. La stessa scheda, le stesse
opzioni e lo stesso intent danno gli stessi elementi con gli stessi id.

## Che cosa scrive

| File | Contenuto |
| --- | --- |
| la copia (`-o`) | la scheda con le nuove zone, piste e via |
| `<copy>.route.json` | il risultato, nella forma [`copperlint/route@0`](../schemas/route.schema.json); `--result` indica un altro file |
| `<copy stem>.kicad_dru` | regole di progetto per i pad che si collegano al loro pour in modo diverso dall'impostazione della zona; scritto solo se serve |

Il comando rifiuta di scrivere sulla scheda di input, di sostituire una copia esistente senza `--overwrite-copy`, oppure di dare
alla copia un nome che condividerebbe il `.kicad_dru` dell'input. Il file dei risultati non può essere un file del progetto
della scheda di input. Il `.kicad_dru` e il file di progetto dell'input non vengono copiati accanto alla copia.

## Quali net, e come

Vengono instradati solo i net con almeno due pad. L'ambito è, in quest'ordine:

1. `--nets`, un elenco di nomi di net oppure `all`;
2. altrimenti i net indicati dalle voci `routing` approvate dell'[intent di progetto](intent.md);
3. altrimenti, se non esiste una voce del genere, tutti i net.

Un net è collegato con **piste** oppure è **pour**. I net di massa sono in pour, e `--pour` ne indica altri. Su una scheda con quattro o più strati di rame il router cerca prima i piani interni: una voce `routing.planes` approvata, le grandi zone di strato interno della scheda stessa, oppure lo stack predefinito segnale/massa/alimentazione/segnale. I net di massa e di alimentazione con un piano usano quel piano, ogni pad riceve un via di fanout, e il file dei risultati li elenca sotto `planes`. Dove un net di massa non ha un piano, viene instradato con piste, a meno che `--pour` o `--pour-layers` lo indichi. Una voce di routing
può impostare il metodo di un net (`trace`, `pour` o `auto`). Con `auto`, anche un net di alimentazione va in pour su una
scheda con quattro o più strati di rame, quando la voce gli assegna degli strati. Uno strato di rame ospita il pour di un solo
net; un net che non trova uno strato libero per il pour viene instradato con piste, e una nota lo dice. Lo strato di pour
predefinito è l'ultimo strato di rame; `--pour-layers` o il campo `layers` della voce ne scelgono altri.

Le piste seguono angoli di 0 e 90 gradi e diagonali, su una griglia ricavata dalle regole. La loro larghezza è quella della
classe di net, oppure il `width_mm` della voce di routing, e viene allargata quando l'intent assegna alla classe di net una
corrente massima (IPC-2221). I via hanno la dimensione della classe di net, entro il foro minimo e l'anello anulare del profilo
del produttore. Le coppie differenziali non sono instradate come coppie, e le lunghezze non vengono uguagliate.

## Collegamenti dei pad

Ogni pad di un net in pour, su uno strato di pour, riceve un termal relief. Un pad esposto è collegato pieno. Una voce di
routing può chiedere un altro collegamento per un net (`thermal` o `solid`) o per un singolo pad (`thermal`, `solid` o `none`),
con una larghezza dei raggi se serve. Un pad senza rame su uno strato di pour viene collegato con una pista e scende sul piano
tramite un via. Un collegamento pieno indicato da una voce viene usato solo se la voce è approvata.

Per i componenti piccoli a due pad il router prevede il rame in entrambi i pad. Dove i due lati differiscono troppo, allarga la
pista sottile al pad oppure restringe i raggi di quel componente, per ridurre il rischio di tombstoning. Il file dei risultati e
il riepilogo stampato elencano che cosa è stato fatto.

## Voci di routing nell'intent di progetto

```yaml
routing:
  - id: main
    status: approved
    rationale: Ground on the bottom layer, supply tracks wider.
    scope: {nets: all, exclude_nets: [NC_TEST]}
    layers: [F.Cu, B.Cu]          # track layers
    nets:
      - {net: GND, method: pour}
      - {net: VIN, width_mm: 0.6, critical: true}
    joins:
      - {pad: J1.4, join: solid, reason: carries the return current}
    params: {grid_pitch_mm: 0.1}
```

I net critici, e le classi di net di clock e critiche, vengono instradati prima degli altri. `params` accetta anche `via_cost`,
`iterations` e `budget`. Due voci approvate che assegnano a un net un metodo diverso o strati diversi sono un errore.
`--include-proposed` usa anche le voci proposte, ma da quelle non crea mai un collegamento pieno. Lo [schema dell'intent](../schemas/intent.schema.json)
elenca tutti i campi.

## Zone di partizione

Con `partitions` approvate nell'intent di progetto, il router può tenere ogni net fuori dalle partizioni che gli sono
estranee, lette come le legge il lint: la regione che misura `PART-AD`, e i corpi dei convertitori, dei riferimenti e
dei componenti analogici di confine che `AN-DIG-UNDER` protegge.

- `--zones wall` chiude queste celle ai net estranei. Quando una connessione non ha altro percorso, o la sua ricerca
  esaurisce il limite per ricerca, viene instradata ancora una volta attraverso il muro: una connessione murata senza via
  d'uscita viene quindi instradata senza i suoi muri. Un budget di unità esaurito può ancora lasciarne una aperta,
  come senza zone, e raramente un via di un percorso precedente dello stesso net può bloccare il posto del via di una
  connessione successiva, come ogni termine di costo. Il risultato la conta in
  `stats.zone_relaxed` e la elenca con il suo net sotto `partition_zones.relaxed`.
- `--zones cost` aggiunge invece un prezzo a ogni passo verso una tale cella (`zone_mult` nei `params` di routing, in
  millesimi di un passo base).
- `--zones off` instrada senza zone. Senza l'opzione decide il parametro di routing `zone_mode`; il valore predefinito
  è `off`.

Quando il percorso di una connessione ha pagato un prezzo di zona (anche per le coppie che hanno un prezzo solo in modalità `wall`) o un prezzo per un vuoto nel piano di riferimento, e la regione con prezzo supera la finestra di ricerca, la connessione viene cercata ancora una volta in una finestra più ampia che contiene quelle zone e le celle del vuoto, così può aggirare una regione con prezzo quando costa meno. Il nuovo percorso è tenuto solo se è strettamente più economico.

Alcune coppie ricevono un prezzo anche in modalità `wall`, per esempio un net con un pad dentro la partizione. Il
risultato le elenca con il motivo sotto `partition_zones.cost_only`, e il riepilogo le stampa. I net in pour non
ricevono né muro né prezzo, e le zone stanno solo sugli strati delle piste. Un net il cui `max_under_mm` proprio per
un corpo protetto differisce da quello del corpo (una voce `limits` approvata) non riceve né muro né prezzo su quel
corpo, perché la zona porta una sola tolleranza; una nota nel risultato lo nomina. Una voce di routing può spegnere
con `terms` i muri e i prezzi di una regola per i net del suo ambito (per esempio `terms: {PART-CROSS: off}`): vale
per `PART-AD`, `AN-DIG-UNDER`, `PART-CROSS` e le regole del piano di riferimento `RET-PATH`, `RET-VIA` e `STACK-REF`,
e il controllo dell'intento avvisa di un interruttore per qualsiasi altra regola. Una scheda senza partizioni non costruisce
alcuna zona, quindi il suo risultato è lo stesso che con `--zones off`. Quando una scheda ha partizioni ma non viene
costruita alcuna zona (per esempio `PART-AD` è disattivata), una nota nel
risultato dice perché.

Mentre `PART-CROSS` è attiva, i net che la regola giudica sono tenuti anche fuori dalla fascia di confine all'esterno
delle finestre di attraversamento: i net che devono attraversare un confine di partizione (piste di segnale, di
alimentazione e di massa; i net colati ne restano fuori), i net che restano su una partizione con un contorno
`region_mm` disegnato o con massa divisa e, su una partizione analogica, i net di segnale di componenti fuori da ogni
partizione, che lì non hanno finestra. Su una partizione con massa divisa senza `region_mm` la fascia segue il
contorno della zona di rame, dove la regola misura. La fascia è tagliata con la geometria della regola stessa e
si apre solo dove una pista lascia la regione dentro una finestra di quella partizione. Un net con il muro e senza
connessioni sotto `partition_zones.relaxed` non fa quindi alcun attraversamento che la regola segnali fuori dalle
finestre (la ricerca vede gli assi delle piste tra i punti della griglia, non il breve collegamento dalla griglia a
un pad). Dove due partizioni condividono un contorno, un attraversamento lì conta una volta. Un net che entrambe
le partizioni giudicano può attraversare il tratto comune a una finestra dell'una o dell'altra partizione, perché la
regola lì le accetta entrambe: la sua fascia è elencata come `<id della partizione>:shared` e si apre alle finestre di
entrambe le partizioni dove i due contorni corrono lungo una stessa retta con le regioni su lati opposti. Una
partizione con più vicine di questo tipo riceve una fascia per ogni insieme di vicine che giudicano gli stessi net,
elencata come `<id della partizione>:shared:<id delle vicine uniti da +>`; ciascuna si apre solo alle finestre della
partizione stessa e a quelle di tali vicine. Un net che
solo una delle due partizioni giudica resta alle finestre di quella partizione. La ricerca conta gli attraversamenti come la regola (una breve escursione entro
`min_excursion_mm` non conta), su tutto il rame di un net insieme, e tralascia un punto che non può giudicare con
certezza (accanto a una finestra, a un angolo del contorno che una pista taglia, accanto a una breve estremità di un
percorso), quindi non ne conta mai più di quanti la regola ne segnalerebbe per lo stesso rame. La fascia stessa resta chiusa
anche dove una breve escursione non conterebbe. Gli attraversamenti nelle finestre oltre `max_crossings` non hanno
prezzo. `zone_wall_min_speed` non tocca questi net: i net che attraversano e i net propri di una partizione hanno il
muro qualunque sia la loro velocità, e solo i net estranei e i net di componenti fuori da ogni partizione ricevono un
prezzo al suo posto sotto quella soglia. Un net che attraversa e la cui finestra più vicina è lontana dal suo
percorso (il percorso attraverso di essa più di tre volte il percorso diritto tra i suoi pad dentro e fuori, e più lungo
di oltre 10 mm) riceve invece un prezzo sulla fascia, e il risultato lo indica con il motivo `far_window`. Una zona
la cui fascia non è aperta da alcuna finestra dà un prezzo ai suoi net che attraversano, con il motivo `no_window`.
Un net con il muro che il primo passaggio lascia aperto viene prima cercato ancora una volta da solo con le sue
zone. Una connessione che può attraversare solo in una finestra viene cercata verso
le finestre, e con le zone un'iterazione di negoziazione cerca di nuovo solo i net che tengono un conflitto o dalla cui
area di ricerca un altro net è uscito.

### Chi cede il passo

Dove le zone lasciano ancora due net a volere le stesse celle, `--yield` (o il parametro di routing `yield_by_speed`)
dice quale cede, secondo il rango di velocità di ogni net (quiet, slow, medium, fast):

- `analog_first` (predefinito): i net quieti non cedono mai. Sono i net analogici, di riferimento, hi-Z, di guardia,
  di massa e di alimentazione, i net tra un quarzo e il suo integrato, e ogni net che il piano segna come analogico
  (una catena di sensore, una coppia simmetrica, un pin analogico o di riferimento di un convertitore, una classe di
  net analog o sensitive), qualunque sia la loro velocità. I net digitali cedono, il più lento per primo, così un net
  veloce viene piegato il meno possibile.
- `faster`: cede per primo il net veloce; i net quieti mai.
- `slower`: cede per primo il net quieto; i net veloci mai.
- `off`: nessuno ha la precedenza.

Un net che non cede mai non viene mai scelto per cedere i suoi muri a un altro net. Se non ha alcun giro
alternativo, la ricerca allentata o il nuovo instradamento senza zone lo fanno comunque passare attraverso i suoi
muri, e le note dell'instradamento lo dicono. Altrove ha la precedenza,
senza che gli sia promesso il percorso più corto: una cella condivisa gli costa meno che agli altri, un giro di
rip-up lo instrada prima dei net falliti che possono cedere, e se resta aperto la ricerca lo prende per primo.
Quando l'altro net non ha un giro alternativo, può comunque spostarsi. I net vengono fissati nell'ordine del piano;
il parametro di routing `yield_commit_order: quiet_first` fissa per primi, nel loro gruppo, i net che non cedono
mai.

Con `--zones wall`, quando le celle sovrautilizzate smettono di diminuire, un net murato che può cedere e il cui
percorso ha occupato celle sovrautilizzate sul suo muro o accanto per più di tre iterazioni di fila viene
instradato attraverso i suoi muri (il primo nell'ordine; a parità, il più tardo
nel piano).
Quando il prezzo di una cella condivisa ha raggiunto il suo tetto, la negoziazione si ferma dopo sei iterazioni a
quel prezzo in cui le celle sovrautilizzate non sono diminuite e nessun net ha ceduto, salvo se un net murato che
può cedere ha occupato celle sovrautilizzate sul suo muro o accanto per una a tre iterazioni di fila, perché può
ancora cedere. Il passaggio dopo la negoziazione, che instrada ogni net lontano da quelli che lo precedono, risolve
le celle ancora condivise.
Un net murato rimasto con una connessione aperta viene instradato ancora una volta senza le sue zone, salvo se l'ordine di cessione è disattivato (`--yield off` o `yield_by_speed: off`; questo passo appartiene alla cessione di precedenza; la
ricerca con le sue zone, descritta sopra, gira comunque, qualunque sia `--yield`). Il
risultato elenca tali connessioni sotto `partition_zones.relaxed` con la causa `yield` o `unzoned`, e
`partition_zones.per_net` le conta per net con il rango del net, il suo fattore e il motivo di quel rango;
`params.costs` contiene il fattore di ogni rango. L'ordine agisce solo quando viene costruita una zona.

### Deviazioni che mantengono il piano di riferimento

Un net mandato intorno a una zona può perdere ciò che rendeva buono il suo vecchio percorso: il piano sotto di
esso, un via di ritorno vicino al suo cambio di layer. Con una zona costruita, `--detour-reference on`
(predefinito; anche il parametro di routing `detour_reference`) fa pagare ai net veloci e medi questo prezzo nella
ricerca, pari a ciò che il lint segnalerebbe:

- una pista sopra un vuoto o una separazione nel piano di un layer adiacente, per i net che `RET-PATH` giudica.
  Il piano è il contorno delle zone dei net di piano sul layer accanto alla pista (quelle della scheda e quelle del
  router), contato quando copre almeno `min_ref_coverage` della scheda; il confine tra due net di piano conta come
  vuoto. Come nella regola, un vuoto tra due pezzi separati del piano è una separazione e costa sempre; un vuoto
  dentro un solo pezzo costa solo da `min_void_run_mm` in su, e la lunghezza entro `escape_mm` dalle estremità e
  dai via della pista non è contata.
- un via tra due layer che hanno entrambi un riferimento e non ne condividono nessuno, lontano da un via di ritorno
  di un net di massa o di piano (`max_return_via_mm`, `min_return_vias`), per i net che `RET-VIA` giudica. I via
  passanti e i pad passanti di quei net contano come ritorni, e così i via di piano del router.
- un via verso un layer di piste senza piano di riferimento, per i net che `STACK-REF` giudica. È solo un prezzo:
  la regola segnala un costo per layer, non per net. Quando nessun layer di piste ha un piano, non viene costruito.

Peso e parametri di ogni regola si applicano come nel lint, e una regola spenta non aggiunge nulla. Nulla viene
murato: un net prende ancora il vuoto quando ogni altra strada costa di più. I net lenti e quieti, i net colati e
un net con un proprio limite per una di queste regole non ricevono quel prezzo. Il risultato elenca i net prezzati
per termine sotto `partition_zones.detour_reference`. I prezzi stimano ciò che il lint segnalerebbe: il contorno
non è il riempimento, quindi antipad, spazio intorno ai pad e piste sul layer del piano che ne tagliano il
riempimento non sono visti. Controllate il lint della copia riempita. `--detour-reference off` instrada come
prima.

## Zone e `kicad-cli`

Il router pianifica le zone di pour ma non le riempie. Quando trova `kicad-cli`, le zone della copia vengono riempite di nuovo (su una
copia temporanea di quella di copperlint), un net in pour su due o più strati riceve via di cucitura, le nuove piste e via
pendenti vengono rimossi, e le connessioni di ogni net sono contate sulla scheda riempita di nuovo.

Senza `kicad-cli`, oppure con `--no-refill`, le zone vengono scritte non riempite e i net in pour sono segnalati come
`poured_unverified`: riempi di nuovo la copia in KiCad (premi B) e controllala.

## Leggere il risultato

Il comando stampa quante connessioni ha instradato, i collegamenti dei pad, ogni net non completo e, per ogni connessione aperta,
i due pin e un motivo (per esempio `blocked: no path on the grid`, `no drop via within 2 mm` o `budget`). Leggi anche le note alla fine.

- `--lint` analizza l'input e la copia e stampa i reperti HARD e il costo SOFT per entrambi, con i conteggi di
  `ROUTE-OPEN`, `ROUTE-VIA` e `TOMBSTONE`.
- `--verify-drc` esegue il DRC di KiCad su entrambi e riporta i reperti nuovi. Richiede `kicad-cli`.

Il codice di uscita è 2 per un errore di uso o di input, 1 quando `--verify-drc` trova nuovi reperti DRC, e 0 negli altri casi.
**Un codice di uscita 0 non significa che ogni net sia instradato**: controlla il riepilogo o il file dei risultati.

Il router può chiudere una connessione anche se ciò viola una regola HARD, per esempio un percorso più lungo del limite di lunghezza. Ogni rilievo HARD chiuso così compare sotto `force_closed` nel file dei risultati, una voce per rilievo e per net instradato con il numero delle sue connessioni, e viene stampato come `FORCE-CLOSED` nel riepilogo; `counts.force_closed` e la scheda **Variants** contano queste voci. Il rapporto di lint della copia contiene il rilievo.

Il file dei risultati elenca anche, sotto `needs_sim`, i tratti accoppiati che `MS-DIG-AWAY`, `MS-CLK-ADC` e `NOISE-3W` lasciano passare perché restano entro il loro limite, ma vicini ad esso (entro `sim_margin_ratio` sotto di esso, 20 % di default), oppure, su una rete il cui record `net_signals` approvato segna la vittima come intollerante, perché raggiungono `sim_margin_ratio` (20 % di default) del limite. Un tratto accoppiato sotto questa quota non viene elencato, nemmeno su una rete sensibile. Il lint non li giudica: verificateli in una simulazione del circuito. Il riepilogo li stampa come `NEEDS SIMULATION`. L'elenco usa i parametri predefiniti delle regole (il comando route non ha `--param`): un lint con parametri modificati può quindi elencare altri tratti. È solo informativo e non cambia mai un esito né un costo.

## Opzioni

| Opzione | Significato |
| --- | --- |
| `-o`, `--out PATH` | la nuova copia della scheda (obbligatoria) |
| `--nets all\|NET[,NET...]` | net da instradare; può essere ripetuta |
| `--pour NET[,NET...]` | metti in pour anche questi net |
| `--pour-layers LAYER[,...]` | strati di pour (predefinito: l'ultimo strato di rame) |
| `--layers LAYER[,...]` | strati delle piste (predefinito: quelli delle voci di routing, altrimenti tutti gli strati di rame tranne i piani interni, a meno che lo stack-up marchi uno strato `mixed`) |
| `--include-proposed` | usa anche le voci di routing proposte |
| `--zones off\|cost\|wall` | zone di partizione (predefinito: lo `zone_mode` dell'intent, altrimenti `off`) |
| `--yield analog_first\|faster\|slower\|off` | chi cede dove le zone lasciano un conflitto (predefinito: lo `yield_by_speed` dell'intent, altrimenti `analog_first`) |
| `--detour-reference on\|off` | con le zone, i net veloci e medi pagano i costi del piano di riferimento del loro percorso (predefinito: il `detour_reference` dell'intent, altrimenti `on`) |
| `--refill`, `--no-refill` | riempi di nuovo le zone della copia con `kicad-cli` (predefinito: attivo quando viene trovato) |
| `--verify-drc` | confronta il DRC di input e copia |
| `--lint` | analizza prima e dopo il routing |
| `--pitch MM` | passo della griglia, almeno 0.05 (predefinito: dalle regole) |
| `--lns` | cerca i net aperti con una ricerca a grande vicinato e rilancia il kernel sul rame che il controllo esatto rifiuta (predefinito: spento) |
| `--units N`, `--budget N` | limite alle unità di lavoro (espansioni di ricerca), ripartito tra le fasi del router; i due nomi sono la stessa opzione (predefinito: nessuno) |
| `--seed N` | seme della ricerca a grande vicinato, quindi agisce solo con `--lns`; registrato anche nel risultato |
| `--fab NAME`, `--intent PATH` | profilo del produttore e intent di progetto |
| `--result PATH` | file dei risultati |
| `--overwrite-copy` | sostituisce una copia di output esistente |
