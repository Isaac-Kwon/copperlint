---
translates: d88e1dd555ba
---

# Varianti di piazzamento

Una sola esecuzione dà un solo piazzamento. Se vuoi scegliere, copperlint può produrre più candidati per tutta la scheda
o per un gruppo di parti (un sottocircuito), ordinarli e mostrarli affiancati. Confronti e scegli tu. Nulla si muove
finché non premi **Apply**.

I candidati e la mappa a colori sono anteprime. Sono calcolati su copie e disegnati come fantasmi sull'immagine della
scheda. Solo una persona applica un candidato, nella finestra. Un agente può avviare un insieme e leggerlo, ma non può
sceglierne uno.

## Creare un insieme

Apri la scheda **Variants**. In alto scrivi lo **Scope** (`board`, oppure l'id di un gruppo) e il numero di
**Candidates** (da 2 a 8, il massimo che chiedi; copperlint tenta fino a tre volte tante esecuzioni e scarta quelle che finiscono con gli stessi spostamenti, quindi un insieme può avere meno righe di quante ne hai chieste), poi premi **Run candidates**. La scheda non cambia mentre i candidati vengono creati. Un agente
può chiedere lo stesso con `run_placer` e l'argomento `variants`, e leggere il risultato con `get_assembly`
(`kind: variants`); l'insieme compare anche in questa scheda.

Gli stessi input danno gli stessi candidati, quindi un insieme si può rifare con lo stesso risultato.

Un insieme viene conservato in una cartella `variants` accanto al file dell'intento (accanto a `assembly.yaml`), quindi
l'insieme e la traccia di una scelta ci sono ancora dopo un riavvio del daemon. Un nuovo insieme dello stesso scope
sostituisce quello vecchio. Le copie di un instradamento completo restano in una cartella temporanea.

Per tutta la scheda, ogni candidato toglie tutti i gruppi dalla scheda e li ripiazza tutti, poi sistema le parti
sciolte. Un gruppo con parti tenute da piste non viene ripiazzato, e l'insieme lo elenca come mantenuto; le sue parti non tenute da piste possono ancora spostarsi un poco quando le parti sciolte vengono sistemate. L'insieme porta anche la
scheda com'è ora, come riferimento per il confronto; non è un candidato e non si può scegliere.

Per un gruppo dentro un altro gruppo copperlint fa una sola esecuzione: un gruppo così viene ripiazzato dove si trova, e
nessuna strategia lo cambia; l'insieme ha quindi un solo candidato, e la scheda lo dice.

Un insieme che non si può creare lo dice subito, e non viene creato alcun candidato:

- non c'è un piano di assemblaggio (proponine uno e approvalo prima);
- le piste tengono ogni parte che un'esecuzione potrebbe spostare, o una parte di ogni gruppo piazzato (togli quelle
  piste in KiCad);
- nulla sulla scheda è stato ancora piazzato da Assemble (esegui prima Assemble).

Se un insieme o un instradamento completo fallisce dopo essere partito, la scheda dice perché sopra la tabella.

## Leggere la tabella

Ogni riga è un candidato: **Rank**, **Name**, **Strategy**, HARD, SOFT, **Moved** (parti), **Open (coarse)** e, per i
candidati instradati, **Routed** (completamento), **Vias** e **Open**. Quando si crea un insieme, copperlint instrada per impostazione predefinita i due candidati migliori su una copia e li riclassifica in base al risultato. Gli altri mostrano solo il conteggio approssimativo finché non premi **Route fully (R)**. Un clic su una colonna ordina per quella. La prima riga, in corsivo, è il riferimento: la scheda com'è adesso, valutata allo stesso modo. È l'esecuzione predefinita con cui si confronta ogni candidato; non ha posizione in classifica e non si può scegliere. Sopra la tabella sono elencati i gruppi lasciati fissi (non riposizionati, con il motivo); ogni altro gruppo dell'ambito è stato variato.

L'ordine mette prima chi ha meno violazioni HARD, poi la loro entità, poi il conteggio approssimato dei collegamenti
aperti, poi SOFT. Il conteggio approssimato è una stima. Un candidato instradato su una copia viene riordinato tra gli
instradati in base al lint di quella copia. Le altre colonne, come la dispersione, servono solo alla lettura. Un
candidato che non è terminato mostra **failed**, non ha numeri (sta dopo gli altri) e sotto la sua immagine dice perché non è terminato. Uno che ha raggiunto il limite di tempo (capped) mostra un numero di rango ma sta dopo tutti quelli terminati. Non puoi scegliere né l'uno né l'altro (la finestra dice «This candidate did not finish, so it cannot be picked»), né instradarli per intero.

## Confrontarne due

Due immagini, **A** e **B**, stanno affiancate. Sono immagini fisse: non c'è zoom né spostamento. Seleziona una riga per A e premi
**Space** per mettere un'altra riga in B. **X** le scambia. Sotto ogni immagine ci sono i suoi numeri: completamento,
via e collegamenti aperti, oppure "Coarse only".

Interruttori per le immagini:

- **Ghost tracks (T)**: le piste di una copia instradata, in tratto tenue.
- **Heat tiles (C)**: dove il cablaggio sarebbe affollato.
- **Open links (N)**: i collegamenti ancora non instradati. Dopo un instradamento completo sono quelli che la copia
  instradata ha lasciato aperti; prima, ogni collegamento del candidato è disegnato come linea di collegamento (ratsnest).
- **Differences (D)**: le parti spostate rispetto alla scheda.

**Route fully (R)** instrada il candidato scelto su una copia, così la sua immagine mostra piste vere. L'instradamento è
solo un'anteprima: le piste non vengono mai applicate alla tua scheda e la copia non resta accanto ad essa. La copia è fatta dalla scheda così com'è ora nella tua sessione, quindi contano gli spostamenti e le piste non salvati. L'instradamento usa le classi di net e le regole delle via del
file di progetto KiCad accanto alla tua scheda (`.kicad_pro`), come `copperlint route`. Quando un insieme non ha potuto
instradare un candidato su una copia, la sua immagine dice perché (per esempio: KiCad era occupato).

Se il router ha chiuso una connessione benché una regola HARD sia violata, un avviso sotto l'immagine lo segnala ed
elenca le prime cinque. Il documento di routing di un candidato elenca anche, sotto `needs_sim`, i tratti accoppiati che `MS-DIG-AWAY`, `MS-CLK-ADC` e `NOISE-3W` lasciano passare senza giudicarli (le stesse voci del file dei risultati di route; le prime 50, il resto è contato in `needs_sim_more`). Verificali in una simulazione di circuito. La finestra mostra il conteggio sotto l'immagine, con le prime voci.

## Tasti

Su e Giù, oppure J e K, scelgono una riga. Da 1 a 9 saltano a una riga. Space imposta B, X scambia, T, C, N e D sono gli
interruttori sopra, R instrada, Invio mostra l'anteprima, Esc la scarta. I tasti funzionano quando il pannello ha il
focus e ogni tasto ha anche un pulsante.

## Anteprima, poi Apply

**Invio** (o il pulsante **Preview**) chiede al demone che cosa farebbe la scelta e mostra il numero di HARD prima e dopo, con un avviso se aumentasse. Un altro Invio sposta il focus su **Apply**; un tasto non applica mai da solo. Poi:

- **Apply** porta tutti gli spostamenti sulla scheda come un solo passo. In KiCad **Ctrl+Z** annulla l'intero passo.
  Funziona solo sulla scheda per cui il candidato è stato creato. Una scelta può anche segnalare «waiting for KiCad» (niente è definitivo finché KiCad non risponde) o «rolled back by the check» (non è cambiato nulla). Una scelta riuscita registra anche le nuove posizioni dei gruppi nel piano di assemblaggio.
- **Discard** scarta l'anteprima.

copperlint rifiuta la scelta, senza cambiare nulla, quando:

- farebbe salire il numero di HARD, o il controllo del commit la annullerebbe;
- una delle sue parti è bloccata, trattenuta o in un gruppo manuale, perché la scelta è tutto o niente;
- la scheda o il piano sono cambiati dopo la creazione dell'insieme (le righe diventano grigie e la scheda dice di
  rifare l'esecuzione).

Offline la scelta va nella copia separata e mai nel file della scheda.

## Vedi anche

- La [scheda Plan](plan-tab.md) e l'[assemblaggio a stadi](assembly.md), dove i gruppi vengono preparati e piazzati.
- [Piazzare un gruppo a mano](hand.md), con la mappa a colori **Where can it go?**.
- [Dove interviene una persona](human-loop.md) per le altre anteprime e la regola di Apply.
- [Daemon e MCP](daemon-mcp.md) per il lato agente.
