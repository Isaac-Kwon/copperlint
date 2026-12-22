---
translates: a149de0ae1fd
---

# Piazzare un gruppo a mano

Di norma l'[assemblaggio a stadi](assembly.md) piazza ogni gruppo: se ne occupano la chat dell'assemblatore o la politica
predefinita. Per un gruppo che volete disporre voi, come un riferimento delicato o un front end, potete indicare che lo
piazza una persona. L'esecuzione lascia allora in pace quelle parti e vi aspetta solo dove serve il vostro risultato.

## Chi piazza un gruppo

Ogni gruppo del [piano](plan-tab.md) ha un **placement** con tre valori. Un gruppo senza valore proprio eredita quello del
gruppo superiore; senza alcun valore lo piazza l'AI, come prima.

| Valore | Significato |
| --- | --- |
| AI | l'esecuzione piazza il gruppo, come sempre |
| person | voi disponete le parti e mettete il gruppo sulla scheda; con Done le parti sono bloccate (held), quindi nessun agente, politica o placer le sposta |
| person, inside | voi disponete le parti dentro il gruppo; l'esecuzione può poi spostare e ruotare il gruppo come corpo rigido quando lo adatta alla scheda, e la forma che avete fatto resta |

Il valore si imposta in tre punti, tutti modifiche del piano (un piano rivisto perde la revisione, come con ogni modifica):

- la colonna **Placement** dell'albero nelle schede Assembly, Plan e Hand placement;
- l'**interruttore dell'intera esecuzione** nella scheda Assembly: *AI places all* (predefinito), *I place all* oppure
  *Per group*, che lascia ogni gruppo al valore della sua colonna;
- **Take over** nella vista di un gruppo AI: lo porta a *person* e lo apre. Il risultato dell'AI è il punto di partenza.

Potete impostare qualsiasi valore. Un agente può proporre il passaggio da AI a person solo come proposta nell'elenco di
revisione del piano e non vi toglie mai un gruppo.

## Dove si trova l'editor

L'editor è un pannello accanto all'albero del piano e mostra un gruppo alla volta. Si vede in due modi:

- **Scheda Hand placement**: lo stesso albero con il pannello sempre attivo. I gruppi da piazzare a mano vengono per primi
  e l'albero non ha modifiche di raggruppamento (restano nella scheda Plan). La scheda mostra un conteggio e dice quale
  gruppo l'esecuzione sta aspettando.
- **Scheda Plan**: spuntate **Placement** nella barra degli strumenti per attivare il pannello accanto all'albero. Il
  pool delle parti a destra passa dietro un interruttore, così potete tornarci. La scelta è ricordata dalla finestra.

Servono una sessione di scheda, live da KiCad oppure offline. Offline, tutto ciò che applicate va nella copia di sessione
della scheda, mai nel vostro file.

L'albero ha colonne in più: **Placement**, **Placed** (piazzate sul totale), **HARD** (rilievi nel gruppo) e **Hand**
(to do, in progress, done). Cliccate una riga di gruppo, o premete Invio, per aprirlo. Cliccando una riga di parte la
selezionate nel pannello. Si può aprire qualsiasi gruppo, anche uno AI, ma resta di sola lettura finché non lo rilevate.

## La vista del gruppo

L'immagine inquadra la regione del gruppo. Le sue parti sono a colori pieni, tutte le altre sono attenuate e di sola
lettura. Si vedono contorno, keepout, lo slot del gruppo e i riquadri sbiaditi degli altri gruppi. Linee sottili uniscono
i pad di una rete dentro il gruppo e una freccia per rete esce verso il pad più vicino fuori dal gruppo, con il nome di
quella parte. Le reti di alimentazione e massa sono un segno sul pad, non linee. I rilievi che toccano le parti del
gruppo sono disegnati come nel resto della finestra. Le parti non ancora sulla scheda aspettano nel **cestino delle
parti** sotto l'immagine; trascinatele sull'immagine.

Il pannello laterale mostra il punteggio del gruppo (HARD e SOFT, per regola), come è cambiato da quando l'avete aperto, i
rilievi (un clic li evidenzia), la parte scelta (riferimento, valore, rotazione, lato, reti, held, locked) e la nota e gli
avvisi del controllo del piano. Si mostrano solo grandezze del lint.

## Modifica, bozza e Apply

- Trascinate per spostare; la griglia si imposta nella barra (Alt disattiva l'aggancio).
- R e Maiusc+R ruotano le parti scelte di 90 gradi, il campo Rotation accetta qualsiasi angolo.
- I tasti freccia spostano di un passo di griglia, con Maiusc di dieci.
- Selezione a riquadro o Maiusc+clic per aggiungere parti; allineamento a sinistra, destra, in alto, in basso o ai centri,
  distribuzione uniforme e gli strumenti Row e Column.
- Il ribaltamento di una parte sull'altro lato si fa in KiCad; la finestra lo spiega quando premete F.

Le modifiche sono tenute come **bozza**. L'immagine mostra subito la bozza, e un'anteprima discreta dopo ogni gesto
mostra nuovo punteggio e rilievi senza toccare la scheda. La barra della bozza conta le modifiche ("N changes not
applied") e ha **Preview**, **Apply**, **Undo**, **Redo** e **Discard** (Ctrl+Invio applica).

**Apply** invia l'intera bozza come un'unica modifica: una voce di annullamento in KiCad se live, una scrittura nella
copia se offline. Vale la regola di ogni modifica della scheda: se i rilievi HARD aumentassero, non si applica nulla e la
barra dice quali sono aumentati. Poiché la bozza si applica per intero, le parti che si incrociano per strada non contano.

Altre tre protezioni: si muovono solo le parti del gruppo aperto; una parte bloccata in KiCad non si muove mai; e se nel
frattempo la scheda è cambiata (una modifica in KiCad, un passo dell'esecuzione), Apply è rifiutato perché lo stato è
vecchio. La finestra rilegge la scheda e riofferisce la bozza come posizioni sulla nuova scheda, elencando le modifiche le
cui parti si sono spostate. Le parti spostate diventano held, come quando le spostate in KiCad. Con una bozza in attesa,
aprire un altro gruppo o lasciare la scheda chiede se applicare, scartare o restare.

<a id="where-can-it-go"></a>

## Where can it go?

Nella vista del gruppo scegli esattamente una parte e premi **Where can it go?**. La griglia attorno alla parte viene
colorata in base a come cambierebbe il punteggio del lint se la parte stesse lì. È di sola lettura: nulla si muove e la
mappa non è una scelta. Un clic su una cella porta la parte lì nella bozza, e Apply la controlla come sempre.

- I colori freddi (blu) sono meglio della posizione attuale, quelli caldi (arancio) peggio. Una cella senza riempimento
  significa nessuna variazione. La legenda mostra la scala e la variazione SOFT agli estremi.
- Le celle **verified** (piene, con bordo) sono valutate con il lint completo. Le celle **predicted** (tenui) sono stime
  rapide. Il tooltip dice quale delle due è e la variazione di HARD e SOFT.
- Una cella **tratteggiata** farebbe salire HARD, quindi Hand la rifiuterebbe. Un piccolo segno di spunta indica che
  HARD scenderebbe.
- **Copper not re-priced** elenca le regole che leggono le piste. Il rame non si muove con la parte, quindi la mappa
  lascia fuori quelle regole invece di tirare a indovinare.
- Se la scheda o la bozza cambiano, la mappa sbiadisce e lo dice. **Refresh** la rifà; non si riesegue mai da sola.

## L'aiuto di copperlint

Entrambi i pulsanti agiscono solo su richiesta, senza chiamare l'AI, e mettono il risultato nella bozza, non sulla scheda.

- **Suggest** esegue il placer solo su questo gruppo e mostra il risultato come contorni fantasma con la differenza di
  punteggio. Usatelo per intero o cliccate i fantasmi uno a uno.
- **Tidy** elimina le sovrapposizioni tra le parti del gruppo con gli spostamenti più piccoli.
- **Stage beside the board** dispone le parti del gruppo accanto al contorno come punto di partenza.

Lasciano stare le parti bloccate e anche le vostre parti held, salvo che spuntiate **May move my held parts**.

## Modificare invece in KiCad

**Edit in KiCad** seleziona i footprint del gruppo in KiCad e ci zooma. Il pannello continua a mostrare il gruppo e si
ridisegna a ogni lettura, così vedete il punteggio mentre spostate le parti là. Gli spostamenti in KiCad sono vostri e non
sono controllati dalla regola HARD; le parti diventano held. **Show the slot in KiCad** disegna a richiesta lo slot del
gruppo sul livello di overlay.

## Done

Premete **Done** quando il gruppo è finito. Servono tutte le parti sulla scheda (per *person, inside* dentro l'area del
gruppo) e nessun rilievo HARD nel gruppo. Con rilievi HARD potete scegliere **Done anyway**: i rilievi restano nel
rapporto e all'esecuzione si dice che il gruppo è finito con essi. È una vostra decisione, come in KiCad. Una bozza va
prima applicata o scartata. Done scrive solo il piano, mai la scheda: il gruppo è segnato placed (o staged, per *person,
inside*, finché l'esecuzione non lo adatta alla scheda) e come fatto da voi, e le parti sono held. **Reopen** annulla.

**Let the AI place this group** restituisce il gruppo all'AI dopo una conferma. I vostri blocchi sulle sue parti restano;
rilasciateli nella scheda Controls se l'AI deve spostarle.

## Cosa fa l'esecuzione

L'esecuzione prosegue con i gruppi che non dipendono da un gruppo a mano e aspetta solo quando il passo successivo ne ha
bisogno: il passo di posa del genitore, o quando non resta altro. Il passo di un gruppo a mano richiede voi; la chat
dell'assemblatore e la politica non possono rispondere e anche saltarlo è rifiutato. Contano solo le risposte della
finestra. Durante l'attesa la scheda Hand placement e un messaggio nominano i gruppi ancora aperti. Gli agenti non possono
spostare le parti di un gruppo a mano aperto.
