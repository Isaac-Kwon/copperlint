---
translates: 1da386e0fe6e
---

# Avvio rapido: usare copperlint dentro KiCad

Questa pagina segue un unico percorso, da un'installazione pulita a questo risultato: trascini un componente in KiCad e osservi cambiare il punteggio di copperlint,
poi lasci che un agente di coding sposti componenti sulla stessa scheda aperta, con la possibilità di annullare ogni passaggio.
Le altre pagine descrivono i comandi uno per uno; questa li mette in ordine. Per una scheda nuova con lo schema già
completo, [dallo schema alla scheda piazzata](flow.md) elenca le fasi e la scheda Flow della finestra mostra la
prossima.

## Cosa è live e cosa richiede un pulsante

| Cosa | Comportamento |
| --- | --- |
| Spostare, ruotare o ribaltare un componente in KiCad | **Automatico.** copperlint interroga KiCad a intervalli (KiCad non ha eventi di modifica) ed esegue di nuovo il lint quando la modifica si è assestata: circa un secondo o due su una scheda piccola, di più su una grande. Mentre trascini, KiCad rifiuta le richieste, quindi nulla si aggiorna finché non rilasci il componente. |
| Aggiungere o eliminare un componente, bloccare un componente | **Automatico**, ma rilevato solo da una rilettura completa più lenta (al massimo ogni 10 secondi). |
| Piste, via, zone, contorno della scheda, net | **Automatico**, un po' più lento degli spostamenti dei componenti: circa 3-5 secondi dopo che smetti di modificare su una scheda piccola (il controllo gira ogni 2 secondi e attende che la modifica si assesti), di più su una grande. copperlint rilegge il modello della scheda ed esegue di nuovo il lint; il punteggio è mostrato come *provvisorio* finché non termina. Controlla solo mentre la finestra di copperlint è visibile o un agente è attivo, mai mentre KiCad è occupato (un trascinamento, una finestra di dialogo), e distanzia i controlli in proporzione al loro costo (fino a 30 secondi su una scheda molto grande). |
| Modifiche ai pad, un net rinominato in un footprint | Non monitorati di per sé. Premi *Lint now* (tasto `l`); il modello della scheda viene comunque riletto in background ogni 30 secondi circa mentre la finestra è visibile o un agente è attivo. |
| Marcatori overlay in KiCad | **Disegnati su richiesta.** Dopo un passaggio dell'agente si aggiornano da soli se erano attivi. Dopo le *tue* modifiche non vengono ridisegnati: la finestra li segnala come *obsoleti* finché non premi *Refresh overlays*. Un'opzione nel tab Controls, *Redraw overlays after my edits*, li ridisegna per te (disattivata per impostazione predefinita, vedi il passo 7). |
| Selezione | **In entrambe le direzioni.** Dalla finestra a KiCad è immediata; da KiCad alla finestra viene controllata circa quattro volte al secondo mentre la finestra di copperlint è visibile. |
| File del design intent | Rilevato entro circa due secondi dal salvataggio. |
| Modifiche dell'agente | **Immediate** e annullabili: ogni passaggio è un commit di KiCad. |

copperlint legge la scheda aperta in KiCad, non il file su disco, quindi non serve salvare per vedere le segnalazioni.

## Installare dal Plugin and Content Manager di KiCad

È il percorso più breve: nessun terminale, nessun `uv`, nessun checkout. Ti servono KiCad **10.0** e una connessione a internet per la prima installazione.

1. Nel gestore di progetti di KiCad apri il **Plugin and Content Manager** (l'icona del pacchetto nella barra degli strumenti in alto), poi clicca
   **Manage...** (in alto a destra) per modificare l'elenco dei repository.
2. Aggiungi un repository: clicca **+**, incolla l'indirizzo qui sotto e premi **Save**. Poi scegli **copperlint** nel menu a discesa dei repository in
   alto nel manager.

    ```text
    https://isaac-kwon.github.io/copperlint/pcm/repository.json
    ```

3. Nella scheda **Plugins** seleziona **copperlint**, premi **Install**, poi **Apply Pending Changes**.
4. Quando KiCad chiede *"This plugin requires the KiCad API, which is currently disabled ... Would you like to enable it?"*, rispondi
   **Yes**. (Se hai risposto No, spunta manualmente *Preferences > Plugins > Enable KiCad API*, come al passo 2 più sotto.)
5. KiCad crea ora un ambiente Python privato per il plugin. Bastano pochi secondi e non viene mostrato nulla; poi il pulsante
   **copperlint: start session** compare nella barra degli strumenti in alto dell'editor PCB. Se non c'è ancora, attendi un momento e
   riapri l'editor PCB.
6. Apri la tua scheda nell'editor PCB e premi il pulsante. Una pagina copperlint si apre subito nel browser e spunta ogni passo man mano
   che viene eseguito. La prima volta scarica copperlint e `kicad-python` nell'ambiente del plugin (circa 100 MB di pacchetti Python, un
   paio di minuti) e mostra l'avanzamento di pip. Poi avvia il programma in background di copperlint e si collega a questo KiCad, e la
   stessa pagina diventa la finestra di copperlint. Le pressioni successive saltano il download.

Se hai installato da un file `.zip` (*Install from File...* nel manager), i passi sono gli stessi dal passo 3 in poi.
Per aggiornare, apri il manager e premi **Update** quando mostra una nuova versione. Se il pulsante non compare o non fa nulla
dopo un aggiornamento, clicca con il tasto destro sull'azione copperlint in *Preferences > PCB Editor > Plugins* e scegli **Recreate Plugin
Environment**. Su Linux KiCad usa il primo `python3` nel tuo `PATH` per quell'ambiente (serve il modulo `venv`); su
Windows e macOS KiCad usa il proprio Python.

Avevi installato la versione 0.1.0? Disinstallala prima dal manager, poi installa la nuova versione: l'identificativo del
pacchetto è cambiato, quindi KiCad lo considera un pacchetto diverso e non lo aggiorna sul posto. La versione 0.1.0 non è
mai stata caricata in KiCad, quindi non si perde nulla.

Usa questa installazione oppure quella per sviluppatori qui sotto, non entrambe: entrambe registrano un plugin chiamato `copperlint`.

## Percorso per sviluppatori: installare da un checkout

I passi da 1 a 3 qui sotto installano da un checkout del repository con `uv`. Se hai usato il Plugin and Content Manager, passa al passo 4.

## 1. Installare copperlint

Ti servono Python 3.11 o successivo e [uv](https://docs.astral.sh/uv/). Da un checkout del repository:

```bash
uv sync
uv run copperlint --help
```

`uv sync` installa anche `kicad-python`, il client per l'API IPC di KiCad. Lascia il checkout dov'è: il passo 3 registra
il percorso di questo ambiente Python, in modo che KiCad possa avviare copperlint in seguito.

## 2. Abilitare l'API in KiCad

Ti serve KiCad **10.0**. copperlint è testato con 10.0.4 (Windows) e 10.0.8 (container Linux); KiCad 9 non è supportato.

1. In KiCad apri *Preferences > Preferences...* e seleziona la pagina **Plugins**.
2. Spunta **Enable KiCad API**.
3. Nella stessa pagina, assicurati che sia selezionato un **Python interpreter** (*Detect Automatically* ne trova uno). Senza di esso KiCad
   dice "external Python plugins will not be available" e il pulsante di copperlint nella barra degli strumenti non compare mai.
4. Riavvia KiCad. Non abbiamo verificato se KiCad avvii il suo server API senza un riavvio, quindi riavvia per sicurezza.

L'impostazione è memorizzata come `api.enable_server` in `kicad_common.json` (su Windows sotto `%APPDATA%\kicad\10.0\`).

## 3. Installare il plugin

```bash
uv run copperlint install-plugin
```

Copia il plugin nella cartella utente dei plugin di KiCad (solo una cartella chiamata `copperlint`, e solo se è la nostra),
scrive un `launcher.json` che registra come avviare copperlint e stampa il percorso della cartella. Per vedere la cartella senza installare:
`uv run copperlint install-plugin --print-dir`.

| Sistema | Cartella dei plugin |
| --- | --- |
| Windows | `Documents\KiCad\10.0\plugins` (segue una cartella Documenti spostata) |
| macOS | `~/Documents/KiCad/10.0/plugins` |
| Linux | `$XDG_DATA_HOME/kicad/10.0/plugins`, altrimenti `~/.local/share/kicad/10.0/plugins` |

Per un'altra cartella (un'installazione Flatpak, un KiCad portatile) usa `--dest FOLDER`; per un'altra versione di KiCad usa `--kicad-version`.

KiCad analizza la cartella all'avvio. Se KiCad era già in esecuzione, riavvialo oppure usa *Tools > External Plugins >
Refresh Plugins*. Nell'**editor PCB** (non nel gestore di progetti) compare quindi un pulsante **copperlint: start session** nella
barra degli strumenti in alto. Il plugin registra anche *lint now*, *show window* e *clear overlays*, ma senza pulsanti nella barra degli strumenti; le stesse
funzioni sono nella finestra di copperlint.

## 4. Aprire la tua scheda

Apri il progetto e poi l'editor PCB (`.kicad_pcb`). Non serve altro: nessun salvataggio, nessuna esportazione. Lascia
la scheda aperta per il resto della procedura.

## 5. Avviare la sessione

Clicca **copperlint: start session**. Dietro il pulsante:

1. KiCad avvia un piccolo script con l'indirizzo del proprio socket API nell'ambiente.
2. Lo script avvia in background il daemon di copperlint, se non è in esecuzione (solo loopback, una porta casuale, un token
   che non lascia mai la tua macchina), e gli chiede una sessione live su quel KiCad.
3. Il daemon si connette, legge la scheda, esegue il lint completo e apre la finestra di copperlint nel browser tramite un
   link monouso.

Il primo lint richiede qualche secondo (di più su schede con centinaia di componenti). L'intestazione della finestra mostra la
connessione (*Connected*), il punteggio (numero di HARD, entità HARD totale, costo SOFT) e un andamento.

!!! note "Nessun pulsante, oppure preferisci un terminale"
    Esegui `uv run copperlint app`. Nella finestra clicca **Open...**: elenca le finestre di KiCad in esecuzione con il nome della scheda;
    clicca **Attach**. Questo non richiede il plugin.

## 6. Leggere le segnalazioni e gli overlay

La finestra ha l'elenco delle segnalazioni a sinistra (filtri per tier, regola, priorità e reference), l'immagine della scheda al centro
e, a destra, i tab con il dettaglio di una segnalazione, il registro delle azioni, la cronologia, i controlli e gli agenti.

- Premi `Enter` o `s` su una segnalazione, clicca *Select in KiCad*, oppure clicca un componente nell'immagine della scheda: i componenti della segnalazione vengono
  **selezionati in KiCad e la vista ingrandisce su di essi**. La casella *Follow row in KiCad* seleziona mentre ti sposti nell'elenco,
  senza ingrandire.
- Nell'altra direzione, seleziona dei componenti in KiCad e l'elenco evidenzia le segnalazioni che li coinvolgono; *Only parts selected in KiCad*
  filtra l'elenco su di essi.

Per vedere i marcatori sulla scheda stessa:

1. In KiCad abilita un layer utente: *File > Board Setup > Board Editor Layers*, spunta per esempio `User.1`. copperlint non
   abilita, non disabilita e non rinomina mai i layer, e un layer disabilitato non mostra nulla, senza avvisi.
2. Nella finestra apri il tab **Controls**, scrivi il layer in *Overlays > Layer* (l'elenco propone quelli abilitati;
   sono ammessi `User.N`, `Dwgs.User`, `Cmts.User`, `Eco1.User` ed `Eco2.User`) e premi *Set layer*.
   Se salti questo passaggio, copperlint propone in quel campo il primo `User.N` abilitato (oppure `Eco1.User`) e lo usa quando premi
   **Overlays**; il messaggio che compare indica quale layer ha usato. Se nessuno di questi è abilitato, ti dice di abilitarne uno in KiCad.
   Un agente non riceve mai questo valore predefinito: gli viene detto di chiederlo a te.
3. Premi **Overlays** nella barra della scheda (oppure *Refresh overlays*).

KiCad mostra ora su quel layer un cerchio in corrispondenza di ogni segnalazione: raggio 1,0 mm per una segnalazione HARD e 0,6 mm per una SOFT, linea
da 0,1 mm, al massimo le prime 50 segnalazioni. Sono normali elementi grafici sul layer, creati in un unico commit di KiCad annullabile,
e **vengono salvati con la scheda se la salvi**. Finché esistono dei marcatori, la finestra mostra sopra l'immagine della scheda un avviso rosso
che lo segnala, e le azioni *start session* e *show window* del plugin mostrano una finestra di avvertimento. Usa *Clear overlays* (un pulsante nella
tab Controls, e il pulsante **Overlays** nella barra della scheda quando sono attivi) prima di salvare una scheda che condividerai.

## 7. Correggere qualcosa e vedere l'aggiornamento

In KiCad trascina in una posizione migliore un componente che ha una segnalazione e rilascialo. Dopo un istante l'intestazione mostra un punteggio provvisorio
(etichettato *provisional*, calcolato a partire dal componente spostato), poi quello esatto; la freccia dell'andamento cambia e l'elenco delle segnalazioni
e il tab della cronologia si aggiornano. Se gli overlay erano attivi, vengono segnalati come obsoleti: premi *Refresh overlays*.

Le modifiche a piste, via, zone, contorno e net vengono rilevate allo stesso modo, pochi secondi dopo che smetti (il registro della finestra dice
"you edited copper or the outline"); non serve *Lint now*.

**Redraw overlays after my edits** (tab Controls, disattivata per impostazione predefinita) ridisegna gli overlay mostrati dopo circa 3
secondi di inattività, al massimo ogni 10 secondi. È disattivata perché ogni ridisegno è una voce in più nell'elenco di annullamento di KiCad: con l'opzione attiva, `Ctrl+Z` dopo
una modifica annulla prima il ridisegno, non la tua modifica, e il ridisegno svuota l'elenco di ripristino di KiCad. Attivala solo se accetti questo comportamento.

Da sapere:

- I componenti che sposti tu stesso sono **trattenuti** (held) per il resto della sessione: copperlint non li sposterà in seguito, e nemmeno un agente.
  *Release holds* li restituisce.
- Una finestra di dialogo modale aperta in KiCad (per esempio le proprietà del footprint) fa sì che KiCad rifiuti letture e scritture; copperlint
  mostra *busy*, attende e accoda ciò che hai richiesto.
- Le modifiche ai pad o ai nomi dei net dentro un footprint non sono monitorate; premi *Lint now* dopo quelle.

## 8. Collegare design intent e profilo di fabbricazione

L'intent e il profilo di fabbricazione vengono collegati **alla creazione della sessione**, tramite la posizione dei file, non tramite la barra degli strumenti.

- **Intent:** copperlint legge `<cartella della scheda>/copperlint/design_intent.yaml`. Controlla le modifiche ogni due secondi, quindi
  salvare il file riesegue il lint; viene rilevato anche un file creato dopo l'avvio della sessione. Solo le voci con `status: approved`
  cambiano il risultato; un agente scrive solo voci `proposed`, e sei tu ad approvarle (un'azione di una persona). Nella finestra
  apri la scheda **Flow** e premi *Review and approve the plan*: spunta le voci su cui sei d'accordo e premi *Approve
  selected* (vedi [rivedere e approvare nella finestra](flow.md#rivedere-e-approvare-nella-finestra)). Da terminale:

  ```bash
  uv run copperlint intent check   --intent path/to/copperlint/design_intent.yaml --board path/to/board.kicad_pcb
  uv run copperlint intent approve --intent path/to/copperlint/design_intent.yaml --board path/to/board.kicad_pcb --by "Your Name" --all-proposed
  ```

- **Profilo di fabbricazione:** nella scheda **Flow** premi *Choose a fab profile* e scegli il processo del tuo produttore di
  schede; copperlint lo scrive nel file di intent come `project.fab_profile`. A mano, indica lì un profilo della cartella
  `fab_profiles/` (per esempio `jlcpcb_4l_standard`). Un agente può anche passare `fab` a `open_session` per una sessione live non ancora aperta.

Vedi [Design intent](intent.md) per il file stesso.

## 9. Lasciare che Claude Code lavori sulla scheda aperta

Registra il server MCP una sola volta. Senza terminale: nella finestra di copperlint apri la scheda **Agents** e premi
*Connect a coding agent*. *Add copperlint to Claude Code* esegue per te il `claude mcp add` di Claude Code (per ogni
progetto, con il percorso completo del Python che esegue copperlint) e *Install the skills* copia le skill di copperlint in
`~/.claude/skills`. Poi avvia una nuova sessione di Claude Code. Claude Code deve essere installato; per un altro client MCP
la finestra mostra la configurazione da copiare.

Da terminale, invece, eseguilo tramite `uv` in modo che trovi l'ambiente del passo 1 (usa il tuo percorso):

```bash
claude mcp add copperlint -- uv run --directory /path/to/copperlint copperlint mcp-stdio
```

`copperlint mcp-config` lo stampa per te: il comando breve `copperlint mcp-stdio` quando `copperlint` è nel tuo `PATH`, altrimenti la
forma con il percorso completo del Python che lo esegue (`<python> -m copperlint mcp-stdio`), per Claude Code e come JSON generico. Eseguilo
dentro l'ambiente del passo 1 (`uv run copperlint mcp-config`) in modo che il percorso sia quello del Python di quell'ambiente.
Il comando stdio parla con lo stesso daemon avviato dal pulsante della barra degli strumenti e, se serve, lo avvia.
Se il terminale non trova `claude`, o se vuoi anche le skill di copperlint in Claude Code, vedi
[Daemon e MCP](daemon-mcp.md) (sezioni *Quando il comando `claude` non viene trovato* e *Prompt e skill*).

Avvia prima la sessione in KiCad (passo 5), poi chiedi a Claude Code, per esempio:

> Use copperlint. Call `list_sessions` and work in the live session that is listed (do not open a new one). Get the lint
> report, fix the HARD findings first with `apply_actions` (a dry run first), and tell me what you changed.

Cosa vedi:

- Ogni `apply_actions` è **un commit di KiCad chiamato `copperlint: ...`**: i componenti si spostano sul tuo schermo e Modifica > Annulla ha una voce
  per ogni passaggio. I tab del registro delle azioni e della cronologia nella finestra elencano ogni passaggio con il punteggio successivo.
- Un passaggio che farebbe aumentare il numero di segnalazioni HARD viene **rifiutato prima che qualcosa si muova**. Se un agente raggruppa i passaggi in
  una `transaction` (begin, poi commit) e alla fine il numero di HARD è più alto, copperlint esegue il rollback dell'intero gruppo con un ulteriore
  commit di compensazione (così anche il rollback è una voce di annullamento).
- I footprint bloccati (in KiCad o dall'intent) e i componenti che hai spostato a mano non vengono mai spostati.
- Limiti: 50 passaggi per transazione e 1000 per sessione dell'agente; dopo 5 passaggi senza miglioramento o 3 rollback le scritture dell'agente
  si fermano finché non premi *Resume agents*.
- Il tab **Controls** ha *Pause agents*, *Commit agent work* e *Roll back agent work*; il tab Agents mostra le chiamate dell'agente.

## 10. Annullare

Premi `Ctrl+Z` in KiCad (annulla l'ultimo passaggio, che può essere quello dell'agente). copperlint nota che la scheda è tornata a uno
stato precedente e lo comunica all'agente alla sua scrittura successiva ("revert detected"); l'agente deve allora rileggere la scheda prima di
proseguire. *Revert to checkpoint* nel tab Controls torna indietro di più passaggi in una volta.

## 11. Terminare

- *Clear overlays* (nella finestra, oppure l'azione della barra degli strumenti se l'hai aggiunta) rimuove i marcatori dalla scheda.
- Chiudere il tab del browser non ferma nulla. *Close session* nel tab Controls termina la sessione; la scheda resta com'è.
- *Stop copperlint* nel tab Controls (premilo due volte) ferma il daemon, come `uv run copperlint stop`. Altrimenti termina da solo dopo 60 minuti senza una finestra aperta, un job in esecuzione
  o una transazione aperta. Se KiCad si chiude per primo, la sessione si riconnette quando KiCad è di nuovo attivo (attendendo da 2 a 10 secondi tra un tentativo e l'altro).
- `uv run copperlint status` mostra se un daemon è in esecuzione e le sue sessioni.

## Risoluzione dei problemi

| Problema | Causa e soluzione |
| --- | --- |
| Nessun pulsante **copperlint** dopo l'installazione dal Plugin and Content Manager | KiCad sta ancora creando l'ambiente Python del plugin (pochi secondi), o l'API è disattivata. Attendi, poi riapri l'editor PCB; se continua a mancare, usa *Recreate Plugin Environment* (vedi sopra). Su Linux, `python3` con il modulo `venv` deve essere nel `PATH`. |
| La pagina di copperlint dice che l'installazione è fallita | Niente rete, un proxy, oppure GitHub non è raggiungibile. *Details* nella pagina mostra l'output di pip. Sistema la connessione e premi di nuovo il pulsante: l'installazione viene ritentata. |
| Nessun pulsante **copperlint** nell'editor PCB (installazione per sviluppatori) | La cartella dei plugin non è quella che KiCad legge (verifica con `install-plugin --print-dir`), KiCad non è stato riavviato o i plugin non sono stati ricaricati (*Tools > External Plugins > Refresh Plugins*), in *Preferences > Plugins* non è stato selezionato alcun interprete Python, oppure ti trovi nel gestore di progetti e non nell'editor PCB. |
| Cliccando il pulsante non succede nulla | Dovrebbe aprirsi subito una pagina copperlint nel browser. Se non si apre, la finestra di errore (Windows) o lo stderr di KiCad indica il problema. Uno comune: il checkout o il suo `.venv` è stato spostato o ricostruito dopo `install-plugin`; esegui di nuovo `install-plugin`. |
| "Cannot connect to KiCad" oppure *No running KiCad ... found* nella finestra Open | L'API è disattivata (passo 2) o KiCad non è stato riavviato dopo averla attivata. Un KiCad senza scheda aperta, o ancora in caricamento, non risponde ancora. Con un KiCad Flatpak la cartella dei plugin e il socket si trovano sotto `~/.var/app/org.kicad.KiCad/` (usa `--dest` per la cartella). |
| Più finestre di KiCad | Il pulsante della barra degli strumenti usa sempre il KiCad in cui è stato cliccato. La finestra **Open...** elenca ogni istanza raggiungibile. Su **Windows solo il primo KiCad avviato ha un endpoint API**; gli altri non possono essere collegati. Su Linux e macOS ogni istanza ha il proprio socket. |
| Le segnalazioni non cambiano dopo una modifica | Spostamenti, rotazioni, flip, piste, via, zone, contorno ed elenchi di net sono monitorati in autonomia (il rame con qualche secondo di ritardo). Le modifiche ai pad no: premi *Lint now*. Il rame viene controllato solo mentre la finestra di copperlint è visibile. Se il badge dice *busy*, è aperta una finestra di dialogo di KiCad oppure è in corso un trascinamento. |
| Gli overlay sono bloccati, obsoleti o mancanti | Il layer degli overlay non è abilitato nel setup della scheda di KiCad, in Controls non è stato impostato alcun layer, oppure i marcatori sono obsoleti dopo delle modifiche: *Refresh overlays*. *Clear overlays* rimuove ogni marcatore creato da copperlint; sono normali cerchi, quindi funziona anche `Ctrl+Z`. |
| La finestra dice *Login expired* o *Daemon stopped* | Il daemon si è riavviato o fermato. Clicca di nuovo il pulsante della barra degli strumenti oppure esegui `uv run copperlint app`. |
| Porta in uso o "another process holds the daemon lock" | Per impostazione predefinita il daemon prende una porta libera qualsiasi, quindi un conflitto si verifica solo con un'opzione `--port` fissa. Esegui `uv run copperlint status`; se mostra un daemon, `copperlint stop`. Se non ne mostra nessuno ma l'errore persiste, termina dal task manager il processo Python `copperlint` rimasto attivo. |
| L'agente ha aperto una seconda sessione sullo stesso KiCad | Non dovrebbe succedere: `open_session` per una sessione live senza socket restituisce la sessione aperta dal plugin (o l'unica sessione live, se ce n'è esattamente una). Se usi più KiCad, l'agente deve passare `kicad_socket`. |

## Differenze tra i sistemi

| | Windows | macOS | Linux |
| --- | --- | --- | --- |
| Cartella dei plugin | `Documents\KiCad\10.0\plugins` | `~/Documents/KiCad/10.0/plugins` | `~/.local/share/kicad/10.0/plugins` |
| Endpoint API di KiCad | named pipe, solo la prima istanza | socket Unix `/tmp/kicad/api.sock`, poi `api-<pid>.sock` | come macOS (Flatpak: sotto `~/.var/app/org.kicad.KiCad/`) |
| Errore dal pulsante | finestra di dialogo | solo stderr | solo stderr |
| File del daemon | `%LOCALAPPDATA%\copperlint` | `~/.cache/copperlint/run`, `~/.local/share/copperlint` | `$XDG_RUNTIME_DIR/copperlint`, `~/.local/share/copperlint` |

## Cosa è stato verificato

Il bridge (passi da 5 a 7 e 9: lettura, spostamento, una voce di annullamento per passaggio, spostamenti dell'utente che diventano componenti trattenuti, rilevamento dell'annullamento) è testato con
KiCad 10.0.8 in un container. Gli script del plugin e la gestione delle azioni della barra degli strumenti da parte del daemon sono coperti da test con un
KiCad simulato. Il pulsante della barra degli strumenti stesso, e l'installazione dal Plugin and Content Manager, non sono ancora stati confermati su un KiCad desktop reale, e nulla è stato eseguito su macOS (i suoi percorsi seguono la convenzione di KiCad): se non compare, usa
`copperlint app` e **Attach**, e segnalalo.
