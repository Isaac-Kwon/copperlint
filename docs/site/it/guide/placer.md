---
translates: 7ec2dad76064
---

# Placer

```bash
copperlint place BOARD -o COPY [--mode improve|readjust|scratch] [--seed SEED] [--budget N]
                 [--fab FAB] [--intent INTENT] [--anneal] [--move-routed] [--keep-routing]
                 [--result RESULT] [--moves MOVES] [--overwrite-copy]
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
| `--result` | File di risultato (predefinito `<COPY>.place.json`, `schema: copperlint/place@0`). |
| `--moves` | Scrive il log degli spostamenti accettati in formato JSON Lines. |

I footprint bloccati in KiCad o dall'intent non vengono mai spostati. Il comando stampa un riepilogo e termina con codice `1` se restano violazioni
HARD, `0` altrimenti e `2` in caso di errore di input.

La modalità scratch su una scheda con routing ne invalida il routing esistente, quindi solo nella copia rimuove piste, via e riempimenti
di zona (i contorni delle zone restano) di ogni net con almeno un componente spostato, e il file di risultato elenca ciò che è stato rimosso per ciascuna net
(`body.routing`). Il lint della copia corrisponde così a ciò che la ricerca ha valutato. `BOARD` non viene mai modificato.
