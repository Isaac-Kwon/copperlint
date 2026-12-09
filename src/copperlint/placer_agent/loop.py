"""The bounded placement loop.

Each turn the model sees the score key and a short numbered list of fixes taken from the lint report, and
answers with indices or ``stop``. The harness (not the model) previews, applies only a step that improves the
score key, and rolls back anything else. A step that would raise HARD is always refused. The model never
writes a coordinate and never sees a tool it could misuse.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from copperlint.placer_agent.providers import Provider, ProviderError
from copperlint.placer_agent.toolclient import ToolError, Tools

JsonDict = dict[str, Any]
EPS = 1e-6

SYSTEM_PROMPT = (
    "You assist a PCB placement tool. A lint report lists problems, each with fixes the tool can run. "
    "You only choose among the numbered fixes you are given; you cannot invent moves or coordinates.\n"
    "Prefer fixes for HARD findings, then SOFT findings with the largest cost. A group fix repairs "
    "several parts at once and is usually better than its single fixes. Choose at most {max_picks} "
    "options per turn, and never two that move the same part.\n"
    "The tool previews every choice and undoes any that does not improve the score, so a wrong choice only "
    "costs a turn. Choose stop when no listed fix is worth applying.\n"
    'Answer with one JSON object and nothing else: {{"choose": [3]}} or {{"choose": [0, 2]}} or '
    '{{"choose": "stop"}}.'
)


@dataclass(slots=True)
class Budgets:
    max_turns: int = 20
    max_tokens: int = 60_000
    wall_s: float = 600.0
    top: int = 8
    min_cost: float = 1.0
    max_picks: int = 3
    max_invalid: int = 2
    max_rejects: int = 4
    reply_tokens: int = 300


@dataclass(slots=True)
class Option:
    index: int
    kind: str  # "fix" | "group"
    rule: str
    tier: str
    size: float
    refs: list[str]
    hint: str
    actions: list[JsonDict]

    @property
    def sig(self) -> str:
        return json.dumps(self.actions, sort_keys=True)

    def line(self) -> str:
        do = "; ".join(_action_text(a) for a in self.actions[:4])
        if len(self.actions) > 4:
            do += f"; +{len(self.actions) - 4} more"
        head = (
            f"[{self.index}] {'GROUP ' if self.kind == 'group' else ''}{self.tier} {self.rule} {self.size:g}"
        )
        return f"{head} | {self.hint} | {do}" if self.hint else f"{head} | {do}"


def _action_text(a: JsonDict) -> str:
    args = a.get("args", {})
    ref = args.get("ref")
    rest = ",".join(f"{k}={v}" for k, v in sorted(args.items()) if k != "ref")
    return f"{a.get('tool')} {ref or ''}{' ' + rest if rest else ''}".strip()


def score_of(doc: JsonDict | None) -> JsonDict:
    s = doc or {}
    return {
        "hard": int(s.get("hard", 0)),
        "hard_magnitude_mm": float(s.get("hard_magnitude_mm", 0.0)),
        "soft_cost": float(s.get("soft_cost", 0.0)),
    }


def score_key(s: JsonDict) -> tuple[int, float, float]:
    return (s["hard"], s["hard_magnitude_mm"], s["soft_cost"])


def hard_raised(before: JsonDict, after: JsonDict) -> bool:
    return after["hard"] > before["hard"] or (
        after["hard"] == before["hard"] and after["hard_magnitude_mm"] > before["hard_magnitude_mm"] + EPS
    )


def improves(before: JsonDict, after: JsonDict) -> bool:
    """Strictly better on the score key (HARD count, HARD magnitude, SOFT cost), compared in that order."""
    if after["hard"] != before["hard"]:
        return after["hard"] < before["hard"]
    if abs(after["hard_magnitude_mm"] - before["hard_magnitude_mm"]) > EPS:
        return after["hard_magnitude_mm"] < before["hard_magnitude_mm"]
    return after["soft_cost"] < before["soft_cost"] - EPS


def build_options(report: JsonDict, budgets: Budgets, rejected: set[str]) -> list[Option]:
    """Numbered fixes from one report page: group fixes first, then the single fixes in report order."""
    violations: list[JsonDict] = [v for v in report.get("violations", []) if isinstance(v, dict)]
    by_rule: dict[str, list[JsonDict]] = {}
    for v in violations:
        by_rule.setdefault(str(v.get("rule")), []).append(v)
    out: list[Option] = []

    def add(
        kind: str, rule: str, tier: str, size: float, refs: list[str], hint: str, actions: list[JsonDict]
    ) -> None:
        opt = Option(len(out), kind, rule, tier, size, refs, hint, actions)
        if opt.sig not in rejected and not any(o.sig == opt.sig for o in out):
            out.append(opt)

    for g in report.get("group_fixes", []) or []:
        rule = str(g.get("rule"))
        members = by_rule.get(rule, [])
        tier = str(members[0].get("tier", "HARD")) if members else "HARD"
        size = round(sum(float(m.get("magnitude_mm", m.get("cost", 0.0))) for m in members), 3)
        acts = [a for a in g.get("actions", []) if isinstance(a, dict)]
        if acts:
            add("group", rule, tier, size, [str(r) for r in g.get("refs", [])], "", acts)
    for v in violations:
        tier = str(v.get("tier", "SOFT"))
        size = float(v.get("magnitude_mm", v.get("cost", 0.0)))
        if not v.get("fixable") or (tier != "HARD" and size < budgets.min_cost):
            continue
        for fx in v.get("fix", []) or []:
            if not isinstance(fx, dict) or fx.get("executable") is False or "tool" not in fx:
                continue
            add(
                "fix",
                str(v.get("rule")),
                tier,
                size,
                [str(r) for r in v.get("refs", [])],
                str(v.get("hint", ""))[:160],
                [{"tool": fx["tool"], "args": fx.get("args", {})}],
            )
    return out


def render_state(score: JsonDict, options: Sequence[Option], turn: int, budgets: Budgets, note: str) -> str:
    lines = [
        f"Turn {turn} of {budgets.max_turns}. Score: HARD {score['hard']} "
        f"({score['hard_magnitude_mm']:g} mm), SOFT {score['soft_cost']:g}. Lower is better.",
    ]
    if note:
        lines.append(f"Last turn: {note}")
    lines.append("Fixes:")
    lines += [o.line() for o in options]
    lines.append('Reply with {"choose": [indices]} or {"choose": "stop"}.')
    return "\n".join(lines)


class ChoiceError(ValueError):
    pass


_KEYS = ("choose", "choice", "pick", "fix", "fixes", "indices", "answer")
_BARE = re.compile(r"^\[?\s*\d+(\s*,\s*\d+)*\s*\]?$")


def parse_choice(text: str, n_options: int, max_picks: int) -> list[int] | None:
    """Indices chosen, ``None`` for stop. Raises ``ChoiceError`` with a message the model can act on."""
    raw = text.strip()
    raw = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", raw).strip()
    value: Any = None
    found = False
    start = raw.find("{")
    if start >= 0:
        depth, end = 0, -1
        for i in range(start, len(raw)):
            depth += raw[i] == "{"
            depth -= raw[i] == "}"
            if depth == 0:
                end = i
                break
        if end > 0:
            try:
                doc = json.loads(raw[start : end + 1])
            except ValueError:
                doc = None
            if isinstance(doc, dict):
                for k in _KEYS:
                    if k in doc:  # pyright: ignore[reportUnknownMemberType]
                        value, found = doc[k], True  # pyright: ignore[reportUnknownVariableType]
                        break
    if not found:
        if _BARE.match(raw):
            value, found = json.loads(raw if raw.startswith("[") else f"[{raw}]"), True
        elif raw.lower().strip("\"'. ") in ("stop", "none"):
            return None
    if not found:
        raise ChoiceError('reply with one JSON object such as {"choose": [0]} or {"choose": "stop"}')
    if value is None or (isinstance(value, str) and value.strip().lower() in ("stop", "none", "")):
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        value = [value]
    if (
        not isinstance(value, list)
        or not value
        or not all(  # pyright: ignore[reportUnknownArgumentType]
            isinstance(i, int) and not isinstance(i, bool)
            for i in value  # pyright: ignore[reportUnknownVariableType]
        )
    ):
        raise ChoiceError('"choose" must be a list of option numbers, or "stop"')
    picks: list[int] = []
    for i in value:  # pyright: ignore[reportUnknownVariableType]
        if not 0 <= i < n_options:
            raise ChoiceError(f"option {i} does not exist; choose from 0 to {n_options - 1}")
        if i not in picks:
            picks.append(i)
    if len(picks) > max_picks:
        raise ChoiceError(f"choose at most {max_picks} options")
    return picks


def combine(options: Sequence[Option], picks: Sequence[int]) -> list[JsonDict]:
    seen: dict[str, int] = {}
    actions: list[JsonDict] = []
    for p in picks:
        for a in options[p].actions:
            ref = a.get("args", {}).get("ref")
            if ref is not None and seen.setdefault(str(ref), p) != p:
                raise ChoiceError(f"options {seen[str(ref)]} and {p} both move {ref}; choose one of them")
            actions.append(a)
    return actions


class TurnLog:
    """JSON lines: one run header, one record per turn (what was sent, what came back), one end record."""

    def __init__(self, fh: TextIO | None) -> None:
        self.fh = fh

    def close(self) -> None:
        if self.fh is not None:
            self.fh.close()
            self.fh = None

    def write(self, rec: JsonDict) -> None:
        if self.fh is not None:
            self.fh.write(json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n")
            self.fh.flush()


@dataclass(slots=True)
class RunResult:
    stop_reason: str = ""
    turns: int = 0
    steps_applied: int = 0
    steps_rejected: int = 0
    invalid_replies: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    wall_s: float = 0.0
    score_start: JsonDict = field(default_factory=lambda: {})
    score_end: JsonDict = field(default_factory=lambda: {})
    error: str = ""
    solver: JsonDict = field(default_factory=lambda: {})
    """Hybrid runs: what the deterministic placer did before the loop (scores, wall time, parts moved)."""

    def as_dict(self) -> JsonDict:
        return {
            "stop_reason": self.stop_reason,
            "turns": self.turns,
            "steps_applied": self.steps_applied,
            "steps_rejected": self.steps_rejected,
            "invalid_replies": self.invalid_replies,
            "tokens": self.tokens_in + self.tokens_out,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "wall_s": round(self.wall_s, 3),
            "score_start": self.score_start,
            "score_end": self.score_end,
            "error": self.error,
            **({"solver": self.solver} if self.solver else {}),
        }


def run_loop(
    tools: Tools,
    provider: Provider,
    session: str,
    budgets: Budgets,
    log: TurnLog,
    clock: Callable[[], float] = time.monotonic,
) -> RunResult:
    res = RunResult()
    t0 = clock()
    sess: JsonDict = {"session": session} if session else {}
    system = SYSTEM_PROMPT.format(max_picks=budgets.max_picks)
    rejected: set[str] = set()
    note = ""
    invalid_run = 0
    reject_run = 0

    def finish(reason: str) -> RunResult:
        res.stop_reason = reason
        res.wall_s = clock() - t0
        try:
            res.score_end = score_of(tools.call("get_board_summary", dict(sess)).get("score"))
        except ToolError:
            pass
        log.write({"kind": "end", **res.as_dict()})
        return res

    try:
        while True:
            if res.turns >= budgets.max_turns:
                return finish("max_turns")
            if res.tokens_in + res.tokens_out >= budgets.max_tokens:
                return finish("max_tokens")
            if clock() - t0 >= budgets.wall_s:
                return finish("wall_time")
            report = read_report(tools, sess, budgets.top)
            state_hash = str(report.get("state_hash", ""))
            score = score_of(report.get("summary"))
            if not res.score_start:
                res.score_start = score
            options = build_options(report, budgets, rejected)
            if not options:
                return finish("no_options")
            res.turns += 1
            user = render_state(score, options, res.turns, budgets, note)
            note = ""
            try:
                reply = provider.complete(system, user, budgets.reply_tokens)
            except ProviderError as exc:
                res.error = str(exc)
                log.write(
                    {"kind": "turn", "turn": res.turns, "outcome": "provider_error", "error": res.error}
                )
                return finish("provider_error")
            res.tokens_in += reply.input_tokens
            res.tokens_out += reply.output_tokens
            rec: JsonDict = {
                "kind": "turn",
                "turn": res.turns,
                "state_hash": state_hash,
                "score": score,
                "options": len(options),
                "sent": reply.request,
                "reply": reply.text,
                "tokens": [reply.input_tokens, reply.output_tokens],
            }
            try:
                picks = parse_choice(reply.text, len(options), budgets.max_picks)
                if picks is not None:
                    actions = combine(options, picks)
            except ChoiceError as exc:
                res.invalid_replies += 1
                invalid_run += 1
                note = f"your reply was not usable: {exc}"
                log.write({**rec, "outcome": "invalid", "detail": str(exc)})
                if invalid_run > budgets.max_invalid:
                    return finish("invalid_replies")
                continue
            invalid_run = 0
            if picks is None:
                log.write({**rec, "outcome": "stop"})
                return finish("model_stop")
            rec["picks"] = picks
            outcome, detail = _try_step(tools, sess, state_hash, actions, score)
            log.write({**rec, "outcome": outcome, **detail})
            if outcome == "applied":
                res.steps_applied += 1
                reject_run = 0
                rejected.clear()
                aft = detail["after"]
                note = (
                    f"applied option(s) {picks}; score is now HARD {aft['hard']}, SOFT {aft['soft_cost']:g}"
                )
            elif outcome == "stale":
                note = "the board changed; options were refreshed"
            else:
                res.steps_rejected += 1
                reject_run += 1
                rejected.add(json.dumps(actions, sort_keys=True))
                for p in picks:
                    rejected.add(options[p].sig)
                note = f"option(s) {picks} were not applied ({detail.get('why', outcome)})"
                if reject_run >= budgets.max_rejects:
                    return finish("stalled")
    except ToolError as exc:
        res.error = str(exc)
        return finish("tool_error")


def read_report(tools: Tools, sess: JsonDict, top: int, max_pages: int = 4) -> JsonDict:
    """The first report page, extended by following the cursor until ``top`` violations are in hand (a page
    holds at most about 6000 characters, so one page can carry fewer than asked)."""
    args: JsonDict = {**sess, "top": top, "actionable_only": True}
    report = tools.call("get_lint_report", args)
    violations: list[Any] = list(report.get("violations", []))
    page = report.get("page") or {}
    pages = 1
    while len(violations) < top and page.get("next_cursor") and pages < max_pages:
        more = tools.call("get_lint_report", {**args, "cursor": page["next_cursor"]})
        violations += list(more.get("violations", []))
        page = more.get("page") or {}
        pages += 1
    return {**report, "violations": violations[:top]}


def _try_step(
    tools: Tools, sess: JsonDict, state_hash: str, actions: list[JsonDict], before: JsonDict
) -> tuple[str, JsonDict]:
    """Preview, then begin / apply / commit. Returns ``(outcome, detail)``; the board is unchanged unless
    the outcome is ``applied``."""
    try:
        pv = tools.call("apply_actions", {**sess, "actions": actions, "dry_run": True})
    except ToolError as exc:
        return "rejected", {"why": f"preview failed: {exc.message}"[:200]}
    if pv.get("refused"):
        return "rejected", {"why": f"refused: {pv['refused']}"}
    pb, pa = score_of(pv.get("score_before")), score_of(pv.get("score_after"))
    detail: JsonDict = {"preview": {"before": pb, "after": pa}}
    if pv.get("would_raise_hard") or hard_raised(pb, pa):
        return "rejected", {**detail, "why": "it would raise HARD"}
    if not improves(pb, pa):
        return "rejected", {**detail, "why": "it does not improve the score"}
    hash_before = str(pv.get("state_hash_before") or state_hash)
    try:
        tools.call("transaction", {**sess, "op": "begin", "label": "agent-place step"})
    except ToolError as exc:
        return "rejected", {**detail, "why": f"cannot open a transaction: {exc.message}"[:200]}
    try:
        ap = tools.call(
            "apply_actions",
            {**sess, "actions": actions, "expected_state_hash": hash_before, "message": "agent-place step"},
        )
    except ToolError as exc:
        _rollback(tools, sess)
        if exc.code == "stale_state":
            return "stale", detail
        return "rejected", {**detail, "why": f"apply failed: {exc.message}"[:200]}
    after = score_of(ap.get("score_after"))
    if not ap.get("applied") or hard_raised(before, after) or not improves(before, after):
        _rollback(tools, sess)
        return "rejected", {
            **detail,
            "after": after,
            "why": "the applied result did not improve; rolled back",
        }
    try:
        cm = tools.call("transaction", {**sess, "op": "commit"})
    except ToolError as exc:
        _rollback(tools, sess)
        return "rejected", {**detail, "why": f"commit failed: {exc.message}"[:200]}
    if cm.get("committed") is False:
        return "rejected", {**detail, "why": "the commit gate rolled the step back"}
    return "applied", {**detail, "after": after}


def _rollback(tools: Tools, sess: JsonDict) -> None:
    try:
        tools.call("transaction", {**sess, "op": "rollback"})
    except ToolError:
        pass


def open_log(path: Path | None, overwrite: bool) -> TurnLog:
    if path is None:
        return TurnLog(None)
    if path.exists() and not overwrite:
        raise FileExistsError(f"{path} exists; use --overwrite-copy to replace it")
    path.parent.mkdir(parents=True, exist_ok=True)
    return TurnLog(path.open("w", encoding="utf-8", newline="\n"))
