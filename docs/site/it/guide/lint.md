---
translates: ef6d5548cdaf
---

# Lint e report

```bash
copperlint lint BOARD [--fab FAB] [--intent INTENT] [--drc] [--no-project-exclusions]
                      [--param RULE.name=value] [-o OUTPUT] [--summary]
```

| Opzione | Significato |
| --- | --- |
| `--fab FAB` | Profilo fab, per nome (dalla cartella `fab_profiles/`) o come percorso di un file di profilo. |
| `--intent INTENT` | File YAML del design intent, vedi [Design intent](intent.md). |
| `--drc` | Esegue anche il DRC di `kicad-cli` su una copia temporanea e ne integra le segnalazioni. Richiede `kicad-cli`. |
| `--no-project-exclusions` | Ignora le esclusioni DRC memorizzate nel file `.kicad_pro` accanto alla scheda. |
| `--param RULE.name=value` | Sovrascrive un parametro di una regola per questa esecuzione, per esempio `HARD-OVERLAP.min_gap_mm=0.1`. Ripetibile. |
| `-o OUTPUT` | Scrive il report JSON completo in questo file. |
| `--summary` | Stampa il riepilogo testuale invece del JSON. |

Codici di uscita: `0` nessuna violazione HARD, `1` almeno una violazione HARD, `2` errore di utilizzo o di input.

Il file della scheda viene solo letto. Profili fab forniti con il repository: `jlcpcb_2l_standard`, `jlcpcb_4l_standard`,
`jlcpcb_pcba_standard`, `pcbway_2l_standard`.

## Cosa contiene un report

Un report è un documento JSON con `schema: copperlint/report@0`, un `envelope` (data e ora, versione dello strumento, hash del `body`) e un
`body`. Il `body` contiene:

- il **punteggio**: il numero di violazioni HARD con la loro entità totale e il costo SOFT complessivo;
- ogni **violazione**: regola, livello (tier), i riferimenti coinvolti, il valore misurato e l'unità di misura, il limite e la provenienza
  del limite (default della regola, ruleset, scheda, profilo fab o una voce per istanza), un suggerimento e le correzioni proposte;
- il **ruleset** eseguito, con ogni valore di parametro usato e la sua fonte;
- le voci **MANUAL** con l'indicazione se siano state attestate da una persona;
- gli hash degli input (scheda, intent, profilo fab), in modo che un report possa essere collegato allo stato che ha valutato.

Gli stessi input producono un `body` identico byte per byte su ogni macchina. Solo l'envelope dipende da data e ora. Il formato è descritto
dallo [schema del report](../schemas/index.md).

## Leggere il riepilogo

`--summary` stampa il numero e l'entità delle violazioni HARD, il costo SOFT, l'hash dello stato, una riga per ogni regola eseguita e le
segnalazioni principali. L'ultima riga indica la copertura: quante righe del catalogo sono state verificate da una regola implementata e quante
voci restano a carico di una persona.

Una regola che non può valutare una scheda (per esempio una regola di routing su una scheda senza piste) viene segnalata come non applicabile
con il motivo; non viene mai saltata silenziosamente. Ogni regola e i suoi parametri sono elencati nel
[riferimento delle regole](../rules/index.md).

## Rendering

```bash
copperlint render BOARD [--report REPORT] [--focus VIOLATION_ID] [--side top|bottom|both]
                        [-o OUTPUT.svg|.png] [--highlight REF] [--crop X0,Y0,X1,Y1]
```

Disegna la scheda e le segnalazioni di un report in formato SVG (o PNG). `--focus` ritaglia la vista su una singola violazione. `--kicad` aggiunge un'esportazione di `kicad-cli` come layer di sfondo.

## Altri comandi

- `copperlint pour` e `copperlint refill` scrivono i pour di massa in una copia separata della scheda, e le regole sul piano di massa li giudicano; vedi [Piani di massa](ground.md).
- `copperlint facts BOARD` stampa in JSON i fatti derivati dalla scheda (tipi di net, ruoli dei componenti, candidati al disaccoppiamento).
- `copperlint view REPORT` e `copperlint app` aprono il [visualizzatore di report e la dashboard](plugin-dashboard.md).
