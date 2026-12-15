"""The ``assembler`` chat role: a small local model runs the staged assembly plan one step at a time.

Every step is a fresh context (system text, plan summary, step card as a numbered menu); the model answers
one JSON choice. An answer that cannot be read is asked for once more, then copperlint's default policy
answers that step. After several fallbacks in a row the policy runs the rest until the person hands the run
back. Two failed steps on one cluster, or a card that needs a person, end the turn and wait for the person.

A decision model (``Host.decide``) gets the same step as one ``choice`` question and returns probabilities
instead of text: one request per step, and below ``min_confidence`` the default policy answers.

The class holds no network and no KiCad code: the chat manager hands it a ``Host`` (tool calls, one model
request, chat items, waiting for a job), so tests drive it with fakes. Numbers marked (heuristic) have no
source.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from copperlint.chat import asm_prompt as ap
from copperlint.chat.providers import ChatReply
from copperlint.placer_agent.providers import ProviderError

if TYPE_CHECKING:
    from copperlint.chat.decisions import Decision

JsonDict = dict[str, Any]

PERSON_NOTE_MAX: Final = 300
MAX_ESCALATE_REFS: Final = 40
PLAN_PAGES: Final = 5
STEP_LOG_KEEP: Final = 5000
REPLY_KEEP: Final = 400
STALE_STEP_CAP: Final = 5
"""Answers discarded as ``stale_step`` in one run before it pauses (heuristic)."""
STEPS_RE: Final = re.compile(r"\b(\d{1,3}) steps?\b")
RUN_STATES: Final = (
    "idle",
    "running",
    "waiting_job",
    "waiting_person",
    "paused",
    "blocked",
    "done",
    "stopped",
)


@dataclass(frozen=True)
class AsmBudgets:
    reply_tokens: int = ap.ASM_REPLY_TOKENS
    requests_per_step: int = 2
    request_timeout_s: float = 120.0
    run_wall_s: float = 14_400.0
    max_steps: int | None = None
    fallback_streak: int = 5
    provider_error_streak: int = 3
    busy_retries: int = 5
    busy_wait_s: float = 2.0
    stale_state_retries: int = 2
    escalate_after: int = 2


@dataclass
class Host:
    """What the run needs from the chat manager."""

    call: Callable[[str, JsonDict], tuple[JsonDict, bool]]
    """``(tool, args) -> (output, is_error)`` on the chat's own MCP session."""
    ask: Callable[[str, list[JsonDict], str], ChatReply]
    """``(system, messages, step_id) -> reply``; raises ``ProviderError``. Books the request in the ledger."""
    add: Callable[[JsonDict], int]
    emit: Callable[[], None]
    wait_job: Callable[[str, bool], JsonDict]
    """``(job, own) -> view``: waits for a job (progress line, Stop) and returns its last view. ``own`` is
    true for a job this chat's ``assembly_step`` started; the chat only lists those."""
    stopped: Callable[[], bool]
    clock: Callable[[], float]
    sleep: Callable[[float], None]
    explain: Callable[[str], str] = lambda m: m  # noqa: E731
    decide: Callable[[str, str, dict[str, str], str], Decision] | None = None
    """Set when the model is a decision model: ``(instructions, state, options, step_id) -> decision``;
    raises ``ProviderError``. Books the request in the ledger. ``ask`` is then not used."""


class _Stop(Exception):
    """The person stopped (or closed) the chat: leave the run at once, write nothing more."""


def _err(out: Mapping[str, Any]) -> tuple[str, str]:
    e = out.get("error")
    if isinstance(e, dict):
        return str(e.get("code") or "error"), str(e.get("message") or "")  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    return "error", ""


def _members(card: Mapping[str, Any]) -> list[str]:
    cl = card.get("cluster")
    rows: Sequence[Any] = cl.get("members") or [] if isinstance(cl, dict) else []  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    refs: list[str] = []
    for r in rows:
        ref = r[0] if isinstance(r, (list, tuple)) and r else (r.get("ref") if isinstance(r, dict) else r)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if isinstance(ref, str) and ref:
            refs.append(ref)
    return refs[:MAX_ESCALATE_REFS]


def _cluster_of(card: Mapping[str, Any]) -> dict[str, Any]:
    cl = card.get("cluster")
    if isinstance(cl, dict):
        return {
            "id": str(cl.get("id") or ""),  # pyright: ignore[reportUnknownMemberType]
            "label": str(cl.get("label") or ""),  # pyright: ignore[reportUnknownMemberType]
            "kind": str(cl.get("kind") or ""),  # pyright: ignore[reportUnknownMemberType]
        }
    return {"id": "", "label": str(card.get("phase") or ""), "kind": ""}


LABEL_MAX = 60
"""A cluster label shown next to the person's answer buttons is clipped to this many characters."""


def _clip_label(label: str) -> str:
    """A planner-written label as data: one line, no double quotes (it is shown quoted), at most
    ``LABEL_MAX`` characters."""
    text = " ".join(label.split()).replace('"', "'")
    return text if len(text) <= LABEL_MAX else text[: LABEL_MAX - 1].rstrip() + "…"


def _details(out: Mapping[str, Any]) -> dict[str, Any]:
    e = out.get("error")
    d = e.get("details") if isinstance(e, dict) else None  # pyright: ignore[reportUnknownMemberType]
    return d if isinstance(d, dict) else {}  # pyright: ignore[reportUnknownVariableType]


def _row_key(row: Mapping[str, Any]) -> tuple[Any, Any, Any]:
    return row.get("status"), row.get("parent"), row.get("order", row.get("n"))


@dataclass
class AssemblerRun:
    """State of one assembler chat across its turns (every turn of the person continues the run)."""

    host: Host
    settings_num_ctx: int
    ctx_local: bool
    instructions: str = ""
    show_default: bool = True
    answer_mode: str = "choice"
    max_steps_setting: int | None = None
    endpoint: str = ""
    transport: str = ""
    provider_name: str = ""
    model_name: str = ""
    min_confidence: float = 0.0
    """A decision model's answer below this confidence is left to the default policy (``policy:unsure``)."""
    budgets: AsmBudgets = field(default_factory=AsmBudgets)

    state: str = "idle"
    plan_hash: str | None = None
    steps: int = 0
    by_model: int = 0
    by_policy: int = 0
    by_person: int = 0
    invalid: int = 0
    policy_mode: bool = False
    current_step: str | None = None
    max_steps: int | None = None
    person_note: str = ""
    failures: dict[str, int] = field(default_factory=lambda: {})
    fallback_run: int = 0
    provider_run: int = 0
    provider_errors: int = 0
    last_note: str = ""
    plan_rows: dict[str, tuple[Any, Any, Any]] | None = None
    waiting_step: str | None = None
    waiting_cluster: str | None = None
    waiting_plan: str | None = None
    """The plan hash of the card the run waits at (a new card item when it changes)."""
    waiting_card: str | None = None
    """The card id of the card the run waits at: another board state, plan or holds at the same step give
    another card id, and a new card item (the window's buttons answer only the card they were shown on)."""
    step_log: list[JsonDict] = field(default_factory=lambda: [])
    created: str = ""
    _t0: float = 0.0
    _run_steps: int = 0
    _stale: dict[str, int] = field(default_factory=lambda: {})
    _busy: int = 0
    _stale_steps: int = 0

    # ---- views

    def summary(self) -> JsonDict:
        return {
            "state": self.state,
            "steps": self.steps,
            "by_model": self.by_model,
            "by_policy": self.by_policy,
            "by_person": self.by_person,
            "invalid": self.invalid,
            "policy_mode": self.policy_mode,
            "current_step": self.current_step,
            "plan_hash": self.plan_hash,
            "max_steps": self.max_steps,
        }

    def _notice(self, kind: str, text: str, **extra: Any) -> None:
        self.host.add({"role": "notice", "kind": kind, "text": text, **extra})
        self.host.emit()

    def _end(self, state: str) -> None:
        self.state = state
        self.host.emit()

    # ---- entry points

    def start(self, text: str) -> None:
        """A message of the person: remember it as the note for every step, read ``N steps``, run."""
        self.person_note = " ".join(text.split())[:PERSON_NOTE_MAX]
        m = STEPS_RE.search(text)
        self.max_steps = (
            max(1, min(1000, int(m.group(1)))) if m else self.max_steps_setting
        )  # a number in the text wins over the setting
        self.run()

    def resume(self) -> None:
        """The person pressed Continue (after an answer in the window, or Resume agents)."""
        self._guarded(self._resume)

    def _resume(self) -> None:
        if self.state == "waiting_person" and self.waiting_step is not None:
            card, ok = self._read_card()
            if not ok:
                return
            self._answered_elsewhere(card)
        self._run()

    def _answered_elsewhere(self, card: JsonDict) -> None:
        """The step the run waits at is no longer the current one: usually the person answered it (on the
        chat's card, whose buttons go straight to the window's step route, or in the Assembly tab; the plan's
        step log has it as ``human:ui/person``), else the plan moved on. That cluster starts again."""
        if self.waiting_step is None:
            return
        if card.get("status") == "ready" and card.get("step_id") == self.waiting_step:
            return
        self._notice(
            "answered",
            f"Step {self.waiting_step} no longer waits (it was answered, or the plan moved on); going on.",
        )
        self.failures.pop(self.waiting_cluster or "fill", None)
        self.waiting_step = None
        self.waiting_cluster = None
        self.waiting_plan = None
        self.waiting_card = None

    def refresh(self) -> None:
        """The window's answer to the waiting card was refused as out of date: read the card again and show
        it, taking no step. A new card item when the card changed at the same step (the board, the plan or the
        holds); when the step no longer waits for the person, the run pauses (Resume goes on)."""
        self._guarded(self._refresh)

    def _refresh(self) -> None:
        if self.state != "waiting_person" or self.waiting_step is None:
            return
        self._busy = 0
        while True:
            card, ok = self._read_card()
            if not ok:
                return
            if card.get("status") != "preparing":
                break
            # the card is prepared again on the changed board (a stage or floor solve can outlast the card
            # wait): wait for it, it is no sign that the step moved on
            job = card.get("job")
            if not isinstance(job, str) or not job:
                if not self._busy_wait():
                    return
                continue
            view = self.host.wait_job(job, False)
            if self.host.stopped():
                raise _Stop
            if view.get("status") not in ("done", "failed", "cancelled", "unknown"):
                self._notice("paused", f"{job} is still running. Press Resume to go on.")
                return self._end("paused")
        if card.get("status") == "ready" and card.get("step_id") == self.waiting_step:
            cid = _cluster_of(card)["id"] or "fill"
            if card.get("needs_person") or self.failures.get(cid, 0) >= self.budgets.escalate_after:
                return self._escalate(card)
        self._notice(
            "answered",
            f"Step {self.waiting_step} no longer waits for you (it was answered, or the plan or the board "
            "changed). Press Resume to go on.",
        )
        self.failures.pop(self.waiting_cluster or "fill", None)
        self.waiting_step = self.waiting_cluster = self.waiting_plan = self.waiting_card = None
        self._end("paused")

    def hand_back(self) -> None:
        """The person lets the model answer again."""
        self.policy_mode = False
        self.fallback_run = 0
        self.provider_run = 0
        self._notice("policy_mode", "The model answers the steps again.", policy_mode=False)

    def take_over(self) -> None:
        """The person lets copperlint's default policy answer the rest."""
        self.policy_mode = True
        self._notice(
            "policy_mode", "copperlint's default policy answers the remaining steps.", policy_mode=True
        )

    def decide_step(self) -> None:
        """ "Let copperlint decide this step": the card's default, requested by the person, then go on.

        Only the step the person was asked about is answered; when the plan has moved on, the run just goes
        on with the new step.
        """
        self._guarded(self._decide)

    def _decide(self) -> None:
        self._run_steps = 0
        self._t0 = self.host.clock()
        self._stale = {}
        card, ok = self._read_card()
        if not ok:
            return
        waited = self.waiting_step
        self._answered_elsewhere(card)  # "decide the rest" right after the person's own answer
        # the ready card is answered by the policy when it is the step the person was asked about, or
        # when no step is waiting (the person pressed the button on a stopped run): never by the model
        if card.get("status") == "ready" and (waited is None or card.get("step_id") == waited):
            self.failures.pop(_cluster_of(card)["id"] or "fill", None)
            if not self._step(card, forced="person"):
                return
        self._run()

    def _guarded(self, work: Callable[[], None]) -> None:
        try:
            work()
        except _Stop:
            self._notice("stopped", "Stopped.")
            self._end("stopped")

    def _call(self, tool: str, args: JsonDict) -> tuple[JsonDict, bool]:
        """Every tool call of the run: none once the person stopped or closed the chat."""
        if self.host.stopped():
            raise _Stop
        return self.host.call(tool, args)

    # ---- the loop

    def run(self) -> None:
        self._guarded(self._run)

    def _run(self) -> None:
        h = self.host
        self._run_steps = 0
        self._t0 = h.clock()
        self._stale = {}
        self._stale_steps = 0
        self._busy = 0
        if not self.created:
            self.created = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.state = "running"
        self._announce_egress()
        h.emit()
        while True:
            if h.stopped():
                raise _Stop
            if self.max_steps is not None and self._run_steps >= self.max_steps:
                self._notice("paused", f"Paused after {self._run_steps} steps. Say go on to continue.")
                return self._end("paused")
            if h.clock() - self._t0 > self.budgets.run_wall_s:
                self._notice("paused", "Paused after four hours (time budget). Say go on to continue.")
                return self._end("paused")
            card, ok = self._read_card()
            if not ok:
                return
            status = card.get("status")
            if status == "preparing":
                job = card.get("job")
                if not isinstance(job, str) or not job:
                    if not self._busy_wait():
                        return
                    continue
                self.state = "waiting_job"
                h.emit()
                view = h.wait_job(job, False)
                self.state = "running"
                if h.stopped():
                    raise _Stop
                if view.get("status") not in ("done", "failed", "cancelled", "unknown"):
                    self._notice("paused", f"{job} is still running. Say go on to continue.")
                    return self._end("paused")
                continue
            if status == "blocked":
                return self._blocked(card)
            if status == "done":
                return self._done()
            self._track_plan(card)
            cid = _cluster_of(card)["id"] or "fill"
            if card.get("needs_person") or self.failures.get(cid, 0) >= self.budgets.escalate_after:
                return self._escalate(card)
            if not self._step(card):
                return

    def _read_card(self) -> tuple[JsonDict, bool]:
        while True:
            out, err = self._call("get_assembly", {"kind": "card"})
            if not err:
                return out, True
            if _err(out)[0] in ("assembly_busy", "busy") and self._busy_wait():
                continue
            if self.state != "paused":
                self._tool_error("get_assembly", out)
            return {}, False

    # ---- one step

    def _step(self, card: JsonDict, forced: str | None = None) -> bool:
        """Answer one card. ``False`` ends the turn (state set). ``forced='person'`` applies the default."""
        h = self.host
        step_id = str(card.get("step_id") or "")
        self.current_step = step_id
        sout, serr = self._call("get_assembly", {"kind": "summary"})
        summary: JsonDict = {} if serr else sout
        menu = ap.build_menu(card, show_default=self.show_default)
        if not menu:
            self._notice("error", f"Step {step_id} has no answers; stopping.", error=True)
            self._end("stopped")
            return False
        plain = menu if not self.show_default else ap.build_menu(card, show_default=False)
        d = ap.default_index(card, plain)
        if d < 0:
            d = _skip_or_first(plain)
        by, choice, reply_text, invalid, tokens, model_ms = "policy", d, "", 0, None, None
        requested = "person" if forced == "person" else None
        if requested or self.policy_mode or self._stale.get(step_id, 0) >= self.budgets.stale_state_retries:
            by = "policy"
        else:
            by, choice, reply_text, invalid, tokens, model_ms = self._ask_model(
                card, summary, menu, d, step_id
            )
            if h.stopped():
                raise _Stop  # the answer is thrown away, nothing is written
        item = menu[choice]
        args = {**ap.step_args(card, item), "source": "model" if by == "model" else "policy"}
        out, err = self._call("assembly_step", args)
        if err:
            return self._after_error(card, out, step_id)
        result = str(out.get("result") or "")
        job = out.get("job")
        if result == "running" and isinstance(job, str):
            self.state = "waiting_job"
            h.emit()
            view = h.wait_job(job, True)
            self.state = "running"
            res = view.get("result")
            result = str(res.get("result") or "") if isinstance(res, dict) else ""  # pyright: ignore[reportUnknownMemberType]
            result = result or ("committed" if view.get("status") == "done" else str(view.get("status")))
        self._record(
            card, summary, menu, d, choice, by, reply_text, invalid, tokens, model_ms, out, result, requested
        )
        cid = _cluster_of(card)["id"] or "fill"
        if step_id == self.waiting_step:
            self.waiting_step = self.waiting_cluster = self.waiting_plan = self.waiting_card = None
        self._own_plan_hash(out)
        if requested == "person":
            self.failures.pop(cid, None)
        elif result == "rolled_back" or by == "policy:invalid":
            self.failures[cid] = self.failures.get(cid, 0) + 1
        self.last_note = _result_note(result, out)
        self._busy = 0
        self._run_steps += 1
        if result == "pending":
            self._notice("paused", "A commit waits for you. Accept or reject it, then press Continue.")
            self._end("paused")
            return False
        return True

    def _ask_model(
        self, card: JsonDict, summary: JsonDict, menu: Sequence[ap.MenuItem], d: int, step_id: str
    ) -> tuple[str, int, str, int, list[int] | None, int | None]:
        """``(by, choice, reply, invalid, tokens, ms)`` after at most two requests."""
        h = self.host
        b = self.budgets
        system = ap.system_text(self.instructions)
        user = ap.render_step(card, summary, menu, note=self.last_note, person_note=self.person_note)
        num_ctx = self.settings_num_ctx if self.ctx_local else max(self.settings_num_ctx, 100_000)
        user, ok = ap.fit(system, user, num_ctx, b.reply_tokens)
        if not ok:
            self._fallback("policy:context")
            return "policy:context", d, "", 0, None, None
        if h.decide is not None:
            return self._ask_decider(h.decide, system, user, menu, d, step_id)
        messages: list[JsonDict] = [{"role": "user", "text": user}]
        tin = tout = 0
        t0 = h.clock()
        text = ""
        invalid = 0
        for attempt in range(b.requests_per_step):
            if h.stopped():
                raise _Stop
            try:
                reply = h.ask(system, messages, step_id)
            except ProviderError as exc:
                return self._provider_error(str(exc), d, tin, tout, t0)
            tin += reply.input_tokens
            tout += reply.output_tokens
            text = reply.text.strip()
            if not text:
                return self._provider_error("the model sent an empty reply", d, tin, tout, t0)
            self.provider_run = 0
            try:
                pick = ap.parse_step_answer(text, menu)
            except ap.ChoiceError as exc:
                invalid += 1
                self.invalid += 1
                if attempt + 1 >= b.requests_per_step:
                    break
                messages = [
                    {"role": "user", "text": user},
                    {"role": "assistant", "text": text[:REPLY_KEEP]},
                    {"role": "user", "text": ap.reask_note(str(exc))},
                ]
                continue
            ms = int((h.clock() - t0) * 1000)
            if pick is None:
                self._fallback("policy:abstain")
                return "policy:abstain", d, text[:REPLY_KEEP], invalid, [tin, tout], ms
            self.fallback_run = 0
            return "model", pick, text[:REPLY_KEEP], invalid, [tin, tout], ms
        self._fallback("policy:invalid")
        return "policy:invalid", d, text[:REPLY_KEEP], invalid, [tin, tout], int((h.clock() - t0) * 1000)

    def _ask_decider(
        self,
        decide: Callable[[str, str, dict[str, str], str], Decision],
        system: str,
        user: str,
        menu: Sequence[ap.MenuItem],
        d: int,
        step_id: str,
    ) -> tuple[str, int, str, int, list[int] | None, int | None]:
        """One request to a decision model: no reply to parse, so no second request."""
        t0 = self.host.clock()
        instructions, state, options = ap.decision_request(system, user, menu)
        try:
            dec = decide(instructions, state, options, step_id)
        except ProviderError as exc:
            return self._provider_error(str(exc), d, 0, 0, t0)
        tokens = [dec.reply.input_tokens, dec.reply.output_tokens]
        ms = int((self.host.clock() - t0) * 1000)
        text = dec.reply.text[:REPLY_KEEP]
        self.provider_run = 0
        try:
            pick = ap.decision_pick(dec.choice, menu)
        except ap.ChoiceError:
            self.invalid += 1
            self._fallback("policy:invalid")
            return "policy:invalid", d, text, 1, tokens, ms
        if dec.confidence < self.min_confidence:
            self._fallback("policy:unsure")
            return "policy:unsure", d, text, 0, tokens, ms
        self.fallback_run = 0
        return "model", pick, text, 0, tokens, ms

    def _provider_error(
        self, message: str, d: int, tin: int, tout: int, t0: float
    ) -> tuple[str, int, str, int, list[int] | None, int | None]:
        self.provider_run += 1
        self.provider_errors += 1
        if self.provider_errors % 5 == 1:
            self._notice("error", self.host.explain(message)[:600], error=True)
        self._fallback("policy:provider")
        ms = int((self.host.clock() - t0) * 1000)
        return "policy:provider", d, "", 0, [tin, tout] if tin or tout else None, ms

    def _fallback(self, why: str) -> None:
        self.fallback_run += 1
        b = self.budgets
        if not self.policy_mode and (
            self.fallback_run >= b.fallback_streak or self.provider_run >= b.provider_error_streak
        ):
            self.policy_mode = True
            self._notice(
                "policy_mode",
                "The model is not answering usefully; copperlint's default policy runs the remaining "
                "steps. Use Let the model answer again to hand the run back.",
                policy_mode=True,
                why=why,
            )

    # ---- results of a step

    def _after_error(self, card: JsonDict, out: JsonDict, step_id: str) -> bool:
        code, message = _err(out)
        if code == "stale_step":
            cur = _details(out).get("current_step_id")
            self._stale_steps += 1
            self._notice(
                "stale_step",
                f"Step {step_id} was answered elsewhere"
                + (f"; the current step is {cur}." if isinstance(cur, str) and cur else "."),
            )
            if self._stale_steps >= STALE_STEP_CAP:
                self._notice("paused", "The steps keep changing under the run; paused. Press Continue.")
                self._end("paused")
                return False
            return True
        if code == "stale_state":
            n = self._stale.get(step_id, 0) + 1
            self._stale[step_id] = n
            if n > self.budgets.stale_state_retries + 1:
                self._notice("paused", f"The board kept changing under step {step_id}; paused.", error=True)
                self._end("paused")
                return False
            return True  # read the card again; after the retries the default policy answers
        if code == "assembly_done":
            self._done()
            return False
        if code == "held" or (code == "invalid_answer" and message.startswith("the run is blocked")):
            reason = "held" if code == "held" else message.rsplit(":", 1)[-1].strip()
            self._blocked({"blocked": reason, "note": ""})
            return False
        if code == "needs_person":
            # the engine keeps this step for a person (it failed too often, or a region has no room for its
            # parts) and refuses the chat's answers, the policy's included: wait for the person
            self._escalate(card, refused=True)
            return False
        if code == "invalid_answer":
            self.invalid += 1
            self._notice("error", f"Step {step_id}: the answer was refused ({message}).", error=True)
            self._end("stopped")
            return False
        if code in ("assembly_busy", "busy"):
            return self._busy_wait()
        if code in ("paused", "escalated"):
            self._notice("paused", "Agents are paused in the window. Resume agents, then press Continue.")
            self._end("paused")
            return False
        if code in ("pending_commit", "limit_reached"):
            self._notice("paused", f"{message} Then press Continue.")
            self._end("paused")
            return False
        if code == "transaction_open":
            self._notice(
                "paused",
                f"A transaction is open ({message}); commit or roll it back in the window.",
            )
            self._end("paused")
            return False
        if code == "budget_exhausted":
            self._budget_stop(out)
            return False
        self._tool_error("assembly_step", out)
        return False

    def _budget_stop(self, out: JsonDict) -> None:
        details = _details(out)
        limit = details.get("limit")
        n = f"{limit}" if isinstance(limit, int) and not isinstance(limit, bool) else ""
        if "steps" in details:
            self._notice(
                "paused",
                f"The open transaction used its {n} steps; commit it in the window, then press Continue.",
                error=True,
            )
            self._end("paused")
            return
        self._notice(
            "stopped",
            "This chat used its MCP step budget" + (f" ({n} per session)" if n else "") + ". End it and "
            "start a new one; the plan keeps the progress.",
            error=True,
        )
        self._end("stopped")

    def _tool_error(self, tool: str, out: JsonDict) -> None:
        code, message = _err(out)
        if tool == "get_assembly" and code in ("paused", "escalated"):
            self._notice("paused", "Agents are paused in the window. Resume agents, then press Continue.")
            self._end("paused")
            return
        if code == "budget_exhausted":
            self._budget_stop(out)
            return
        text = {
            "no_plan": "The plan file is gone; make a plan in the Assembly tab, or ask Claude Code to plan.",
        }.get(code, f"{tool}: {code}: {message}"[:600])
        self._notice("error", text, error=True, code=code)
        self._end("stopped")

    def _busy_wait(self) -> bool:
        """Wait a little for a busy assembly; ``False`` (state paused) after ``busy_retries`` tries."""
        self._busy += 1
        if self._busy > self.budgets.busy_retries:
            self._notice("paused", "The assembly stayed busy; paused. Press Continue when it is free.")
            self._end("paused")
            return False
        self.host.sleep(self.budgets.busy_wait_s)
        return True

    def _record(
        self,
        card: JsonDict,
        summary: JsonDict,
        menu: Sequence[ap.MenuItem],
        d: int,
        choice: int,
        by: str,
        reply: str,
        invalid: int,
        tokens: list[int] | None,
        model_ms: int | None,
        out: JsonDict,
        result: str,
        requested: str | None = None,
    ) -> None:
        self.steps += 1
        if by == "model":
            self.by_model += 1
        elif requested == "person":
            self.by_person += 1
        else:
            self.by_policy += 1
        local = card.get("local")
        item: JsonDict = {
            "role": "step",
            "kind": "step",
            "step_id": card.get("step_id"),
            "step_n": card.get("n"),
            "of": card.get("of"),
            "phase": card.get("phase"),
            "cluster": _cluster_of(card),
            "menu": [m.as_json() for m in menu],
            "default": d,
            "choice": choice,
            "reply": reply,
            "by": by,
            "invalid": invalid,
            "result": result or None,
            "tokens": tokens,
            "model_ms": model_ms,
            "plan_hash": card.get("plan_hash"),
        }
        if requested:
            item["requested_by"] = requested
        for k in ("hard_before", "hard_after"):
            if out.get(k) is not None:
                item[k] = out[k]
        if isinstance(local, dict):
            item["local"] = {"hard": local.get("hard"), "soft": local.get("soft")}  # pyright: ignore[reportUnknownMemberType]
        self.host.add(item)
        self.host.emit()
        hb, ha = out.get("hard_before"), out.get("hard_after")
        self.step_log.append(
            {
                "kind": "step",
                "step_id": card.get("step_id"),
                "phase": card.get("phase"),
                "card": card,
                "summary": summary,
                "default": d,
                "menu": [m.as_json() for m in menu],
                "answer": choice,
                "by": by,
                **({"requested_by": requested} if requested else {}),
                "invalid": invalid,
                "result": result or None,
                "hard_before": hb if isinstance(hb, int) and not isinstance(hb, bool) else None,
                "hard_after": ha if isinstance(ha, int) and not isinstance(ha, bool) else None,
                "tokens": tokens,
            }
        )
        del self.step_log[: max(0, len(self.step_log) - STEP_LOG_KEEP)]

    # ---- escalation, blocked, done

    def _escalate(self, card: JsonDict, refused: bool = False) -> None:
        """Wait for the person at ``card``. ``refused``: the engine refused the chat's answer to it, so only
        the person answers it (copperlint cannot decide it from the chat); said even when the run already
        waits at that step (the person pressed "let copperlint decide").

        The item carries the card's step id, plan hash, card id and menu: the window's buttons on it send the
        person's answer to the window-only step route with those, never through this chat. A new item is
        added when the step, the plan or the board state at the step changed (another card id), so the
        buttons on screen answer the current card. The cluster's label (written by a planner) is clipped and
        quoted: it is data, never an instruction next to the buttons."""
        step_id = str(card.get("step_id") or "")
        plan_hash = card.get("plan_hash")
        cid = card.get("card_id")
        card_key = cid if isinstance(cid, str) else None
        if card.get("phase") == "hand":
            return self._escalate_hand(card, step_id, plan_hash, card_key)
        refs = _members(card)
        if refs:
            self._call("select_in_kicad", {"refs": refs})
        menu = ap.build_menu(card, show_default=True)
        cl = _cluster_of(card)
        cl = {**cl, "label": _clip_label(cl["label"])}
        if (
            self.waiting_step != step_id
            or self.waiting_plan != plan_hash
            or self.waiting_card != card_key
            or refused
        ):
            self.waiting_step = step_id
            self.waiting_plan = plan_hash if isinstance(plan_hash, str) else None
            self.waiting_card = card_key
            name = f'cluster "{cl["label"]}"' if cl["label"] else (cl["id"] or "the loose parts")
            self.host.add(
                {
                    "role": "step",
                    "kind": "needs_person",
                    "step_id": step_id,
                    "step_n": card.get("n"),
                    "of": card.get("of"),
                    "phase": card.get("phase"),
                    "cluster": cl,
                    "menu": [m.as_json() for m in menu],
                    "default": ap.default_index(card, ap.build_menu(card, show_default=False)),
                    "text": f"Step {step_id} on {name} needs you. The parts are selected "
                    + (
                        "in KiCad. Pick an answer here or in the Assembly tab: this step takes a person's "
                        "answer only."
                        if refused
                        else "in KiCad. Pick an answer here or in the Assembly tab, or let copperlint decide."
                    ),
                    "plan_hash": plan_hash,
                    "card_id": card_key,
                }
            )
        self.current_step = step_id
        self.waiting_cluster = cl["id"] or "fill"
        self._end("waiting_person")

    def _escalate_hand(self, card: JsonDict, step_id: str, plan_hash: Any, card_key: str | None) -> None:
        """The run waits at a group a person places: no menu, no model call, nothing to answer here. The item
        names the open hand groups; the person places them in the Hand placement tab, then presses Resume."""
        cl = _cluster_of(card)
        info = card.get("hand")
        opened = info.get("open") if isinstance(info, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        groups = [str(g) for g in opened if isinstance(g, str)] if isinstance(opened, list) else []  # pyright: ignore[reportUnknownVariableType]
        if cl["id"] and cl["id"] not in groups:
            groups.insert(0, cl["id"])
        if self.waiting_step != step_id or self.waiting_plan != plan_hash or self.waiting_card != card_key:
            self.waiting_step = step_id
            self.waiting_plan = plan_hash if isinstance(plan_hash, str) else None
            self.waiting_card = card_key
            self.host.add(
                {
                    "role": "step",
                    "kind": "needs_person",
                    "reason": "hand",
                    "hand": groups,
                    "step_id": step_id,
                    "step_n": card.get("n"),
                    "of": card.get("of"),
                    "phase": "hand",
                    "text": "The run waits for you to place: "
                    + ", ".join(groups)
                    + ". Place them in the Hand placement tab, then press Resume.",
                    "plan_hash": plan_hash,
                    "card_id": card_key,
                }
            )
        self.current_step = step_id
        self.waiting_cluster = cl["id"] or "fill"
        self._end("waiting_person")

    def _blocked(self, card: JsonDict) -> None:
        reason = str(card.get("blocked") or "")
        note = str(card.get("note") or "")
        text = {
            "held": "Only some parts can move; see the banner at the top of the window (hold or leave the "
            "bulk change, or Release all holds). " + note,
            "no_outline": "Draw the outline in KiCad, then press Continue.",
            "copper": "Tracks hold every part copperlint could move, so the assembly stopped. "
            + (f"{note}." if note else "Remove those tracks in KiCad to let them move, then press Continue."),
            "no_plan": "Make a plan in the Assembly tab, or ask Claude Code to plan; then press Continue.",
        }.get(reason, f"The assembly is blocked ({reason or 'unknown'}). {note}")
        self._notice("blocked", text.strip(), reason=reason)
        self._end("blocked")

    def _done(self) -> None:
        sout, serr = self._call("get_assembly", {"kind": "summary"})
        c = sout.get("counts", {}) if not serr and isinstance(sout.get("counts"), dict) else {}  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        self._notice(
            "done",
            f"The assembly is done: {c.get('placed', 0)} placed, {c.get('skipped', 0)} skipped; "
            f"{self.steps} steps by you in this chat ({self.by_model} model, {self.by_policy} policy, "
            f"{self.by_person} person).",
        )
        self._end("done")

    # ---- plan changes

    def _track_plan(self, card: JsonDict) -> None:
        h = str(card.get("plan_hash") or "")
        if self.plan_hash is None:
            self.plan_hash = h or None
            self.plan_rows = self._read_rows()[0]
            return
        if h and h != self.plan_hash:
            self._plan_changed(card, h)

    def _own_plan_hash(self, out: JsonDict) -> None:
        """The step's own change of the plan (a split, a status) is not reported as ``plan_changed``."""
        h = out.get("plan_hash")
        if isinstance(h, str) and h and self.plan_hash is not None and h != self.plan_hash:
            self.plan_hash = h
            self.plan_rows = self._read_rows()[0]

    def _read_rows(self) -> tuple[dict[str, tuple[Any, Any, Any]], JsonDict]:
        rows: dict[str, tuple[Any, Any, Any]] = {}
        head: JsonDict = {}
        cursor: str | None = None
        for page in range(PLAN_PAGES):
            args: JsonDict = {"kind": "plan"}
            if cursor:
                args["cursor"] = cursor
            out, err = self._call("get_assembly", args)
            if err:
                break
            if page == 0:
                head = out
            for r in out.get("clusters") or []:
                if isinstance(r, dict) and r.get("id"):
                    rows[str(r["id"])] = _row_key(r)  # pyright: ignore[reportUnknownArgumentType]
            pg = out.get("page")
            cursor = pg.get("next_cursor") if isinstance(pg, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if not cursor:
                break
        return rows, head

    def _plan_changed(self, card: JsonDict, new_hash: str) -> None:
        before = self.plan_hash
        rows, head = self._read_rows()
        old = self.plan_rows or {}
        added = [k for k in rows if k not in old]
        removed = [k for k in old if k not in rows]
        changed = [k for k in rows if k in old and rows[k] != old[k]]
        who = head.get("changed") if isinstance(head.get("changed"), dict) else {}
        by, at, tool = (who.get("by"), who.get("at"), who.get("tool")) if who else (None, None, None)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        review = ap.review_state(head.get("review")) if head.get("review") else None
        for k in removed:
            self.failures.pop(k, None)
        src = " ".join(
            x
            for x in (f"by {by}" if by else "", f"at {at}" if at else "", f"with {tool}" if tool else "")
            if x
        )
        text = (
            "The assembly plan changed" + (f" ({src})" if src else "") + f": {len(added)} clusters added, "
            f"{len(removed)} removed, {len(changed)} changed."
            + (f" Review is now {review}." if review else "")
            + f" Continuing from step {card.get('step_id')}."
        )
        self._notice(
            "plan_changed",
            text,
            plan_hash_before=before,
            plan_hash_after=new_hash,
            by=by,
            at=at,
            tool=tool,
            added=len(added),
            removed=len(removed),
            changed=len(changed),
            review=review,
        )
        self.plan_hash = new_hash
        self.plan_rows = rows

    # ---- egress disclosure

    def _announce_egress(self) -> None:
        self._notice(
            "egress",
            f"Each step sends about 2 kB to {self.endpoint} ({self.transport}): part references, values, "
            "packages, up to 6 net names, scores and candidate positions of one cluster, and a plan summary.",
        )


def _skip_or_first(menu: Sequence[ap.MenuItem]) -> int:
    for m in menu:
        if m.answer == "skip":
            return m.i
    return 0


def _result_note(result: str, out: Mapping[str, Any]) -> str:
    """``Last step: accepted; HARD 512 -> 509.`` for the next step's text (<= 300 chars)."""
    if not result:
        return ""
    text = f"Last step: {result}"
    hb, ha = out.get("hard_before"), out.get("hard_after")
    if isinstance(hb, int) and isinstance(ha, int):
        text += f"; HARD {hb} -> {ha}"
    return text + "."


def dumps_log(run: AssemblerRun) -> str:
    """The step log as ``copperlint/assembly-steps@0`` JSON lines: a header line, then one line per step."""
    header: JsonDict = {
        "schema": "copperlint/assembly-steps@0",
        "kind": "header",
        "source": "chat",
        "prompt_version": ap.ASM_PROMPT_VERSION,
        "plan_hash": run.plan_hash,
        "created": run.created or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model": {"provider": run.provider_name, "model": run.model_name} if run.model_name else None,
    }
    rows = [header, *run.step_log]
    return "\n".join(json.dumps(r, sort_keys=True) for r in rows) + "\n"
