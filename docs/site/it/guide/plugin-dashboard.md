---
translates: 1fd5b023467e
---

# Plugin KiCad e dashboard

## Visualizzatore di report

`copperlint view REPORT.json` apre un report salvato nella finestra di copperlint. Lo stesso visualizzatore funziona nel browser
senza alcun daemon: aprilo e trascina un report sulla pagina. La [demo](../demo/index.md) lo mostra sulle schede di esempio incluse nel repository.
Il visualizzatore elenca le segnalazioni con filtri (tier, regola, priorità, reference) e permette di scorrerle con la tastiera.

## Dashboard live

`copperlint app [file]` apre la finestra collegata al daemon di copperlint. Con un file `.kicad_pcb` apre quella scheda offline
(facoltativamente con `--intent` e `--fab`); con un'istanza di KiCad in esecuzione mostra una sessione live (punteggio, segnalazioni, cronologia dei passaggi, overlay, elementi bloccati e transazioni).
Il daemon apre da sé la pagina nel tuo browser, tramite un link monouso valido una volta per circa 20 secondi, così né
un segreto di lunga durata né il link finiscono nell'output del comando. Per far accedere un altro browser usa **Logins**,
*Link for another browser* in una finestra aperta, oppure avvia il daemon con `copperlint serve --launch-url-on-console`
(vedi [Sicurezza](daemon-mcp.md#sicurezza)).

## Plugin KiCad

```bash
copperlint install-plugin [--dest DEST] [--kicad-version VERSION] [--print-dir]
```

copia il plugin nella cartella utente dei plugin di KiCad e registra come avviare copperlint. Il plugin aggiunge azioni
alla barra degli strumenti dell'editor PCB:

| Azione | Cosa fa |
| --- | --- |
| copperlint: start session | Collega copperlint a questa istanza di KiCad e apre la finestra di copperlint. |
| copperlint: lint now | Rilegge la scheda ed esegue tutte le regole di posizionamento. |
| show window | Apre la finestra di copperlint per la sessione in corso. |
| clear overlays | Rimuove dalla scheda i marcatori grafici di copperlint. |

Gli overlay vengono disegnati tramite l'API IPC su un layer a tua scelta (se non ne scegli uno, la finestra propone il primo `User.N` abilitato, oppure
`Eco1.User`, e indica quale ha usato); possono essere rimossi in qualsiasi momento e copperlint non abilita, non disabilita e non rinomina mai i layer.
Sono normali elementi della scheda e vengono salvati con essa: finché ne sono presenti, la finestra mostra un avviso e le azioni *start session* e
*show window* mostrano una finestra di avvertimento, quindi rimuovili prima di salvare. Finché è visibile, la finestra riesegue automaticamente il lint dopo le modifiche a componenti, piste,
via, zone, contorno e net; gli overlay mostrati vengono ridisegnati dopo le tue modifiche solo se attivi *Redraw
overlays after my edits* nella scheda Controls (aggiunge una voce di annullamento per ogni ridisegno). La scheda Flow mostra a che punto è la scheda tra lo schema e la scheda piazzata ([dallo schema alla scheda piazzata](flow.md)) e una riga sotto l'intestazione indica la fase successiva. I suoi pulsanti fanno senza terminale le fasi che spettano a te: scegliere un profilo del fornitore, aggiungere datasheet, importare un piano, rivederlo e approvarlo. La scheda Agents collega Claude Code a copperlint e installa le skill. Le modifiche alla scheda sono commit di KiCad, quindi Annulla funziona come di consueto e viene eseguito il rollback di ogni passaggio che
farebbe aumentare il numero di violazioni HARD.
