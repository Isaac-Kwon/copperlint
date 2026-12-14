"""Small-model evaluation harness for the assembler role: ``python -m copperlint.chat.asm_eval``.

``replay`` sends recorded step cards (a ``copperlint/assembly-steps@0`` JSON-lines file) to a model, one fresh
context per step exactly as the chat does, and measures invalid answers, agreement with the default policy,
tokens and latency. It touches no board, no daemon and no KiCad. The endpoint rules are the chat's: this
machine, a Tailscale peer or https; plain http to another host only with ``--allow-http``.

``record`` writes such a step log from an offline run on a copy of a board, with every option of every step
scored by a roll-out (``copperlint.asm_record``).

Exit codes: 0 ok, 2 usage, 3 endpoint unreachable at the first request, 4 a gate was missed (``--gate``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, TextIO

from copperlint.chat import asm_prompt as ap
from copperlint.chat.decisions import DecisionsChat
from copperlint.chat.providers import ChatProvider, ChatReply, OllamaChat, build_chat_provider
from copperlint.placer_agent.providers import ProviderConfig, ProviderError, estimate_tokens

__all__ = ["RESULT_SCHEMA", "STEPS_SCHEMA", "Unreachable", "load_steps", "main", "replay"]

STEPS_SCHEMA: Final = "copperlint/assembly-steps@0"
RESULT_SCHEMA: Final = "copperlint/assembly-eval@0"
GATE_INVALID_FINAL_MAX: Final = 0.05
GATE_NO_WORSE_MIN: Final = 0.95
"""Proposed acceptance gates (heuristic)."""
REQUEST_TIMEOUT_MAX_S: Final = 120.0
PHASES: Final = ("stage", "floor", "fill")
VOLATILE: Final = ("created", "result_hash", "latency_ms_p50", "latency_ms_p95", "latency_ms")

EXIT_OK, EXIT_USAGE, EXIT_UNREACHABLE, EXIT_GATE = 0, 2, 3, 4

JsonDict = dict[str, Any]


def _map(v: Any) -> Mapping[str, Any]:
    return v if isinstance(v, Mapping) else {}


def _seq(v: Any) -> Sequence[Any]:
    return v if isinstance(v, (list, tuple)) else ()


def _int(v: Any, default: int = 0) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def _num(v: Any) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


class Unreachable(Exception):
    """The endpoint did not answer the first request."""


class UsageError(Exception):
    pass


# --- providers --------------------------------------------------


class MockChat:
    """No network. ``replies`` are used in order, then stop; without them every step answers 0."""

    name = "mock"
    model = "mock"
    endpoint = ""
    transport = "mock"

    def __init__(self, replies: Sequence[str] | None = None) -> None:
        self.replies = list(replies) if replies is not None else None
        self.calls = 0

    def chat(
        self, system: str, messages: Sequence[JsonDict], tools: Sequence[JsonDict], max_tokens: int
    ) -> ChatReply:
        self.calls += 1
        if self.replies is None:
            text = '{"choose": [0]}'
        else:
            text = self.replies.pop(0) if self.replies else '{"choose": "stop"}'
        sent = system + "".join(str(m.get("text", "")) for m in messages)
        return ChatReply(text, "", [], estimate_tokens(sent), estimate_tokens(text))

    def list_models(self) -> list[str]:
        return ["mock"]


class _NoThinkOllama(OllamaChat):
    """Ollama chat that asks for no thinking (the assembler's setting); retried once without when refused."""

    think_off = True

    def _post(self, url: str, headers: dict[str, str], body: JsonDict) -> JsonDict:
        if not (self.think_off and url.endswith("/api/chat")):
            return super()._post(url, headers, body)
        try:
            return super()._post(url, headers, {**body, "think": False})
        except ProviderError as exc:
            if "HTTP 400" in str(exc) and "think" in str(exc):
                self.think_off = False
                return super()._post(url, headers, body)
            raise


def build_provider(args: argparse.Namespace) -> ChatProvider:
    if args.provider == "mock":
        replies: list[str] | None = None
        if args.mock_replies:
            raw = json.loads(Path(args.mock_replies).read_text(encoding="utf-8"))
            if not isinstance(raw, list) or not all(isinstance(r, str) for r in raw):  # pyright: ignore[reportUnknownVariableType]
                raise UsageError("--mock-replies must hold a JSON list of strings")
            replies = list(raw)  # pyright: ignore[reportUnknownArgumentType]
        return MockChat(replies)
    cfg = ProviderConfig(
        provider=args.provider,
        endpoint=args.endpoint,
        model=args.model,
        api_key_env=args.api_key_env,
        timeout_s=min(args.timeout, REQUEST_TIMEOUT_MAX_S),
        allow_http=args.allow_http,
    )
    try:
        if args.provider == "ollama" and args.think == "off":
            return _NoThinkOllama(cfg, num_ctx=args.num_ctx)
        return build_chat_provider(cfg, num_ctx=args.num_ctx)
    except ProviderError as exc:
        raise UsageError(str(exc)) from None


# --- steps file --------------------------------------------------


def load_steps(path: Path) -> tuple[JsonDict, list[JsonDict], str]:
    """``(header, steps, sha256)`` of a step log. Raises ``UsageError`` for a file that is not one."""
    raw = path.read_bytes()
    header: JsonDict | None = None
    steps: list[JsonDict] = []
    for n, line in enumerate(raw.decode("utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            doc = json.loads(line)
        except ValueError:
            raise UsageError(f"{path.name}:{n}: not JSON") from None
        if not isinstance(doc, dict):
            raise UsageError(f"{path.name}:{n}: not a JSON object")
        if doc.get("kind") == "header":  # pyright: ignore[reportUnknownMemberType]
            if doc.get("schema") != STEPS_SCHEMA:  # pyright: ignore[reportUnknownMemberType]
                raise UsageError(f"{path.name}:{n}: schema is not {STEPS_SCHEMA}")
            header = doc  # pyright: ignore[reportUnknownVariableType]
        elif doc.get("kind") == "step":  # pyright: ignore[reportUnknownMemberType]
            if not isinstance(doc.get("card"), dict):  # pyright: ignore[reportUnknownMemberType]
                raise UsageError(f"{path.name}:{n}: a step line needs a card")
            steps.append(doc)  # pyright: ignore[reportUnknownArgumentType]
        else:
            raise UsageError(f"{path.name}:{n}: unknown line kind")
    if header is None:
        raise UsageError(f"{path.name}: no header line")
    return header, steps, hashlib.sha256(raw).hexdigest()


# --- measuring --------------------------------------------------


def no_worse(card: Mapping[str, Any], menu: Sequence[ap.MenuItem], choice: int, default: int) -> bool:
    """Is the choice at least as good as the default policy's? (spec: stage, floor, fill rules)"""
    if choice == default:
        return True
    item = menu[choice]
    phase = card.get("phase")
    if phase == "stage":
        hard = _int(_map(card.get("local")).get("hard"))
        return hard > 0 and item.answer != "accept"
    if phase == "floor" and item.answer == "choose" and default >= 0 and menu[default].answer == "choose":
        cands = {_int(_map(c).get("i")): _map(c) for c in _seq(card.get("candidates"))}

        def key(i: int | None) -> tuple[int, int, float]:
            c = cands.get(i if i is not None else -1, {})
            d = _map(c.get("d"))
            return (_int(c.get("new_hard")), _int(d.get("hard")), _num(d.get("soft")))

        return key(item.index) <= key(menu[default].index)
    return False


def _percentile(values: Sequence[int], p: float) -> int:
    if not values:
        return 0
    s = sorted(values)
    return s[max(0, math.ceil(p * len(s)) - 1)]


def _rate(n: int, d: int) -> float:
    return round(n / d, 4) if d else 0.0


@dataclass(slots=True)
class _Outcome:
    choice: int
    by: str
    invalid_first: bool = False
    invalid_final: bool = False
    abstain: bool = False
    provider_error: bool = False
    over_budget: bool = False
    requests: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    sent: list[JsonDict] = field(default_factory=lambda: [])


def _ask(
    provider: ChatProvider,
    system: str,
    user: str,
    menu: Sequence[ap.MenuItem],
    default: int,
    *,
    num_ctx: int,
    clock: Callable[[], float],
    first_request: bool,
    min_confidence: float = 0.0,
) -> _Outcome:
    out = _Outcome(default, "policy")
    user, ok = ap.fit(system, user, num_ctx, ap.ASM_REPLY_TOKENS)
    if not ok:
        out.over_budget = True
        out.by = "policy:context"
        return out
    if isinstance(provider, DecisionsChat):
        return _decide(provider, system, user, menu, out, clock, first_request, min_confidence)
    messages: list[JsonDict] = [{"role": "user", "text": user}]
    for attempt in range(2):
        out.sent.append({"system": system, "messages": [dict(m) for m in messages]})
        t0 = clock()
        try:
            reply = provider.chat(system, messages, [], ap.ASM_REPLY_TOKENS)
        except ProviderError as exc:
            out.requests += 1
            out.latency_ms += round((clock() - t0) * 1000)
            if first_request and attempt == 0:
                raise Unreachable(str(exc)) from None
            out.provider_error = True
            out.by = "policy:provider"
            return out
        out.requests += 1
        out.latency_ms += round((clock() - t0) * 1000)
        out.tokens_in += reply.input_tokens
        out.tokens_out += reply.output_tokens
        if not reply.text.strip():
            out.provider_error = True
            out.by = "policy:provider"
            return out
        try:
            pick = ap.parse_step_answer(reply.text, menu)
        except ap.ChoiceError as exc:
            if attempt == 0:
                out.invalid_first = True
                messages += [
                    {"role": "assistant", "text": reply.text},
                    {"role": "user", "text": ap.reask_note(str(exc))},
                ]
                continue
            out.invalid_final = True
            out.by = "policy:invalid"
            return out
        if pick is None:
            out.abstain = True
            out.by = "policy:abstain"
            return out
        out.choice, out.by = pick, "model"
        return out
    return out


def _decide(
    provider: DecisionsChat,
    system: str,
    user: str,
    menu: Sequence[ap.MenuItem],
    out: _Outcome,
    clock: Callable[[], float],
    first_request: bool,
    min_confidence: float,
) -> _Outcome:
    """One ``choice`` question to a decision model (as ``AssemblerRun._ask_decider``); an answer below
    ``min_confidence`` counts as an abstain."""
    instructions, state, options = ap.decision_request(system, user, menu)
    out.sent.append({"instructions": instructions, "state": state, "options": options})
    t0 = clock()
    try:
        dec = provider.choose(instructions, state, options)
    except ProviderError as exc:
        out.requests += 1
        out.latency_ms += round((clock() - t0) * 1000)
        if first_request:
            raise Unreachable(str(exc)) from None
        out.provider_error = True
        out.by = "policy:provider"
        return out
    out.requests += 1
    out.latency_ms += round((clock() - t0) * 1000)
    out.tokens_in += dec.reply.input_tokens
    out.tokens_out += dec.reply.output_tokens
    try:
        pick = ap.decision_pick(dec.choice, menu)
    except ap.ChoiceError:
        out.invalid_first = out.invalid_final = True
        out.by = "policy:invalid"
        return out
    if dec.confidence < min_confidence:
        out.abstain = True
        out.by = "policy:unsure"
        return out
    out.choice, out.by = pick, "model"
    return out


def _menu_from(rec: Mapping[str, Any]) -> tuple[ap.MenuItem, ...]:
    items: list[ap.MenuItem] = []
    for m in _seq(rec.get("menu")):
        mm = _map(m)
        idx = mm.get("index")
        items.append(
            ap.MenuItem(
                _int(mm.get("i"), len(items)),
                str(mm.get("text", "")),
                str(mm.get("answer", "")),
                idx if isinstance(idx, int) else None,
            )
        )
    return tuple(items)


def shuffled(menu: Sequence[ap.MenuItem], default: int, seed: str) -> tuple[tuple[ap.MenuItem, ...], int]:
    """The menu in a seeded random order (renumbered) and the new position of the default."""
    order = list(range(len(menu)))
    random.Random(seed).shuffle(order)
    items = tuple(ap.MenuItem(n, menu[k].text, menu[k].answer, menu[k].index) for n, k in enumerate(order))
    return items, (order.index(default) if default >= 0 else -1)


def replay(
    steps: Sequence[Mapping[str, Any]],
    provider: ChatProvider,
    *,
    num_ctx: int = 8192,
    show_default: bool = True,
    as_recorded: bool = False,
    repeat: int = 1,
    limit: int | None = None,
    per_step: bool = False,
    clock: Callable[[], float] = time.perf_counter,
    sent_log: TextIO | None = None,
    steps_file: Mapping[str, Any] | None = None,
    instructions: str = "",
    style: str = ap.DEFAULT_STYLE,
    shuffle: bool = False,
    min_confidence: float = 0.0,
) -> JsonDict:
    """Replay recorded steps against a provider; returns the ``copperlint/assembly-eval@0`` result."""
    system = ap.system_text(instructions, style=style)
    todo = list(steps[:limit] if limit else steps)
    rows: list[JsonDict] = []
    outs: list[tuple[str, _Outcome, bool, bool, bool | None]] = []
    blocked = 0
    first = True
    for rec in todo:
        card = _map(rec.get("card"))
        if as_recorded and rec.get("menu"):
            menu = _menu_from(rec)
            default = _int(rec.get("default"), -1)
        else:
            menu = ap.build_menu(card, show_default=show_default, style=style)
            default = ap.default_index(card, menu)
        if not menu or default < 0:
            blocked += 1
            continue
        if shuffle:
            menu, default = shuffled(menu, default, str(rec.get("step_id")))
        if as_recorded and isinstance(rec.get("sent_text"), str):
            user = str(rec["sent_text"])
        else:
            summary = _map(rec.get("summary"))
            user = ap.render_step(card, summary, menu, style=style)
        for _ in range(repeat):
            o = _ask(
                provider,
                system,
                user,
                menu,
                default,
                num_ctx=num_ctx,
                clock=clock,
                first_request=first,
                min_confidence=min_confidence,
            )
            first = False
            if sent_log is not None:
                for s in o.sent:
                    sent_log.write(json.dumps({"step_id": rec.get("step_id"), **s}, sort_keys=True) + "\n")
            recorded = rec.get("answer")
            agree_rec = (o.choice == recorded) if isinstance(recorded, int) else None
            outs.append(
                (
                    str(card.get("phase")),
                    o,
                    o.choice == default,
                    no_worse(card, menu, o.choice, default),
                    agree_rec,
                )
            )
            if per_step:
                rows.append(
                    {
                        "step_id": str(rec.get("step_id")),
                        "phase": str(card.get("phase")),
                        "choice": o.choice,
                        "default": default,
                        "by": o.by,
                        "invalid_first": o.invalid_first,
                        "no_worse": outs[-1][3],
                        "tokens_in": o.tokens_in,
                        "tokens_out": o.tokens_out,
                        "latency_ms": o.latency_ms,
                    }
                )
    return _result(
        outs,
        rows,
        blocked,
        len(todo),
        provider,
        num_ctx,
        show_default,
        as_recorded,
        repeat,
        per_step,
        steps_file,
    )


def _group(outs: Sequence[tuple[str, _Outcome, bool, bool, bool | None]]) -> JsonDict:
    n = len(outs)
    return {
        "steps": n,
        "invalid_final_rate": _rate(sum(o.invalid_final for _, o, _, _, _ in outs), n),
        "agree_default_rate": _rate(sum(a for _, _, a, _, _ in outs), n),
        "no_worse_rate": _rate(sum(w for _, _, _, w, _ in outs), n),
    }


def _result(
    outs: Sequence[tuple[str, _Outcome, bool, bool, bool | None]],
    rows: list[JsonDict],
    blocked: int,
    n_file_steps: int,
    provider: ChatProvider,
    num_ctx: int,
    show_default: bool,
    as_recorded: bool,
    repeat: int,
    per_step: bool,
    steps_file: Mapping[str, Any] | None,
) -> JsonDict:
    n = len(outs)
    tin = [o.tokens_in for _, o, _, _, _ in outs]
    tout = [o.tokens_out for _, o, _, _, _ in outs]
    lat = [o.latency_ms for _, o, _, _, _ in outs]
    recs = [a for _, _, _, _, a in outs if a is not None]
    metrics: JsonDict = {
        "steps": n,
        "blocked_skipped": blocked,
        "requests": sum(o.requests for _, o, _, _, _ in outs),
        "invalid_first_rate": _rate(sum(o.invalid_first for _, o, _, _, _ in outs), n),
        "invalid_final_rate": _rate(sum(o.invalid_final for _, o, _, _, _ in outs), n),
        "abstain_rate": _rate(sum(o.abstain for _, o, _, _, _ in outs), n),
        "agree_default_rate": _rate(sum(a for _, _, a, _, _ in outs), n),
        "no_worse_rate": _rate(sum(w for _, _, _, w, _ in outs), n),
        "agree_recorded_rate": _rate(sum(recs), len(recs)) if recs else None,
        "tokens_in_mean": round(sum(tin) / n, 1) if n else 0.0,
        "tokens_in_max": max(tin, default=0),
        "tokens_out_mean": round(sum(tout) / n, 1) if n else 0.0,
        "over_budget": sum(o.over_budget for _, o, _, _, _ in outs),
        "provider_errors": sum(o.provider_error for _, o, _, _, _ in outs),
        "latency_ms_p50": _percentile(lat, 0.5),
        "latency_ms_p95": _percentile(lat, 0.95),
    }
    by_phase = {ph: _group([x for x in outs if x[0] == ph]) for ph in PHASES if any(x[0] == ph for x in outs)}
    passed = (
        metrics["invalid_final_rate"] <= GATE_INVALID_FINAL_MAX
        and metrics["no_worse_rate"] >= GATE_NO_WORSE_MIN
    )
    result: JsonDict = {
        "schema": RESULT_SCHEMA,
        "created": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "steps_file": dict(steps_file)
        if steps_file
        else {"name": "", "sha256": "0" * 64, "steps": n_file_steps},
        "endpoint": provider.endpoint,
        "transport": provider.transport,
        "model": provider.model,
        "provider": provider.name,
        "num_ctx": num_ctx,
        "prompt_version": ap.ASM_PROMPT_VERSION,
        "show_default": show_default,
        "as_recorded": as_recorded,
        "repeat": repeat,
        "metrics": metrics,
        "by_phase": by_phase,
        "gates": {
            "invalid_final_rate_max": GATE_INVALID_FINAL_MAX,
            "no_worse_rate_min": GATE_NO_WORSE_MIN,
            "passed": passed,
        },
    }
    if per_step:
        result["per_step"] = rows
    result["result_hash"] = result_hash(result)
    return result


def _strip(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _strip(x) for k, x in v.items() if k not in VOLATILE}  # pyright: ignore[reportUnknownVariableType]
    if isinstance(v, list):
        return [_strip(x) for x in v]  # pyright: ignore[reportUnknownVariableType]
    return v


def result_hash(result: Mapping[str, Any]) -> str:
    """SHA-256 of the result without ``created`` and the latency fields."""
    body = json.dumps(_strip(dict(result)), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


# --- command line --------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="asm_eval", description=__doc__.split("\n\n")[0] if __doc__ else "")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("replay", help="send recorded step cards to a model and measure it")
    r.add_argument("steps", type=Path, metavar="STEPS.jsonl")
    r.add_argument(
        "--provider", choices=("ollama", "openai", "anthropic", "decisions", "mock"), required=True
    )
    r.add_argument("--endpoint", default=None)
    r.add_argument("--model", default=None)
    r.add_argument("--num-ctx", type=int, default=8192)
    r.add_argument("--api-key-env", default=None, metavar="VAR")
    r.add_argument(
        "--allow-http", action="store_true", help="plain http to a host that is not local or Tailscale"
    )
    r.add_argument("--show-default", choices=("on", "off"), default="on")
    r.add_argument(
        "--style", choices=ap.STYLES, default=ap.DEFAULT_STYLE, help="prompt text: v3, v2 or the first (v1)"
    )
    r.add_argument("--shuffle", action="store_true", help="send the options in a seeded random order")
    r.add_argument(
        "--min-confidence",
        type=float,
        default=0.0,
        help="decisions: an answer below this confidence (0..1) counts as an abstain",
    )
    r.add_argument("--think", choices=("off", "default"), default="off", help="Ollama: send think=false")
    r.add_argument("--as-recorded", action="store_true", help="send the recorded text and menu")
    r.add_argument("--limit", type=int, default=None)
    r.add_argument("--repeat", type=int, default=1)
    r.add_argument("--timeout", type=float, default=REQUEST_TIMEOUT_MAX_S)
    r.add_argument("--gate", action="store_true", help="exit 4 when a gate is missed")
    r.add_argument("--per-step", action="store_true")
    r.add_argument("--out", type=Path, default=None, metavar="RESULT.json")
    r.add_argument("--sent-log", type=Path, default=None, metavar="SENT.jsonl")
    r.add_argument("--mock-replies", type=Path, default=None, help="JSON list of replies for --provider mock")
    c = sub.add_parser("record", help="record step cards from a board and score every option")
    c.add_argument("board", nargs="?", type=Path)
    c.add_argument("--out", type=Path, default=None)
    c.add_argument("--intent", type=Path, default=None)
    c.add_argument("--plan", type=Path, default=None)
    c.add_argument("--propose", action="store_true", help="make a new plan, ignore any plan file")
    c.add_argument("--fab", default=None, help="fab profile name or path")
    c.add_argument("--seed", type=int, default=None)
    c.add_argument("--max-steps", type=int, default=100_000, help="stop after this many steps")
    c.add_argument(
        "--horizon",
        type=int,
        default=None,
        metavar="N",
        help="policy steps run after an option before it is scored (default: to the end)",
    )
    return p


def _summary_lines(res: Mapping[str, Any]) -> list[str]:
    m = res["metrics"]
    return [
        f"model {res['model']} at {res['endpoint'] or 'mock'} ({res['transport']}), "
        f"num_ctx {res['num_ctx']}, "
        f"show_default {'on' if res['show_default'] else 'off'}",
        f"steps {m['steps']}, requests {m['requests']}, invalid first {m['invalid_first_rate']:.1%}, "
        f"invalid final {m['invalid_final_rate']:.1%}, abstain {m['abstain_rate']:.1%}",
        f"agree with default {m['agree_default_rate']:.1%}, no worse {m['no_worse_rate']:.1%}",
        f"tokens in mean {m['tokens_in_mean']}, max {m['tokens_in_max']}, "
        f"out mean {m['tokens_out_mean']}; "
        f"latency p50 {m['latency_ms_p50']} ms, p95 {m['latency_ms_p95']} ms; "
        f"over budget {m['over_budget']}, "
        f"provider errors {m['provider_errors']}",
        f"gates ({res['gates']['invalid_final_rate_max']:.0%} invalid, "
        f"{res['gates']['no_worse_rate_min']:.0%} no "
        f"worse): {'passed' if res['gates']['passed'] else 'missed'}",
    ]


def main(argv: Sequence[str] | None = None, *, clock: Callable[[], float] = time.perf_counter) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return EXIT_USAGE if exc.code else EXIT_OK
    if args.cmd == "record":
        from copperlint import asm_record  # reads boards: not imported for replay

        return asm_record.run(args)
    try:
        if args.repeat < 1 or (args.limit is not None and args.limit < 1) or args.num_ctx < 512:
            raise UsageError("--repeat and --limit must be at least 1, --num-ctx at least 512")
        if args.provider != "mock" and args.provider != "anthropic" and not args.endpoint:
            raise UsageError("--endpoint is required (for example http://127.0.0.1:11434)")
        _header, steps, digest = load_steps(args.steps)
        provider = build_provider(args)  # checks the endpoint rules before anything is sent
    except (UsageError, OSError, ValueError) as exc:
        print(f"asm_eval: {exc}", file=sys.stderr)
        return EXIT_USAGE
    show_default = args.show_default == "on"
    todo = steps[: args.limit] if args.limit else steps
    approx = 0
    system = ap.system_text(style=args.style)
    for rec in todo:
        card = _map(rec.get("card"))
        menu = ap.build_menu(card, show_default=show_default, style=args.style)
        approx += len(
            (system + ap.render_step(card, _map(rec.get("summary")), menu, style=args.style)).encode("utf-8")
        )
    n_cards = len(todo) * args.repeat
    print(
        f"Sending {n_cards} step cards (about {approx * args.repeat / 1000:.1f} kB) to "
        f"{provider.endpoint or 'the mock provider'} ({provider.transport})",
        file=sys.stderr,
    )
    sent: TextIO | None = None
    try:
        if args.sent_log:
            sent = args.sent_log.open("w", encoding="utf-8")
        res = replay(
            steps,
            provider,
            num_ctx=args.num_ctx,
            show_default=show_default,
            as_recorded=args.as_recorded,
            repeat=args.repeat,
            limit=args.limit,
            per_step=args.per_step,
            clock=clock,
            sent_log=sent,
            steps_file={"name": args.steps.name, "sha256": digest, "steps": len(steps)},
            style=args.style,
            shuffle=args.shuffle,
            min_confidence=args.min_confidence,
        )
    except Unreachable as exc:
        print(f"asm_eval: endpoint unreachable: {exc}", file=sys.stderr)
        return EXIT_UNREACHABLE
    finally:
        if sent is not None:
            sent.close()
    res["result_hash"] = result_hash(res)
    if args.out:
        args.out.write_text(json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for line in _summary_lines(res):
        print(line)
    if args.gate and not res["gates"]["passed"]:
        return EXIT_GATE
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
