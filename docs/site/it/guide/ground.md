---
translates: 526b703abb58
---

# Piani di massa: lint, pour e refill

Cinque regole di lint della fase di routing giudicano il rame di massa di una scheda instradata, una sesta le piste che
attraversano il contorno di una partizione, e due comandi,
`copperlint pour` e `copperlint refill`, scrivono i pour di massa in una copia separata della scheda. Le regole, con tutti i
parametri, sono nel [riferimento delle regole](../rules/index.md).

## Che cosa controllano le regole

Girano nella normale esecuzione del [lint](lint.md) quando la scheda ha rame: zone per le regole dei piani di massa, piste per `PART-CROSS`. Senza, la regola segnala «non applicabile». Spostare i componenti non sposta il rame:
le regole giudicano quindi solo schede instradate. Una zona tratteggiata o senza riempimento è segnalata come sconosciuta
(«riempire di nuovo le zone in KiCad»), mai come pulita: le regole non riempiono nulla da sole.

| Regola | Trova |
| --- | --- |
| `ISLAND` | Rame di pour senza alcun pad del proprio net nel proprio pezzo (rame morto), e grandi pezzi collegati al loro net da meno di due pad, via o piste (deboli). Le zone senza net sono saltate. |
| `PLANE-FRAG` | Un piano di massa diviso in più pezzi su uno strato, e lunghi tratti di piste di altri net dentro un piano di massa sul suo stesso strato. Unire i pezzi o spostare la pista su uno strato di segnale. |
| `STITCH` | Pour di massa su due strati di rame che si sovrappongono ma non sono uniti da abbastanza via. Segnala il punto più lontano da una via di collegamento o da un pin passante e l'area oltre il limite. |
| `EMC-EDGE-STITCH` | Una recinzione di via mancante sul bordo della scheda, dove i pour di massa di due strati lo raggiungono. |
| `GND-POLICY` | Un piano di massa che non segue il `ground_policy` di una partizione approvata (vedi sotto). |
| `PART-CROSS` | Una pista che attraversa il contorno di una partizione analogica o digitale approvata fuori dalle sue finestre di attraversamento (vedi sotto). Sono giudicati i net di segnale, di alimentazione e di massa, tranne i net che i fatti marcano come net di piano (un net di piano di massa spetta a `GND-POLICY`) e i net senza rame. |

`EMC-EDGE-STITCH` gira solo se la scheda indica `max_freq_mhz` (il passo è allora un ventesimo della lunghezza d'onda su
FR-4, `er` 4,2) o `pitch_mm`; senza nessuno dei due risponde «non applicabile». `GND-POLICY` richiede una partizione
approvata con un `ground_policy` e una regione.

Le soglie sono valori predefiniti euristici, nessuna norma le fissa. Esempi: `ISLAND` giudica debole un pezzo di almeno
`weak_min_area_mm2` (20) con meno di `min_links` (2) collegamenti; `STITCH` giudica rispetto a una griglia quadrata di
`pitch_mm` (10); `PLANE-FRAG` tollera `max_cut_mm` (5) di pista estranea e giudica i pour degli strati esterni solo con
`judge_outer_cuts`. Si sovrascrivono come ogni parametro: per l'intera scheda con `--param RULE.name=value` o
`rules.<RULE-ID>.params`, per un net con una voce `limits` approvata, vedi [Design intent](intent.md). Ogni rilievo dice da
dove viene il suo limite.

## Pour su una copia

```bash
copperlint pour BOARD -o COPY --net GND [--layers F.Cu,B.Cu|all] [--policy auto|solid|split]
                [--intent INTENT] [--fab FAB] [--stitch-pitch-mm MM] [--no-stitch]
                [--edge-fence --max-freq-mhz F] [--fence-band-mm MM]
                [--split-gap-mm MM] [--bridge-margin-mm MM]
                [--replace] [--no-refill] [--result FILE] [--overwrite-copy]
```

Il comando non scrive mai `BOARD`. `COPY` è rifiutata se coincide con l'input, se esiste già (senza `--overwrite-copy`) o se
si trova in una cartella privata del repository. Nella copia il comando:

1. aggiunge una zona per strato sull'intero contorno della scheda, chiamata `copperlint:pour:<net>:<layer>` (strati
   predefiniti `F.Cu` e `B.Cu`);
2. riempie di nuovo le zone con `kicad-cli`, su una propria copia temporanea;
3. mette via di cucitura del net su una griglia (`--stitch-pitch-mm`, predefinito 10) dove entrambi gli strati hanno
   riempimento di massa con spazio a sufficienza, poi riempie ancora;
4. con `--edge-fence --max-freq-mhz F` mette anche una fila di via lungo il bordo, distanziate di un ventesimo della lunghezza
   d'onda a quella frequenza (banda predefinita `--fence-band-mm` 2).

Uno strato che contiene già una zona propria con priorità 0 viene saltato, perché KiCad vuole priorità diverse per zone che si
sovrappongono; il risultato dice quale strato e perché. Le zone proprie non vengono mai modificate, i footprint bloccati mai
spostati. `--replace` rimuove prima le zone, le aree di separazione e le via di cucitura di un'esecuzione precedente (e nient'altro);
senza, una zona `copperlint:pour:*` esistente è rifiutata. Le stesse opzioni danno una copia identica byte per byte.

Senza `kicad-cli`, o con `--no-refill`, le zone sono scritte non riempite, non si mette nessuna via e il risultato lo dice.

```bash
copperlint pour board.kicad_pcb -o board.pour.kicad_pcb --net GND --intent board.intent.yaml \
    --edge-fence --max-freq-mhz 2450
copperlint lint board.pour.kicad_pcb --intent board.intent.yaml --summary
```

Aprire la copia in KiCad, controllarla e prendere ciò che serve. Per riempire di nuovo soltanto le zone di una copia:

```bash
copperlint refill BOARD -o COPY [--overwrite-copy]
copperlint wire ... --refill
```

`refill` scrive una copia in cui ogni zona è stata riempita di nuovo da `kicad-cli pcb drc --refill-zones --save-board`;
`wire --refill` fa lo stesso per la copia cablata, e la nota del risultato indica la versione di `kicad-cli`.

Codici di uscita di `pour`: `0` a posto, `1` la copia ha nuovi rilievi DRC rispetto all'input, `2` errore d'uso o di input.
`refill` restituisce `0` o `2`.

## Divisa o continua: `ground_policy`

Una voce `partitions` approvata del [design intent](intent.md) può dichiarare come la massa tratta il confine della
partizione:

```yaml
partitions:
  - id: ADC_ZONE
    kind: analog
    components: [U_ADC, C_ADC1, C_ADC2]
    boundary_components: [U_ADC]
    ground_policy: split_at_boundary   # oppure solid_partitioned
    status: approved
```

La regione è il poligono `region_mm` della voce o, in sua assenza, l'inviluppo convesso dei courtyard dei suoi `components`.

- `split_at_boundary`: il rame di massa può attraversare il confine solo sotto i `boundary_components` (un ADC, un
  isolatore), la finestra di ponte. `GND-POLICY` segnala più di `max_bridge_mm` (0,5) di attraversamento altrove.
- `solid_partitioned`: il piano sotto la partizione deve essere un unico pezzo con il piano intorno, senza una fessura lungo
  il confine più lunga di `max_gap_mm` (5).

`pour --policy auto` (predefinito) divide quando una partizione approvata chiede `split_at_boundary`, e fa il pour continuo
altrimenti; `--policy solid` o `--policy split` impone la scelta. La divisione si fa con aree regola di divieto di pour di
rame chiamate `copperlint:split:*`, larghe `--split-gap-mm` (predefinito 1), lasciate aperte per `--bridge-margin-mm`
(predefinito 1) attorno al courtyard di ogni componente di confine. Se una voce `ground_domains` approvata ha due net di
massa, vanno indicati entrambi con `--net`; il net di massa proprio della partizione ottiene allora una zona propria sulla
partizione.

## Attraversare il contorno di una partizione: `PART-CROSS`

Le piste hanno le stesse finestre della massa. Un net con un pin dentro una partizione analogica o digitale e un pin fuori
può attraversare il contorno della partizione solo entro `bridge_margin_mm` (1 mm) dal courtyard di un componente di
`boundary_components` o, su una partizione `solid_partitioned`, di un componente ponte di una voce `ground_domains`
approvata. Su una partizione `split_at_boundary` il pour si apre solo ai componenti di confine: solo loro aprono una
finestra, e il contorno è quello lungo cui il pour è diviso. `PART-CROSS` segnala:

- ogni attraversamento fuori dalle finestre (costo: il numero);
- più di `max_crossings` (2) attraversamenti di un net nelle finestre, un limite impostabile per net o per partizione;
- su una partizione analogica, un net di segnale che l'intento non marca come analogico e i cui pin sono tutti su componenti fuori da ogni partizione, quando il suo rame entra nella partizione: ogni attraversamento conta, le finestre non lo scusano (i net di alimentazione di tali componenti non sono giudicati);
- su un contorno `region_mm` disegnato o su una partizione `split_at_boundary`, un net i cui pin sono tutti sui componenti della partizione (membri o componenti di confine) ma il cui rame esce dal contorno e vi rientra: anche questi attraversamenti devono passare da una finestra.

Una pista che attraversa e torna indietro entro `min_excursion_mm` (0,5) di rame, come un angolo tagliato, non conta. Dove
due partizioni condividono un contorno, un attraversamento lì è giudicato una volta sola, rispetto alle finestre di
entrambe, e segnalato una volta sola con entrambi gli id.

Un net estraneo alla partizione (un pin sui componenti dell'altro tipo e nessuno su quelli di questa, per esempio un net
digitale che passa vicino ai componenti analogici) non è mai giudicato da `PART-CROSS`. PART-AD lo segnala se corre per
più di `min_net_inside_mm` nella regione di PART-AD, e segnala come intruso un componente dell'altro tipo posto in quella
regione. La regione di PART-AD è il poligono `region_mm`; in sua assenza, su una partizione `split_at_boundary`, il
contorno lungo cui il pour è diviso (un unico inviluppo attorno a tutti i componenti della partizione, lo stesso contorno
che usano anche `PART-CROSS` e `GND-POLICY`); altrimenti l'inviluppo di ciascun gruppo di componenti della partizione. Su
una partizione divisa, una pista digitale tra due gruppi di componenti analogici e un componente digitale posto tra loro
sono quindi segnalati una volta sola, da PART-AD.

Un net estraneo che termina su un componente posto dentro la regione di PART-AD (un componente digitale tra i componenti
analogici) non può aggirarla. La segnalazione di PART-AD indica allora il componente, e il rimedio è spostare il
componente fuori dalla regione (un `move_out` che ne porta fuori il courtyard, con la destinazione arrotondata sulla
griglia di piazzamento `placement_grid_mm`) o farne un componente della partizione; un nuovo routing da solo non la
elimina. Un componente che è anche un intruso riceve questo spostamento una volta sola, dalla sua segnalazione di intruso.
Un componente bloccato è indicato come bloccato, e spetta a voi spostarlo. Un componente che figura anche tra i
componenti di una partizione divisa (per esempio elencato anche nell'altra partizione, o un isolatore che è componente di
confine solo dell'altra partizione) forma esso stesso il contorno, quindi nessuno spostamento lo porta fuori: la
segnalazione lo indica a parte, e il rimedio è elencarlo come componente di confine della partizione o toglierlo da una
delle due liste.

Elencate il convertitore, gli isolatori e i componenti del filtro di alimentazione come `boundary_components` di entrambe le
partizioni che collegano: ogni linea che deve attraversare ha allora una finestra su ciascun lato, e anche un pour diviso si
apre lì. Una partizione senza alcuna finestra ma attraversata è segnalata una volta come sconosciuta.

## Il file dei risultati

Accanto alla copia, `COPY.pour.json` (o `--result FILE`) ha `schema: copperlint/pour@0`. Elenca ogni zona, area di divieto e via
aggiunte dal comando, la politica richiesta e quella usata, lo stato di riempimento e cucitura (con il motivo e le via
candidate scartate), e il lint dei piani di massa prima e dopo (rilievi e sconosciuti per regola). Contiene anche la
variazione del DRC di KiCad rispetto all'input riempito allo stesso modo, e note. Il comando stampa lo stesso come breve
riepilogo. I punti che lo strumento non raggiunge, per esempio un pad di componente che ostacola una via di cucitura,
restano come rilievi di lint da correggere. Vedi gli [schemi](../schemas/index.md).

## Limiti

- I pour sono scritti solo in una copia separata. Non c'è un commit dal vivo dei pour in KiCad; la scheda aperta non viene
  toccata.
- Le zone esistenti restano come sono. Uno strato con una zona propria a priorità 0 non viene riempito.
- `PART-CROSS` misura una partizione senza `region_mm` (e senza massa divisa) rispetto alla regione di PART-AD: gli
  inviluppi dei gruppi dei suoi componenti. Una pista che passa tra due gruppi attraversa anche quel contorno, e un net
  estraneo che passa tra due gruppi senza entrare in un inviluppo è fuori da quella regione: nessuna delle due regole lo
  segnala. Disegnate `region_mm` per una partizione i cui attraversamenti contano.
- Il `move_out` di una segnalazione di PART-AD porta il componente fuori solo dalla regione che nomina: non guarda gli
  altri componenti né le altre regioni. Per una regione con un solo contorno convesso è lo spostamento più breve. Per una
  regione disegnata non convessa porta fuori dal suo inviluppo convesso, e per una regione di più inviluppi di gruppo
  prova solo una scelta di direzioni, quindi lì lo spostamento può essere più lungo del necessario.
- Soglie, passi di griglia e di recinzione sono valori predefiniti euristici: un punto di partenza da sovrascrivere per
  scheda o per net, non un'approvazione.
- Riempimento e cucitura richiedono `kicad-cli`: impostate `COPPERLINT_KICAD_CLI`, mettetelo nel `PATH` o lasciate
  KiCad nella cartella di installazione predefinita.
