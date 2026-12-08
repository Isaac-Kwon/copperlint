---
translates: 407f30ded649
---

# Plugin KiCad e dashboard

## Visualizzatore di report

`copperlint view REPORT.json` apre un report salvato nella finestra di copperlint. Lo stesso visualizzatore funziona nel browser
senza alcun daemon: aprilo e trascina un report sulla pagina. La [demo](../demo/index.md) lo mostra sulle schede di esempio incluse nel repository.
Il visualizzatore elenca le segnalazioni con filtri (tier, regola, priorità, reference) e permette di scorrerle con la tastiera.

## Dashboard live

`copperlint app [file]` apre la finestra collegata al daemon di copperlint. Con un file `.kicad_pcb` apre quella scheda offline
(facoltativamente con `--intent` e `--fab`); con un'istanza di KiCad in esecuzione mostra una sessione live (punteggio, segnalazioni, cronologia dei passaggi, overlay, elementi bloccati e transazioni).
La pagina effettua il login tramite un URL di avvio monouso, così nessun segreto persistente resta in un URL;
`--print-url` stampa un nuovo URL invece di aprire un browser.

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

Gli overlay vengono disegnati tramite l'API IPC su un layer a tua scelta; possono essere rimossi in qualsiasi momento e copperlint non
abilita, non disabilita e non rinomina mai i layer. Le modifiche alla scheda sono commit di KiCad, quindi Annulla funziona come di consueto e viene eseguito il rollback di ogni passaggio che
farebbe aumentare il numero di violazioni HARD.
