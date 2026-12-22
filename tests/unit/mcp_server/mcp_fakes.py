"""A small fake board session for the MCP tests: implements ``BoardSessionService`` over synthetic parts.

Reports are computed from poses: HARD-OVERLAP when two boxes overlap, PROX-DECAP (SOFT) when a capacitor
is farther than 2 mm from U1. Deterministic; the report cache keeps the last 8 states like the real one.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from copperlint.daemon.errors import ServiceError
from copperlint.daemon.service import PlannerInputs, SessionContext, SessionSpec

JsonDict = dict[str, Any]
ROOT = Path(__file__).resolve().parents[3]
BOARD = ROOT / "fixtures" / "boards" / "i2c-moisture-sensor" / "i2c-moist-sensor.kicad_pcb"


def _h(obj: Any) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def default_parts(n_caps: int = 12) -> dict[str, JsonDict]:
    parts: dict[str, JsonDict] = {}

    def add(ref: str, x: float, y: float, w: float, h: float, pkg: str) -> None:
        parts[ref] = {
            "id": f"fp:{ref.lower()}-0000",
            "x": x,
            "y": y,
            "rot": 0.0,
            "w": w,
            "h": h,
            "locked": False,
            "held": False,
            "pkg": pkg,
        }

    add("U1", 50.0, 50.0, 6.0, 6.0, "QFN-32")
    for i in range(1, n_caps + 1):
        add(f"C{i}", 10.0 + 8.0 * ((i - 1) % 8), 20.0 + 6.0 * ((i - 1) // 8), 1.0, 0.6, "0402")
    # C99 overlaps C1 (a HARD violation to start with)
    add("C99", 10.4, 20.0, 1.0, 0.6, "0402")
    parts["C2"]["locked"] = True
    return parts


def small_map_body(ref: str) -> JsonDict:
    """A 3 x 2 map at 0.5 mm: predicted, exact, HARD up, HARD down and an off cell."""
    return {
        "schema": "copperlint/placement-map@0", "map_version": 0, "state_hash": "sha256:" + "a" * 64,
        "ref": ref, "row": 0, "pose": {"x": 1_000_000, "y": 500_000, "rot": 90_000, "side": 0}, "rot": 90_000,
        "origin": [10_000_000, 20_000_000], "pitch_nm": 500_000, "pitch_raised_from": None,
        "i0": 22, "j0": 40, "nx": 3, "ny": 2,
        "state": [2, 3, 2, 3, 1, 0], "dc": [0, 0, 1, 0, 0, 0], "dm": [0, 0, 5_000, 0, 0, 0],
        "ds": [4_000, -2_000, 0, 1_000, 0, 0], "dh": [0] * 6, "colour": [6, 1, -1, 5, 4, 4],
        "hard_down": [], "here": 1, "clip": 4_000,
        "exact": [{"cell": 1, "why": [["PROX-DECAP", -2_000]]}, {"cell": 3, "why": []}],
        "not_repriced": ["ROUTE-X"], "spent_predict": 4, "spent_exact": 2, "hard_drift": 0, "soft_gap_max": 0,
    }  # fmt: skip


class FakeBoard:
    def __init__(
        self, spec: SessionSpec, ctx: SessionContext, parts: dict[str, JsonDict] | None = None
    ) -> None:
        self.sid = ctx.sid
        self._ctx = ctx
        self._spec = spec
        self.parts = parts if parts is not None else default_parts()
        self.mode = spec.mode
        self.pending_bulk: JsonDict | None = None
        self.placer_calls: list[tuple[str | None, int, str, float | None]] = []
        self.cancelled: list[str] = []
        self.variant_runs: list[tuple[JsonDict, str]] = []
        self.map_calls: list[tuple[JsonDict, str]] = []
        self.map_body: JsonDict | None = None
        self.job_script: list[JsonDict] = []
        """Views get_job sees in turn (the last one stays); empty: the fixed done DRC job."""
        self.job_reads = 0
        self.txn: JsonDict | None = None
        self.txn_start: dict[str, JsonDict] | None = None
        self.checkpoints: list[JsonDict] = []
        self.paused = False
        self.escalated = False
        self._cache: OrderedDict[str, JsonDict] = OrderedDict()
        self.commits_pushed = 0
        self.mutations = 0
        self.log_calls: list[str] = []
        self.person_notes: list[tuple[str, dict[str, Any]]] = []
        self.steps = 0
        self.overlay_layer: str | None = None
        self.closed = False
        self.picked: list[str] = []
        self.narrowed: tuple[str | None, str | None] = (None, None)
        self._job = 0
        self.cap_refs = lambda: sorted(r for r in self.parts if r.startswith("C"))

    # ---- model
    def _poses(self) -> dict[str, tuple[float, float, float]]:
        return {r: (p["x"], p["y"], p["rot"]) for r, p in sorted(self.parts.items())}

    def state_hash(self) -> str:
        return _h(self._poses())

    def _overlaps(self) -> list[tuple[str, str, float]]:
        out: list[tuple[str, str, float]] = []
        refs = sorted(self.parts)
        for i, a in enumerate(refs):
            for b in refs[i + 1 :]:
                pa, pb = self.parts[a], self.parts[b]
                dx = (pa["w"] + pb["w"]) / 2 - abs(pa["x"] - pb["x"])
                dy = (pa["h"] + pb["h"]) / 2 - abs(pa["y"] - pb["y"])
                if dx > 0 and dy > 0:
                    out.append((a, b, round(min(dx, dy), 4)))
        return out

    def _build_report(self) -> JsonDict:
        viols: list[JsonDict] = []
        for a, b, depth in self._overlaps():
            vid = f"HARD-OVERLAP:{hashlib.sha256((a + b).encode()).hexdigest()[:12]}"
            viols.append(
                {
                    "id": vid,
                    "rule": "HARD-OVERLAP",
                    "tier": "HARD",
                    "refs": [a, b],
                    "ids": [self.parts[a]["id"], self.parts[b]["id"]],
                    "measured": depth,
                    "limit": 0.0,
                    "unit": "mm",
                    "magnitude_mm": depth,
                    "at_mm": [self.parts[a]["x"], self.parts[a]["y"]],
                    "side": "top",
                    "hint": f"Courtyards of {a} and {b} overlap by {depth} mm; move {b} east.",
                    "fix": [{"tool": "nudge", "args": {"ref": b, "dx_mm": 1.0, "dy_mm": 0.0}}],
                }
            )
        u1 = self.parts["U1"]
        for r in self.cap_refs():
            p = self.parts[r]
            dist = round(((p["x"] - u1["x"]) ** 2 + (p["y"] - u1["y"]) ** 2) ** 0.5, 3)
            if dist > 4.0:
                cost = round(dist - 4.0, 3)
                viols.append(
                    {
                        "id": f"PROX-DECAP:{hashlib.sha256(r.encode()).hexdigest()[:12]}",
                        "rule": "PROX-DECAP",
                        "tier": "SOFT",
                        "priority": "P1",
                        "refs": [r, "U1"],
                        "ids": [p["id"], u1["id"]],
                        "nets": ["+3V3"],
                        "pins": ["U1.14"],
                        "measured": dist,
                        "limit": 4.0,
                        "unit": "mm",
                        "cost": cost,
                        "at_mm": [p["x"], p["y"]],
                        "side": "top",
                        "hint": f"Move {r} next to U1 pin 14 (west side). " + "Keep the loop short. " * 14,
                        "fix": [
                            {
                                "tool": "place_adjacent",
                                "args": {"ref": r, "target_ref": "U1", "target_pin": "14", "side": "W"},
                            },
                            {"tool": "run_placer", "args": {"seed": 1}},
                        ],
                    }
                )
        viols.extend(copy.deepcopy(getattr(self, "extra_violations", [])))
        viols.sort(
            key=lambda v: (v["tier"] != "HARD", -(v.get("magnitude_mm") or v.get("cost") or 0), v["id"])
        )
        hard = [v for v in viols if v["tier"] == "HARD"]
        soft = [v for v in viols if v["tier"] == "SOFT"]
        by_rule: JsonDict = {
            "HARD-OVERLAP": {"count": len(hard), "magnitude": round(sum(v["magnitude_mm"] for v in hard), 4)},
            "HARD-OUTLINE": {"count": 0, "magnitude": 0.0},
            "PROX-DECAP": {"count": len(soft), "cost": round(sum(v["cost"] for v in soft), 3)},
        }
        body = {
            "state_hash": self.state_hash(),
            "summary": {
                "hard": len(hard),
                "hard_magnitude": by_rule["HARD-OVERLAP"]["magnitude"],
                "soft_cost": by_rule["PROX-DECAP"]["cost"],
                "by_rule": by_rule,
                "excluded_nets": ["+3V3", "GND"],
                "unknowns": [{"kind": "height", "refs": ["U1"]}],
                "coverage": {"catalog_rows": 120, "checked": 14, "manual": 106, "ratio": 0.12},
                "manual": {"unattested": 1, "attested": 0, "stale": 0, "failed": 0},
            },
            "page": {"offset": 0, "limit": len(viols), "total": len(viols), "next_offset": None},
            "violations": viols,
        }
        return {"schema": "copperlint/report@0", "envelope": {"session": self.sid}, "body": body}

    def _score(self) -> JsonDict:
        s = self._build_report()["body"]["summary"]
        return {"hard": s["hard"], "hard_magnitude_mm": s["hard_magnitude"], "soft_cost": s["soft_cost"]}

    # ---- reads
    def info(self) -> JsonDict:
        return {
            "session": self.sid,
            "mode": self.mode,
            "board": {
                "name": "fake.kicad_pcb",
                "path": str(BOARD),
                "footprints": len(self.parts),
                "nets": 4,
                "locked": sum(1 for p in self.parts.values() if p["locked"]),
                "held": sum(1 for p in self.parts.values() if p["held"]),
                "movable": sum(1 for p in self.parts.values() if not p["held"] and not p["locked"]),
            },
            "pending_bulk_change": copy.deepcopy(self.pending_bulk),
            "connection": "offline",
            "agents": {"paused": self.paused, "escalated": self.escalated},
            "state_hash": self.state_hash(),
            "placement_hash": self.state_hash(),
            "score": self._score(),
            "txn": copy.deepcopy(self.txn),
            "checkpoints": copy.deepcopy(self.checkpoints[-10:]),
            "overlays": {"layer": self.overlay_layer, "count": 0, "stale": False},
            "drc": {"state": "none"},
            "base_file_changed": False,
            "queued_commands": 0,
            **getattr(self, "extra_info", {}),
        }

    def report(self, *, drc: bool = False, state_hash: str | None = None) -> Mapping[str, Any]:
        cur = self.state_hash()
        rep = self._build_report()
        self._cache[cur] = rep
        self._cache.move_to_end(cur)
        while len(self._cache) > 8:
            self._cache.popitem(last=False)
        if state_hash is None or state_hash == cur:
            return rep
        if state_hash not in self._cache:
            raise ServiceError("cursor_expired", "state no longer cached")
        return self._cache[state_hash]

    def components(self) -> list[JsonDict]:
        out: list[JsonDict] = []
        for ref, p in self.parts.items():
            out.append(
                {
                    "ref": ref,
                    "id": p["id"],
                    "x_mm": p["x"],
                    "y_mm": p["y"],
                    "rot_deg": p["rot"],
                    "side": "top",
                    "locked": p["locked"],
                    "held": p["held"],
                    "bbox_mm": [
                        p["x"] - p["w"] / 2,
                        p["y"] - p["h"] / 2,
                        p["x"] + p["w"] / 2,
                        p["y"] + p["h"] / 2,
                    ],
                    "pkg": p["pkg"],
                }
            )
        return out

    def facts(self) -> Mapping[str, Any]:
        return {
            "decap_candidates": [{"cap": r, "ic": "U1"} for r in self.cap_refs()],
            "board": {"layers": 2},
            "n_parts": len(self.parts),
            **getattr(self, "extra_facts", {}),
        }

    def board_svg(
        self, side: str, focus: str | None, width: int, omit: str | None = None, actor: str = "human:ui"
    ) -> str:
        return "<svg/>"

    def board_meta(self, side: str, shapes: str | None = None) -> JsonDict:
        return {}

    def history(self) -> list[JsonDict]:
        return []

    def log(self, after_seq: int, limit: int) -> list[JsonDict]:
        return []

    def job(self, job: str) -> JsonDict:
        if job != "job-1":
            raise ServiceError("unknown_session", f"no job {job}", http_status=404)
        self.job_reads += 1
        if self.job_script:
            return self.job_script.pop(0) if len(self.job_script) > 1 else self.job_script[0]
        out: JsonDict = {"job": job, "kind": "drc", "status": "done", "result": {"drc_hard": 0}}
        if self.placer_calls:
            mode = self.placer_calls[-1][0]
            out["launch"] = {
                "mode": mode or "scratch",
                "mode_reason": "given by the caller"
                if mode
                else "5 of 6 movable parts lie outside the board outline",
            }
        return out

    def kicad_selection(self) -> JsonDict:
        ids = [self.parts[r]["id"] for r in self.picked]
        return {"ids": ids, "at": "2026-01-01T00:00:00.000Z", "schematic_open": True}

    def selection(self) -> list[str]:
        return []

    # ---- actions
    def _resolve(self, actions: Sequence[Mapping[str, Any]], parts: dict[str, JsonDict]) -> list[JsonDict]:
        resolved: list[JsonDict] = []
        for i, a in enumerate(actions):
            args = a["args"]
            ref = args.get("ref") or next(r for r, p in parts.items() if p["id"] == args["id"])
            if ref not in parts:
                raise ServiceError("unknown_component", f"no component {ref}", details={"index": i})
            p = parts[ref]
            if p["locked"] and a["tool"] != "lock":
                raise ServiceError("locked", f"{ref} is locked", details={"refs": [ref]})
            if p["held"]:
                raise ServiceError("held", f"{ref} is held", details={"refs": [ref]})
            before = {"x_mm": p["x"], "y_mm": p["y"], "rot_deg": p["rot"]}
            t = a["tool"]
            if t == "move_to":
                p["x"], p["y"] = args["x_mm"], args["y_mm"]
                p["rot"] = args.get("rot_deg", p["rot"])
            elif t in ("nudge", "move_inward", "move_out"):
                p["x"] = round(p["x"] + args["dx_mm"], 6)
                p["y"] = round(p["y"] + args["dy_mm"], 6)
            elif t == "rotate":
                p["rot"] = args["rot_deg"] % 360
            elif t == "place_adjacent":
                tgt = parts[args.get("target_ref") or "U1"]
                p["x"] = tgt["x"] - (tgt["w"] + p["w"]) / 2 - 0.2
                p["y"] = tgt["y"]
            elif t == "swap":
                tgt = parts[args["target_ref"]]
                p["x"], tgt["x"] = tgt["x"], p["x"]
                p["y"], tgt["y"] = tgt["y"], p["y"]
            elif t == "snap_to_edge":
                p["x"] = 0.0 + p["w"] / 2
            elif t == "lock":
                p["locked"] = True
            after = {"x_mm": p["x"], "y_mm": p["y"], "rot_deg": p["rot"]}
            moves = [] if before == after else [{"ref": ref, "from": before, "to": after}]
            resolved.append(
                {
                    "index": i,
                    "tool": t,
                    "moves": moves,
                    "legalised": False,
                    "legalise_failed": False,
                    "error": None,
                }
            )
        return resolved

    def _diff(self, old: JsonDict, new: JsonDict) -> JsonDict:
        o = {v["id"]: v for v in old["body"]["violations"]}
        n = {v["id"]: v for v in new["body"]["violations"]}
        added = [v for i, v in n.items() if i not in o]
        gone = [i for i in o if i not in n]
        return {
            "counts": {"new": len(added), "resolved": len(gone), "changed": 0},
            "new": added,
            "resolved": gone,
            "changed": [],
        }

    def _result(
        self, resolved: list[JsonDict], before: JsonDict, after: JsonDict, parts: dict[str, JsonDict]
    ) -> JsonDict:
        sb, sa = before["body"]["summary"], after["body"]["summary"]
        score_b = {
            "hard": sb["hard"],
            "hard_magnitude_mm": sb["hard_magnitude"],
            "soft_cost": sb["soft_cost"],
        }
        score_a = {
            "hard": sa["hard"],
            "hard_magnitude_mm": sa["hard_magnitude"],
            "soft_cost": sa["soft_cost"],
        }
        delta = {k: round(score_a[k] - score_b[k], 6) for k in score_a}
        key_b = (score_b["hard"], score_b["hard_magnitude_mm"], score_b["soft_cost"])
        key_a = (score_a["hard"], score_a["hard_magnitude_mm"], score_a["soft_cost"])
        return {
            "state_hash_before": before["body"]["state_hash"],
            "state_hash_after": after["body"]["state_hash"],
            "resolved": resolved,
            "refused": None,
            "score_before": score_b,
            "score_after": score_a,
            "delta": delta,
            "improves": key_a < key_b,
            "would_raise_hard": score_a["hard"] > score_b["hard"],
            "legalise_failed": False,
            "legalise_failed_refs": [],
            "violations": self._diff(before, after),
        }

    def hand_preview(
        self, cid: str, actions: Sequence[Mapping[str, Any]], expected_state_hash: str | None, actor: str
    ) -> JsonDict:
        raise NotImplementedError

    def hand_apply(
        self,
        cid: str,
        actions: Sequence[Mapping[str, Any]],
        expected_state_hash: str | None,
        actor: str,
        login: str | None = None,
    ) -> JsonDict:
        raise NotImplementedError

    def hand_done(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        raise NotImplementedError

    def hand_state(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        raise NotImplementedError

    def hand_suggest(
        self, cid: str, mode: str, seed: int, may_move_mine: bool, expected_state_hash: str | None, actor: str
    ) -> str:
        raise NotImplementedError

    def preview(
        self,
        actions: Sequence[Mapping[str, Any]],
        expected_state_hash: str | None,
        auto_legalise: bool,
        actor: str | None = None,
    ) -> JsonDict:
        self._check_expected(expected_state_hash)
        before = self._build_report()
        trial = copy.deepcopy(self.parts)
        resolved = self._resolve(actions, trial)
        saved, self.parts = self.parts, trial
        try:
            after = self._build_report()
        finally:
            self.parts = saved
        return self._result(resolved, before, after, trial)

    def _check_expected(self, expected: str | None) -> None:
        if expected is not None and expected != self.state_hash():
            raise ServiceError(
                "stale_state", "the board changed", details={"current_state_hash": self.state_hash()}
            )

    def apply(
        self,
        actions: Sequence[Mapping[str, Any]],
        message: str | None,
        expected_state_hash: str | None,
        auto_legalise: bool,
        actor: str,
        allow_hard_increase: bool = False,
        note: str | None = None,
    ) -> JsonDict:
        self._check_expected(expected_state_hash)
        if self.txn is not None and self.txn["owner"] != actor:
            raise ServiceError(
                "transaction_open", "another actor has a transaction", details={"owner": self.txn["owner"]}
            )
        before = self._build_report()
        trial = copy.deepcopy(self.parts)
        resolved = self._resolve(actions, trial)
        if not allow_hard_increase:
            saved, self.parts = self.parts, trial
            try:
                peek = self._build_report()
            finally:
                self.parts = saved
            if peek["body"]["summary"]["hard"] > before["body"]["summary"]["hard"]:
                raise ServiceError(
                    "would_raise_hard",
                    "these actions would raise the HARD count; nothing was applied",
                    details={"hard_before": before["body"]["summary"]["hard"]},
                    hint="pass allow_hard_increase to override",
                )
        auto = self.txn is None
        if auto:
            self.txn = {
                "id": len(self.checkpoints) + 1,
                "owner": actor,
                "steps": 0,
                "state": "open",
                "auto": True,
            }
            self.checkpoints.append(
                {"id": len(self.checkpoints) + 1, "label": "auto", "hard": before["body"]["summary"]["hard"]}
            )
            self.txn_start = copy.deepcopy(self.parts)
        self.parts = trial
        self.commits_pushed += 1
        self.mutations += 1
        self.txn["steps"] += 1  # type: ignore[index]
        after = self._build_report()
        out = self._result(resolved, before, after, trial)
        moved = sorted({m["ref"] for r in resolved for m in r["moves"]})
        out.update(
            {
                "applied": True,
                "txn_state": "open",
                "predicted": {"state_hash": out["state_hash_after"], "score": out["score_after"]},
                "step": {"moved_refs": moved, "unchanged_refs": []},
                "checkpoint": self.checkpoints[-1]["id"],
                "prediction_matched": True,
                "overlays": {"refreshed": False, "count": 0},
            }
        )
        if auto:
            res = self._finish(actor)
            out["applied"] = res["committed"]
            out["txn_state"] = "committed" if res["committed"] else "rolled_back"
            out["state_hash_after"] = res["state_hash"]
            out["score_after"] = res["score"]
            out["prediction_matched"] = res["committed"]
            out["txn"] = res["txn"]
        else:
            out["txn"] = copy.deepcopy(self.txn)
        return out

    # ---- transactions
    def begin(self, label: str | None, actor: str) -> JsonDict:
        if self.txn is not None:
            raise ServiceError("transaction_open", "open", details={"owner": self.txn["owner"]})
        cp = {"id": len(self.checkpoints) + 1, "label": label or "begin", "hard": self._score()["hard"]}
        self.checkpoints.append(cp)
        self.txn = {"id": cp["id"], "owner": actor, "steps": 0, "state": "open", "auto": False}
        self.txn_start = copy.deepcopy(self.parts)
        return {
            "txn": copy.deepcopy(self.txn),
            "checkpoint": cp["id"],
            "state_hash": self.state_hash(),
            "score": self._score(),
        }

    def _finish(self, actor: str) -> JsonDict:
        if self.txn is None or self.txn_start is None:
            raise ServiceError("no_transaction", "no open transaction")
        hard_before = self.checkpoints[-1]["hard"]
        hard_after = self._score()["hard"]
        txn = dict(self.txn)
        rollback = None
        committed = hard_after <= hard_before
        if not committed:
            moved = sorted(r for r in self.parts if self.parts[r] != self.txn_start.get(r))
            self.parts = self.txn_start
            rollback = {
                "restored_refs": moved,
                "conflict_refs": [],
                "removed": 0,
                "recreated": 0,
                "exact": True,
            }
            txn["state"] = "rolled_back"
        else:
            txn["state"] = "committed"
        txn["hard_before"], txn["hard_after"] = hard_before, hard_after
        self.txn = None
        self.txn_start = None
        return {
            "txn": txn,
            "committed": committed,
            "hard_before": hard_before,
            "hard_after": hard_after,
            "rollback": rollback,
            "state_hash": self.state_hash(),
            "score": self._score(),
        }

    def commit(self, actor: str, note: str | None = None) -> JsonDict:
        return self._finish(actor)

    def rollback(self, actor: str) -> JsonDict:
        if self.txn is None or self.txn_start is None:
            raise ServiceError("no_transaction", "no open transaction")
        moved = sorted(r for r in self.parts if self.parts[r] != self.txn_start.get(r))
        self.parts = self.txn_start
        txn = dict(self.txn, state="rolled_back")
        self.txn = None
        self.txn_start = None
        return {
            "txn": txn,
            "rollback": {
                "restored_refs": moved,
                "conflict_refs": [],
                "removed": 0,
                "recreated": 0,
                "exact": True,
            },
            "state_hash": self.state_hash(),
            "score": self._score(),
        }

    def revert_to(self, checkpoint: int, actor: str) -> JsonDict:
        if not any(c["id"] == checkpoint for c in self.checkpoints):
            raise ServiceError("invalid_arguments", "no such checkpoint")
        return {
            "txn": {"id": 99, "state": "reverted", "steps": 0, "auto": True},
            "committed": True,
            "hard_before": 0,
            "hard_after": 0,
            "rollback": None,
            "state_hash": self.state_hash(),
            "score": self._score(),
        }

    def render_overlays(self, spec: Mapping[str, Any], actor: str) -> JsonDict:
        if self.overlay_layer is None:
            raise ServiceError(
                "overlay_layer_not_set",
                "no overlay layer",
                hint="ask the human to pick an overlay layer in the copperlint window",
            )
        self.commits_pushed += 1
        return {"layer": self.overlay_layer, "created": 3, "deleted": 0, "state_hash": self.state_hash()}

    def clear_overlays(self, actor: str) -> JsonDict:
        return {"deleted": 0, "missing": 0}

    def set_overlay_layer(self, layer: str) -> JsonDict:
        self.overlay_layer = layer
        return self.info()

    def set_overlay_auto(self, on: bool) -> JsonDict:
        return self.info()

    def select(
        self,
        ids: Sequence[str],
        refs: Sequence[str],
        violation_id: str | None,
        zoom: bool,
        cluster: str | None = None,
        sheet: str | None = None,
    ) -> JsonDict:
        sel = list(refs) or [r for r, p in self.parts.items() if p["id"] in ids]
        out: JsonDict = {"selected": [self.parts[r]["id"] for r in sel], "zoomed": False}
        self.narrowed = (cluster, sheet)
        if cluster is not None:
            out["sheets"] = [{"sheet": "aaaa", "name": "a", "n": 1}, {"sheet": "bbbb", "name": "b", "n": 2}]
        return out

    def lock(self, ids: Sequence[str], actor: str) -> JsonDict:
        return {}

    def lint_now(self) -> JsonDict:
        return self.info()

    def run_drc(self) -> str:
        return "job-1"

    def flow(self) -> JsonDict:
        from copperlint.flow.model import FlowInputs, evaluate

        fi = FlowInputs(
            mode="live" if self.mode == "live" else "offline",
            board_path=str(BOARD),
            intent_path=None,
            footprints=len(self.parts),
            unlinked=(),
            nets=3,
            outline=True,
            off_board=("C3",),
            fab_profile=None,
            key_parts=0,
            missing_docs=(),
            intent_exists=False,
            proposed=0,
            approved=0,
            intent_errors=0,
            hard=0,
            hard_rules={},
            soft_cost=0.0,
        )
        return {**evaluate(fi), "running": {"place": None, "drc": None}}

    def skip_stage(self, stage: str, by: str | None, note: str, skip: bool) -> JsonDict:
        return self.flow()

    def run_placer(
        self,
        mode: str | None,
        seed: int,
        actor: str,
        time_cap_s: float | None = None,
        scope: Mapping[str, Any] | None = None,
        slack: str = "plan",
        patterns: str = "rigid",
        note: str | None = None,
        preview: bool = False,
    ) -> str:
        self.placer_calls.append((mode, seed, actor, time_cap_s))
        return "job-1"

    def apply_place_preview(self, job: str, expected_state_hash: str, actor: str) -> JsonDict:
        return {"applied": job}

    def discard_preview(self, key: str) -> JsonDict:
        return {"discarded": False}

    def assembly_step_apply(
        self, preview_id: str, expected_state_hash: str, actor: str, source: str | None, login: str | None
    ) -> JsonDict:
        return {"applied": preview_id}

    def current_hash(self) -> str:
        return "fake-state-hash"

    def part_pose(self, token: str, other: str | None = None) -> JsonDict:
        return {"ref": token}

    def hard_under_intent(self, doc: Mapping[str, Any]) -> JsonDict:
        return {"hard": []}

    def cancel_job(self, job: str, actor: str = "human") -> JsonDict:
        self.cancelled.append(job)
        return {"job": job, "kind": "place", "status": "cancelled", "result": {"applied": False}}

    def get_assembly(
        self,
        kind: str,
        cluster: str | None,
        cursor: str | None,
        actor: str = "cli",
        *,
        compact: bool = False,
        ids: bool = False,
    ) -> JsonDict:
        return {"session": self.sid, "kind": kind, "plan_hash": None, "state_hash": None,
                "status": "blocked", "blocked": "no_plan"}  # fmt: skip

    def assembly_step(
        self, args: Mapping[str, Any], actor: str, source: str | None = None, on_step: Any = None,
        should_yield: Any = None,
    ) -> JsonDict:  # fmt: skip
        return {"session": self.sid, "step_id": args.get("step_id"), "answer": args["answer"],
                "result": "skipped", "moved": 0}  # fmt: skip

    def propose_assembly(self, args: Mapping[str, Any], actor: str, should_yield: Any = None) -> JsonDict:
        return {"session": self.sid, "plan_hash_after": "sha256:" + "0" * 64, "written": False}

    def placement_map(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        self.map_calls.append((dict(args), actor))
        if args.get("ref") == "LOCKED":
            raise ServiceError("locked", "LOCKED is locked, so it has no map")
        return {"session": self.sid, **(self.map_body or small_map_body(str(args["ref"])))}

    def variants_run(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        self.variant_runs.append((dict(args), actor))
        return {"session": self.sid, "kind": "variants_run", "scope": args.get("scope", "board"),
                "job": "job-9", "applied": False}  # fmt: skip

    def variants_route(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        raise ServiceError("not_implemented", "the fake board has no variants")

    def variants_route_doc(self, scope: str, vid: str) -> JsonDict:
        raise ServiceError("not_implemented", "the fake board has no variants")

    def variants_svg(self, scope: str, vid: str, opts: Mapping[str, Any]) -> str:
        raise ServiceError("not_implemented", "the fake board has no variants")

    def variants_preview(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        raise ServiceError("not_implemented", "the fake board has no variants")

    def variants_pick(self, args: Mapping[str, Any], actor: str, login: str | None = None) -> JsonDict:
        raise ServiceError("not_implemented", "the fake board has no variants")

    def set_assembly_review(self, state: str, by: str, actor: str) -> JsonDict:
        raise ServiceError("no_plan", "the fake board has no assembly plan")

    def assembly_plan_doc(self) -> JsonDict | None:
        return None

    def assembly_held_rows(self) -> frozenset[int]:
        return frozenset()

    def assembly_shapes(self, focus: str | None = None) -> JsonDict:
        raise ServiceError("no_plan", "the fake board has no assembly plan")

    def render_assembly_overlays(self, parts: Sequence[str], focus: str | None, actor: str) -> JsonDict:
        raise ServiceError("no_plan", "the fake board has no assembly plan")

    def clear_assembly_overlays(self, actor: str) -> JsonDict:
        raise ServiceError("no_plan", "the fake board has no assembly plan")

    def export_copy(self, dest: Path | None) -> JsonDict:
        return {"path": str(dest or "out"), "moved_refs": sorted(self.parts)[:2]}

    def reload(self, discard: bool) -> JsonDict:
        return self.info()

    def planner_inputs(self) -> PlannerInputs:
        from copperlint.io.kicad_file.reader import parse_board

        text = BOARD.read_text(encoding="utf-8")
        return PlannerInputs(
            static=parse_board(text).static,
            board_text=text,
            board_path=BOARD,
            intent_doc={"schema": "copperlint/intent@0"},
            intent_path=self._ctx.paths.data_dir / "fake-intent" / "design_intent.yaml",
            facts={},
            report_body={},
            state_hash=self.state_hash(),
        )

    def write_intent(self, write: Any) -> Any:
        return write()

    def refuse_open_transaction(self) -> None:
        if self.txn is not None:
            raise ServiceError("transaction_open", "open", details={"owner": self.txn["owner"]})

    def intent_written(self, path: Path) -> None:
        self.log_calls.append(f"intent_written {path.name}")

    def approve_commits(self, on: bool) -> JsonDict:
        raise NotImplementedError

    def accept_txn(self, txn: int) -> JsonDict:
        raise NotImplementedError

    def reject_txn(self, txn: int, reason: str) -> JsonDict:
        raise NotImplementedError

    def limit_hit(self, actor: str, which: str, value: int) -> None:
        pass

    def note_person(self, event: str, **fields: Any) -> None:
        self.person_notes.append((event, dict(fields)))

    def pause_agents(self) -> JsonDict:
        self.paused = True
        return self.info()

    def resume_agents(self) -> JsonDict:
        self.paused = False
        self.escalated = False
        return self.info()

    def held_parts(self) -> JsonDict:
        return {"session": self.sid, "parts": [], "pending": 0}

    def clear_board(self, release: Sequence[str], actor: str) -> JsonDict:
        return {}

    def release_hold(self, ids: Sequence[str]) -> JsonDict:
        return {}

    def decide_bulk_change(self, decision: str) -> JsonDict:
        return {}

    def release_all_holds(self) -> JsonDict:
        return {}

    def decide_checkpoint(self, job: str, decision: str, note: str | None) -> JsonDict:
        return {}

    def request_checkpoint(self, kind: str, message: str, actor: str) -> str:
        return "job-2"

    def cancel_command(self, n: int) -> JsonDict:
        return {}

    def set_ui_visible(self, visible: bool, window: str | None = None) -> None:
        return None

    def is_idle(self) -> bool:
        return self.txn is None

    def close(self) -> None:
        self.closed = True
        if self.txn is not None:
            self._finish("close")
