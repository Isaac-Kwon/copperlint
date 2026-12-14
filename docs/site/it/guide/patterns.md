---
translates: b7f69b35c7e5
---

# Pattern di layout

Un *pattern di layout* dichiara che un insieme di componenti è disposto in modo regolare: otto canali identici, una
coppia speculare, una daisy chain, una fila di connettori su un bordo. Lo si scrive una volta, come voce di
`layout_patterns` nel [design intent](intent.md). Una volta approvata la voce, copperlint fa due cose:

- una **regola** SOFT segnala dove la scheda se ne discosta;
- un **generatore** calcola le posizioni, che si applicano con l'azione `apply_pattern`.

## La voce nell'intent

Ogni voce ha un `id`, un `kind`, i consueti `provenance` e `status` e i campi del proprio tipo. Questo esempio ha un
array di tre canali, con un componente per canale in ogni colonna (`null`: quel canale non ha quel componente), e una
seconda voce per la daisy chain tra i convertitori:

```yaml
layout_patterns:
  - id: adc
    kind: array
    status: proposed
    provenance: {by: human}
    roles: [adc, r_in, c_filt]
    channels:
      - {id: CH1, parts: [U1, R1, C1]}
      - {id: CH2, parts: [U2, R2, null]}
      - {id: CH3, parts: [U3, R3, C3]}
    lattice: {pitch_mm: [0, 7.5]}      # one channel to the next; x, y on the board, y points down
  - id: adc_chain
    kind: chain
    status: proposed
    provenance: {by: human}
    links:
      - {from: U1.DOUT, to: U2.DIN}
      - {from: U2.DOUT, to: U3.DIN}
    array: adc                         # the chained parts are the channel leads of that array
```

Ogni canale ha un **capofila** (lead), il componente della colonna `lead` (predefinita: la prima): indica la posizione
e la rotazione del canale. Il canale di **riferimento** (`reference`, predefinito: il primo) è quello che gli altri
copiano. Per disposizioni su più righe, `lattice` può avere anche `per_row`, `row_pitch_mm` e `order: serpentine`. Lo
[schema dell'intent](../schemas/index.md) elenca tutti i campi.

`copperlint intent check` verifica una voce e segnala, per esempio, canali di lunghezza diversa, una catena che non è
un unico percorso o il passo di una fila di connettori che non corrisponde a quello dell'array a cui è legata.

## Approvazione

I pattern seguono la [consueta procedura di approvazione](intent.md). Regole, generatori e placer usano solo le voci
**approvate**. C'è un'unica eccezione: `apply_pattern` in dry run accetta anche una voce proposta, così si può vedere
che cosa farebbe prima di decidere. Una voce i cui componenti sono cambiati dopo l'approvazione è obsoleta e non viene
usata.

```bash
copperlint intent approve --intent design_intent.yaml --board board.kicad_pcb --by "Your Name" layout_patterns/adc
```

Un agente può preparare le bozze dalla netlist e dai fogli dello schema: `get_planner_context` con `kind:
"suggestions"` e `sections: ["layout_patterns"]`, poi `propose_intent`. Le proposte sono array e coppie speculari (da
fogli ripetuti o blocchi identici), catene, banchi di resistori o condensatori e file di connettori. La generazione
delle bozze non tiene conto della posizione attuale dei componenti. Non può conoscere il passo del reticolo (lattice)
se l'intent approvato non fornisce il passo dei connettori, quindi il campo `lattice` va compilato da una persona o
dal planner.

## I pattern e le loro regole

| `kind` | Dichiara | Regola | `apply_pattern` |
| --- | --- | --- | --- |
| `array` | canali ripetuti | [SYM-CHANNEL](../rules/sym-channel.md): ogni canale è una copia del riferimento. [PAT-GRID](../rules/pat-grid.md): capofila sul reticolo. [PAT-BLOCK](../rules/pat-block.md): i canali non si sovrappongono. [PAT-ORDER](../rules/pat-order.md): canali in ordine | posiziona tutti gli altri canali nelle rispettive posizioni del reticolo, disposti come il riferimento; richiede un `lattice` |
| `mirror` | due canali, uno speculare all'altro (`relation: mirror_x` o `mirror_y`, `axis_mm` facoltativo) | SYM-CHANNEL, PAT-BLOCK; PAT-GRID con `axis_mm` | specchia il canale di riferimento rispetto all'asse, oppure attorno alla posizione attuale dell'altro capofila |
| `chain` | una daisy chain di pin | [CHAIN-HOP](../rules/chain-hop.md): salti uniformi che procedono in avanti | una catena con un proprio `lattice` o `axis` viene disposta nell'ordine dei collegamenti; per una catena legata a un `array` non sposta nulla (applicare l'array) |
| `flow` | stadi di un percorso di segnale e una `direction` | [FLOW](../rules/flow.md): nessuno stadio dietro a quello precedente | sposta ogni stadio oltre quello precedente (`gap_mm`, predefinito 1.0 mm) |
| `bank` | componenti su pin consecutivi di un IC | [BANK-CROSS](../rules/bank-cross.md): nessun collegamento incrociato, rispetto dell'ordine dei pin | li dispone in una fila parallela ai pin, con passo `pitch_mm` o pari al passo dei pin |
| `edge_rail` | connettori lungo un bordo della scheda | [EDGE-PITCH](../rules/edge-pitch.md): passo, allineamento e rotazione | li allinea al primo, ruotati allo stesso modo, con passo `pitch_mm` |
| `row` | componenti in fila (`axis: x` o `y`) | [ROW-ALIGN](../rules/row-align.md) | li allinea a partire dal primo, ruotati allo stesso modo, con passo `pitch_mm` o equidistanti fino all'ultimo |
| `tidy` | componenti sulla griglia di piazzamento | [GRID-SNAP](../rules/grid-snap.md) | li allinea alla griglia; con `rotation: same` li ruota anche allo stesso modo |
| `rooms` | una planimetria a blocchi | nessuna regola propria; [CON-REGION](../rules/con-region.md) dopo l'approvazione delle aree | non sposta nulla; le note contengono una voce keep-in per blocco, da completare con una citazione e inviare a `propose_intent` |
| `testpoints` | punti di test | [TESTPOINT](../rules/testpoint.md): un solo lato, distanza minima (predefinita 2.54 mm) | lascia invariati quelli già conformi e sposta gli altri in posizioni libere |

Le regole dei pattern hanno priorità predefinita P3; con `priorities` nell'intent si può alzarla per la propria
scheda. Le tolleranze predefinite sono euristiche. Un [limite](intent.md) sulla voce modifica una tolleranza solo per
quel pattern, quando la pagina della regola lo consente:

```yaml
limits:
  - id: adc_pose
    rule: SYM-CHANNEL
    param: max_pose_mm
    value: 0.2
    on: {group: layout_patterns/adc}
    provenance: {by: human}
    status: approved
```

## Applicare un pattern

`apply_pattern` è un'azione dello strumento MCP `apply_actions`. Prima si piazza il riferimento (il canale di
riferimento, oppure il primo componente di una catena, di un banco o di una fila), si controlla l'anteprima, infine si
applica:

```json
{"actions": [{"tool": "apply_pattern", "args": {"entry": "adc"}}], "dry_run": true}
```

Il risultato include un blocco `pattern` che indica quanti componenti si spostano, quali sono saltati (`skipped`) e
perché, oltre alle note. Senza `dry_run` viene eseguito come un'unica operazione, quindi un solo annullamento in
KiCad, qualunque sia il numero di componenti spostati. Un insieme di azioni che farebbe aumentare il numero di
violazioni HARD viene rifiutato, a meno che non lo si consenta, come per ogni azione.

- `channels` limita un array o una coppia speculare ai canali indicati.
- `conflict`: `skip` (predefinito) lascia un componente dov'è se la sua destinazione viola una regola HARD; `move`
  mantiene la destinazione e lascia decidere al controllo HARD dell'operazione.
- I componenti bloccati (locked), trattenuti (held) e ancorati (anchored) restano fermi. Quando è bloccato il capofila
  di un canale di un array o di una coppia speculare, il resto del canale viene disposto attorno a esso.
- Una chiamata sposta al massimo 2000 componenti.

A causa dei componenti saltati un canale può risultare disposto solo in parte. Controllare l'elenco `skipped`; le
regole segnalano le difformità residue.

## Il placer e i pattern

`run_placer` e `copperlint place` accettano `patterns: rigid` (predefinito) o `off` (`--patterns`). Con `rigid`, un
array approvato o una coppia speculare approvata i cui canali già corrispondono (nessuna segnalazione SYM-CHANNEL) si
muove come un unico corpo rigido: il placer può spostare l'insieme, non i componenti al suo interno. Le note elencano
le voci lasciate libere.

Nell'[assemblaggio a stadi](assembly.md), un cluster copiato con un passo mirror, che indica `pattern` (una voce
array) e `channel`, viene collocato nella posizione del reticolo di quel canale, disposto come il canale di
riferimento.

"Corrispondere" significa che ogni canale è una copia del riferimento. Il reticolo non viene controllato, quindi canali
uguali ma spaziati in modo irregolare vengono mantenuti così come sono. Applicare il pattern prima di avviare il placer.

## Ciò che non viene fatto automaticamente

- Nulla si applica da solo. Una segnalazione suggerisce `apply_pattern`; l'esecuzione spetta a voi o al vostro agente.
- Nessun cambio di lato. Un componente sul lato opposto rispetto al suo riferimento viene saltato; occorre cambiarne
  il lato in KiCad. Una coppia speculare ha posizioni speculari sullo stesso lato, non è una disposizione sui due lati
  (clamshell).
- Per un array senza reticolo non vengono generate posizioni: non c'è modo di sapere dove collocare i canali. Resta
  verificato da SYM-CHANNEL e PAT-BLOCK, e da PAT-ORDER quando `order_from` fornisce una direzione.
- *Repeat Layout* di KiCad non viene invocato e non vengono create aree con regole di piazzamento.
- Piste, via, zone e testi di serigrafia non vengono copiati.
- Il placer non cerca un passo migliore, e non esistono array polari né a canali speculari alternati.
- Il campo `inset_mm` di una fila di connettori è accettato ma non usato: il primo connettore resta dove è stato
  posizionato.
