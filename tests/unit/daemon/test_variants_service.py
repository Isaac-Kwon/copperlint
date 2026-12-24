"""Variants in the daemon: strategy hooks, plan deltas, and the order of a pick's checks (person only, stale,
unknown / failed, locked, HARD gate, one commit), over fakes of the session and the assembly service."""

from __future__ import annotations

import dataclasses
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from copperlint.assembling import Commit
from copperlint.daemon import api
from copperlint.daemon import variants as dv
from copperlint.daemon.errors import ServiceError
from copperlint.intent.variants import model as vm
from copperlint.solver.variants import ids as vids

BASE = {
    "state_hash": "sha256:state",
    "plan_hash": None,
    "intent_hash": "sha256:intent",
    "fab_hash": "sha256:fab",
    "kernel_version": "k1",
}
SCORE = {"hard": 0, "hard_mag": 0.0, "soft": 1.5, "by_rule": {}}
METRICS = {
    "moved": 1, "spread_ratio": 0.1, "hpwl_mm": 3.0, "rudy_peak": 0.2, "rudy_overflow_tiles": 0,
    "coarse": {"open": 0, "connections": 4}, "route": None,
}  # fmt: skip


def _id(tag: str) -> str:
    return "va-" + (tag * 10)[:10]


def _row(vid: str, rank: int, status: str = "ready") -> dict[str, Any]:
    return {
        "id": vid, "rank": rank, "label": "AB"[rank - 1], "strategy": "seed", "seed": rank, "status": status,
        "moves_hash": vids.moves_hash([]), "score": SCORE, "metrics": METRICS, "rank_basis": "coarse",
    }  # fmt: skip


def _variant(vid: str, status: str = "ready") -> dict[str, Any]:
    return {
        "schema": vm.SCHEMA, "kind": "variant", "set": SET, "id": vid, "base": BASE,
        "strategy": {"kind": "seed", "params": {"round": 0}}, "seed": 1, "status": status,
        "deterministic": True, "moves": [vm.move_doc("a", 1_000_000, 2_000_000, 90_000)],
        "score": SCORE, "metrics": METRICS,
    }  # fmt: skip


SET = "vs-" + "0" * 10
OK, BAD = _id("1"), _id("2")


class FakeAsm:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._job = None

    def plan_doc(self) -> None:
        return None

    def hand_fixed_keys(self) -> frozenset[str]:
        return frozenset()

    def _busy(self) -> ServiceError:
        return ServiceError("assembly_busy", "busy")


class FakeLog:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict[str, Any]]] = []

    def append(self, kind: str, **kw: Any) -> None:
        self.rows.append((kind, kw))


class FakeSession:
    sid = "s1"

    def __init__(self, tmp: Path, hard_rises: bool = False, committed: bool = True) -> None:
        self._tmp_dir = tmp
        self._log = FakeLog()
        self.hard_rises, self.committed = hard_rises, committed
        self.commits: list[tuple[Any, ...]] = []
        self.state = BASE["state_hash"]

    def assembly_snapshot(self) -> Any:
        static = SimpleNamespace(
            index={"a": 0, "b": 1}, footprints=[SimpleNamespace(ref="R1"), SimpleNamespace(ref="R2")]
        )
        pl = SimpleNamespace(locked=np.array([False, False]))
        return SimpleNamespace(
            state_hash=self.state, intent={}, fab={}, static=static, placement=pl, frozen=frozenset(),
            parked=frozenset(), ruleset=None,
        )  # fmt: skip

    def preview_poses(self, poses: Any, expected: str) -> dict[str, Any]:
        before, after = 0, 1 if self.hard_rises else 0
        return {
            "would_raise_hard": after > before, "new_hard": [{"id": "x"}] if after > before else [],
            "score_before": {"hard": before}, "score_after_est": {"hard": after},
        }  # fmt: skip

    def assembly_commit(self, poses: Any, label: str, release: Any, expected: str, actor: str) -> Commit:
        self.commits.append((dict(poses), label, tuple(release), expected, actor))
        return Commit(
            self.committed, 0, 0 if self.committed else 1, len(poses), {"id": 7, "state": "committed"}
        )

    def current_hash(self) -> str:
        return "sha256:after"

    def assembly_plan_path(self) -> Path:
        return self._tmp_dir / "assembly.yaml"  # sets are kept beside it, in variants/


@pytest.fixture
def svc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dv.VariantService:
    monkeypatch.setattr(dv, "frozen_rows", lambda static, pl, intent: {})
    s = dv.VariantService(FakeAsm(), FakeSession(tmp_path))  # type: ignore[arg-type]
    monkeypatch.setattr(
        s,
        "_current",
        lambda snap=None: {**BASE, "state_hash": s.s.state, "kernel_version": "k1"},  # type: ignore[attr-defined]
    )
    index = {
        "schema": vm.SCHEMA, "kind": "index", "set": SET, "scope": {"board": True}, "base": BASE,
        "request": {"n": 2, "strategies": [], "route_top_k": 0, "seed": 0, "mode": None},
        "variants": [_row(OK, 1), _row(BAD, 2, "failed")], "dropped": [], "picked": None,
    }  # fmt: skip
    folder = tmp_path / "variants" / SET
    dv._write(folder / "index.json", index)  # pyright: ignore[reportPrivateUsage]
    dv._write(folder / f"{OK}.json", _variant(OK))  # pyright: ignore[reportPrivateUsage]
    bad = {**_variant(BAD, "failed"), "moves": [], "error": {"code": "no_plan", "message": "no plan"}}
    dv._write(folder / f"{BAD}.json", bad)  # pyright: ignore[reportPrivateUsage]
    s._latest["board"] = SET  # pyright: ignore[reportPrivateUsage]
    return s


def _picked(svc: dv.VariantService) -> Any:
    idx = svc._index("board")  # pyright: ignore[reportPrivateUsage]
    assert idx is not None
    return idx["picked"]


def args(**kw: Any) -> dict[str, Any]:
    return {"scope": "board", "id": OK, "expected_state_hash": BASE["state_hash"], **kw}


def code(fn: Any, *a: Any) -> ServiceError:
    with pytest.raises(ServiceError) as e:
        fn(*a)
    return e.value


def test_only_a_person_picks_or_previews(svc: dv.VariantService) -> None:
    for fn in (svc.pick, svc.preview):
        for actor in ("agent:claude", "cli", "agent:chat-1"):
            assert code(fn, args(), actor).code == "person_only"
    assert not svc.s.commits  # type: ignore[attr-defined]


def test_stale_state_comes_before_the_variant_checks(svc: dv.VariantService) -> None:
    e = code(svc.pick, args(id="va-ffffffffff", expected_state_hash="sha256:older"), "human:ui")
    assert (
        e.code == "stale_state"
        and e.details is not None
        and e.details["current_state_hash"] == BASE["state_hash"]
    )
    svc.s.state = "sha256:moved"  # type: ignore[attr-defined]
    assert code(svc.pick, args(), "human:ui").code == "stale_state"
    assert not svc.s.commits  # type: ignore[attr-defined]


def test_unknown_and_failed_variants(svc: dv.VariantService) -> None:
    e = code(svc.pick, args(id="va-ffffffffff"), "human:ui")
    assert e.code == "unknown_variant" and e.http_status == 404
    e = code(svc.pick, args(id=BAD), "human:ui")
    assert e.code == "variant_failed" and e.http_status == 409 and e.message == "no plan"


def test_a_failed_row_has_no_numbers_and_says_why(svc: dv.VariantService) -> None:
    """A failed candidate is not shown as a clean one (HARD 0, SOFT 0) and does not sort first: its numbers
    are null in the table and in an MCP read, and the row carries the reason it did not finish."""
    rows = {r["id"]: r for r in svc.read(None, None, None, compact=True)["rows"]}
    bad, ok = rows[BAD], rows[OK]
    assert all(bad[k] is None for k in ("hard", "hard_mag", "soft", "moved", "coarse_open"))
    assert bad["error"] == "no plan" and "error" not in ok and ok["hard"] == 0
    one = svc.read(None, BAD, None, compact=True)["body"]
    assert one["error"] == "no plan" and one["error_code"] == "no_plan" and one["row"]["hard"] is None


def test_a_failed_job_of_the_scope_says_why_with_its_details(svc: dv.VariantService) -> None:
    job = SimpleNamespace(
        id="job-3", status="failed", meta={"variants": "run", "scope": "board"},
        error={"code": "copper_held", "message": "tracks hold a part", "details": {"parts": ["R1"]}},
    )  # fmt: skip
    svc.asm._job = job  # type: ignore[attr-defined]
    body = svc.read(None, None, None, compact=True)["body"]
    assert body["failed_job"] == {
        "job": "job-3", "what": "run", "code": "copper_held", "message": "tracks hold a part",
        "details": {"parts": ["R1"]},
    }  # fmt: skip
    assert "failed_job" not in svc.read("c1", None, None, compact=True)["body"]  # another scope's job
    job.status = "done"
    assert "failed_job" not in svc.read(None, None, None, compact=True)["body"]


def test_sets_are_kept_beside_the_intent_and_found_after_a_restart(
    svc: dv.VariantService, tmp_path: Path
) -> None:
    """A daemon restart forgets which set is the newest; the sets beside the intent are read again (the pick
    record with them), and a new set of a scope replaces the older ones, leaving other files alone."""
    assert svc._root() == tmp_path / "variants"  # pyright: ignore[reportPrivateUsage]
    svc.pick(args(), "human:ui", "login-1")
    again = dv.VariantService(svc.asm, svc.s)
    again._current = svc._current  # type: ignore[method-assign]
    out = again.read(None, None, None, compact=True)
    assert out["body"]["set"] == SET and out["body"]["picked"] == OK
    newer = "vs-" + "1" * 10
    folder = tmp_path / "variants" / newer
    idx = vm.loads((tmp_path / "variants" / SET / "index.json").read_text(encoding="utf-8"))
    dv._write(folder / "index.json", {**idx, "set": newer, "picked": None})  # pyright: ignore[reportPrivateUsage]
    (tmp_path / "variants" / SET / "notes.txt").write_text("mine", encoding="utf-8")
    again._prune("board", newer)  # pyright: ignore[reportPrivateUsage]
    assert sorted(p.name for p in (tmp_path / "variants" / SET).iterdir()) == ["notes.txt"]
    assert again._kept_set("board") == newer  # pyright: ignore[reportPrivateUsage]
    assert again._kept_set("c1") is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize("why", ["locked", "held", "hand_group"])
def test_a_part_that_is_no_longer_free_refuses_the_whole_pick(
    svc: dv.VariantService, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    if why == "locked":
        monkeypatch.setattr(dv, "frozen_rows", lambda static, pl, intent: {0: "intent_lock"})
    elif why == "held":
        monkeypatch.setattr(svc.s, "assembly_snapshot", lambda: _held(svc.s))
    else:
        monkeypatch.setattr(svc.asm, "hand_fixed_keys", lambda: frozenset({"a"}))
    e = code(svc.pick, args(), "human:ui")
    assert e.code == why and e.details is not None and e.details["parts"][why] == ["R1"]
    assert not svc.s.commits  # type: ignore[attr-defined]


def _held(s: Any) -> Any:
    snap = FakeSession.assembly_snapshot(s)
    snap.frozen = frozenset({0})
    return snap


def test_would_raise_hard_applies_nothing(tmp_path: Path, svc: dv.VariantService) -> None:
    svc.s.hard_rises = True  # type: ignore[attr-defined]
    e = code(svc.pick, args(), "human:ui")
    assert e.code == "would_raise_hard"
    assert e.details == {"hard_before": 0, "hard_after": 1, "new_hard": [{"id": "x"}]}
    assert not svc.s.commits  # type: ignore[attr-defined]


def test_a_rolled_back_commit_leaves_the_set_unpicked(svc: dv.VariantService) -> None:
    svc.s.committed = False  # type: ignore[attr-defined]
    out = svc.pick(args(), "human:ui")
    assert out["applied"] is False and out["txn_state"] == "rolled_back"
    assert _picked(svc) is None


def test_a_pick_is_one_commit_with_a_short_message_and_is_recorded(svc: dv.VariantService) -> None:
    out = svc.pick(args(), "human:ui", "login-1")
    assert out["applied"] is True and out["txn_state"] == "committed" and out["moved"] == 1
    (call,) = svc.s.commits  # type: ignore[attr-defined]
    poses, label, release, expected, actor = call
    assert poses == {0: (1_000_000, 2_000_000, 90_000)}
    assert label == "copperlint: variant A" and len(label) <= dv.MESSAGE_MAX and release == ()
    assert expected == BASE["state_hash"] and actor == "human:ui"
    picked = _picked(svc)
    assert picked["id"] == OK and picked["by"] == "person" and picked["login"] == "login-1"
    assert picked["state_hash_after"] == "sha256:after" and picked["txn"] == 7
    assert svc.s._log.rows == [("variant_picked", {"set": SET, "id": OK, "moved": 1, "txn": 7})]  # type: ignore[attr-defined]


def test_preview_applies_nothing(svc: dv.VariantService) -> None:
    out = svc.preview(args(), "human:ui")
    assert out["applied"] is False and out["id"] == OK and out["start_state_hash"] == BASE["state_hash"]
    assert not svc.s.commits  # type: ignore[attr-defined]


def test_reads_show_the_table_stale_flag_and_paged_moves(svc: dv.VariantService) -> None:
    out = svc.read(None, None, None, compact=True)
    assert out["kind"] == "variants" and out["status"] == "ready" and out["body"]["set"] == SET
    assert out["body"]["stale"] is False
    assert [r["id"] for r in out["rows"]] == [OK, BAD] and "moves" not in out["rows"][0]
    one = svc.read(None, "A", None, compact=True)
    assert (
        one["rows"] == [{"t": "m", "id": "a", "pose": [1.0, 2.0, 90.0]}]
        and one["page"]["next_cursor"] is None
    )
    svc.s.state = "sha256:moved"  # type: ignore[attr-defined]
    stale = svc.read(None, None, None, compact=True)
    assert stale["body"]["stale"] is True and stale["body"]["reason"] == "state"
    assert code(lambda: svc.read(None, "va-ffffffffff", None, compact=True)).code == "unknown_variant"


def test_a_scope_without_a_set_is_none(svc: dv.VariantService) -> None:
    assert svc.read("c1", None, None, compact=True) == {
        "kind": "variants",
        "status": "none",
        "body": {"scope": "c1", "set": None},
    }


# -- strategies and the memory board


def test_hooks_only_change_order_or_set() -> None:
    assert dv.hooks_for("seed", 1) is None  # the seed strategy with no roots changes only the plan's seed
    h = dv.hooks_for("rotations", 5)
    assert h is not None and h.rotations is not None
    a, b = SimpleNamespace(id="a"), SimpleNamespace(id="b")
    for c in (a, b):  # two opposite quarter turns per cluster, the same on every call
        q = h.rotations(c)  # type: ignore[arg-type]
        assert len(q) == 2 and q[1] == q[0] + 2 and q[0] in (0, 1)
        assert dv.hooks_for("rotations", 5).rotations(c) == q  # type: ignore[union-attr,arg-type]
    n = dv.hooks_for("nearest_site", 1)
    assert n is not None and n.nearest_site is not None and n.nearest_site("fill") is True
    f = dv.hooks_for("floor_order", 3)
    assert f is not None and f.floor_order is not None
    plan = SimpleNamespace(
        clusters=[SimpleNamespace(id="a", parent=None), SimpleNamespace(id="b", parent="a")]
    )
    out = f.floor_order(plan, None, {"z": (0, 0)})  # type: ignore[arg-type]
    assert out["z"] == (0, 0) and out["a"][0] == 2 and "b" not in out
    assert f.floor_order(plan, None, {"z": (0, 0)}) == out  # type: ignore[arg-type]


def test_the_seed_strategy_drops_the_best_clean_site_of_one_root() -> None:
    roots = ("r1", "r2", "r3")
    picked = set()
    for seed in range(12):
        h = dv.hooks_for("seed", seed, roots)
        assert h is not None and h.floor_skip is not None
        skips = {r: h.floor_skip(SimpleNamespace(id=r)) for r in roots}  # type: ignore[arg-type]
        assert sorted(skips.values()) == [0, 0, 1]  # one root, one site
        assert h.floor_skip(SimpleNamespace(id="other")) == 0  # type: ignore[arg-type]
        picked |= {r for r, k in skips.items() if k}
    assert len(picked) > 1  # the seed picks the root


def test_replace_ops_per_scope() -> None:
    doc = {"clusters": [
        {"id": "r1", "parent": None, "status": "placed"}, {"id": "r2", "parent": None, "status": "todo"},
        {"id": "k1", "parent": "r1", "status": "placed"},
    ]}  # fmt: skip
    assert dv.replace_ops(doc, "board") == [{"op": "replace_cluster", "cluster": "r1"}]
    assert dv.replace_ops(doc, "k1") == [{"op": "replace_cluster", "cluster": "k1"}]
    with pytest.raises(ValueError):
        dv.replace_ops(doc, "nope")


def test_plan_delta_keeps_only_what_a_run_changed() -> None:
    before = {"clusters": [{"id": "a", "status": "placed"}, {"id": "b", "status": "placed"}],
              "progress": {"bodies": {"a": {"w": 1}, "b": {"w": 2}}}}  # fmt: skip
    after = {"clusters": [{"id": "a", "status": "placed"}, {"id": "b", "status": "staged"}],
             "progress": {"bodies": {"a": {"w": 1}, "b": {"w": 3}}}}  # fmt: skip
    assert dv.plan_delta(before, after) == ({"b": {"w": 3}}, {"b": "staged"})


def _snap(held: frozenset[int] = frozenset()) -> Any:
    static = SimpleNamespace(
        index={"a": 0, "b": 1, "c": 2},
        footprints=[SimpleNamespace(ref=r, key=k) for r, k in (("R1", "a"), ("R2", "b"), ("R3", "c"))],
    )
    return SimpleNamespace(copper_held=held, static=static, intent={}, frozen=frozenset())


def _plan(*status: str) -> dict[str, Any]:
    return {"clusters": [
        {"id": f"r{i}", "parent": None, "status": st, "members": [{"id": "abc"[i]}]}
        for i, st in enumerate(status)
    ]}  # fmt: skip


def test_refusals_come_before_any_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(snap: Any, doc: Any, scope: str = "board") -> dv.Refusal:
        with pytest.raises(dv.Refusal) as exc:
            dv.prepare_scope(snap, doc, scope)
        return exc.value

    r = refused(None, None)
    assert r.code == "no_plan" and "approve" in r.message
    monkeypatch.setattr(dv, "_copper_stop", lambda snap: True)
    monkeypatch.setattr(dv, "_copper_refs", lambda snap, rows=None: ["R1"])
    r = refused(_snap(frozenset({0})), _plan("placed"))
    assert r.code == "copper_held" and "tracks" in r.message
    monkeypatch.setattr(dv, "_copper_stop", lambda snap: False)
    assert refused(_snap(), _plan("todo", "staged")).code == "nothing_placed"
    assert "Assemble" in refused(_snap(), _plan("todo")).message
    # every placed group holds a part its tracks hold: nothing is free to place again
    r = refused(_snap(frozenset({0, 1})), _plan("placed", "placed", "todo"))
    assert r.code == "copper_held"
    assert r.details == {
        "kept": [{"cluster": "r0", "reason": "copper"}, {"cluster": "r1", "reason": "copper"}]
    }
    assert refused(_snap(), _plan("placed"), "nope").code == "unknown_cluster"
    assert refused(_snap(), _plan("todo"), "r0").code == "nothing_placed"
    assert refused(_snap(frozenset({0})), _plan("placed"), "r0").code == "copper_held"


@dataclasses.dataclass(frozen=True)
class _CopperSnap:
    """A board stand-in whose copper hold is the parts with no ``run_copper`` record (as ``Snapshot`` reads
    ``progress.on_copper``)."""

    static: Any
    intent: Any = dataclasses.field(default_factory=dict)
    frozen: frozenset[int] = frozenset()
    run_copper: Any = dataclasses.field(default_factory=dict)

    @property
    def copper_held(self) -> frozenset[int]:
        return frozenset(r for k, r in self.static.index.items() if k not in self.run_copper)


def test_copper_a_committed_step_put_a_part_onto_holds_nothing_for_a_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The plan's progress.on_copper is read before the refusal check, as an Assemble run reads it: a cluster
    whose parts a step put onto their copper is not refused as held by tracks."""
    monkeypatch.setattr(dv, "_copper_stop", lambda snap: False)
    monkeypatch.setattr(dv, "_copper_refs", lambda snap, rows=None: [])
    refuse = [{"ok": False, "error": {"code": "invalid_plan", "message": "stand-in"}}]
    monkeypatch.setattr(dv.edits, "apply_ops", lambda work, *a: (work, refuse))
    snap: Any = _CopperSnap(_snap().static)
    rec = {"pose": [1, 2, 0, 0], "copper": [[1, 2]]}
    doc = {**_plan("placed"), "progress": {"on_copper": {k: rec for k in ("a", "b", "c")}}}
    with pytest.raises(dv.Refusal) as plain:
        dv.prepare_scope(snap, _plan("placed"), "r0")
    assert plain.value.code == "copper_held"
    with pytest.raises(dv.Refusal) as exc:  # past the copper check: the stand-in plan refuses the cluster
        dv.prepare_scope(snap, doc, "r0")
    assert exc.value.code == "invalid_plan"


def test_a_pick_writes_the_copper_its_steps_put_parts_onto() -> None:
    before = {"progress": {"on_copper": {"a": {"pose": [0, 0, 0, 0], "copper": []}, "z": {"pose": [9]}}}}
    after = {"progress": {"on_copper": {"b": {"pose": [5, 0, 0, 0], "copper": [[1]]}, "z": {"pose": [9]}}}}
    moved = {"a": (1, 0, 0), "b": (5, 0, 0), "c": (7, 0, 0)}
    assert dv.on_copper_delta(before, after, moved) == {"a": None, "b": after["progress"]["on_copper"]["b"]}


class FakeStore:
    def __init__(self, doc: dict[str, Any]) -> None:
        self.doc, self.writes = doc, 0

    def read(self) -> dict[str, Any]:
        return self.doc

    def write(self, doc: dict[str, Any]) -> None:
        self.doc, self.writes = doc, self.writes + 1


def test_a_pick_updates_the_plans_copper_records(svc: dv.VariantService) -> None:
    """The copper records a variant carries go into the plan after the commit: ``None`` drops an entry, a
    record replaces one, and entries of parts the variant did not move stay."""
    new = {"pose": [5, 0, 0, 0], "copper": [[1, 2]]}
    folder = svc._folder(SET)  # pyright: ignore[reportPrivateUsage]
    dv._write(folder / f"{OK}.json", {**_variant(OK), "on_copper": {"a": None, "b": new}})  # pyright: ignore[reportPrivateUsage]
    keep = {"pose": [9, 0, 0, 0], "copper": []}
    old = {"pose": [0, 0, 0, 0], "copper": []}
    store = FakeStore({"plan_hash": None, "clusters": [], "progress": {"on_copper": {"a": old, "z": keep}}})
    svc.asm._store_for = lambda: store  # type: ignore[attr-defined]
    out = svc.pick(args(), "human:ui")
    assert out["applied"] and out["plan_recorded"] and store.writes == 1
    assert store.doc["progress"]["on_copper"] == {"b": new, "z": keep}


def test_a_nested_scope_set_has_one_run_and_says_why(
    svc: dv.VariantService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A group inside another group is placed again where it stands: the service plans one run and the set's
    index carries the note that says so."""
    from copperlint.solver.variants import plan as vplan

    start = SimpleNamespace(nested=True, kept=())
    monkeypatch.setattr(dv, "prepare_scope", lambda snap, doc, scope: start)
    planned: list[Any] = []

    def runs(start_: Any, rs: Any, base: Any, n: int, *a: Any) -> tuple[list[dv.RunResult], int]:
        planned.extend(rs)
        moves = {"a": (1_000_000, 2_000_000, 90_000)}
        return [dv.RunResult(rs[0], OK, "ready", moves=moves, final=object())], 1  # type: ignore[arg-type]

    cp = SimpleNamespace(
        rudy={"tile_mm": 1.0, "grid": [1, 1], "origin_mm": [0.0, 0.0], "peak_utilisation": 0.1,
              "util_permille": [1]},
        open=0, connections=4, expansions=1, pitch_nm=1_000_000, budget=10,
    )  # fmt: skip
    summary = {"hard": 0, "hard_magnitude": 0.0, "soft_cost": 0.0, "by_rule": {}}
    monkeypatch.setattr(dv, "compute_runs", runs)
    monkeypatch.setattr(dv, "lint", lambda *a, **k: {"body": {"summary": summary}})
    monkeypatch.setattr(dv, "coarse_preview", lambda *a, **k: cp)
    monkeypatch.setattr(dv, "spread_ratio", lambda *a, **k: 0.1)
    monkeypatch.setattr(dv, "hpwl_mm", lambda *a, **k: 3.0)

    def snapshot() -> Any:
        snap = FakeSession.assembly_snapshot(svc.s)  # type: ignore[arg-type]
        snap.routing, snap.facts = None, None
        return snap

    monkeypatch.setattr(svc.s, "assembly_snapshot", snapshot)
    job: Any = SimpleNamespace(cancel=threading.Event())
    status, out = svc._run_body(job, "one", vplan.Request(n=2, route_top_k=0))  # pyright: ignore[reportPrivateUsage]
    assert status == "done" and len(planned) == 1 and out["note"] == dv.NESTED_NOTE
    idx = svc._index("one")  # pyright: ignore[reportPrivateUsage]
    assert idx is not None and idx["note"] == dv.NESTED_NOTE and len(idx["variants"]) == 1


def test_the_service_refuses_a_run_without_a_plan_before_a_job(svc: dv.VariantService) -> None:
    launched: list[Any] = []
    svc.s.assembly_plan_path = lambda: "plan.yaml"  # type: ignore[attr-defined]
    svc.asm._launch = lambda *a, **k: launched.append(a)  # type: ignore[attr-defined]
    err = code(svc.run, {"scope": "board", "n": 2}, "human:ui")
    assert err.code == "no_plan" and not launched


def _result(i: int, h: str | None) -> dv.RunResult:
    from copperlint.solver.variants.plan import Run

    run = Run(i, "seed", (("round", i),), i)
    if h is None:
        return dv.RunResult(run, f"va-{i:010d}", "failed", error="stopped")
    return dv.RunResult(run, f"va-{i:010d}", "ready", {"k": (int(h), 0, 0)})


def test_compute_runs_stops_at_n_distinct_in_run_order(monkeypatch: pytest.MonkeyPatch) -> None:
    from copperlint.solver.variants.plan import Request, plan_runs

    plan = {0: "1", 1: "1", 2: None, 3: "2", 4: "3", 5: "4"}
    seen: list[int] = []

    def fake(start: Any, run: Any, base: Any, memo: Any, cancelled: Any) -> dv.RunResult:
        seen.append(run.index)
        return _result(run.index, plan.get(run.index, str(run.index)))

    monkeypatch.setattr(dv, "run_one", fake)
    runs = plan_runs("board", True, Request(n=3))
    out, computed = dv.compute_runs(None, runs, BASE, 3, 1, lambda: False)  # type: ignore[arg-type]
    assert [r.run.index for r in out] == [0, 1, 2, 3, 4] and computed == 5 and seen == [0, 1, 2, 3, 4]
    assert [r.moves_hash() is None for r in out] == [False, False, True, False, False]
    seen.clear()
    out, computed = dv.compute_runs(None, runs, BASE, 3, 1, lambda: True)  # type: ignore[arg-type]
    assert out == [] and computed == 0 and seen == []


def test_worker_count_is_bounded() -> None:
    assert dv.worker_count(1) == 1
    assert 1 <= dv.worker_count(12) <= dv.MAX_WORKERS


def test_the_memory_board_hash_is_the_board_not_the_path() -> None:
    from copperlint.assembling import Snapshot
    from copperlint.core.model import Placement

    z = np.zeros(2, dtype=np.int64)
    pl = Placement(z, z, z, np.zeros(2, dtype=np.int8), np.array([False, False]), None)  # type: ignore[arg-type]
    snap = Snapshot(None, pl, None, {}, {}, None, {}, frozenset(), frozenset(), "s0", 0, "")  # type: ignore[arg-type]

    def board(steps: list[dict[int, tuple[int, int, int]]]) -> str:
        be = dv.MemBackend(snap, {})
        for poses in steps:
            be.commit(poses, "x", (), "")
        return be.snap.state_hash

    a = board([{0: (5, 0, 0)}, {1: (7, 0, 0)}])
    assert a.startswith("mem:")
    assert (
        a
        == board([{1: (7, 0, 0)}, {0: (5, 0, 0)}])
        == board([{0: (9, 0, 0)}, {0: (5, 0, 0)}, {1: (7, 0, 0)}])
    )
    assert board([{0: (5, 0, 0)}]) != a
    assert board([]) == "s0"


# -- the routes


def test_variant_routes_and_their_auth() -> None:
    by = {(r.method, r.pattern.pattern): r.auth for r in api.ROUTES if "/variants" in r.pattern.pattern}
    writes = [k for k, a in by.items() if k[0] == "POST"]
    assert len(writes) == 4 and all(by[k] == "window" for k in writes)
    reads = [k for k in by if k[0] == "GET"]  # the table, a candidate's route document, its picture
    assert len(reads) == 3 and all(by[k] == "api" for k in reads)
    assert "variants" in api.ASM_KINDS


def test_the_full_route_needs_the_session_copy_not_the_file(svc: dv.VariantService) -> None:
    """A session that cannot copy its board says why, with a fixed sentence and the error's own code."""

    def fail() -> str:
        raise dv.ServiceError(
            "kicad_busy", "dialog open in C:/Users/someone/AppData/copy-1a2b/board.kicad_pcb"
        )

    svc.s.scratch_copy_text = fail  # type: ignore[attr-defined]
    text, why, cause = svc._source_text()  # pyright: ignore[reportPrivateUsage]
    assert text is None and cause == "kicad_busy" and "KiCad was busy" in why
    assert "C:" not in why and "copy-" not in why
    svc.s.scratch_copy_text = lambda: "(kicad_pcb)"  # type: ignore[attr-defined]
    assert svc._source_text() == ("(kicad_pcb)", "", "")  # pyright: ignore[reportPrivateUsage]


def test_a_failed_board_copy_is_retryable_not_a_500(svc: dv.VariantService) -> None:
    def fail() -> str:
        raise dv.ServiceError("not_connected", "gone")

    svc.s.scratch_copy_text = fail  # type: ignore[attr-defined]
    svc.s._board_path = svc.s._tmp_dir / "b.kicad_pcb"  # type: ignore[attr-defined]
    svc.asm._running = lambda: False  # type: ignore[attr-defined]
    err = code(svc.route, {"scope": "board", "id": OK}, "human:ui")
    assert err.code == "board_copy_failed" and err.retryable and err.http_status == 503
    assert err.details == {"cause": "not_connected"}


def test_a_permanent_copy_failure_is_not_retryable(svc: dv.VariantService) -> None:
    def fail() -> str:
        raise dv.ServiceError("unavailable", "no board")

    svc.s.scratch_copy_text = fail  # type: ignore[attr-defined]
    svc.s._board_path = svc.s._tmp_dir / "b.kicad_pcb"  # type: ignore[attr-defined]
    svc.asm._running = lambda: False  # type: ignore[attr-defined]
    err = code(svc.route, {"scope": "board", "id": OK}, "human:ui")
    assert err.code == "board_copy_failed" and not err.retryable


def test_route_with_a_running_job_takes_no_copy(svc: dv.VariantService) -> None:
    calls: list[int] = []

    def copy() -> str:
        calls.append(1)
        return "(kicad_pcb)"

    svc.s.scratch_copy_text = copy  # type: ignore[attr-defined]
    svc.s._board_path = svc.s._tmp_dir / "b.kicad_pcb"  # type: ignore[attr-defined]
    svc.asm._running = lambda: True  # type: ignore[attr-defined]
    err = code(svc.route, {"scope": "board", "id": OK}, "human:ui")
    assert err.code == "assembly_busy" and not calls


def test_a_full_route_fills_the_table_row_and_the_variant(
    svc: dv.VariantService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """After "Route fully" the row of the table (and so its sort and an MCP read) and the variant's own file
    carry the routed numbers; the rank stays the set's."""
    from copperlint.variants_route import FullRoute

    svc.s.scratch_copy_text = lambda: "(kicad_pcb)"  # type: ignore[attr-defined]
    svc.s._board_path = tmp_path / "b.kicad_pcb"  # type: ignore[attr-defined]
    svc.asm._running = lambda: False  # type: ignore[attr-defined]
    plain = svc.s.assembly_snapshot
    svc.s.assembly_snapshot = lambda: SimpleNamespace(**vars(plain()), routing=None, facts=None)  # type: ignore[method-assign]
    ran: list[Any] = []

    def launch(actor: str, wait_s: float, body: Any, **meta: Any) -> Any:
        ran.append(body(None))
        return SimpleNamespace(id="j1")

    svc.asm._launch = launch  # type: ignore[attr-defined]
    full = {
        "completion": 0.75, "vias": [[1.0, 1.0, 0.6]], "open": [["N1", 0.0, 0.0, 1.0, 1.0]], "length_mm": 3.0,
        "route_hash": "sha256:" + "d" * 64, "layers": ["F.Cu", "B.Cu"], "tracks": [], "force_closed": [],
        "needs_sim": [],
    }  # fmt: skip
    metrics = {
        "force_closed": 0, "completion": 0.75, "vias": 1, "open": 1, "length_mm": 3.0, "route_open": 1,
        "routed_key": [0, 0.0, 1.5],
    }  # fmt: skip
    monkeypatch.setattr(dv, "full_preview", lambda *a, **k: FullRoute(full, metrics))
    cp = SimpleNamespace(
        rudy={"tile_mm": 1.0, "grid": [1, 1], "origin_mm": [0.0, 0.0], "peak_utilisation": 0.1,
              "util_permille": [1]},
        open=2, connections=4, expansions=1, pitch_nm=1_000_000, budget=10,
    )  # fmt: skip
    monkeypatch.setattr(dv, "coarse_preview", lambda *a, **k: cp)
    before = svc.read("board", None, None, compact=True)
    assert "route" not in before["rows"][0]
    out = svc.route({"scope": "board", "id": OK}, "human:ui")
    assert out["job"] == "j1" and ran and ran[0][0] == "done"
    table = svc.read("board", None, None, compact=True)
    row = next(r for r in table["rows"] if r["id"] == OK)
    assert row["route"] == {"completion": 0.75, "vias": 1, "open": 1, "force_closed": 0}
    assert row["rank"] == 1 and row["basis"] == "coarse"
    one = svc.read("board", OK, None, compact=True)
    assert one["body"]["row"]["route"] == row["route"]
    assert one["body"]["route"]["full"]["completion"] == 0.75
    folder = tmp_path / "variants" / SET
    v = vm.loads((folder / f"{OK}.json").read_text(encoding="utf-8"))
    assert v["metrics"]["route"] == metrics


def test_open_links_are_the_routed_copys_and_differences_need_no_slot_b(
    svc: dv.VariantService, tmp_path: Path
) -> None:
    """Open links (N) draws the links a full route left open (before one, the airwires); Differences (D)
    marks moved parts only, never the open links."""
    from route_cli_support import board_text

    from copperlint.io.kicad_file.reader import parse_board
    from copperlint.variants_route import route_doc

    read = parse_board(board_text())
    svc.s.assembly_snapshot = lambda: SimpleNamespace(  # type: ignore[method-assign]
        static=read.static, placement=read.placement, routing=read.routing
    )
    cp = SimpleNamespace(
        rudy={"tile_mm": 1.0, "grid": [1, 1], "origin_mm": [0.0, 0.0], "peak_utilisation": 0.1,
              "util_permille": [1]},
        open=2, connections=3, expansions=1, pitch_nm=1_000_000, budget=10,
    )  # fmt: skip
    folder = tmp_path / "variants" / SET

    def full(opens: list[list[Any]]) -> dict[str, Any]:
        return {
            "completion": 0.5, "vias": [], "open": opens, "length_mm": 1.0,
            "route_hash": "sha256:" + "e" * 64, "layers": ["F.Cu", "B.Cu"], "tracks": [], "force_closed": [],
            "needs_sim": [],
        }  # fmt: skip

    def pic(**opts: bool) -> str:
        return svc.board_svg("board", OK, opts)

    assert 'class="rat"' in pic(ratsnest=True)  # coarse only: the airwires
    dv._write(folder / f"{OK}.route.json", route_doc(SET, OK, BASE, cp, full([["SIG", 5.0, 5.0, 12.0, 5.0]])))  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]
    routed = pic(ratsnest=True)
    assert routed.count('class="op"') == 1 and 'class="rat"' not in routed
    assert 'class="op"' not in pic(diff=True) and 'class="op"' not in pic()
    dv._write(folder / f"{OK}.route.json", route_doc(SET, OK, BASE, cp, full([])))  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]
    done = pic(ratsnest=True)
    assert 'class="op"' not in done and 'class="rat"' not in done  # routed with nothing left open


def test_a_route_failure_keeps_the_reason_without_paths() -> None:
    from copperlint.pipeline import PipelineError

    reason = dv._reason(PipelineError("net GND on F.Cu in C:/Users/me/x/board.kicad_pcb failed"))  # pyright: ignore[reportPrivateUsage]
    assert "GND" in reason and "F.Cu" in reason and "C:" not in reason and "board.kicad_pcb" not in reason


def test_build_set_writes_the_route_note_when_the_board_copy_fails(
    svc: dv.VariantService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A set whose board copy fails is still written, the candidate's route document carrying the note."""
    from copperlint.solver.variants import plan as vplan

    def fail() -> str:
        raise dv.ServiceError("kicad_busy", "busy")

    svc.s.scratch_copy_text = fail  # type: ignore[attr-defined]
    svc.s._board_path = tmp_path / "b.kicad_pcb"  # type: ignore[attr-defined]
    cp = SimpleNamespace(
        rudy={"tile_mm": 1.0, "grid": [1, 1], "origin_mm": [0.0, 0.0], "peak_utilisation": 0.1,
              "util_permille": [1]},
        open=0, connections=4, expansions=1, pitch_nm=1_000_000, budget=10,
    )  # fmt: skip
    summary = {"hard": 0, "hard_magnitude": 0.0, "soft_cost": 0.0, "by_rule": {}}  # a lint summary
    monkeypatch.setattr(dv, "lint", lambda *a, **k: {"body": {"summary": summary}})
    monkeypatch.setattr(dv, "coarse_preview", lambda *a, **k: cp)
    monkeypatch.setattr(dv, "spread_ratio", lambda *a, **k: 0.1)
    monkeypatch.setattr(dv, "hpwl_mm", lambda *a, **k: 3.0)
    run = vplan.Run(0, "seed", (("round", 0),), 1)
    result = dv.RunResult(run, OK, "ready", moves={"a": (1_000_000, 2_000_000, 90_000)}, final=object())  # type: ignore[arg-type]
    snap = svc.s.assembly_snapshot()
    snap.routing, snap.facts = None, None
    req = vplan.Request(n=2, route_top_k=1)  # a set asks for 2..8 candidates
    request = {"n": 2, "strategies": [], "route_top_k": 1, "seed": 0, "mode": None}
    svc.build_set(snap, BASE, "board", SET, request, req, [result], lambda: False)
    folder = tmp_path / "variants" / SET
    doc = vm.loads((folder / f"{OK}.route.json").read_text(encoding="utf-8"))
    assert doc["full"] is None and doc["full_note"] and "C:" not in doc["full_note"]
    assert (folder / "index.json").exists()


def test_a_route_note_is_fixed_text_without_paths() -> None:
    from copperlint.pipeline import PipelineError
    from copperlint.variants_route import PreviewError

    for exc in (PreviewError("C:/x/y"), PipelineError("/home/u/z"), OSError("C:/q"), ValueError("/r")):
        note = dv._route_note(exc)  # pyright: ignore[reportPrivateUsage]
        assert note.startswith("the full route failed") and "/" not in note and "C:" not in note


def test_a_set_file_with_a_route_note_is_written_and_read_back(tmp_path: Path) -> None:
    """The route document the run writes for an unrouted candidate must pass the validator."""
    base = {**BASE}
    doc = {
        "schema": vm.SCHEMA, "kind": "route", "set": SET, "id": OK, "base": base,
        "coarse": {}, "rudy": {}, "full": None, "full_note": "KiCad was busy",
    }  # fmt: skip
    path = tmp_path / f"{OK}.route.json"
    dv._write(path, doc)  # pyright: ignore[reportPrivateUsage]
    assert vm.loads(path.read_text(encoding="utf-8"))["full_note"].startswith("KiCad was busy")
    with pytest.raises(vm.VariantsError):
        vm.validate({**doc, "full": {}})  # a note only when there is no full route
    with pytest.raises(vm.VariantsError):
        vm.validate({**doc, "full_note": "x" * 301})


def test_the_session_copy_is_a_read_not_a_save() -> None:
    """``scratch_copy_text`` reads the board text through the bridge; it writes nothing and keeps the code."""
    from copperlint.daemon.board import BoardSession, BusyTimeout

    class Bridge:
        def __init__(self, exc: Exception | None) -> None:
            self.exc = exc
            self.calls: list[str] = []

        def board_text(self) -> str:
            self.calls.append("board_text")
            if self.exc is not None:
                raise self.exc
            return "(kicad_pcb)"

        def save_copy(self, path: str) -> None:  # must never be used
            raise AssertionError("no save")

    errors: Any = BoardSession._errors  # pyright: ignore[reportPrivateUsage]

    def stub(exc: Exception | None) -> Any:
        me = SimpleNamespace(
            _call=lambda fn, _prio: fn(), _require_board=lambda: None, _bridge=Bridge(exc), _tmp_dir=None
        )
        me._errors = lambda: errors(me)
        return me

    scratch: Any = BoardSession.scratch_copy_text
    ok = stub(None)
    assert scratch(ok) == "(kicad_pcb)" and ok._bridge.calls == ["board_text"]
    busy = stub(BusyTimeout("dialog"))
    with pytest.raises(ServiceError) as e:
        scratch(busy)
    assert e.value.code == "kicad_busy"


# -- scope, parked parts, ids and paths


def test_a_cluster_scope_is_its_subtree_and_its_members_rows() -> None:
    doc = {"clusters": [
        {"id": "r", "parent": None, "members": [{"id": "a"}]},
        {"id": "k", "parent": "r", "members": [{"id": "b"}]},
        {"id": "o", "parent": None, "members": [{"id": "c"}]},
    ]}  # fmt: skip
    sub = dv.subtree_ids(doc, "r")
    assert sub == {"r", "k"}
    static = SimpleNamespace(index={"a": 0, "b": 1, "c": 2})
    assert dv.scope_rows(doc, sub, static) == {0, 1}
    assert dv._scope_done(
        {"clusters": [{"id": "r", "status": "placed"}, {"id": "k", "status": "skipped"}]}, sub
    )  # pyright: ignore[reportPrivateUsage]
    assert not dv._scope_done(
        {"clusters": [{"id": "r", "status": "placed"}, {"id": "k", "status": "todo"}]}, sub
    )  # pyright: ignore[reportPrivateUsage]


def test_a_pick_releases_the_parked_parts_it_places(
    svc: dv.VariantService, monkeypatch: pytest.MonkeyPatch
) -> None:
    def parked() -> Any:
        snap = FakeSession.assembly_snapshot(svc.s)  # type: ignore[arg-type]
        snap.parked = frozenset({0})
        return snap

    monkeypatch.setattr(svc.s, "assembly_snapshot", parked)
    svc.pick(args(), "human:ui")
    assert svc.s.commits[0][2] == (0,)  # type: ignore[attr-defined]


@pytest.mark.parametrize("bad", ["../x", "va-../../x", "vs-zz", "va-FFFFFFFFFF"])
def test_ids_are_checked_before_any_file_is_touched(svc: dv.VariantService, bad: str) -> None:
    with pytest.raises(ServiceError):
        svc._folder(bad)  # pyright: ignore[reportPrivateUsage]
    assert code(svc.pick, args(id=bad), "human:ui").code == "unknown_variant"
    assert code(svc.pick, args(**{"set": bad}), "human:ui").code == "invalid_arguments"
    assert code(svc.route, {"scope": "board", "id": bad}, "human:ui").code in (
        "unknown_variant",
        "stale_state",
    )


def test_a_scratch_folder_stays_inside_the_sessions_variants_folder(tmp_path: Path) -> None:
    from copperlint.variants_route import PreviewError, _scratch_folder  # pyright: ignore[reportPrivateUsage]

    board = tmp_path / "board" / "b.kicad_pcb"
    with pytest.raises(PreviewError):
        _scratch_folder(board, tmp_path / "tmp", "../../escape")
    assert _scratch_folder(board, tmp_path / "tmp", OK).parent == (tmp_path / "tmp" / "variants").resolve()
