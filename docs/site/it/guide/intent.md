---
translates: 41f5c09ec00b
---

# Design intent

La netlist dice cosa è connesso. Il file di *design intent* dice cosa vuole l'ingegnere oltre a questo: quali componenti
vanno raggruppati, quale connettore è posizionato su quale bordo, quanto vicino al proprio pin deve trovarsi un condensatore di disaccoppiamento. La
posizione predefinita è `<board folder>/copperlint/design_intent.yaml`; puoi indicare un altro file con `--intent`.
Il formato del file è `schema: copperlint/intent@0`, vedi lo [schema dell'intent](../schemas/index.md) e il relativo esempio.

## Approvazione

Ogni voce riporta una `provenance` (chi o che cosa l'ha prodotta e in base a quali evidenze) e uno `status`:

- `proposed`: scritta da un agente, da una skill o dal label miner. **Ignorata dalle regole.**
- `approved`: una persona l'ha accettata. Solo le voci approvate modificano il risultato del lint.

Un agente non modifica mai una voce approvata; propone una nuova voce o un diff. L'approvazione spetta a una persona:

```bash
copperlint intent check   --intent design_intent.yaml --board board.kicad_pcb [--json] [--strict]
copperlint intent diff    old.yaml new.yaml
copperlint intent approve --intent design_intent.yaml --board board.kicad_pcb --by "Your Name" groups/BUCK
copperlint intent approve --all-proposed ...     # every proposed entry without errors
copperlint intent approve --auto ...             # apply the project's approval policy (needs --board)
copperlint intent propose-merge ...              # merge a draft or an agent proposal into the project intent
```

`intent approve --dry-run` mostra cosa cambierebbe. Una *policy di approvazione* (`schema: copperlint/approval-policy@0`)
elenca quali tipi di voci un agente può proporre e quali proposte possono essere approvate automaticamente, per esempio
le voci di prossimità del disaccoppiamento ricavate dalla netlist e corredate da evidenze.

## Limiti

I `limits` impostano un parametro di una regola per un singolo componente, un pin, una net, una coppia o una voce di intent invece che per l'intera scheda:

```yaml
limits:
  - id: U_BUCK_VIN_CIN
    rule: PROX-DECAP
    param: max_distance_mm
    value: 2.0
    on: {pin: U_BUCK.VIN}
    provenance: {by: human, evidence: "datasheet layout guidance"}
    status: approved
```

Precedenza, dalla più alta: una voce `limits` per istanza approvata, i `rules.<RULE-ID>.params` a livello di scheda, il
`--param` da riga di comando, il profilo fab, il valore predefinito della regola. Ogni segnalazione indica da dove proviene il suo limite
(`limit_source`), e il report elenca ogni override utilizzato. Le voci che fanno riferimento a un componente riportano un hash `bound` e
diventano obsolete (e non vengono applicate) quando il componente cambia.

Quali parametri accettano un valore per istanza, e in quale direzione punta «più restrittivo», è indicato in ogni
[pagina di regola](../rules/index.md).

## Vincoli

Quando nessuna regola specifica si applica, i `constraints` esprimono un requisito generico. Ogni `kind` è una regola SOFT che valuta solo le voci
approvate:

| Kind | Esprime |
| --- | --- |
| `CON-DIST` | una distanza minima o massima tra due componenti o pin |
| `CON-REGION` | una regione di mantenimento (keep-in) o di esclusione (keep-out) (può muoversi con un componente) |
| `CON-SIDE` | il lato della scheda su cui si trova un componente, o lo stesso lato di un altro componente |
| `CON-ORIENT` | rotazioni consentite, o una rotazione relativa a un altro componente |
| `CON-SPREAD` | l'estensione massima di un insieme di componenti |
| `CON-NET-LEN` | la lunghezza massima di una net o di un percorso |
| `CON-NET-VIAS` | il numero massimo di via su una net |

Vincoli e limiti possono riportare `citations` (hash del documento, pagina, citazione) in modo che un numero sia riconducibile alla sua fonte.

## Segnali delle net

`net_signals` contiene fatti di velocità e di rumore per net, così che i controlli successivi e il router sappiano
quanto è veloce una net e quanto rumore tollera. Ogni record indica `nets` (nomi o glob) e fornisce alcuni dei
seguenti campi, tutti interi:

| Campo | Unità | Significato |
| --- | --- | --- |
| `role` | | `aggressor` (genera fronti veloci), `victim` (richiede un percorso silenzioso) o `both` |
| `edge_rise_ps` | ps | fronte 10-90 % più veloce della net, con il suo carico e la sua alimentazione |
| `toggle_khz` | kHz | frequenza massima di clock, di bit o di commutazione; 0 significa statico |
| `bandwidth_khz` | kHz | vittima: la banda di segnale che deve restare pulita |
| `swing_mv` | mV | aggressore: l'ampiezza di un fronte |
| `noise_tolerance_uv` | uV | vittima: il massimo rumore accoppiato che la net tollera; per un ingresso di convertitore, mezzo LSB |

Un campo omesso è sconosciuto, mai zero. Ogni numero richiede una `basis` (`datasheet`, `intent` o `heuristic`), e
`datasheet` e `intent` richiedono anche una `cite`: il datasheet con pagina o tabella, oppure l'id della voce di
intento da cui viene il numero. `bandwidth_khz` e `noise_tolerance_uv` di una vittima vengono solo da un datasheet e non
sono mai stimati; una vittima che non li ha è considerata intollerante. Il pianificatore propone record con valori
predefiniti approssimativi per categoria, marcati `heuristic`; una persona li approva come ogni altra voce, e solo i
record approvati vengono letti. Un record che contraddice una classe di net (una vittima su una net `clock`, un
aggressore veloce su una net `analog`) è un avviso del controllo dell'intento. Nessuna regola legge ancora i record:
cambiano l'hash dell'intento e nient'altro nel rapporto di lint.

## Altre sezioni

`groups`, `anchors`, `partitions`, `proximity_rules`, `hot_loops`, `net_classes`, `matched_groups`, `diff_pairs`,
`current_paths`, `kelvin`, `decap`, `thermal_pairs` e `locks` forniscono dati alle regole e al placer. I componenti sono indicati
tramite alias che si risolvono attraverso la tabella `components`: prima il percorso del simbolo, poi l'UUID del footprint per gli elementi presenti solo sulla scheda,
infine il reference designator (con un avviso). Lo schema documenta ogni campo.

`layout_patterns` dichiara layout ripetuti e ordinati, come array di canali, daisy chain e file di connettori; vedi
[pattern di layout](patterns.md).
