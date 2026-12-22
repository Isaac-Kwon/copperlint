"""Text for the assembler role: the system text, the plan summary, one step card as a numbered menu, and the
parsing of the model's answer. Pure functions of their arguments (no clock, no network, no files), so the chat
and the evaluation harness (``chat/asm_eval.py``) send byte-identical text for the same card.

A card is the output of ``get_assembly kind: card``; a summary the output of ``kind: summary``.
Numbers marked (heuristic) have no source.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from copperlint.placer_agent.loop import ChoiceError, parse_choice
from copperlint.placer_agent.providers import estimate_tokens
from copperlint.solver.assemble import policy

__all__ = [
    "ASM_PROMPT_VERSION",
    "ASM_REPLY_TOKENS",
    "DEFAULT_STYLE",
    "NOTE_MAX",
    "STEP_MAX",
    "SUMMARY_MAX",
    "STYLES",
    "SYSTEM_MAX",
    "ChoiceError",
    "MenuItem",
    "build_menu",
    "decision_pick",
    "decision_request",
    "default_index",
    "fit",
    "parse_step_answer",
    "policy_card",
    "reask_note",
    "render_step",
    "render_summary",
    "step_args",
    "system_text",
]

log = logging.getLogger(__name__)

ASM_PROMPT_VERSION: Final = 4
STYLES: Final = ("v3", "v2", "v1")
DEFAULT_STYLE: Final = "v3"
"""``v3`` states the retry rules of the default policy (retry only a run that was cut short; three attempts at
most); ``v2`` states an older rule and what each option does; ``v1`` is the first text, kept to compare.
v2 and v3 also name the anchor, compact and refine steps (prompt 4)."""
SYSTEM_MAX: Final = 3000
SUMMARY_MAX: Final = 1000
STEP_MAX: Final = 2000
NOTE_MAX: Final = 300
INSTRUCTIONS_MAX: Final = 600
ASM_REPLY_TOKENS: Final = 512
"""Reply budget of one request (heuristic)."""
TOKEN_FACTOR: Final = 1.5
"""Safety factor on the chars / 4 estimate for tokenizers that split refs and numbers finer (heuristic)."""
CTX_SHARE: Final = 0.7
"""Share of ``num_ctx`` a request may use (as ``ChatManager._budget_tokens``)."""

MAX_MEMBERS: Final = 8
MAX_NETS: Final = 6
MAX_RULES: Final = 3
MAX_CANDIDATES: Final = 5
MAX_LAST: Final = 3
MAX_WARNINGS: Final = 5
_VALUE_MAX: Final = 24
_LABEL_MAX: Final = 40
_ID_MAX: Final = 48

_VERBS: Final = ("accept", "choose", "retry", "split", "skip")
_ANSWER_LINE: Final = 'Reply with one JSON object: {"choose": [0]}'
_ANSWER_LINE_V2: Final = (
    'Reply with one JSON object that names one option, such as {"choose": [1]} for option [1].'
)

_SYSTEM_V1: Final = (
    "You help place the parts of a printed circuit board one cluster at a time. A cluster is a small group "
    "of parts that belong together (a chip with its capacitors, a crystal with its load caps). The plan "
    "works through the clusters in three phases:\n"
    "- stage: the cluster was packed on a scratch board. You decide whether to keep it.\n"
    "- floor: the cluster is placed on the real board at one of a few candidate positions.\n"
    "- fill: the loose parts that belong to no cluster are placed.\n"
    "Each message is one step with a numbered list of options. accept keeps the proposed result; retry runs "
    "it again with a new random seed; split makes smaller clusters; skip leaves the parts for a later stage; "
    "place at (x, y) puts the cluster at that candidate. HARD means a rule that must not be broken (a count, "
    "lower is better); SOFT is a quality score (lower is better).\n"
    "A step that raises the HARD count is undone, and the person can undo any step. The option marked "
    "(default) is what copperlint's own rules would pick; choose another option only when the step shows a "
    "reason.\n"
    'Answer with one JSON object that holds the number of one option, for example {"choose": [0]}. Write '
    'nothing else. {"choose": "stop"} means you cannot decide; copperlint then picks the default.'
)

_SYSTEM_V2: Final = (
    "You help place the parts of a printed circuit board one cluster at a time. A cluster is a small group "
    "of parts that belong together (a chip with its capacitors, a crystal with its load caps). Each message "
    "is one step. HARD is a count of broken must-not rules: lower is better and above 0 is a fault. SOFT is "
    "a quality score, lower is better. A step that raises HARD is undone; the person can undo any step.\n"
    "How to choose, by the word after the step number:\n"
    "- stage (a cluster was packed on a scratch board): if local HARD is 0, choose accept. If local HARD is "
    "above 0, do not choose accept: choose retry while retry is offered; when retry is gone, choose split if "
    "split is offered, else skip.\n"
    "- floor (the cluster goes on the real board at one candidate position): choose the first place option "
    "that says OK (it adds no HARD). Never choose a place option that says RAISES HARD. If no place option "
    "is OK, choose retry; when retry is gone, split; when split is not offered, skip.\n"
    "- fill (the loose parts that belong to no cluster): choose accept.\n"
    "- anchor (anchored parts and edge connectors go to their anchor or the board edge), compact (the placed "
    "clusters are pulled together), refine (a last polish of the whole board): choose accept. Do not choose "
    "retry. Choose skip only when the person's instructions say to leave those parts, or the board, as they "
    "are.\n"
    "Each option line says what it does and what it costs. The option marked (default) follows these rules.\n"
    'Answer with one JSON object that holds the number of one option, such as {"choose": [2]} for '
    'option [2]. Write nothing else. {"choose": "stop"} means you cannot decide; copperlint then picks '
    "the default."
)

_SYSTEM_V3: Final = (
    "You help place the parts of a printed circuit board one cluster at a time. A cluster is a small group "
    "of parts that belong together (a chip with its capacitors, a crystal with its load caps). Each message "
    "is one step. HARD is a count of broken must-not rules: lower is better and above 0 is a fault. SOFT is "
    "a quality score, lower is better. A step that raises HARD is undone; the person can undo any step.\n"
    "A step line says Attempt N and whether the run was cut short (by the time limit or the candidate "
    "budget) or ended on its own. A new seed only helps a run that was cut short, so retry only then. "
    "From Attempt 4 on, never choose accept or place: split if offered, else skip.\n"
    "How to choose, by the word after the step number:\n"
    "- stage (a cluster was packed on a scratch board): if local HARD is 0, choose accept. If local HARD is "
    "above 0, never accept: choose retry only when the run was cut short, retry is offered and the cluster "
    "is not a block. Otherwise choose split when the cluster is a block or has 3 or more parts and split is "
    "offered, else skip.\n"
    "- floor (the cluster goes on the real board at one candidate position): choose the first place option "
    "that says OK (it adds no HARD). Never choose a place option that says RAISES HARD. If no place option "
    "is OK: on Attempt 1 choose retry (it pushes placed parts aside); later choose retry only when the run "
    "was cut short and retry is offered; otherwise split if offered, else skip.\n"
    "- fill (the loose parts that belong to no cluster): choose accept.\n"
    "- anchor (anchored parts and edge connectors go to their anchor or the board edge), compact (the placed "
    "clusters are pulled together), refine (a last polish of the whole board): choose accept. Do not choose "
    "retry. Choose skip only when the person's instructions say to leave those parts, or the board, as they "
    "are.\n"
    "Parts of a group with placement person or person_inside are the person's: never choose an option that "
    "moves them.\n"
    "Each option line says what it does and what it costs. The option marked (default) follows these rules.\n"
    'Answer with one JSON object that holds the number of one option, such as {"choose": [2]} for '
    'option [2]. Write nothing else. {"choose": "stop"} means you cannot decide; copperlint then picks '
    "the default."
)

_TEXT: Final[dict[tuple[str, str], str]] = {
    ("anchor", "accept"): "accept: place the edge-anchored parts at their edges",
    ("anchor", "skip"): "skip: leave the anchored parts where they are",
    ("compact", "accept"): "accept: pull the placed bodies together; HARD never rises",
    ("compact", "skip"): "skip: keep the bodies where the floor put them",
    ("refine", "accept"): "accept: apply the final polish of the whole board",
    ("refine", "retry"): "retry: polish again with a new seed",
    ("refine", "skip"): "skip: leave the board as it is",
    ("stage", "accept"): "accept: keep the staged cluster",
    ("stage", "retry"): "retry: stage it again with a new seed",
    ("stage", "split"): "split: make smaller clusters",
    ("stage", "skip"): "skip: leave its parts for the fill stage",
    ("floor", "retry"): "retry: search the candidates again with a new seed",
    ("floor", "split"): "split: dissolve this group into its children",
    ("floor", "skip"): "skip: leave its parts for the fill stage",
    ("fill", "accept"): "accept: apply the fill result",
    ("fill", "retry"): "retry: run the fill again with a new seed",
    ("fill", "skip"): "skip: leave the loose parts where they are",
}
_ORDER: Final = {
    "anchor": ("accept", "skip"),
    "compact": ("accept", "skip"),
    "refine": ("accept", "retry", "skip"),
    "stage": ("accept", "retry", "split", "skip"),
    "floor": ("choose", "retry", "split", "skip"),
    "fill": ("accept", "retry", "skip"),
}


@dataclass(frozen=True, slots=True)
class MenuItem:
    i: int
    text: str
    """The option without its number and without the default marker."""
    answer: str
    """The ``assembly_step`` answer: accept | choose | retry | split | skip."""
    index: int | None = None
    """The candidate index for ``choose``."""

    def as_json(self) -> dict[str, Any]:
        return {"i": self.i, "text": self.text, "answer": self.answer, "index": self.index}


# --- small helpers ----------------------------------------------------------


def _map(v: Any) -> Mapping[str, Any]:
    return v if isinstance(v, Mapping) else {}


def _seq(v: Any) -> Sequence[Any]:
    return v if isinstance(v, (list, tuple)) else ()


def _int(v: Any, default: int = 0) -> int:
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    return default


def _num(v: Any) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def review_state(review: Any) -> str:
    """The state word of a plan review (``{state, by, at}`` or a bare string); ``none`` when absent."""
    state = review.get("state") if isinstance(review, Mapping) else review
    return state if isinstance(state, str) and state else "none"


def _clip(text: Any, n: int) -> str:
    s = " ".join(str(text).split())
    return s if len(s) <= n else s[: max(0, n - 1)] + "…"


def _g(x: float) -> str:
    """A number without trailing zeros, at most 2 decimals."""
    s = f"{x:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _signed(x: float, nd: int) -> str:
    s = f"{x:+.{nd}f}"
    return s.replace("-0.0", "+0.0") if s in ("-0.0",) else s


def system_text(instructions: str = "", *, style: str = DEFAULT_STYLE) -> str:
    """What a step is, how to choose and how to answer. ``instructions`` (the person's, cut to 600 chars)
    is appended."""
    base = {"v1": _SYSTEM_V1, "v3": _SYSTEM_V3}.get(style, _SYSTEM_V2)
    text = " ".join(instructions.split())
    if not text:
        return base
    if len(text) > INSTRUCTIONS_MAX:
        text = text[: INSTRUCTIONS_MAX - 1] + "… [cut]"
    return f"{base}\nThe person's instructions: {text}"[:SYSTEM_MAX]


# --- default and menu ----------------------------------------------------------


def policy_card(card: Mapping[str, Any]) -> dict[str, Any]:
    """The fields ``policy.decide`` reads, taken from a ``get_assembly`` card.

    The policy retries only a run the clock or the candidate budget cut short (``time_capped``,
    ``out_of_budget``), and retries a floor without a free site once by pushing placed parts aside. The card
    carries no ``evicted`` flag: the runner evicts from a floor's second attempt on, so it follows from
    ``attempt`` unless the card says so. ``attempts`` is ``card.attempt - 1``, as ``auto`` passes it."""
    cluster = _map(card.get("cluster"))
    cands = [_map(c) for c in _seq(card.get("candidates"))]
    attempt = _int(card.get("attempt"))
    failed = max(0, attempt - 1)  # the card counts the step being asked; the policy counts the failed ones
    evicted = card.get("evicted") if "evicted" in card else card.get("phase") == "floor" and failed > 0
    return {
        "phase": card.get("phase"),
        "blocked": card.get("blocked"),
        "attempts": failed,
        "time_capped": bool(card.get("time_capped")),
        "out_of_budget": bool(card.get("out_of_budget")),
        "evicted": bool(evicted),
        "local_hard": _int(_map(card.get("local")).get("hard")),
        "members": _int(cluster.get("parts"), len(_seq(cluster.get("members")))),
        "kind": cluster.get("kind"),
        "candidates": [
            {
                "index": _int(c.get("i")),
                "new_hard": _int(c.get("new_hard")),
                "d_hard": _int(_map(c.get("d")).get("hard")),
            }
            for c in cands
        ],
        "has_children": "split" in _seq(card.get("answers")),
    }


def _allowed(card: Mapping[str, Any]) -> set[str] | None:
    answers = card.get("answers")
    if not isinstance(answers, (list, tuple)):
        return None
    return {str(a) for a in answers}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]


def _candidate_text(c: Mapping[str, Any]) -> str:
    at = _seq(c.get("at_mm"))
    x, y = (_num(at[0]), _num(at[1])) if len(at) >= 2 else (0.0, 0.0)
    rot = _num(c.get("rot_deg"))
    d = _map(c.get("d"))
    parts = [
        f"place at ({x:.1f}, {y:.1f}) mm, {_g(rot)} deg: HARD {_int(d.get('hard')):+d}, "
        f"SOFT {_signed(_num(d.get('soft')), 1)}, new HARD {_int(c.get('new_hard'))}, "
        f"{_int(c.get('out_of_slack'))} parts at slack limit"
    ]
    if c.get("near"):
        parts.append(f"next to {_clip(c['near'], _ID_MAX)}")
    return ", ".join(parts)


def _ok_candidate(c: Mapping[str, Any]) -> bool:
    return _int(c.get("new_hard")) == 0 and _int(_map(c.get("d")).get("hard")) <= 0


def _candidate_text_v2(c: Mapping[str, Any]) -> str:
    at = _seq(c.get("at_mm"))
    x, y = (_num(at[0]), _num(at[1])) if len(at) >= 2 else (0.0, 0.0)
    d = _map(c.get("d"))
    soft = _signed(_num(d.get("soft")), 1)
    if _ok_candidate(c):
        verdict = f"OK, adds no HARD (SOFT {soft})"
    else:
        verdict = (
            f"RAISES HARD (new HARD {_int(c.get('new_hard'))}, HARD {_int(d.get('hard')):+d}), do not choose"
        )
    text = f"place at ({x:.1f}, {y:.1f}) mm, {_g(_num(c.get('rot_deg')))} deg: {verdict}"
    slack = _int(c.get("out_of_slack"))
    return text + (f", {slack} parts at slack limit" if slack else "")


def _text_v2(card: Mapping[str, Any], phase: str, verb: str) -> str:
    hard = _int(_map(card.get("local")).get("hard"))
    attempt = _int(card.get("attempt"))
    if phase == "stage":
        if verb == "accept":
            return (
                "accept: keep the staged cluster; local HARD is 0, nothing to fix"
                if hard == 0
                else f"accept: keep the staged cluster although local HARD is {hard} "
                "(a must-not rule is still broken)"
            )
        left = "attempts are left" if attempt <= policy.MAX_ATTEMPTS else "no attempts are left"
        if verb == "retry":
            return (
                "retry: stage it again with a new seed; not needed, local HARD is already 0"
                if hard == 0
                else f"retry: stage it again with a new seed to clear local HARD {hard} ({left})"
            )
        if verb == "split":
            return (
                "split: make smaller clusters; not needed, local HARD is 0"
                if hard == 0
                else f"split: make smaller clusters when local HARD {hard} stays after the retries"
            )
        return (
            "skip: leave its parts for the fill stage; gives up on this cluster"
            if hard == 0
            else f"skip: leave its parts for the fill stage when local HARD {hard} stays "
            "and a split is no use"
        )
    if phase == "floor":
        if verb == "retry":
            return "retry: search the candidates again with a new seed; use when no place option is OK"
        if verb == "split":
            return (
                "split: dissolve this group into its children; use when retries are gone and no place is OK"
            )
        return "skip: leave its parts for the fill stage; the last resort when nothing else works"
    return _TEXT[(phase, verb)]


def _text_v3(card: Mapping[str, Any], phase: str, verb: str) -> str:
    hard = _int(_map(card.get("local")).get("hard"))
    cut = bool(card.get("time_capped")) or bool(card.get("out_of_budget"))
    block = _map(card.get("cluster")).get("kind") == "block"
    if phase == "stage" and verb == "retry":
        if hard == 0:
            return "retry: stage it again with a new seed; not needed, local HARD is already 0"
        if block:
            return "retry: stage it again with a new seed; not for a block, split it instead"
        if cut:
            return (
                f"retry: stage it again with a new seed; the run was cut short, so it may clear HARD {hard}"
            )
        return "retry: stage it again with a new seed; the run ended on its own, so a new seed rarely helps"
    if phase == "floor" and verb == "retry":
        if _int(card.get("attempt")) <= 1:
            return "retry: search again and push placed parts aside; use when no place option is OK"
        if cut:
            return "retry: search again with a new seed; the run was cut short, so use it when no place is OK"
        return "retry: search again with a new seed; the run ended on its own, so a new seed rarely helps"
    return _text_v2(card, phase, verb)


def _base_menu(card: Mapping[str, Any], max_attempts: int, style: str = DEFAULT_STYLE) -> list[MenuItem]:
    phase = str(card.get("phase") or "")
    order = _ORDER.get(phase)
    if order is None:
        return []
    allowed = _allowed(card)
    attempt = _int(card.get("attempt"))
    items: list[MenuItem] = []
    for verb in order:
        if allowed is not None and verb not in allowed:
            continue
        if verb == "retry" and attempt > max_attempts:  # ``max_attempts`` failed answers used up
            continue
        if verb == "choose":
            cands = [_map(c) for c in _seq(card.get("candidates"))][:MAX_CANDIDATES]
            for c in cands:
                k = _int(c.get("i"))
                text = _candidate_text(c) if style == "v1" else _candidate_text_v2(c)
                items.append(MenuItem(len(items), text, "choose", k))
            continue
        if style == "v1":
            text = _TEXT[(phase, verb)]
        elif style == "v3":
            text = _text_v3(card, phase, verb)
        else:
            text = _text_v2(card, phase, verb)
        items.append(MenuItem(len(items), text, verb, None))
    return items


def _find(menu: Sequence[MenuItem], action: str, candidate: int | None) -> int:
    for m in menu:
        if m.answer == action and (action != "choose" or candidate is None or m.index == candidate):
            return m.i
    return -1


def default_index(card: Mapping[str, Any], menu: Sequence[MenuItem]) -> int:
    """Menu position of the default policy's answer, ``-1`` when the card is blocked or has no menu.

    ``policy.decide`` decides; when the card carries a different ``default`` that the menu can show, the card
    wins and a warning is logged (the one rule must stay one rule).
    """
    if not menu:
        return -1
    ans = policy.decide(policy_card(card))
    if ans.action == "stop":
        return -1
    i = _find(menu, ans.action, ans.candidate)
    if i < 0:
        i = _find(menu, "skip", None)
    if i < 0:
        i = 0
    cd = card.get("default")
    if isinstance(cd, str) and cd != menu[i].answer:
        j = _find(menu, cd, None)
        if j >= 0:
            log.warning(
                "step %s: card default %r differs from the policy answer %r",
                card.get("step_id"),
                cd,
                ans.action,
            )
            return j
    return i


def build_menu(
    card: Mapping[str, Any],
    *,
    show_default: bool = True,
    max_attempts: int = policy.MAX_ATTEMPTS,
    style: str = DEFAULT_STYLE,
) -> tuple[MenuItem, ...]:
    """The numbered options of a card in a fixed order; ``merge_into`` and ``auto`` are never offered.

    ``retry`` is left out once ``card.attempt > max_attempts`` (``max_attempts`` failed answers are used up).
    With ``show_default`` the default policy's option carries the marker ``(default)``.
    """
    items = _base_menu(card, max_attempts, style)
    if not show_default or not items:
        return tuple(items)
    d = default_index(card, items)
    if d < 0:
        return tuple(items)
    return tuple(MenuItem(m.i, m.text + " (default)", m.answer, m.index) if m.i == d else m for m in items)


# --- rendering ----------------------------------------------------------


def render_summary(summary: Mapping[str, Any]) -> str:
    """``Plan: 11 placed, 1 staged, 0 skipped, 75 to do, 23 loose. Review: none. Last: ...`` (<= 1000)."""
    c = _map(summary.get("counts"))
    line = (
        f"Plan: {_int(c.get('placed'))} placed, {_int(c.get('staged'))} staged, {_int(c.get('skipped'))} "
        f"skipped, {_int(c.get('todo'))} to do, {_int(summary.get('loose'))} loose."
    )
    line += f" Review: {_clip(review_state(summary.get('review')), 40)}."
    last = [_map(x) for x in _seq(summary.get("last"))][-MAX_LAST:]
    if last:
        line += " Last: " + "; ".join(
            f"{_clip(x.get('step_id', ''), _ID_MAX)} {_clip(x.get('answer', ''), 12)} "
            f"{_clip(x.get('result', ''), 14)}"
            for x in last
        )
        line += "."
    warns = [_clip(w, 30) for w in _seq(summary.get("warnings"))][:MAX_WARNINGS]
    if warns:
        line += " Warnings: " + ", ".join(warns) + "."
    return line[:SUMMARY_MAX]


def _step_body(
    card: Mapping[str, Any], menu: Sequence[MenuItem], n_members: int, n_nets: int, style: str = DEFAULT_STYLE
) -> str:
    phase = str(card.get("phase") or "?")
    cl = _map(card.get("cluster"))
    head = f"Step {_int(card.get('n'))} of {_int(card.get('of'))}, {phase}."
    if cl:
        bits = [_clip(x, _LABEL_MAX) for x in (cl.get("kind"), cl.get("domain")) if x]
        bits.append(f"{_int(cl.get('parts'), len(_seq(cl.get('members'))))} parts")
        if cl.get("parent"):
            bits.append(f"in {_clip(cl['parent'], _ID_MAX)}")
        head += (
            f' Cluster {_clip(cl.get("id", ""), _ID_MAX)} "{_clip(cl.get("label", ""), _LABEL_MAX)}": '
            + ", ".join(bits)
            + "."
        )
    lines = [head]
    members = [_seq(m) for m in _seq(cl.get("members"))]
    if members:
        shown = members[:n_members]
        text = "; ".join(" ".join(_clip(f, _VALUE_MAX) for f in m[:3] if f not in (None, "")) for m in shown)
        more = _int(cl.get("more")) + len(members) - len(shown)
        lines.append("Parts: " + text + (f"; ... +{more} more" if more > 0 else ""))
    nets = [_clip(n, 30) for n in _seq(cl.get("ext_nets"))]
    if cl:
        slack = cl.get("slack_mm")
        tail = f"Slack {_num(slack):.1f} mm." if isinstance(slack, (int, float)) else "Slack: default."
        if nets:
            extra = f" +{len(nets) - n_nets} more" if len(nets) > n_nets else ""
            lines.append("Nets to other clusters: " + ", ".join(nets[:n_nets]) + extra + ". " + tail)
        else:
            lines.append(tail)
    local = _map(card.get("local"))
    if local:
        rules = _map(local.get("by_rule"))
        top = sorted(rules.items(), key=lambda kv: (-_num(kv[1]), kv[0]))[:MAX_RULES]
        by = " (" + ", ".join(f"{_clip(k, 24)} {_num(v):.2f}" for k, v in top) + ")" if top else ""
        label = "Staged result" if phase == "stage" else "Local score"
        lines.append(
            f"{label}: local HARD {_int(local.get('hard'))}, SOFT {_num(local.get('soft')):.2f}{by}. "
            f"Attempt {_int(card.get('attempt'))}."
        )
        if style != "v1" and phase == "stage":
            lines[-1] += (
                " Local HARD is above 0: a must-not rule is still broken."
                if _int(local.get("hard")) > 0
                else " Local HARD is 0: no must-not rule is broken."
            )
    else:
        lines.append(f"Attempt {_int(card.get('attempt'))}.")
    if style == "v3" and phase in ("stage", "floor"):
        cut = bool(card.get("time_capped")) or bool(card.get("out_of_budget"))
        lines.append("Run: cut short (time limit or candidate budget)." if cut else "Run: ended on its own.")
    held = [_clip(h, 16) for h in _seq(card.get("held_members"))]
    if held:
        lines.append(
            "Held parts (cannot move): "
            + ", ".join(held[:MAX_MEMBERS])
            + (f" +{len(held) - MAX_MEMBERS} more" if len(held) > MAX_MEMBERS else "")
        )
    copper = [_clip(h, 16) for h in _seq(card.get("copper_held"))]
    if copper:
        lines.append(
            "Held by their tracks (cannot move): "
            + ", ".join(copper[:MAX_MEMBERS])
            + (f" +{len(copper) - MAX_MEMBERS} more" if len(copper) > MAX_MEMBERS else "")
        )
    if card.get("note"):
        lines.append("Note: " + _clip(card["note"], 80))
    lines.append("Options:")
    for m in menu:
        lines.append(f"[{m.i}] {m.text}")
    return "\n".join(lines)


def render_step(
    card: Mapping[str, Any],
    summary: Mapping[str, Any],
    menu: Sequence[MenuItem],
    *,
    note: str = "",
    person_note: str = "",
    style: str = DEFAULT_STYLE,
) -> str:
    """The user message of one step: plan summary, card with numbered menu, notes, answer line.

    The card part is at most ``STEP_MAX`` chars (members, nets shrink first); the whole text is at most
    ``SUMMARY_MAX + STEP_MAX + 2 * NOTE_MAX`` plus the answer line.
    """
    n_members, n_nets = MAX_MEMBERS, MAX_NETS
    body = _step_body(card, menu, n_members, n_nets, style)
    while len(body) > STEP_MAX and (n_members > 1 or n_nets > 0):
        if n_members > 1:
            n_members -= 1
        else:
            n_nets -= 1
        body = _step_body(card, menu, n_members, n_nets, style)
    if len(body) > STEP_MAX:
        body = body[: STEP_MAX - 1] + "…"
    parts = [render_summary(summary), body] if summary else [body]
    if note:
        parts.append(_clip(note, NOTE_MAX))
    if person_note:
        parts.append("The person says: " + _clip(person_note, NOTE_MAX))
    parts.append(_ANSWER_LINE if style == "v1" else _ANSWER_LINE_V2)
    return "\n".join(parts)


DECIDE_QUESTION: Final = "Which option should copperlint take for this step?"
_ANSWER_RULE: Final = re.compile(r"\n?Answer with one JSON object.*?picks the default\.", re.DOTALL)


def decision_request(system: str, user: str, menu: Sequence[MenuItem]) -> tuple[str, str, dict[str, str]]:
    """``(instructions, state, options)`` of one step for a decision model: the system text without its
    reply format, the step without its answer line, and the menu as option key (its number) -> text."""
    instructions = _ANSWER_RULE.sub("", system).strip() + "\n" + DECIDE_QUESTION
    state = "\n".join(ln for ln in user.split("\n") if ln not in (_ANSWER_LINE, _ANSWER_LINE_V2))
    return instructions, state, {str(m.i): m.text for m in menu}


def decision_pick(choice: str, menu: Sequence[MenuItem]) -> int:
    """Menu position of a decision model's option key. Raises ``ChoiceError`` for a key not in the menu."""
    if choice.isdigit() and int(choice) < len(menu):
        return int(choice)
    raise ChoiceError(f"the model chose {choice!r}, which is not an option of this step")


def reask_note(error: str) -> str:
    msg = _clip(error, 200)
    return f'Your reply was not usable: {msg}. Reply with one JSON object such as {{"choose": [0]}}.'


# --- answer ----------------------------------------------------------


_WORD = re.compile(r"[a-z_]+")


def _lenient(text: str, menu: Sequence[MenuItem]) -> int | None:
    raw = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text.strip()).strip()
    verb: str | None = None
    index: int | None = None
    start = raw.find("{")
    if start >= 0:
        end = raw.rfind("}")
        try:
            doc = json.loads(raw[start : end + 1]) if end > start else None
        except ValueError:
            doc = None
        if isinstance(doc, dict):
            v = doc.get("answer")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if isinstance(v, str):
                verb = v.strip().lower()
            i = doc.get("index")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if isinstance(i, int) and not isinstance(i, bool):
                index = i
    elif _WORD.fullmatch(raw.lower().strip("\"'. ")):
        verb = raw.lower().strip("\"'. ")
    if verb is None or verb not in _VERBS:
        return -1
    hits = [m for m in menu if m.answer == verb and (verb != "choose" or index is None or m.index == index)]
    return hits[0].i if len(hits) == 1 else -1


def parse_step_answer(text: str, menu: Sequence[MenuItem]) -> int | None:
    """Menu position the reply names, ``None`` for stop (the default applies). Raises ``ChoiceError``.

    ``placer_agent.loop.parse_choice`` first; then a lenient reading: ``{"answer": "skip"}``,
    ``{"answer": "choose", "index": k}`` or a bare verb that names exactly one menu item.
    """
    try:
        picks = parse_choice(text, len(menu), max_picks=1)
    except ChoiceError as exc:
        found = _lenient(text, menu)
        if found is not None and found >= 0:
            return found
        raise ChoiceError(str(exc)) from None
    return None if picks is None else picks[0]


def step_args(card: Mapping[str, Any], item: MenuItem) -> dict[str, Any]:
    """Arguments of ``assembly_step`` for a menu item (``retry`` sends no seed: the engine's default)."""
    args: dict[str, Any] = {"answer": item.answer, "step_id": card.get("step_id")}
    if item.index is not None:
        args["index"] = item.index
    return args


# --- budget ----------------------------------------------------------


def _tokens(system: str, user: str) -> float:
    return TOKEN_FACTOR * estimate_tokens(system + user)


def fit(system: str, user: str, num_ctx: int, reply_tokens: int) -> tuple[str, bool]:
    """``(user, ok)``: ``ok`` when ``1.5 * tokens(system + user) <= 0.7 * num_ctx - reply_tokens``.

    When over, optional lines go one by one, in this order: the ``Last:`` part of the plan summary,
    the plan summary, the person's note, the last-step note. Returns the shrunk text and whether it fits.
    """
    limit = CTX_SHARE * num_ctx - reply_tokens
    if _tokens(system, user) <= limit:
        return user, True
    lines = user.split("\n")

    def drop(pred: Any) -> bool:
        nonlocal lines
        new = [ln for ln in lines if not pred(ln)]
        changed = len(new) != len(lines)
        lines = new
        return changed

    def cut_last() -> bool:
        nonlocal lines
        changed = False
        out: list[str] = []
        for ln in lines:
            if ln.startswith("Plan: ") and " Last: " in ln:
                head, _, rest = ln.partition(" Last: ")
                tail = rest.partition(". Warnings:")[2]
                ln = head + (". Warnings:" + tail if tail else "")
                changed = True
            out.append(ln)
        lines = out
        return changed

    for step in (
        cut_last,
        lambda: drop(lambda ln: ln.startswith("Plan: ")),
        lambda: drop(lambda ln: ln.startswith("The person says: ")),
        lambda: drop(lambda ln: ln.startswith("Last step: ")),
    ):
        if step() and _tokens(system, "\n".join(lines)) <= limit:
            return "\n".join(lines), True
    shrunk = "\n".join(lines)
    return shrunk, _tokens(system, shrunk) <= limit
