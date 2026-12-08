---
translates: 4bdd619affa4
---

# Regole personalizzate di KiCad (`.kicad_dru`)

```bash
copperlint dru BOARD [--intent INTENT] [--fab FAB] [--copper-oz OZ] [--delta-t C]
                [--write | --in-place | --out OUT] [--force-block] [--check] [--quiet]
```

Compila l'intent approvato e il profilo fab in regole di progetto personalizzate di KiCad, in modo che il DRC nativo di KiCad faccia rispettare ciò che
l'ingegnere ha approvato. Per impostazione predefinita viene stampato il blocco gestito.

- `--write` scrive `<board stem>.copperlint.kicad_dru` accanto al file della scheda.
- `--in-place` modifica `<board stem>.kicad_dru` tra i marcatori di copperlint, previo backup. Il testo al di fuori dei marcatori
  non viene mai toccato; un blocco modificato manualmente viene mantenuto a meno che non si passi `--force-block`.
- `--out OUT` scrive un file di regole altrove (unito tramite i marcatori se esiste già).
- `--check` esegue `kicad-cli pcb drc` su una copia temporanea con le regole e una regola canary, e indica se KiCad
  ha caricato l'intero file (`kicad-cli` scarta silenziosamente un file di regole con un errore di sintassi).

`--copper-oz` e `--delta-t` impostano il peso del rame e l'aumento di temperatura usati per le larghezze calcolate in base alla corrente.
I file `.kicad_pcb` e `.kicad_pro` non vengono mai scritti. Codici di uscita: `0` esito positivo, `1` il controllo ha rilevato che le regole non sono
state caricate, `2` errore di utilizzo o di input.
