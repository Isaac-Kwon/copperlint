---
translates: 6b9ed9cec591
---

# Dove interviene una persona

copperlint decide molto da solo: classifica net e condensatori, sceglie i limiti, esegue il placer e lascia che gli agenti
lavorino sulla scheda. La finestra offre un punto in cui vedere ciascuna di queste decisioni e ribaltarla. Questa pagina
elenca quei punti. Ognuno scrive la tua risposta, con il tuo nome e un motivo, nel file del piano (il design intent).
Nessuno di essi scrive nel file della scheda: le modifiche alla scheda passano da KiCad come un unico passo annullabile,
oppure finiscono in una copia separata quando lavori offline.

La maggior parte delle finestre di dialogo chiede **Your name**. Il nome viene registrato insieme alla risposta, e la
finestra lo ricorda.

## Correggere un fatto

Nella scheda Flow, la prima fase (la fase delle parti) ha un pannello **What copperlint classified**. Elenca ciò che
copperlint ha letto dalla scheda, ciascuno con il motivo per cui è stato letto così: il tipo di un net, il net di piano
di un dominio di massa, se un condensatore è di disaccoppiamento, di bulk o altro, il ruolo di una parte, il suo package e
la sua altezza. Quando un'altezza non è nota, il pannello dice da dove proviene un valore noto.

**Override...** su una riga apre una finestra con il campo, il nuovo **Value**, **Why** e **Your name**; **Save
correction** lo scrive. La correzione viene applicata dopo il passaggio di copperlint e compare nel report, quindi le
regole che dipendono dal fatto (vicinanza dei disaccoppiamenti, regole di massa) usano il tuo valore. **Remove** annulla
una correzione.

## Modificare o rifiutare una proposta

Le proposte del planner o di una skill sono elencate nella revisione del piano (**Plan review and approval** negli
strumenti). Ogni riga ha:

- **Edit, then approve...**: cambi un valore (per esempio da 2.0 mm a 1.5 mm) e premi **Approve my version**. La tua
  versione diventa una voce approvata da te e la proposta viene segnata come sostituita da essa.
- **Reject...**: scegli un motivo (*It is wrong*, *Not on this board*, *Maybe later* oppure un testo tuo) e una nota
  facoltativa. Una voce rifiutata non ha effetto sulle regole, e un agente non può proporre di nuovo la stessa voce
  finché non la riapri con **Un-reject**. Le voci rifiutate hanno un filtro proprio accanto a *Proposed*, *Approved*,
  *Approved by policy* e *All*.
- **I checked this**: segna una pagina o una citazione come letta da te. Le citazioni che nessuno ha controllato sono
  elencate nella pagina di sign-off.

Non esiste ancora un pulsante per revocare una voce che una persona ha approvato. Per cambiarla o ritirarla, modificala
o rifiutala in questa revisione.

## Politica di approvazione e priorità

Nella stessa revisione, **Approval policy...** decide quali tipi di voci possono essere approvate senza di te (oppure
**Approve nothing automatically**). Le correzioni dei fatti, i casi HARD ammessi e le priorità restano sempre di tua
competenza: la politica non può approvarli. Una voce approvata dalla politica mostra il nome della politica e ha
**Revoke**, che la riporta a proposta.

**Rule priorities...** imposta P1, P2 o P3 per ogni regola, oppure disattiva una regola per questa scheda. Nel costo SOFT
P1 pesa 9, P2 pesa 3 e P3 pesa 1, e una regola disattivata non viene eseguita.

## Anteprima prima di applicare

Un'esecuzione del placer, un passo di assemblaggio e una correzione dalla lista mostrano prima un'anteprima, disegnata
come fantasmi sull'immagine della scheda con l'elenco delle parti che si sposterebbero, le loro distanze e la variazione
di punteggio. Poi:

- **Apply** applica il risultato alla scheda come un unico passo; **Ctrl+Z** in KiCad lo annulla. È disattivato se
  l'anteprima aggiungerebbe violazioni HARD.
- **Discard** scarta l'anteprima.

Se la scheda è cambiata dopo l'anteprima, non si applica nulla e bisogna rieseguire. Il dettaglio di una violazione ha
**Preview this fix** per la correzione che elenca.

## Il menu della parte

Fai clic destro su una parte nell'immagine della scheda. Il menu offre **Lock**, **Keep ... near here**, **Keep ... at this
rotation**, **Keep ... on this side** e **Keep ... next to another part...**. Un blocco (hold) è tutto o niente; queste
voci esprimono ciò che vuoi nel mezzo. Ogni scelta tranne Lock scrive subito una voce approvata con il tuo nome, e un
toast ne indica il nome. Una parte bloccata resta bloccata.

## Ammettere una violazione SOFT, consentire una HARD per specifica

Apri una violazione nella scheda Detail.

- **Waive...** (violazioni SOFT): porta il limite che la violazione misura al valore misurato, arrotondato verso l'esterno,
  così la violazione sparisce. Inserisci un motivo e il tuo nome; la voce viene approvata con il tuo nome.
- **Allow by specification...** (violazioni HARD di regole che possono essere consentite): una violazione HARD non si
  ammette con una deroga, perché una deroga direbbe soltanto "accetto questo". Una concessione dice che la specifica
  rende il caso legittimo. Scegli una **Basis**: *Fab process (cited)*, *Datasheet (cited)*, *Mechanical (a note)* o
  *Engineering judgment (a note)*. Una base con citazione richiede una **Source** e una **Quote from the source**; le
  altre richiedono una nota di almeno 12 caratteri. Scegli a che cosa si **Applies to** (questo pin, questa coppia di parti
  o questa parte), puoi aggiungere il processo che serve e un costo extra, poi premi **Check and show the entry** e
  **Confirm: allow this**. La finestra mostra il conteggio HARD prima e dopo. La violazione passa nella lista *allowed*
  del report con la sua base; non viene nascosta. Un agente può proporre una concessione ma non può approvarla, e neppure
  la politica. Le regole senza concessione (per esempio un pad troppo corto) lo dicono.

**Why this limit** nel dettaglio mostra quale livello ha fissato il limite (una voce di intento, un'impostazione della
scheda, il ruleset, il profilo di produzione o il valore predefinito della regola), il suo valore, e la voce e le
citazioni che stanno dietro.

## Commit dell'agente che aspettano te

Nella scheda Agents, **I approve agent commits (this session)** fa sì che ogni commit dell'agente aspetti come scheda
in sospeso: le parti spostate, la variazione di punteggio e la nota dell'agente. **Accept** lo mantiene; **Reject and
undo** lo annulla, con un motivo facoltativo che viene comunicato all'agente. La regola HARD resta valida anche quando
accetti.

**Agent limits** imposta, per ogni agente, i passi sulla scheda, i secondi dalla sua prima scrittura, i caratteri degli
strumenti per connessione, i passi senza HARD in discesa, i commit consecutivi senza un punteggio migliore e i rollback
consecutivi. 0 significa nessun limite. Quando un agente raggiunge un limite, la scheda indica quale, e **Resume agents**
lo sblocca.

## Voci DRC

Dopo un'esecuzione DRC, **DRC items** (nella pagina di sign-off) elenca le voci importate e quelle che l'importazione ha
scartato, per esempio il rumore di connessioni mancanti su una scheda non instradata. Puoi **Exclude** una voce con un
motivo, e **Take back** più tardi. L'esclusione è salvata accanto allo stato del flusso, non nella scheda. Se il DRC non
è stato eseguito in questa sessione, o è stato eseguito prima dell'ultima modifica, l'elenco lo dice.

## Sign-off

La fase che segue il controllo DRC apre la pagina **Sign-off**: l'hash dello stato, le violazioni HARD rimaste, le
violazioni SOFT più costose, gli elementi manuali da attestare (**Attest** con *Pass*, *Fail* o *Waived*), le deroghe, le
violazioni HARD consentite con le loro conseguenze, le citazioni che nessuno ha controllato, i valori predefiniti
euristici usati, e i file e gli elementi creati in KiCad. **Sign off this state** registra il tuo nome, l'ora e l'hash
dello stato. Il sign-off diventa obsoleto quando cambiano la scheda o l'intento.

## Perché hai spostato quella parte? (scheda Log)

Quando sposti una parte in KiCad, o applichi un posizionamento manuale, e una violazione su di essa o vicino peggiora,
compare o ritorna, la scheda **Action log** elenca lo spostamento sotto **Moves that went against a finding**. Ogni
riga ha un solo clic:

- **Rule wrong here**: per una violazione SOFT scrive una deroga come sopra. Per una violazione HARD non scrive nulla; la
  finestra apre la finestra di concessione se la regola lo consente.
- **Special case**: mantiene la parte spostata entro 5 mm da dove si trova ora.
- **Later**: registra la risposta e non cambia nulla.

Le righe sono marcate **guess**: lo spostamento e la violazione sono vicini, ma non è dimostrato che siano collegati. Una
tabella sopra di esse conta, per regola, quante volte uno spostamento è andato contro quella regola. Tutto resta su questo
computer, nei dati di sessione. Non viene inviato a nessun modello e non viene esportato.
