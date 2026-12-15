---
translates: 8d45f34bf622
---

# La scheda Plan

La scheda Plan della finestra di copperlint mostra il piano dell'[assemblaggio a stadi](assembly.md) come albero di
gruppi e componenti e permette di modificarlo. Il piano è il file `copperlint/assembly.yaml`; modificarlo non sposta nulla
sulla scheda. La scheda richiede una sessione su una scheda, live da KiCad oppure offline. Con un solo report è vuota. Si
apre con la cifra 9.

## Avviare un piano

Se non c'è un piano, scegli come cominciare. Il piano viene scritto subito.

- **Start empty**: nessun gruppo.
- **One group per schematic sheet**: i gruppi si annidano come i fogli. Con *Let copperlint form small groups inside each
  sheet* (attivo per impostazione predefinita) i condensatori di disaccoppiamento, i componenti del regolatore e simili
  vengono raccolti sotto il loro IC.
- **Start from the automatic proposal**: la bozza che copperlint ricava dalla netlist e dall'intento di progetto.
- **Ask the AI planner** apre la [chat AI](ai-chat.md), dove il ruolo di pianificatore può proporre i gruppi.

## Leggere l'albero

A sinistra c'è il piano. Una riga di gruppo mostra chi l'ha creato (pianificatore AI, proposer, persona o riempimento), id,
etichetta, tipo, dominio e regione (una regione ereditata è attenuata), il numero dei suoi componenti e il totale, lo stato
(todo, staged, placed o skipped) e gli avvisi del controllo del piano, come *big group*, *single part*, *nested deep* o
*parts that fit another group*. Gli avvisi sono consigli e non bloccano nulla.

Una riga di componente mostra riferimento, valore, footprint, foglio e il motivo per cui il componente sta nel suo gruppo,
più i contrassegni *seed* (il componente attorno a cui è costruito un gruppo), *held*, *locked* e *left out on purpose*.

A destra, **Not in any group** elenca gli altri componenti, raggruppati per foglio, tipo, valore o package. Ogni lato ha il
proprio filtro. *Collapse to groups* nasconde i componenti, *Expand to parts* li mostra, e la riga sopra l'albero conta
gruppi e componenti.

## Scegliere i componenti

Fai clic su una riga per sceglierla, Ctrl+clic per aggiungerne o toglierne una, Maiusc+clic per un intervallo. Una scelta
semplice da un lato cancella quelle dell'altro. **Clear** toglie le scelte. La riga sopra l'albero dice da dove vengono le
scelte: *Picked here*, oppure *Selected in KiCad* con l'ora in cui sono state prese. Con una scheda live, doppio clic o
Invio su una riga seleziona in KiCad il componente, o tutti i componenti del gruppo, e ci zooma; vedi la sezione «Lo
schema di KiCad» in fondo.

## Modificare

| Azione | Tasto | Che cosa fa |
| --- | --- | --- |
| New group | `n` | crea un gruppo con i componenti e i gruppi scelti, con etichetta, id, tipo, dominio e gruppo padre; senza id ne ricava uno dall'etichetta o dal primo componente |
| Move to... | `m` | sposta le scelte in un gruppo; senza gruppo di destinazione i componenti vanno nel pool e i gruppi al livello superiore |
| Edit | F2 | etichetta, tipo, dominio, regione, margine e nota di un gruppo |
| Merge into... | | unisce un gruppo a un altro che non gli sta sotto |
| Dissolve | Canc su un gruppo | elimina un gruppo; i suoi componenti vanno al gruppo sopra o al pool (chiede conferma) |
| Up, Down | Alt+Su, Alt+Giù | sposta un gruppo tra i suoi vicini; l'ordine è l'ordine di assemblaggio |
| To the pool | Canc su un componente | toglie i componenti dal loro gruppo |
| Leave out on purpose | | registra che i componenti non appartengono a nessun gruppo, con un motivo facoltativo |
| Remove the mark | | annulla quanto sopra |

Si può anche trascinare: righe su un gruppo, gruppi su *Drop groups here for the top level* e componenti sul lato destro
per toglierli. Un gruppo da cui escono l'ultimo componente e l'ultimo gruppo figlio viene rimosso.

In un albero le frecce, Home e Fine si spostano, Destra e Sinistra aprono e chiudono un gruppo, `*` apre tutti i gruppi
accanto a quello corrente, Spazio sceglie, Ctrl+A sceglie ogni componente visibile ed Esc cancella le scelte.

## Bozza e Save

Le modifiche sono tenute prima come **bozza** nella finestra. L'albero mostra il piano come lo scriverebbe *Save*, ogni
passo viene controllato senza scrivere, e un passo che darebbe un piano non valido è rifiutato con il motivo. La barra della
bozza conta le modifiche non salvate e un punto segna la scheda.

- **Save** (Ctrl+S) scrive la bozza. **Undo** (Ctrl+Z), **Redo** (Ctrl+Y o Ctrl+Maiusc+Z) e **Discard** agiscono solo sulla
  bozza; le modifiche già salvate non si annullano da qui.
- Una bozza contiene fino a 200 operazioni di modifica (un'azione può comprenderne diverse). Da 180 in poi la barra chiede
  di salvare.
- La bozza sopravvive al ricaricamento della pagina. Quando cambi scheda ti viene chiesto se tenerla o scartarla.
- Se il piano era stato revisionato e le tue modifiche lo cambiano, la barra avverte che salvando si perde la revisione.
- Se il piano memorizzato cambia mentre modifichi (l'ha scritto un pianificatore o un'altra finestra), la bozza viene
  applicata al nuovo piano. Ti viene chiesto se tenere o scartare i passi che non si applicano più o che riguardano un
  gruppo cambiato. Un passo che non si applica blocca *Save* finché non lo risolvi o lo annulli. Se il cambiamento emerge
  solo a *Save*, non viene salvato nulla: controlla la bozza e salva di nuovo.

Un gruppo che crei o modifichi è contrassegnato come tuo. La modifica del piano da parte di un agente non può cambiarlo né
rimuoverlo, a meno che l'agente dichiari che lo hai chiesto tu.

## Sostituire il piano

**Replace the plan...** ricomincia da capo (vuoto, per foglio o dalla proposta). Le modifiche non salvate vanno prima
salvate o scartate. *Keep the groups people made or edited* è attivo per impostazione predefinita. La finestra di dialogo
mostra quanti gruppi verrebbero aggiunti, rimossi e cambiati prima che venga scritto qualcosa, e il pulsante chiede
conferma ancora una volta.

## Lo schema di KiCad

La finestra non legge e non scrive mai lo schema. Lo collega attraverso il cross-probing di KiCad: un componente scelto
nell'editor di schemi viene selezionato sulla scheda, e la finestra legge quella selezione della scheda; un componente
selezionato sulla scheda viene mostrato da KiCad nell'editor di schemi. Il collegamento funziona quindi solo quando la
scheda è aperta live da KiCad, e i pulsanti qui sotto compaiono solo allora. Con una scheda offline o un report non ci
sono, e un doppio clic dice che per selezionare serve una scheda live.

Perché il cross-probing funzioni, apri lo schema e la scheda dal gestore di progetti di KiCad, non come programmi separati,
e tieni attive le preferenze di cross-probing di KiCad. Un editor di schemi e un editor di schede avviati da soli non
comunicano tra loro, e copperlint non può cambiarlo. Un suggerimento sopra l'albero lo ricorda finché non lo chiudi, e
compare sempre quando non si rileva uno schema aperto. L'unica domanda che copperlint rivolge a KiCad sullo schema è se ce
n'è uno aperto.

- **Take the KiCad selection** sceglie nella finestra i componenti selezionati ora in KiCad, apre i gruppi che li
  contengono e svuota entrambi i filtri. Se nessuno dei componenti selezionati è nel piano, non cambia nulla e un messaggio
  lo dice.
- **Follow the KiCad selection** fa lo stesso a ogni cambiamento della selezione di KiCad, così un clic nello schema mostra
  il componente nell'albero. La scelta vale per la sessione del browser. Una selezione fatta dalla finestra stessa viene
  riconosciuta e non rimbalza indietro. Follow non vede una deselezione: KiCad conserva la vecchia selezione della scheda
  quando fai clic nello spazio vuoto dello schema, quindi le scelte restano fino alla prossima scelta in KiCad o a *Clear*.
- **Una riga di gruppo** seleziona tutti i suoi componenti in KiCad, e l'editor di schemi li mostra. Lo schema mostra un
  foglio alla volta. Se i componenti stanno su più fogli, un piccolo menu offre tutti i componenti (sulla scheda) oppure un
  foglio con il suo numero di componenti; lo schema mostra solo i componenti del foglio scelto. Scegliendo tutti i
  componenti li si seleziona sulla scheda, ma lo schema mostra comunque un solo foglio.

Limiti: la finestra non distingue una selezione fatta nello schema da una fatta sulla scheda e dice solo *Selected in
KiCad*. Si prendono solo i componenti del piano; fili, simboli di alimentazione e testi non sono componenti. copperlint non
può impostare direttamente una selezione nell'editor di schemi né leggerne i gruppi: l'editor di schemi della versione di
KiCad provata non risponde quasi a nulla tramite l'API, quindi tutto passa dalla scheda. È stato provato con KiCad 10 su
Linux; altre versioni e Windows non sono verificati. Modificare il piano non richiede affatto KiCad.
