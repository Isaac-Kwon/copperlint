---
translates: 0132d4de4797
---

# Placer-Agent

copperlint trennt [Planen vom Platzieren](../philosophy.md): Der Planner entscheidet, was das Board braucht, und hält es als
freigegebenen Design Intent fest; der Placer verschiebt nur Bauteile, bis der Lint-Bericht besser ist. Der Placer braucht kein
eigenes Urteilsvermögen, deshalb kann er der [deterministische Placer](placer.md), ein Coding-Agent oder ein kleines lokales Modell
sein. Diese Seite behandelt die letzten beiden: den Skill **copperlint-placer** für Claude Code und `copperlint agent-place`, ein
Harness, mit dem ein günstigeres oder lokales Modell dieselbe Arbeit über eine begrenzte Auswahl erledigt.

Beide nutzen dieselben [Daemon- und MCP-Tools](daemon-mcp.md); daher wird jeder Schritt vorab geprüft, lässt sich in KiCad
rückgängig machen und wird am selben Bericht gemessen.

## Claude Code mit dem Skill

Das Repository liefert einen Skill unter `skills/copperlint-placer/SKILL.md` mit. Er vermittelt die Schleife: sich mit einer Sitzung
verbinden, den Bericht beginnend mit dem Behebbaren lesen, Vorschau, Anwenden mit `expected_state_hash`, Schritte in einer
Transaktion gruppieren, den Placer (`run_placer`) ausführen, wenn viele Bauteile weit von einer guten Platzierung entfernt sind, nach klaren Kriterien anhalten und
berichten. Er listet auch die Fallstricke auf, die frühere Agentenläufe am meisten Zeit gekostet haben.

```bash
# once: give Claude Code the tools and the skill
claude mcp add copperlint -- copperlint mcp-stdio
mkdir -p ~/.claude/skills && cp -r skills/copperlint-placer ~/.claude/skills/
```

Geben Sie dann zum Beispiel diese Anweisung: „Place the decoupling caps and clear the HARD findings on this board; the intent is approved.“
Der Skill ändert nie Intent, Sperren oder Routing und schreibt nie Ihre Board-Datei: Live-Änderungen sind KiCad-Commits, die Sie
rückgängig machen können, und eine Offline-Sitzung schreibt eine separate Kopie.

## Ein lokales oder günstigeres Modell mit `agent-place`

```bash
copperlint agent-place BOARD -o COPY [--hybrid] [--provider none|openai|anthropic] [--model NAME]
                       [--endpoint URL] [--api-key-env NAME] [--max-turns N] [--max-tokens N] [--wall-s S]
copperlint agent-place --session s1 [--provider ...]     # attach to a live (or offline) session
```

Das Modell schreibt nie eine Koordinate und sieht nie ein Tool, das es missbrauchen könnte. In jeder Runde liest das Harness den
Bericht und zeigt dem Modell einen kompakten Zustand: den Score-Schlüssel und die wichtigsten behebbaren Befunde, jeweils mit den
Korrekturen, die copperlint selbst aufgezählt hat.

```text
Turn 1 of 20. Score: HARD 6 (161.6 mm), SOFT 293.549. Lower is better.
Fixes:
[0] GROUP HARD HARD-OUTLINE 161.6 | move_inward C1 dx_mm=-28.501,dy_mm=0.0; move_inward C9 ...; +2 more
[1] HARD HARD-OUTLINE 28.5 | C1 pad copper extends 28.5 mm beyond the board edge. | move_inward C1 ...
[7] SOFT PROX-CRIT 134.425 | Put load cap C2 beside Y1 on the same side ... | place_adjacent C2 target_ref=Y1,...
Reply with {"choose": [indices]} or {"choose": "stop"}.
```

Das Modell antwortet mit einer Korrekturnummer, einer kurzen Liste (höchstens drei, nie zwei, die dasselbe Bauteil verschieben)
oder `stop`. Alles andere wird ein- oder zweimal mit der Begründung zurückgeschickt, dann endet der Lauf. Den Rest erledigt das Harness:

1. Es prüft die gewählten Korrekturen in der Vorschau. Ein Schritt wird nur angewendet, wenn sich der Score-Schlüssel verbessert,
   verglichen in dieser Reihenfolge: Anzahl der HARD-Verletzungen, HARD-Ausmaß, SOFT-Kosten. Ein Schritt, der HARD erhöhen würde,
   wird immer abgelehnt.
2. Es wendet den Schritt in einer Transaktion mit dem soeben gelesenen `state_hash` an, prüft das Ergebnis erneut und setzt die Transaktion zurück,
   wenn das Board nicht besser ist, als die Vorschau versprochen hat.
3. Eine abgelehnte Korrektur wird erst wieder angeboten, wenn ein Schritt angewendet wurde, und der Lauf endet nach vier
   Ablehnungen in Folge.

Der Lauf endet außerdem, wenn das Modell `stop` sagt, wenn keine Korrektur mehr übrig ist (SOFT-Befunde unter `--min-cost`,
Standard 1.0, werden nicht angeboten) oder bei einem Budget: `--max-turns` (20), `--max-tokens` (60000, Eingabe plus Ausgabe),
`--wall-s` (600). Der Exit-Code ist 1, wenn HARD-Befunde verbleiben, sonst 0.

### Provider und Konfiguration

| Provider | Übertragungsformat | Verwendung |
| --- | --- | --- |
| `none` (Alias `mock`) | kein Netzwerk; wählt immer Korrektur 0 | Tests und die Baseline, die ein echtes Modell schlagen muss |
| `openai` | OpenAI-kompatibel `POST {endpoint}/chat/completions` | Ollama, LM Studio, vLLM, OpenAI |
| `anthropic` | Anthropic Messages `POST {endpoint}/v1/messages` | Claude-Modelle |

Flags haben Vorrang vor Umgebungsvariablen. Der API-Schlüssel ist nie ein Flag-Wert oder ein Dateieintrag: Sie geben den **Namen**
der Umgebungsvariablen an, die ihn enthält.

| Flag | Variable | Standard |
| --- | --- | --- |
| `--provider` | `COPPERLINT_AGENT_PROVIDER` | `none` |
| `--endpoint` | `COPPERLINT_AGENT_ENDPOINT` | `http://127.0.0.1:11434/v1` (openai), `https://api.anthropic.com` (anthropic) |
| `--model` | `COPPERLINT_AGENT_MODEL` | für einen echten Provider erforderlich |
| `--api-key-env` | `COPPERLINT_AGENT_API_KEY_ENV` | keiner bei openai; `ANTHROPIC_API_KEY` bei anthropic |

Beispiel mit [Ollama](https://ollama.com), nach `ollama pull qwen2.5:14b-instruct`:

```bash
export COPPERLINT_AGENT_PROVIDER=openai
export COPPERLINT_AGENT_ENDPOINT=http://127.0.0.1:11434/v1
export COPPERLINT_AGENT_MODEL=qwen2.5:14b-instruct
copperlint agent-place my.kicad_pcb -o my.agent.kicad_pcb --max-turns 15
```

LM Studio ist `http://127.0.0.1:1234/v1`; bei einem vLLM-Server verwenden Sie den angegebenen `--port` mit `/v1`. Ein Modell, das
ausführlich nachdenkt, braucht eventuell ein höheres `--max-tokens`. Anfragen werden nicht gestreamt; OpenAI-kompatible Anfragen verwenden Temperatur 0.

### Hybridmodus

```bash
copperlint agent-place my.kicad_pcb -o my.agent.kicad_pcb --hybrid --place-mode scratch --seed 1
```

`--hybrid` führt zuerst den deterministischen Placer aus (derselbe Code wie `copperlint place`; sein Ergebnis geht nach
`COPY.place.json`), öffnet das Ergebnis als Sitzung und lässt das Modell den Rest nachbessern. Verwenden Sie das, wenn das Board
noch weit von einer fertigen Platzierung entfernt ist: Der Solver verschiebt viele Bauteile mit geringem Aufwand, und das Modell hat nur noch
wenige Entscheidungen zu treffen. `--place-mode`, `--seed` und `--place-budget` konfigurieren den Placer. Der Hybridmodus benötigt ein Offline-`BOARD`.

### Was wohin gesendet wird

| Daten | Ziel | Hinweise |
| --- | --- | --- |
| Board-Datei, Intent, Lint-Bericht | den lokalen Daemon (`127.0.0.1`) | wie bei jedem copperlint-Tool |
| Der dem Modell gezeigte Zustand (Score, Regelnamen, Bauteilreferenzen, Hinweise, Korrekturtext) | **nur** den von Ihnen konfigurierten Endpunkt | wird vor dem Lauf auf stderr ausgegeben; ein entfernter Endpunkt muss https verwenden |
| API-Schlüssel | den Endpunkt, als Request-Header | aus der von Ihnen angegebenen Variablen gelesen; nie protokolliert oder geschrieben |
| Ausgabe | `COPY` und das Log daneben | die Quell-Board-Datei wird nie geschrieben; Live-Sitzungen ändern sich nur über KiCad-Commits |

Es werden weder eine Board-Datei noch eine Netzliste gesendet: Das Modell sieht die nummerierte Korrekturliste, nicht das Board. Mit `--provider none` verlässt nichts den Rechner.

### Das Log lesen

Jeder Lauf schreibt ein JSON-Lines-Log neben die Kopie (`COPY.agent.jsonl` oder `--log PATH`; bei einer Live-Sitzung ist der
Standard `copperlint-agent-place.jsonl` im aktuellen Ordner). Es ist die Aufzeichnung dessen, was gesendet wurde.

| Eintrag | Felder |
| --- | --- |
| `run` (erster) | Provider, Modell, Endpunkt, Modus, Hybrid, Budgets |
| `turn` (einer pro Modellaufruf) | `turn`, `state_hash`, `score`, `options` (wie viele Korrekturen angeboten wurden), `sent` (die Anfrage: URL, Header-Namen und der exakte JSON-Body), `reply` (der Text des Modells), `tokens`, `picks`, `outcome`, und bei einem Schritt die Scores `preview` und `after` |
| `end` (letzter) | Stopp-Grund, Runden, angewendete und abgelehnte Schritte, unbrauchbare Antworten, Tokens, Laufzeit, Score zu Beginn und am Ende, `solver` (Hybrid) |

`outcome` ist `applied`, `rejected` (mit `why`), `invalid` (die Antwort war unbrauchbar), `stop` oder
`provider_error`. Eine kurze Zusammenfassung:

```bash
python -c "import json,sys; [print(r['turn'], r['outcome'], r.get('why','')) for r in map(json.loads, open(sys.argv[1])) if r['kind']=='turn']" my.agent.kicad_pcb.agent.jsonl
```

Das Log enthält Bauteilreferenzen und Regeltexte Ihres Boards. Es bleibt auf Ihrer Festplatte; löschen Sie es, wenn Sie fertig sind.

## Varianten vergleichen

`scripts/bench_placer_arms.py` führt drei Varianten auf den eingecheckten Boards und auf reduzierten Kopien (kleine Bauteile
außerhalb der Kontur platziert) aus: den Solver allein, die Schleife allein und Hybrid. Es zeichnet Score-Schlüssel, Schritte,
Runden, Tokens und Laufzeit in `bench/results/local/placer_arms.jsonl` (von Git ignoriert) auf und gibt eine Tabelle aus. Standardmäßig
ist der Provider `none`, es läuft also offline, und die Schleifenvariante ist die Baseline „immer Korrektur 0“. Um ein Modell
auszuprobieren, geben Sie die Flags explizit an:

```bash
python scripts/bench_placer_arms.py --provider openai --model qwen2.5:14b-instruct
```

Ein Modell lohnt sich nur, wenn es diese Baseline auf denselben Boards und mit demselben Score-Schlüssel schlägt.

## Siehe auch

- [Warum copperlint](../philosophy.md): die Trennung von Planner und Placer.
- [Placer](placer.md): der deterministische Placer.
- [Daemon und MCP](daemon-mcp.md): die Tools, die beide Wege nutzen.
