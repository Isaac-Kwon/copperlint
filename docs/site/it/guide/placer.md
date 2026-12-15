---
translates: ee70551df8df
---

# Placer

```bash
copperlint place BOARD -o COPY [--mode improve|readjust|scratch] [--seed SEED] [--budget N]
                 [--fab FAB] [--intent INTENT] [--anneal] [--move-routed] [--keep-routing]
                 [--split-edge-tabs] [--result RESULT] [--moves MOVES] [--overwrite-copy]
```

Il placer è deterministico a parità di seed. Ottimizza esattamente le grandezze che il lint riporta (l'entità
HARD e il costo SOFT ponderato), usando lo stesso valutatore delle regole. Non scrive mai su `BOARD`: il risultato va
nel file separato `COPY`, che viene rifiutato se coincide con l'input o esiste già (a meno che non si specifichi `--overwrite-copy`).

| Opzione | Significato |
| --- | --- |
| `--mode` | `improve` (predefinito), `readjust` o `scratch`; vedi `copperlint place --help`. |
| `--seed` | Seed casuale. Stessi input e stesso seed danno lo stesso risultato. |
| `--budget` | Limite alle valutazioni dei candidati (predefinito 2000000). |
| `--anneal` | Aggiunge una fase di annealing (disattivata per impostazione predefinita). |
| `--move-routed` | Sposta anche i componenti con rame collegato. Disattivata per impostazione predefinita (la modalità scratch la implica). |
| `--keep-routing` | Modalità scratch su una scheda con routing: mantiene nella copia le piste, i via e i riempimenti di zona preesistenti. Richiede `--move-routed`. |
| `--split-edge-tabs` | Solo nella copia: taglia il bordo della scheda tra le due estremità di ogni linguetta di bordo che vi poggia, così la linguetta chiude il contorno in KiCad. `body.edge_splits` elenca cosa è stato tagliato. |
| `--result` | File di risultato (predefinito `<COPY>.place.json`, `schema: copperlint/place@0`). |
| `--moves` | Scrive il log degli spostamenti accettati in formato JSON Lines. |

I footprint bloccati in KiCad o dall'intent non vengono mai spostati. Il comando stampa un riepilogo e termina con codice `1` se restano violazioni
HARD, `0` altrimenti e `2` in caso di errore di input.

La modalità scratch su una scheda con routing ne invalida il routing esistente, quindi solo nella copia rimuove piste, via e riempimenti
di zona (i contorni delle zone restano) di ogni net con almeno un componente spostato, e il file di risultato elenca ciò che è stato rimosso per ciascuna net
(`body.routing`). Il lint della copia corrisponde così a ciò che la ricerca ha valutato. `BOARD` non viene mai modificato.

Connettori di bordo: un'impronta con una propria catena Edge.Cuts aperta (la linguetta a contatti di un connettore
a pettine, o un jack attorno a cui il bordo della scheda forma una tacca) viene letta come linguetta di bordo di quel
componente, non come contorno aperto; così si legge anche una scheda i cui componenti non sono ancora piazzati.
HARD-EDGE-TAB chiede entrambe le estremità della catena sul bordo della scheda e la linguetta rivolta verso l'esterno
(una tacca, cioè una catena senza pad al suo interno, è rivolta verso l'interno). Prima delle altre fasi il placer
mette ognuno di questi componenti fuori dal bordo sul bordo dritto più vicino che vada bene, orientato correttamente,
e lo lascia lì. KiCad richiede anche che il bordo sia tagliato tra le estremità della linguetta: `--split-edge-tabs` lo
fa nella copia. In una sessione live copperlint non modifica il contorno; tagliate il bordo in KiCad.

## Che cosa prezza la ricerca

Su una scheda senza ancora rame, il placer prezza anche le regole di sbroglio, così le sue scelte tengono conto del costo di sbrogliare i net che piazza, oltre alle regole di piazzamento come HPWL (la lunghezza semiperimetrale pesata dei net che non sono piani) e PLACE-SPREAD (i componenti piazzati restano compatti, qualunque sia la dimensione del contorno). Su una scheda con piste il rame c'è già e non cambia nulla. Dopo la ricerca un passo di compattazione avvicina tra loro i componenti piazzati: sposta un componente, o un gruppo legato, verso gli altri solo se non si aggiunge alcun reperto HARD e il costo scende, e lascia stare i componenti bloccati, trattenuti e sbrogliati. È deterministico come il resto del placer. Né la prezzatura né la compattazione garantiscono che HPWL o PLACE-SPREAD siano puliti; il rapporto di lint dice che cosa resta.
