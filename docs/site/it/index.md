---
translates: dda3d5719095
---

# copperlint

copperlint trasforma le regole di posizionamento che gli ingegneri PCB hanno in testa in controlli eseguibili da una macchina.
Esegue il lint di una scheda KiCad, riporta ogni segnalazione con il valore misurato e il limite rispetto al quale è stata valutata,
e fornisce gli strumenti a corredo: un placer deterministico, un bridge verso KiCad con overlay in tempo reale e un server MCP
che permette agli agenti di coding di leggere il report e proporre modifiche nel rispetto delle stesse regole.

## Come si integra con KiCad

```text
 KiCad board (.kicad_pcb)  --read-only-->  copperlint lint  -->  report (JSON)  -->  viewer / dashboard
        ^                                        |
        | undoable IPC commits                   +--> placer: writes a separate copy of the board
        |                                        +--> .kicad_dru export: managed block of custom rules
 copperlint daemon  <---- MCP (stdio) ---- coding agents
```

- **Lint** legge un file `.kicad_pcb` e non lo scrive mai. Il report è deterministico: gli stessi input producono
  un corpo del report identico byte per byte.
- **Le regole** sono HARD (un difetto da correggere) o SOFT (un costo da ridurre), più le voci MANUAL che richiedono
  il giudizio di una persona e compaiono in ogni report come attestate o non attestate. Vedi il [riferimento delle regole](rules/index.md).
- **Il design intent** è un file YAML in cui l'ingegnere (o un agente, come proposta) registra cosa deve fare la scheda:
  gruppi, ancore, limiti, vincoli. Vengono usate solo le voci approvate da una persona. Vedi
  [Design intent](guide/intent.md).
- **Le modifiche in tempo reale** a una scheda aperta passano attraverso l'API IPC di KiCad come commit, quindi ogni passaggio è una singola voce di annullamento.
  L'output offline viene sempre scritto in una copia separata. I footprint bloccati in KiCad o dall'intent non vengono mai spostati.
- **Tutto resta sulla tua macchina.** Il daemon e la dashboard restano in ascolto solo sull'interfaccia di loopback e richiedono un
  token per ogni sessione.

## Installazione

copperlint richiede Python 3.11 o superiore ed è gestito con [uv](https://docs.astral.sh/uv/). Da una copia locale
del repository:

```bash
uv sync
uv run copperlint --help
```

Il comando `lint` richiede soltanto il file della scheda. `lint --drc` richiede inoltre `kicad-cli` nel `PATH`.
Il bridge live richiede un'istanza di KiCad in esecuzione con l'API IPC abilitata (il gruppo di dipendenze `live`, installato per impostazione predefinita).

Per Windows ci sarà anche un'[app desktop](guide/desktop-app.md) con programma di installazione; la prima versione non è
ancora pubblicata.

## Avvio rapido

```bash
uv run copperlint lint path/to/board.kicad_pcb --summary
```

Il comando stampa il punteggio, le segnalazioni per regola e quelle principali, e termina con `0` se non ci sono violazioni HARD,
con `1` se ce n'è almeno una e con `2` in caso di errore di utilizzo o di input. Senza `--summary` viene stampato il report JSON
completo; `-o report.json` lo scrive in un file che puoi aprire nel [visualizzatore di report](demo/index.md).

Per usarlo dentro KiCad (rilievi in tempo reale, overlay, un agente di coding sulla scheda aperta): [Guida rapida: usare copperlint dentro KiCad](guide/quickstart-kicad.md).

Passi successivi: [Lint e report](guide/lint.md), poi [Design intent](guide/intent.md).
