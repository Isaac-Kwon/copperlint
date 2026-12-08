# Placer agent

copperlint splits [planning from placing](../philosophy.md): the planner decides what the board needs and records it
as approved design intent, and the placer only moves parts until the lint report is better. The placer needs no
judgment of its own, so it can be the [deterministic placer](placer.md), a coding agent, or a small local model.
This page covers the last two: the **copperlint-placer** skill for Claude Code, and `copperlint agent-place`, a
harness that lets a cheaper or local model do the same work through a bounded choice.

Both go through the same [daemon and MCP tools](daemon-mcp.md), so every step is previewed, can be undone in KiCad,
and is judged by the same report.

## Claude Code with the skill

The repository ships a skill at `skills/copperlint-placer/SKILL.md`. It teaches the loop: attach to a session, read
the report fixable-first, preview, apply with `expected_state_hash`, group steps in a transaction, run the placer
(`run_placer`) when many parts are far off, stop on clear criteria, and report back. It also lists the traps that
cost earlier agent runs the most time.

```bash
# once: give Claude Code the tools and the skill
claude mcp add copperlint -- copperlint mcp-stdio
mkdir -p ~/.claude/skills && cp -r skills/copperlint-placer ~/.claude/skills/
```

Then ask, for example: "Place the decoupling caps and clear the HARD findings on this board; the intent is approved."
The skill never edits intent, locks or routing, and never writes your board file: live changes are KiCad commits you
can undo, and an offline session writes a separate copy.

## A local or cheaper model with `agent-place`

```bash
copperlint agent-place BOARD -o COPY [--hybrid] [--provider none|openai|anthropic] [--model NAME]
                       [--endpoint URL] [--api-key-env NAME] [--max-turns N] [--max-tokens N] [--wall-s S]
copperlint agent-place --session s1 [--provider ...]     # attach to a live (or offline) session
```

The model never writes a coordinate and never sees a tool it could misuse. Each turn the harness reads the report
and shows the model a compact state: the score key and the top fixable findings, each with the fixes copperlint
itself enumerated.

```text
Turn 1 of 20. Score: HARD 6 (161.6 mm), SOFT 293.549. Lower is better.
Fixes:
[0] GROUP HARD HARD-OUTLINE 161.6 | move_inward C1 dx_mm=-28.501,dy_mm=0.0; move_inward C9 ...; +2 more
[1] HARD HARD-OUTLINE 28.5 | C1 pad copper extends 28.5 mm beyond the board edge. | move_inward C1 ...
[7] SOFT PROX-CRIT 134.425 | Put load cap C2 beside Y1 on the same side ... | place_adjacent C2 target_ref=Y1,...
Reply with {"choose": [indices]} or {"choose": "stop"}.
```

The model answers with one fix number, a short list (at most three, never two that move the same part) or `stop`.
Anything else is sent back once or twice with the reason, then the run ends. The harness does the rest:

1. It previews the chosen fixes. A step is applied only if the score key improves, compared in this order: HARD
   count, HARD magnitude, SOFT cost. A step that would raise HARD is always refused.
2. It applies the step inside a transaction with the `state_hash` it just read, checks the result again, and rolls
   back if the board is not better than the preview promised.
3. A rejected fix is not offered again until a step is applied, and the run stops after four rejections in a row.

The run also stops when the model says `stop`, when no fix is left (SOFT findings under `--min-cost`, default 1.0,
are not offered), or on a budget: `--max-turns` (20), `--max-tokens` (60000, input plus output), `--wall-s` (600).
The exit code is 1 if HARD findings remain and 0 otherwise.

### Providers and configuration

| Provider | Wire format | Use for |
| --- | --- | --- |
| `none` (alias `mock`) | no network; always picks fix 0 | tests, and the baseline a real model has to beat |
| `openai` | OpenAI-compatible `POST {endpoint}/chat/completions` | Ollama, LM Studio, vLLM, OpenAI |
| `anthropic` | Anthropic Messages `POST {endpoint}/v1/messages` | Claude models |

Flags win over environment variables. The API key is never a flag value or a file entry: you give the **name** of
the environment variable that holds it.

| Flag | Variable | Default |
| --- | --- | --- |
| `--provider` | `COPPERLINT_AGENT_PROVIDER` | `none` |
| `--endpoint` | `COPPERLINT_AGENT_ENDPOINT` | `http://127.0.0.1:11434/v1` (openai), `https://api.anthropic.com` (anthropic) |
| `--model` | `COPPERLINT_AGENT_MODEL` | required for a real provider |
| `--api-key-env` | `COPPERLINT_AGENT_API_KEY_ENV` | none for openai; `ANTHROPIC_API_KEY` for anthropic |

Example with [Ollama](https://ollama.com), after `ollama pull qwen2.5:14b-instruct`:

```bash
export COPPERLINT_AGENT_PROVIDER=openai
export COPPERLINT_AGENT_ENDPOINT=http://127.0.0.1:11434/v1
export COPPERLINT_AGENT_MODEL=qwen2.5:14b-instruct
copperlint agent-place my.kicad_pcb -o my.agent.kicad_pcb --max-turns 15
```

LM Studio is `http://127.0.0.1:1234/v1`; a vLLM server is whatever `--port` you gave it, with `/v1`. A model that
reasons at length may need `--max-tokens` raised. Requests are not streamed; OpenAI-compatible requests use temperature 0.

### Hybrid mode

```bash
copperlint agent-place my.kicad_pcb -o my.agent.kicad_pcb --hybrid --place-mode scratch --seed 1
```

`--hybrid` runs the deterministic placer first (the same code as `copperlint place`; its result goes to
`COPY.place.json`), opens the result as the session and lets the model polish what is left. Use it when the board is
far from placed: the solver moves many parts cheaply and the model only has a few choices to make. `--place-mode`,
`--seed` and `--place-budget` configure the placer. Hybrid needs an offline `BOARD`.

### What gets sent where

| Data | Goes to | Notes |
| --- | --- | --- |
| Board file, intent, lint report | the local daemon (`127.0.0.1`) | as for every copperlint tool |
| The state shown to the model (score, rule names, part references, hints, fix text) | **only** the endpoint you configured | printed on stderr before the run; a remote endpoint must use https |
| API key | the endpoint, as a request header | read from the variable you named; never logged or written |
| Output | `COPY` and the log, beside it | the source board is never written; live sessions change only through KiCad commits |

No board file and no netlist is sent: the model sees the numbered fix list, not the board. With `--provider none` nothing leaves the machine.

### Reading the log

Every run writes a JSON-lines log beside the copy (`COPY.agent.jsonl`, or `--log PATH`; for a live session the
default is `copperlint-agent-place.jsonl` in the current folder). It is the "what was sent" record.

| Record | Fields |
| --- | --- |
| `run` (first) | provider, model, endpoint, mode, hybrid, budgets |
| `turn` (one per model call) | `turn`, `state_hash`, `score`, `options` (how many fixes were offered), `sent` (the request: URL, header names, and the exact JSON body), `reply` (the model's text), `tokens`, `picks`, `outcome`, and for a step `preview` and `after` scores |
| `end` (last) | stop reason, turns, steps applied and rejected, unusable replies, tokens, wall time, score start and end, `solver` (hybrid) |

`outcome` is `applied`, `rejected` (with `why`), `invalid` (the reply could not be used), `stop` or
`provider_error`. A quick summary:

```bash
python -c "import json,sys; [print(r['turn'], r['outcome'], r.get('why','')) for r in map(json.loads, open(sys.argv[1])) if r['kind']=='turn']" my.agent.kicad_pcb.agent.jsonl
```

The log holds part references and rule text from your board. It stays on your disk; delete it when you are done.

## Comparing arms

`scripts/bench_placer_arms.py` runs three arms on the committed boards and on stripped copies (small parts moved off
the outline): the solver alone, the loop alone, and hybrid. It records the score key, steps, turns, tokens and wall
time to `bench/results/local/placer_arms.jsonl` (git-ignored) and prints a table. By default the provider is `none`,
so it runs offline and the loop arm is the "always fix 0" baseline. To try a model, give the flags explicitly:

```bash
python scripts/bench_placer_arms.py --provider openai --model qwen2.5:14b-instruct
```

A model earns its place only if it beats that baseline on the same boards and the same score key.

## Related

- [Why copperlint](../philosophy.md): the planner and placer split.
- [Placer](placer.md): the deterministic placer.
- [Daemon and MCP](daemon-mcp.md): the tools both paths use.
