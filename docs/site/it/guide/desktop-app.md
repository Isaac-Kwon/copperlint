---
translates: 0bdd392c87b9
---

# App desktop (Windows)

copperlint desktop è un'app per Windows che mostra la finestra di copperlint in una finestra propria invece che in una
scheda del browser. Porta con sé una propria copia di copperlint, compreso il programma in background (il daemon),
quindi non richiede Python. Finestre di dialogo e pulsanti dell'app e di KiCad sono in inglese e qui sono riportati
così.

!!! warning "Non ancora pubblicata"
    La prima versione desktop non è ancora pubblicata. L'app sarà nella
    [pagina Releases di GitHub](https://github.com/Isaac-Kwon/copperlint/releases); finché una release lì non ha un
    programma di installazione, usa il [plugin KiCad](quickstart-kicad.md) o un checkout. Nemmeno la parte KiCad
    dell'app (il passaggio all'app e il pulsante di stato) è nel pacchetto plugin 0.1.1: arriva con la prossima release.

## Installazione

1. Dalla [pagina Releases](https://github.com/Isaac-Kwon/copperlint/releases), scarica
   `copperlint_<version>_x64-setup.exe`.
2. Eseguilo. Il programma di installazione non ha una firma del codice, quindi Windows SmartScreen mostra *PC protetto
   da Windows*. Scegli **Ulteriori informazioni** (More info), poi **Esegui comunque** (Run anyway). Fallo solo per un
   file scaricato da quella pagina.
3. L'app si installa solo per il tuo account e non richiede diritti di amministratore. Compare nel menu Start come
   **copperlint desktop**.

L'app usa il runtime WebView2 di Microsoft, incluso in Windows 11. Dove manca, lo scarica il programma di installazione.

L'app non aggiunge il pulsante in KiCad. Per quello, installa anche il [plugin](quickstart-kicad.md).

## Chi esegue il programma in background

Un solo daemon serve la finestra di copperlint, il pulsante in KiCad e gli agenti di programmazione (MCP). Sei tu a
scegliere quale copia di copperlint lo avvia:

| Scelta | Il daemon viene avviato da | L'app |
| --- | --- | --- |
| **App desktop** (consigliata) | la copia installata con l'app | lo avvia e ne mostra la finestra |
| **Plugin KiCad** | l'ambiente Python del plugin in KiCad | ne mostra solo la finestra |

La domanda viene posta una volta: dall'app al primo avvio oppure, se l'app è installata, alla prima pressione di un
pulsante copperlint in KiCad. Puoi cambiare scelta in qualsiasi momento:

- nella finestra di copperlint: **Settings**, sezione *copperlint daemon*. Se il daemon in esecuzione non corrisponde
  alla nuova scelta, premi **Stop now**;
- in KiCad: il pulsante **copperlint: status** (sotto).

Un daemon che sta lavorando su una scheda non viene mai fermato per un cambio: copperlint dice che è occupato e riprovi
quando ha finito.

Con **App desktop**, i pulsanti di KiCad (tranne **copperlint: status**) passano il lavoro all'app, che apre la
finestra; non compaiono né schede del
browser né pagine di avanzamento. Con **Plugin KiCad**, o senza l'app, i pulsanti funzionano come descritto
nell'[avvio rapido](quickstart-kicad.md).

### Agenti di programmazione (MCP)

I client MCP continuano a collegarsi a `copperlint mcp-stdio`. Questo comando usa il daemon in esecuzione, qualunque
sia, e se non ce
n'è nessuno avvia quello che hai scelto: un client configurato in precedenza non va modificato dopo un cambio
(un'eccezione è descritta sotto). (Un
copperlint più vecchio dell'app desktop non conosce la scelta e avvia il proprio daemon quando non ne è in esecuzione
nessuno.)

Senza un'installazione di Python, registra il programma fornito con l'app. La configurazione degli agenti nella
finestra lo fa quando è in esecuzione il daemon dell'app. A mano, per Claude Code:

```powershell
claude mcp add copperlint -- "$env:LOCALAPPDATA\copperlint desktop\copperlint\copperlint.exe" mcp-stdio
```

Con la scelta **Plugin KiCad**, quel programma incluso non avvia un daemon: avvia prima copperlint da KiCad. Per gli
strumenti e gli altri client vedi [Daemon e MCP](daemon-mcp.md).

## Finestra di stato in KiCad

Il pulsante **copperlint: status** nella barra degli strumenti dell'editor PCB apre una piccola pagina nel browser.
Mostra se il daemon è in esecuzione, chi lo ha avviato, il programma, la porta e la versione, le versioni del plugin e
dell'app, se questo KiCad è collegato, il numero di sessioni di scheda, client MCP e accessi da finestra, e la tua
scelta. I suoi pulsanti aprono la finestra di copperlint, scelgono o cambiano chi esegue il daemon, fermano un daemon
inattivo e chiudono la pagina. La pagina si chiude da sola se non viene visualizzata per circa 10 minuti.

La stessa pagina si apre da sola quando la pressione di un pulsante richiede prima una risposta: non è stata ancora
fatta una scelta, il daemon in esecuzione non è quello scelto, oppure hai scelto l'app desktop e non è installata.

## Quando versioni o scelte non corrispondono

L'app non usa mai in silenzio un daemon che non corrisponde alla tua scelta. Chiede:

| Situazione | Pulsanti |
| --- | --- |
| Hai scelto l'app desktop, ma è in esecuzione un daemon di altra provenienza o di un'altra versione | **Switch: stop it and start the app's**, **Open it in the browser**, **Quit** |
| Hai scelto il plugin KiCad e il suo daemon ha una versione diversa dall'app | **Open in this app anyway**, **Open in the browser**, **Quit** |
| Hai scelto il plugin KiCad, ma è in esecuzione il daemon dell'app | **Open it anyway**, **Stop it**, **Quit** |
| Hai scelto il plugin KiCad e nessun daemon è in esecuzione | **Switch to the desktop app**, **Quit** (oppure esci e avvia copperlint da KiCad) |

Un daemon occupato non viene fermato. Un daemon più vecchio di questa funzione non può dire se è occupato, quindi
l'app chiede prima di fermarlo. Una finestra che mostra un daemon non corrispondente ne riporta versione e provenienza
nella barra del titolo.

Chiudendo l'ultima finestra l'app termina. Il daemon resta in esecuzione fino allo scadere del consueto tempo di
inattività. Il menu
**copperlint** dell'app contiene *Open in the browser*.

## Aggiornamenti

- All'avvio l'app chiede a GitHub se esiste una release più recente. Puoi disattivarlo con *Check for updates on start*
  nel menu **copperlint**; *Check for updates...*, nello stesso menu, controlla quando vuoi.
- Nulla viene installato senza chiedere: scegli **Install now** o **Later**. Se copperlint è in uso, puoi scegliere
  **Update on next start**.
  A quell'avvio l'app lo installa prima di avviare il daemon. Se un daemon è già in esecuzione, prima chiede
  (**Install now** o **Later**). Un daemon occupato non viene mai fermato.
- Gli aggiornamenti sono firmati e l'app rifiuta un download la cui firma non corrisponde. Una build senza chiave di
  aggiornamento ha gli aggiornamenti disattivati.
- Il controllo e il download degli aggiornamenti sono le uniche richieste in uscita dell'app, oltre all'endpoint LLM
  che configuri tu. Non contengono dati della scheda.
- Se uno strumento di programmazione con IA è collegato a copperlint (MCP), l'app dice che cosa deve chiudere e
  chiede prima. **Sì** chiude quei collegamenti, poi ricolleghi lo strumento; **No** non cambia nulla. Un'esecuzione
  silenziosa del programma di installazione non chiude nulla e si interrompe.

L'app aggiorna solo se stessa. Il plugin KiCad si aggiorna nel Plugin and Content Manager di KiCad.

## Dove si trovano i file e disinstallazione

| Cartella | Contiene |
| --- | --- |
| `%LOCALAPPDATA%\copperlint desktop` | l'app installata e la sua copia di copperlint |
| `%LOCALAPPDATA%\copperlint` | i tuoi dati: impostazioni, la scelta di chi esegue il daemon, i log (`run\desktop.log` per l'app) |
| `%LOCALAPPDATA%\dev.isaack.copperlint.desktop` | i dati del browser della finestra dell'app |

Disinstalla **copperlint desktop** dalle *Impostazioni* di Windows, *App*. Vengono rimosse l'app e la sua
registrazione; la cartella dati di copperlint e le tue schede restano. Se il daemon dell'app è occupato, il programma
di disinstallazione chiede di riprovare o annullare.
Se uno strumento di programmazione con IA è collegato a copperlint (MCP), il programma di disinstallazione, come
un'installazione sopra una versione precedente, chiede prima di chiudere quel collegamento.

Dopo, se avevi scelto **App desktop**, il pulsante in KiCad apre la finestra di stato; premi
**Use the KiCad plugin**. Registra di nuovo gli agenti di programmazione se puntavano al programma nella cartella
dell'app.

## Un limite da conoscere

Per aprire una finestra, il daemon avvia l'app (o il browser) con un link di accesso monouso sulla riga di comando,
valido per circa 20 secondi. Un altro programma eseguito con il tuo utente potrebbe leggerlo lì. Un accesso di questo
tipo compare in **Logins** nella finestra; vedi [come accede una finestra](daemon-mcp.md#come-accede-una-finestra).
