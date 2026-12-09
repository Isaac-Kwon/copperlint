"""The bounded placement loop against a scripted tool layer: choices are validated, steps are previewed,
only an improvement is applied, a HARD increase is always refused, and the budgets stop the run."""

from __future__ import annotations

import json
from typing import Any

import pytest

from copperlint.mcp import schemas
from copperlint.placer_agent.loop import (
    Budgets,
    ChoiceError,
    TurnLog,
    build_options,
    combine,
    hard_raised,
    improves,
    parse_choice,
    run_loop,
    score_of,
)
from copperlint.placer_agent.providers import MockProvider, ProviderError, Reply
from copperlint.placer_agent.toolclient import ToolError

Json = dict[str, Any]


def sc(hard: int, mag: float, soft: float) -> Json:
    return {"hard": hard, "hard_magnitude_mm": mag, "soft_cost": soft}


def viol(rule: str, ref: str, size: float, tier: str = "SOFT", fix: list[Json] | None = None) -> Json:
    key = "magnitude_mm" if tier == "HARD" else "cost"
    return {
        "id": f"{rule}:{ref}",
        "rule": rule,
        "tier": tier,
        key: size,
        "refs": [ref],
        "fixable": True,
        "hint": f"fix {ref}",
        "fix": fix or [{"tool": "move_to", "args": {"ref": ref, "x_mm": 1, "y_mm": 2}}],
    }


class FakeTools:
    """A tiny board: each option name maps to the score it leads to."""

    def __init__(self, report: list[Json], outcomes: dict[str, Json]) -> None:
        self.report = report
        self.outcomes = outcomes  # ref -> {"after": score, "apply_after": score?, "preview_raise": bool}
        self.score = sc(2, 10.0, 100.0)
        self.hash = 1
        self.calls: list[tuple[str, Json]] = []
        self.txn = False
        self.pending: Json | None = None
        self.stale_once = False

    def _ref(self, args: Json) -> str:
        return str(args["actions"][0]["args"]["ref"])

    def call(self, tool: str, args: Json | None = None) -> Json:
        args = args or {}
        tool = schemas.operation(tool, args)  # the merged tools' operations keep their old names here
        self.calls.append((tool, args))
        if tool == "get_lint_report":
            return {
                "state_hash": f"sha256:{self.hash}",
                "summary": dict(self.score),
                "violations": [v for v in self.report if v["refs"][0] not in self.fixed],
                "group_fixes": [],
            }
        if tool == "preview_actions":
            out = self.outcomes[self._ref(args)]
            return {
                "score_before": self.score,
                "score_after": out["after"],
                "would_raise_hard": out.get("preview_raise", False),
                "refused": None,
                "state_hash_before": f"sha256:{self.hash}",
            }
        if tool == "begin":
            self.txn = True
            return {"txn": 1}
        if tool == "apply_actions":
            if self.stale_once:
                self.stale_once = False
                raise ToolError("apply_actions", "stale_state", "the board changed")
            assert args["expected_state_hash"] == f"sha256:{self.hash}"
            out = self.outcomes[self._ref(args)]
            self.pending = out.get("apply_after", out["after"])
            self.last_ref = self._ref(args)
            return {"applied": True, "score_after": self.pending}
        if tool == "commit":
            assert self.pending is not None
            self.score, self.pending, self.txn = self.pending, None, False
            self.hash += 1
            self.fixed.add(self.last_ref)
            return {"committed": True}
        if tool == "rollback":
            self.pending, self.txn = None, False
            return {}
        if tool == "get_board_summary":
            return {"score": self.score}
        raise AssertionError(tool)

    fixed: set[str]
    last_ref: str


def tools_for(report: list[Json], outcomes: dict[str, Json]) -> FakeTools:
    t = FakeTools(report, outcomes)
    t.fixed = set()
    return t


def first_picker(user: str) -> str:
    return '{"choose": [0]}'


def names(t: FakeTools) -> list[str]:
    return [c[0] for c in t.calls]


# ---- choice parsing ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ('{"choose": [1]}', [1]),
        ('{"choose": 2}', [2]),
        ('```json\n{"choice": [0, 2]}\n```', [0, 2]),
        ('Sure. {"choose": [1, 1, 0]} done', [1, 0]),
        ("2", [2]),
        ("[0, 1]", [0, 1]),
        ('{"choose": "stop"}', None),
        ('{"choose": []}', "bad"),
        ('{"choose": null}', None),
        ("stop", None),
        ('{"choose": [9]}', "bad"),
        ('{"choose": [-1]}', "bad"),
        ('{"choose": [true]}', "bad"),
        ('{"choose": [0, 1, 2, 3]}', "bad"),
        ("I think option 1 is best", "bad"),
        ("", "bad"),
    ],
)
def test_parse_choice(text: str, want: list[int] | None | str) -> None:
    if want == "bad":
        with pytest.raises(ChoiceError):
            parse_choice(text, 4, 3)
    else:
        assert parse_choice(text, 4, 3) == want


def test_two_options_that_move_the_same_part_are_refused() -> None:
    report = {
        "violations": [
            viol("A", "C1", 5.0),
            viol("B", "C1", 4.0, fix=[{"tool": "rotate", "args": {"ref": "C1", "rot_deg": 90}}]),
            viol("C", "C2", 3.0),
        ],
    }
    opts = build_options(report, Budgets(), set())
    assert len(opts) == 3
    with pytest.raises(ChoiceError, match="both move C1"):
        combine(opts, [0, 1])
    assert len(combine(opts, [0, 2])) == 2


def test_options_skip_cheap_soft_unfixable_and_non_executable_and_rejected() -> None:
    cheap = viol("A", "C1", 0.4)
    unfixable = {**viol("B", "C2", 9.0), "fixable": False}
    manual = viol("C", "C3", 9.0, fix=[{"tool": "x", "args": {"ref": "C3"}, "executable": False}])
    ok = viol("D", "C4", 2.0)
    hard_small = viol("E", "C5", 0.1, tier="HARD")
    opts = build_options({"violations": [cheap, unfixable, manual, ok, hard_small]}, Budgets(), set())
    assert [o.refs for o in opts] == [["C4"], ["C5"]]
    again = build_options({"violations": [ok, hard_small]}, Budgets(), {opts[0].sig})
    assert [o.refs for o in again] == [["C5"]] and again[0].index == 0


def test_group_fixes_come_first() -> None:
    report = {
        "violations": [viol("HARD-OUTLINE", "C1", 3.0, tier="HARD")],
        "group_fixes": [
            {
                "rule": "HARD-OUTLINE",
                "refs": ["C1", "C2"],
                "actions": [{"tool": "move_inward", "args": {"ref": "C1"}}],
            }
        ],
    }
    opts = build_options(report, Budgets(), set())
    assert opts[0].kind == "group" and opts[0].tier == "HARD" and "GROUP HARD HARD-OUTLINE" in opts[0].line()


def test_score_key_order() -> None:
    assert improves(sc(2, 5, 9), sc(1, 50, 99))
    assert not improves(sc(1, 5, 9), sc(2, 1, 0))
    assert improves(sc(1, 5, 9), sc(1, 4, 99))
    assert improves(sc(0, 0, 9), sc(0, 0, 8))
    assert not improves(sc(0, 0, 9), sc(0, 0, 9))
    assert hard_raised(sc(0, 0, 9), sc(1, 1, 0)) and hard_raised(sc(1, 2, 9), sc(1, 3, 0))
    assert not hard_raised(sc(1, 2, 9), sc(1, 2, 99))
    assert score_of(None) == sc(0, 0.0, 0.0)


# ---- the loop ------------------------------------------------------------------------------------------


def one_fix_board() -> FakeTools:
    return tools_for([viol("PROX-CRIT", "C1", 50.0)], {"C1": {"after": sc(0, 0.0, 10.0)}})


def test_an_improving_step_is_previewed_applied_in_a_transaction_and_committed() -> None:
    t = one_fix_board()
    res = run_loop(t, MockProvider(), "s1", Budgets(), TurnLog(None))
    assert res.steps_applied == 1 and res.steps_rejected == 0
    assert names(t)[:6] == [
        "get_lint_report",
        "preview_actions",
        "begin",
        "apply_actions",
        "commit",
        "get_lint_report",
    ]
    assert res.score_start == sc(2, 10.0, 100.0) and res.score_end == sc(0, 0.0, 10.0)
    assert res.stop_reason == "no_options"
    assert all(a.get("session") == "s1" for _, a in t.calls)


def test_a_step_that_does_not_improve_is_never_applied() -> None:
    t = tools_for([viol("PROX-CRIT", "C1", 50.0)], {"C1": {"after": sc(2, 10.0, 100.0)}})
    res = run_loop(t, MockProvider(), "s1", Budgets(), TurnLog(None))
    assert res.steps_applied == 0 and res.steps_rejected == 1
    assert "apply_actions" not in names(t) and "begin" not in names(t)
    assert res.stop_reason == "no_options"  # the rejected option is not offered again


def test_a_hard_increase_is_refused_even_when_soft_improves() -> None:
    t = tools_for([viol("PROX-CRIT", "C1", 50.0)], {"C1": {"after": sc(3, 12.0, 1.0)}})
    res = run_loop(t, MockProvider(), "s1", Budgets(), TurnLog(None))
    assert res.steps_applied == 0 and "apply_actions" not in names(t)
    t2 = tools_for([viol("PROX-CRIT", "C1", 50.0)], {"C1": {"after": sc(0, 0.0, 1.0), "preview_raise": True}})
    assert run_loop(t2, MockProvider(), "s1", Budgets(), TurnLog(None)).steps_applied == 0
    assert "apply_actions" not in names(t2)


def test_an_applied_result_that_is_worse_than_the_preview_is_rolled_back() -> None:
    t = tools_for(
        [viol("PROX-CRIT", "C1", 50.0)],
        {"C1": {"after": sc(0, 0.0, 10.0), "apply_after": sc(3, 4.0, 5.0)}},
    )
    res = run_loop(t, MockProvider(), "s1", Budgets(), TurnLog(None))
    assert res.steps_applied == 0 and res.steps_rejected == 1
    assert "rollback" in names(t) and "commit" not in names(t)
    assert t.score == sc(2, 10.0, 100.0)


def test_a_stale_state_refreshes_and_retries() -> None:
    t = one_fix_board()
    t.stale_once = True
    res = run_loop(t, MockProvider(), "s1", Budgets(), TurnLog(None))
    assert res.steps_applied == 1 and res.steps_rejected == 0
    assert "rollback" in names(t)


def test_model_stop_and_unusable_replies() -> None:
    t = one_fix_board()
    res = run_loop(t, MockProvider(['{"choose": "stop"}']), "s1", Budgets(), TurnLog(None))
    assert res.stop_reason == "model_stop" and res.steps_applied == 0 and "preview_actions" not in names(t)
    t = one_fix_board()
    prov = MockProvider(["no idea", "still no", "nope", '{"choose":[0]}'])
    res = run_loop(t, prov, "s1", Budgets(max_invalid=2), TurnLog(None))
    assert res.stop_reason == "invalid_replies" and res.invalid_replies == 3 and res.steps_applied == 0
    t = one_fix_board()
    res = run_loop(t, MockProvider(["bad", '{"choose":[0]}']), "s1", Budgets(), TurnLog(None))
    assert res.invalid_replies == 1 and res.steps_applied == 1


def test_the_model_is_told_why_its_reply_was_not_usable() -> None:
    seen: list[str] = []

    def pick(user: str) -> str:
        seen.append(user)
        return '{"choose": [7]}' if len(seen) == 1 else '{"choose": [0]}'

    run_loop(one_fix_board(), MockProvider(choose=pick), "s1", Budgets(), TurnLog(None))
    assert "option 7 does not exist" in seen[1]


class Spender:
    name = "spender"
    model = "m"
    endpoint = ""

    def __init__(self, tokens: int) -> None:
        self.tokens = tokens

    def complete(self, system: str, user: str, max_tokens: int) -> Reply:
        return Reply('{"choose": [0]}', self.tokens, 10)


def many_fixes(n: int) -> FakeTools:
    report = [viol("PROX-CRIT", f"C{i}", 50.0 - i) for i in range(n)]
    outcomes = {f"C{i}": {"after": sc(2, 10.0, 99.0 - i)} for i in range(n)}
    t = tools_for(report, outcomes)
    return t


def test_budgets_stop_the_run() -> None:
    res = run_loop(many_fixes(5), MockProvider(), "s1", Budgets(max_turns=2, max_rejects=9), TurnLog(None))
    assert res.stop_reason == "max_turns" and res.turns == 2
    res = run_loop(many_fixes(5), Spender(500), "s1", Budgets(max_tokens=1000, max_rejects=9), TurnLog(None))
    assert res.stop_reason == "max_tokens" and res.tokens_in + res.tokens_out >= 1000
    ticks = iter(range(0, 1000, 40))
    res = run_loop(
        many_fixes(5),
        MockProvider(),
        "s1",
        Budgets(wall_s=100, max_rejects=9),
        TurnLog(None),
        clock=lambda: next(ticks),
    )
    assert res.stop_reason == "wall_time"
    flat = many_fixes(8)
    flat.outcomes = {f"C{i}": {"after": sc(2, 10.0, 100.0)} for i in range(8)}
    res = run_loop(flat, MockProvider(), "s1", Budgets(max_rejects=2), TurnLog(None))
    assert res.stop_reason == "stalled" and res.steps_rejected == 2


class Broken:
    name = "broken"
    model = "m"
    endpoint = "http://127.0.0.1:1"

    def complete(self, system: str, user: str, max_tokens: int) -> Reply:
        raise ProviderError("connection refused")


def test_a_provider_error_stops_cleanly_and_is_logged(tmp_path: Any) -> None:
    path = tmp_path / "log.jsonl"
    with path.open("w", encoding="utf-8") as fh:
        res = run_loop(one_fix_board(), Broken(), "s1", Budgets(), TurnLog(fh))
    assert res.stop_reason == "provider_error" and "connection refused" in res.error
    recs = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [r["kind"] for r in recs] == ["turn", "end"] and recs[0]["outcome"] == "provider_error"


def test_the_log_records_what_was_sent_and_what_came_back(tmp_path: Any) -> None:
    path = tmp_path / "log.jsonl"
    with path.open("w", encoding="utf-8") as fh:
        run_loop(one_fix_board(), MockProvider(), "s1", Budgets(), TurnLog(fh))
    recs = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    turn = recs[0]
    assert turn["kind"] == "turn" and turn["outcome"] == "applied" and turn["picks"] == [0]
    assert turn["reply"] == '{"choose": [0]}' and "PROX-CRIT" in turn["sent"]["user"]
    assert recs[-1]["kind"] == "end" and recs[-1]["steps_applied"] == 1
