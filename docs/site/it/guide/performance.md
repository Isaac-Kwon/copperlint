---
translates: 99e7c0675a2f
---

# Prestazioni e modulo nativo

copperlint è scritto in Python puro e non richiede altro. Un modulo Rust opzionale, `copperlint-native`, esegue più velocemente i cicli critici. Ogni kernel mantiene il proprio codice Python come riferimento: con o senza il modulo, oppure con `COPPERLINT_NO_NATIVE=1` il report di lint è identico byte per byte e il placer esegue gli stessi spostamenti.

## Che cosa gira in Rust

| Kernel | Usato da | Che cosa sostituisce |
| --- | --- | --- |
| Parser di S-expression | ogni comando che legge un `.kicad_pcb` | il tokenizer basato su espressioni regolari |
| Filtro a box dei siti | la ricerca di legalizzazione del placer | un test di box numpy per ogni posa candidata, ora una chiamata per anello di pose |
| Query sui contorni | regole del grafo del rame (percorso di ritorno, via nel pad, regole di guardia e del ponte di rame tra antipad (web)) | punto-in-poligono e lati-in-box sui contorni delle zone, con un interval tree per i contorni grandi |
| Sovrapposizione, penetrazione e distanza tra poligoni, e broad-phase dei box | HARD-OVERLAP e gli helper di geometria | la geometria esatta in aritmetica intera in Python |
| Assegnazione (algoritmo ungherese) | PROX-DECAP | l'assegnazione in Python |
| Rotazione in virgola fissa di punti e box dei pad | posizionamento di pad e courtyard ovunque | codice numpy e Python in aritmetica intera per ogni punto |

Tutti usano l'aritmetica intera con la stessa regola di arrotondamento del codice Python. Un input che un kernel non copre (una coordinata oltre circa 1 m, un pezzo di courtyard non convesso, un numero che non entra in 128 bit) viene rifiutato e il calcolo passa al codice Python, così il risultato non dipende mai dall'implementazione che lo ha eseguito.

## Velocità

Guadagni tipici su una macchina Windows con CPython 3.12 (il migliore tra più esecuzioni; variano con la scheda):

| Carico di lavoro | Python | Con il modulo nativo |
| --- | --- | --- |
| Parsing dei file delle schede del corpus di test | 1,5 s | 0,4 s (4x) |
| Lint completo, 16 schede da 40 a 800 componenti | 6,6 s | 4,2 s (1,6x) |
| Placer, 300 componenti, 3000 candidati | 20,4 s | 7,4 s (2,8x; il solo kernel di assegnazione ha dato 1,9x) |

Le aree di regole ampie e le net instradate lunghe guadagnano di più, le schede piccole meno: la maggior parte del tempo di un lint piccolo è l'avvio di Python. `bench/solver/native_speedup.py` ripete questi numeri sulla tua macchina.

## Come ottenere il modulo

La release include un wheel per piattaforma (Windows x64, macOS Intel e Apple silicon, Linux x86_64), ciascuno per Python 3.11 e versioni successive. Installa quello della tua piattaforma accanto a copperlint:

```bash
pip install --no-deps copperlint_native-<version>-cp311-abi3-<platform>.whl
python -c "from copperlint import _native; print(_native.NATIVE is not None)"
```

Per compilarlo dai sorgenti servono Rust e maturin: `maturin develop --release -m native/copperlint-native/Cargo.toml` all'interno dell'ambiente virtuale del progetto. Un modulo compilato con un'altra versione dei kernel viene ignorato. `COPPERLINT_NO_NATIVE=1` lo disattiva.
