---
translates: 2ce44098d746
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
| `--refill`, `--no-refill` | riempi di nuovo le zone della copia con `kicad-cli` (predefinito: attivo quando viene trovato) |
| `--verify-drc` | confronta il DRC di input e copia |
| `--lint` | analizza prima e dopo il routing |
| `--pitch MM` | passo della griglia, almeno 0.05 (predefinito: dalle regole) |
| `--budget N` | limite alle espansioni di ricerca (predefinito: nessuno) |
| `--seed N` | registrato solo nel risultato; non cambia il routing |
| `--fab NAME`, `--intent PATH` | profilo del produttore e intent di progetto |
| `--result PATH` | file dei risultati |
| `--overwrite-copy` | sostituisce una copia di output esistente |
