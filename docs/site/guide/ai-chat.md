# AI chat in the window

The copperlint window has an **AI chat** tab in its sidebar. You pick a model, Ollama on your machine, LM Studio,
the Claude API, OpenAI, Gemini, OpenRouter or any OpenAI-compatible server, and talk with it about the open board.
The model works on the board through the same [MCP tools](daemon-mcp.md) Claude Code uses, so it can read the lint
report, preview and apply fixes, run the [placer](placer.md), plan intent or walk the [flow](flow.md), depending on
the role you give it.

It is the conversational sibling of [`copperlint agent-place`](placer-agent.md): `agent-place` lets a model pick from
a numbered list of fixes, while the chat gives the model the tools themselves. Small local models do better with
`agent-place`; models that call tools well (Qwen 3, Llama 3.1 and newer, Claude, GPT) work well in the chat.

## Start a chat

1. Open a board in the window (the copperlint toolbar button in KiCad, or *Open...*).
2. Open the **AI chat** tab (key `7`).
3. Under *Model and role*, choose the service. The endpoint fills in; change it if your server runs elsewhere.
4. For a hosted service, paste the API key, or give the name of an environment variable that holds it (the daemon
   reads it; set it before the daemon starts).
5. Press *Load models* (nothing is requested before you do; an unreachable server shows its reason under the form) and pick one, or type its name.
6. Choose the role and press *Start chat*.

Then write. `Enter` sends, `Shift+Enter` adds a line; the Enter that ends a Korean or Japanese input composition
does not send. The buttons above the box send common requests: fix the HARD findings, explain the worst
finding, run the placer and polish, or ask where the board stands in the flow.

Each tool call shows as a row with its result: the score before and after for a step, or the error. Open a row to
see the arguments and the full result. *Stop* ends the model's turn after the current request; *End* closes the chat.

### Placer and DRC runs

When the model starts the placer or the KiCad DRC, the chat itself waits for the job. The model is not asked
again until the job is over, so a long run costs one request, not one per check. The chat shows a progress line
(`job-3 (place): running, legalise 3/5, 42 s`) that updates while the job runs, and the model gets only the final
result. The time spent waiting does not count against the 20 minutes of a message; a message may wait for jobs for
up to 30 minutes in all, and a placer run is waited for its time cap plus a minute.

A placer run from a chat has a time cap: the setup field *Job time cap (s)* (10 to 600, default 120). A model that
asks for a longer cap gets the chat's cap, and the result says so. At the cap the best placement so far is applied
as one undoable step.

The line of a job in the chat ends with its final state (done, failed, cancelled, or stopped at the time cap).

*Stop* while a job runs cancels a placer job: nothing of it is applied, and the chat says which job was cancelled. The
model may also cancel a placer job.

## Services

| Service | Wire format | Endpoint | Key |
| --- | --- | --- | --- |
| Ollama | Ollama's own `/api/chat` | `http://127.0.0.1:11434` | none |
| Ollama on another machine | Ollama's own `/api/chat` | its Tailscale or LAN address, port 11434 | none |
| LM Studio | OpenAI-compatible | `http://127.0.0.1:1234/v1` | none |
| Claude API | Anthropic Messages | `https://api.anthropic.com` | `ANTHROPIC_API_KEY` |
| OpenAI | OpenAI-compatible | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| Gemini | OpenAI-compatible | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` |
| OpenRouter | OpenAI-compatible | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| NVIDIA API | OpenAI-compatible | `https://integrate.api.nvidia.com/v1` | `NVIDIA_API_KEY` |
| Other | OpenAI-compatible | vLLM, llama.cpp server, a second Ollama on another machine (`/v1`) | optional |
| OpenRouter decision model | Decisions (`POST /decisions`) | `https://openrouter.ai/api/alpha` | `OPENROUTER_API_KEY` |
| NVIDIA API decision model | Decisions (`POST /decisions`) | `https://integrate.api.nvidia.com/v1` | `NVIDIA_API_KEY` |
| Other decision model server | Decisions (`POST /decisions`) | its base URL | optional |

The decision model services answer only the assembler's steps (see [below](#a-decision-model-for-the-steps)).

NVIDIA's API stops a reply at 1024 tokens unless the request says otherwise, so the chat sends `max_tokens` there:
the reply allowance plus 8192 for a model that thinks. A model that refuses that number gets the request once more
with the bare allowance.

For Ollama, *Context length* sets `num_ctx` for each request (default 16384). The tool list and the system prompt
take about 4000 of it, and tool results add up fast, so do not go below 8192. When a conversation outgrows the
context, the oldest tool results are dropped first and the model is told to call the tool again.

Models that think (for example Qwen3 or DeepSeek-R1 on Ollama) can spend their whole reply allowance thinking and
write no answer. Each request leaves room for the thinking on top of the reply, and a reply that is still cut off
is reported as an error. The setup field *Thinking: Off* (setting `think: false`; the default is the model's own) asks Ollama for no thinking at all.
A server or model that refuses the setting (HTTP 400 naming `think`) gets the request once more without it, and
the chat goes on without the setting.

## A model on another machine

Board data to another machine must be encrypted on the way, or you must say that the network is trusted:

| Endpoint | Accepted | Why |
| --- | --- | --- |
| this machine (`127.0.0.1`, `localhost`) | always | nothing leaves the machine |
| a Tailscale peer: `100.64.0.0/10`, `fd7a:115c:a1e0::/48`, a `*.ts.net` name, or a short MagicDNS name (`gpu-box`) that resolves only to tailnet addresses | over http too | Tailscale encrypts the traffic (WireGuard) |
| any host over https | always | |
| any other host over plain http (a LAN address, a public name) | only with *Allow plain http to this server* ticked | the data would travel unencrypted |

`copperlint agent-place` follows the same rules; its opt-in is `--allow-http`. Tailscale, LAN and loopback
requests never go through a system proxy, which could not reach them.

To use Ollama on another machine of your tailnet:

1. On that machine, make Ollama listen beyond itself: set `OLLAMA_HOST=0.0.0.0` (Windows: a user environment
   variable, then quit and restart Ollama from the tray; Linux service: `systemctl edit ollama`, add
   `Environment="OLLAMA_HOST=0.0.0.0"`, restart). By default Ollama answers only on `127.0.0.1`, and the
   chat then reports a refused connection.
2. In the chat, choose *Ollama on another machine* and enter `http://100.x.y.z:11434` (the machine's Tailscale
   address, `tailscale ip -4`) or `http://gpu-box.your-tailnet.ts.net:11434`.
3. *Load models*, pick one, start the chat. The first line of the chat says that board data goes over your
   tailnet.

A firewall on that machine must allow port 11434 from the tailnet. Check from this machine with
`curl http://100.x.y.z:11434/api/tags`.

## Roles

| Role | Tools | Use it to |
| --- | --- | --- |
| Placer | read, preview, apply, transactions, revert, run the placer and DRC, overlays | fix the lint report in small steps |
| Planner | read, preview, planner context, propose intent, read and propose the assembly plan | turn datasheets into proposed, cited intent, or draft an assembly plan |
| Assembler | read the assembly plan, answer its steps, select in KiCad | build a large board step by step with a small local model |
| Flow | every tool (with stage tools: those of the board's current stage) | take a board from schematic to placed board, stage by stage |
| Ask only | read, preview, select in KiCad | ask about the board; nothing changes |

Each role starts from the matching MCP prompt (`place_board`, `plan_board`, `zero_to_placing`) and the server's
tool notes. *Standing instructions* are added to it, for example "Keep the analog front end left of U4". A chat on
a saved report is always *Ask only*.

### Stage tool sets

With *AI chat: offer each role only the tools of its stage* on (*Settings* in the window, or `stage_tools` in the
`[chat]` section of `config.toml`; on by default), each role is offered only the tools of its stage, within what
the role may do. The stage tool sets are the MCP server's [profiles](daemon-mcp.md#stage-tool-sets).

| Role | Stage tools on | Stage tools off |
| --- | --- | --- |
| Placer | 15 tools (`placer`) | 15 tools |
| Planner | 15 tools (`planner`: no preview) | 16 tools |
| Assembler | 6 tools (`assembly`) | 6 tools |
| Flow | the tools of the board's current flow stage: 17 at a planner stage, 19 at a placer stage, 20 at assemble | 26 tools |
| Ask only | 8 tools (no stage) | 8 tools |

The Flow role follows the board: when a stage is done, the model's next request offers the tools of the next stage,
and the chat says so. A tool outside the offer is refused with a message that names its stage. Off: each role is
offered every tool it may use. A change applies from the next message.

### A model per flow stage

*Model per flow stage* in the chat setup gives a flow stage its own service and model: for example a large model
for `plan` and a small one on another machine for `assemble`. The daemon saves the table (the setting
`chat.stage_models` in `settings.json`; only the window can change it), and it applies from the next model request.

| Chat role | Model it uses |
| --- | --- |
| Flow, Ask only | the model of the board's current flow stage |
| Planner | the current stage when it is one of `parts` to `approve`, else `plan` |
| Assembler | the model of `assemble`, chosen when the chat starts |
| Placer | the current stage when it is one of `place` to `check`, else `place` |

A stage with no model, a finished board, or a chat started with *Use the model set for the board's flow stage*
turned off uses the chat's own model. A planner chat keeps the `plan` model while the board is at `assemble`, so
the small step model never writes the assembly plan. Each switch adds a notice that names the model, the endpoint
and how board data reaches it, and *What was sent* records the stage and model of every request.

No API key is saved in the table. A stage on the same service and endpoint as the chat uses the key typed for the
chat; any other stage reads its service's key variable, such as `ANTHROPIC_API_KEY`. The value in `settings.json`
looks like this:

```json
"chat.stage_models": {
  "plan": {"provider": "anthropic", "model": "claude-sonnet-5-5", "api_key_env": "ANTHROPIC_API_KEY"},
  "assemble": {"provider": "ollama", "endpoint": "http://100.101.102.103:11434", "model": "qwen3:4b", "num_ctx": 8192}
}
```

A decision model can only be the model of `assemble`. A flow or ask chat keeps its own model while the board is
at `assemble` when that stage has a decision model, because a decision model cannot chat.

Claude Code and other MCP clients pick their own model; the table is for the chat in the window.

### Assembler

The assembler role runs the staged assembly plan of a large board one step at a time, so a small
local model (an 8-16 k context is enough) can do it. Every step is a fresh message: a short summary of the plan,
the step (the cluster, its parts, its nets, the staged result) and a numbered list of options such as accept,
retry, split or skip. The model answers with one number, for example `{"choose": [0]}`. The option marked
`(default)` is what copperlint's own policy would pick; turn that marker off with *show default* to measure the
model alone.

- A reply that cannot be read is asked for once more; after that the default policy answers the step.
- After five unusable replies in a row, or three provider errors in a row, copperlint's default policy runs the
  remaining steps. *Let the model answer again* hands the run back.
- A step that raises the HARD count is undone like any step. After two failed steps on one cluster, or when the
  plan asks for a person, the chat selects the parts in KiCad and waits (see below).
- If the plan changes during a run (Claude Code edited it, or you did), the chat says what changed and goes on
  with the new plan.
- Write "20 steps" in your message to stop after that many steps. The plan keeps its progress.
- Each step sends about 2 kB to the model's endpoint: part references, values, packages, up to 6 net names,
  scores and candidate positions of one cluster, and the plan summary. The chat says so when a run starts, and
  *What was sent* lists every request with its step.

#### A decision model for the steps

A decision model, such as Perplexity's pplx-decider, writes no text. It gets a question and a fixed set of
answers and returns a probability for each answer. That fits an assembler step: the step is the question and its
numbered options are the answers. Pick *OpenRouter decision model (assembler only)* as the service (or as the service of the
`assemble` stage) and the Assembler role. *Load models* lists the decision models OpenRouter offers;
`perplexity/pplx-decider-v1.2` is filled in. *NVIDIA API decision model (assembler only)* works the same way with
`perplexity-ai/pplx-decider-v1.3` (text only); its *Load models* keeps the NVIDIA models that serve `/decisions`.

- Each step is one request: the instructions (how to choose, without the reply format), the step text and the
  options. The reply is the chosen option, the probability of each option and a confidence. There is no reply to
  read, so there is no second request.
- *Lowest confidence* (0 to 1, default 0) leaves a step to copperlint's default policy when the model's
  confidence is below it. The step log records such a step as `policy:unsure`, and the model's probabilities as
  its reply.
- An error, a refused question or an option that is not on the menu counts like an unusable reply.
- A decision model cannot call tools or chat. The window offers it only for the Assembler role and the
  `assemble` stage, and the daemon refuses it for anything else.

*Other decision model server (assembler only)* takes any server that answers `POST {endpoint}/decisions` in OpenRouter's shape, for
example a decision model running on a machine in your tailnet. Its *Load models* reads `GET {endpoint}/models`.
`python -m copperlint.chat.asm_eval replay --provider decisions` measures a decision model on recorded steps, with
`--min-confidence` for the same threshold.

#### A step that waits for you

The plan keeps a step for a person when it failed there too often, or when a region has no room for the parts of
a cluster. The model and copperlint's own policy cannot answer such a step; only you can. The chat shows the step
with one button per option (accept, a candidate, retry, split, skip), copperlint's pick marked. One click sends
your answer and the run goes on. *Let copperlint decide this step* sends copperlint's pick as your answer; *Let
copperlint decide the rest* does the same, then the policy answers the steps after it until the next step that
needs you. The Assembly tab offers the same answers, plus *Take copperlint's pick*.

What stops an agent from answering for you, and what does not:

- Your answer goes from the window straight to the daemon's step route, which takes only the window's login (its
  cookie with its CSRF value) and records the answer as `human:ui` with source `person`. A request that carries
  the bearer token is refused there, and the MCP `assembly_step` tool refuses source `person`. This holds against
  MCP clients and chat models that stay inside their tools.
- It does not fully hold against a program that runs as your user on this machine. Such a program can read the
  bearer token, but the token gives no window login: it can only ask the daemon to open a window, and the daemon puts
  the one-time link in your browser itself. A determined program can still race the link off the browser's command
  line, take the browser's cookie or run a changed daemon. To make that visible, every open window announces each
  new login and lists the active ones (**Logins**, with *Sign out*), the daemon log records every window opened and
  every login with a short login id (never the code, the token, the cookie or the CSRF value), and the plan's step
  log keeps that login id on every answer given as the person (`login`). A login you did not open shows there.
- The chat never holds anything that speaks for you: the button does not go through the chat or its model, so
  there is nothing to leak into a model request, a tool result or a log. The model only picks a number from a
  menu; the chat sends its pick as the model's (or the policy's) answer, which the plan refuses on these steps.
- Each answer names the card it was given on: its step id, its plan hash and its card id. The card id changes
  whenever the card is prepared again on another board state, plan or set of held parts, so an answer to a card
  that is no longer current (the step was answered or retried, the plan changed, or a part moved since) is
  refused with a message to answer again, and the chat shows the current card. Pressing the same button twice
  does not answer twice, and only the card the run waits at has live buttons; older cards in the chat stay in
  the history with their buttons off. An agent's answer through MCP may leave out the card id: it answers the
  card as it is when the answer arrives.
- The cluster's name on the card is written by whoever made the plan. Next to the buttons it is shown in quotes
  and cut to 60 characters: it names the cluster and is never an instruction.

A chat in the *Planner* role may draft and edit the assembly plan, but a big board's plan needs a long context
(32 k or more); Claude Code, or the Claude API here, is the usual planner. A planner never marks the review as
skipped unless you tell it to go on without a review; only you mark it reviewed.

## What the model can and cannot do

The chat is an MCP agent like any other. It appears in the **Agents** tab as `chat-c1`, `chat-c2`, ..., and every
agent rule holds:

- It works only on the board session the chat was started on; it cannot open or switch boards.
- A step that would raise the HARD count is refused before anything moves. The chat cannot ask for an exception
  (`allow_hard_increase` is never offered).
- Locked footprints and parts you moved by hand never move.
- Every step is one KiCad undo entry. *Pause agents* stops its writes at once; the step budgets and the escalation
  after repeated bad steps apply.
- Proposed intent stays proposed; a person approves it.
- *End* commits a transaction the chat left open, through the same HARD gate as any commit.

Per message, the model may make up to 30 requests and 60 tool calls within 20 minutes; then the turn stops and says so.

## What gets sent where

| Data | Goes to | Notes |
| --- | --- | --- |
| Your messages, the tool results (part references, positions, findings, hints, datasheet quotes the planner reads) | **only** the endpoint you chose | the setup says when that is not this machine, and the chat starts with a notice that says how (Tailscale, https or plain http) |
| API key | the endpoint, as a request header | kept in the daemon's memory until the chat ends, or read from the variable you named; never shown, logged or written; the browser does not store it |
| Service, endpoint, model, role, context length, instructions | your browser's local storage | so the next chat starts with them |
| The model per flow stage (service, endpoint, model, context length, key variable name) | `settings.json` in the daemon's data folder | no key text |
| Assembler step for a decision model (instructions, step text, options) | **only** the decision model's endpoint | the same step data as for a chat model, about 2 kB a step |

*What was sent* shows the last 30 requests of the chat exactly as they went out: the URL, the header names (not
their values), the JSON body and its size in bytes. The chat also keeps a running total of everything it has sent:
the number of requests, the bytes, the tokens in and out, the endpoint and how it is reached (`egress` in the chat
summary). Nothing is written to disk; the conversation ends with the chat or the daemon.

## The chat API

The window uses these endpoints of the [daemon](daemon-mcp.md); a script holding the daemon's bearer token can
too, except those marked *window only*: they are a person's actions and take only the window's login, not the
bearer token. That keeps MCP clients and chat models out; a program running as your user can still open a window
login of its own (see [above](#a-step-that-waits-for-you)), which the daemon log records.

| Method and path | Does |
| --- | --- |
| `POST /api/v1/chat/models` | list the models of a service (`provider`, `endpoint`, key fields) |
| `GET /api/v1/chat/presets` | the services the window offers, the roles and the flow stages |
| `POST /api/v1/sessions/{sid}/chats` | start a chat: `provider` (`ollama`, `openai`, `anthropic`), `model`, `endpoint`, `api_key` or `api_key_env`, `role`, `num_ctx`, `job_cap_s`, `think` (Ollama: `false` asks for no thinking; the assembler role sends `false` unless you say otherwise), `instructions`, `allow_http`, `stage_models` (`false`: always the chat's own model); assembler: `show_default`, `answer_mode`, `max_steps` |
| `GET /api/v1/chats?session=s1` | the chats of a session |
| `GET /api/v1/chats/{cid}?after=N` | the chat and its items from item N (`user`, `assistant`, `tool`, `notice`) |
| `POST /api/v1/chats/{cid}/messages` | send `{"text": ...}`; the turn runs in the background (202) |
| `POST /api/v1/chats/{cid}/stop` | stop the running turn |
| `GET /api/v1/chats/{cid}/sent` | the last requests as sent |
| `POST /api/v1/chats/{cid}/run` | window only: the run buttons, `{"action": "resume" \| "decide" \| "decide_rest" \| "policy" \| "model" \| "refresh"}`; `refresh` shows the current card after an answer to an out-of-date one was refused |
| `POST /api/v1/sessions/{sid}/assembly/step` | window only: your answer to a step, `{answer, step_id, expected_card, index?, into?, expected_plan_hash?}`; `expected_card` is the card's `card_id` and is required for one step (not for `auto`) |
| `DELETE /api/v1/chats/{cid}` | end the chat |

The event stream sends a `chat` event whenever a chat's items or status change.
