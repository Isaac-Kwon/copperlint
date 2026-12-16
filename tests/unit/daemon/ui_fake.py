"""A live-looking board session for the UI tests: reads come from the stub (a real board lint), every write is
kept in memory and announced on the event bus the way the real session does. It lets the UI API and the
screenshot script exercise each action without KiCad."""

from __future__ import annotations

import copy
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from copperlint.daemon.errors import ServiceError
from copperlint.daemon.service import SessionContext, SessionSpec
from copperlint.daemon.stub import StubSession

JsonDict = dict[str, Any]
DEFAULT_BOARD = (
    Path(__file__).resolve().parents[3]
    / "fixtures"
    / "boards"
    / "i2c-moisture-sensor"
    / "i2c-moist-sensor.kicad_pcb"
)


class LiveFakeSession(StubSession):
    def __init__(self, spec: SessionSpec, ctx: SessionContext) -> None:
        self.live_spec = spec
        base = spec.board_path or DEFAULT_BOARD
        mode = spec.mode
        inner = SessionSpec("offline", board_path=base) if mode in ("live", "offline") else spec
        super().__init__(inner, ctx)
        self.mode = mode
        self.connection = "connected" if mode == "live" else ("offline" if mode == "offline" else "report")
        self.busy = False
        self.paused = False
        self.escalated = False
        self.txn: JsonDict | None = None
        self.checkpoints: list[JsonDict] = [{"id": 1, "label": "start", "hard": self._summary()["hard"]}]
        self.selected: list[str] = []
        self.locked: set[str] = set()
        self.held: set[str] = set()
        self.pending_bulk: set[str] | None = None
        self.overlay_layer: str | None = None
        self.overlay_count = 0
        self.queue: dict[int, tuple[str, Any]] = {}
        self.calls: list[tuple[str, Any]] = []
        self.counter = 0
        self.closed = 0
        self.jobs: dict[str, JsonDict] = {}
        self.skips: dict[str, str] = {}
        self.history_points: list[JsonDict] = []
        self.log_entries: list[JsonDict] = [{"seq": 1, "t": "2026-12-07T09:00:00.000Z", "event": "open"}]
        self._flock = threading.Lock()

    # ---- helpers used by tests
    def open_agent_txn(self, owner: str = "agent:mcp1") -> None:
        self.txn = {"id": 2, "owner": owner, "steps": 1, "state": "open"}
        self.ctx_emit("txn", id=2, owner=owner, state="open")

    def ctx_emit(self, type: str, **data: Any) -> None:  # noqa: A002
        self._ctx.emit(type, **data)

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.ctx_emit("busy", busy=busy, operation="modal")
        if not busy:
            for n, (_name, fn) in sorted(self.queue.items()):
                fn()
                self.ctx_emit("command", n=n, status="done")
            self.queue.clear()

    def _write(self, name: str, fn: Any, human: bool = True) -> JsonDict:
        if self.mode == "report":
            raise ServiceError("read_only", "report sessions are read only")
        if human and self.txn and self.txn["state"] == "open" and name not in ("pause", "resume", "lock"):
            raise ServiceError(
                "transaction_open", "agent transaction open", details={"owner": self.txn["owner"]}
            )
        if self.busy:
            self.counter += 1
            self.queue[self.counter] = (name, fn)
            return {"queued": True, "command": self.counter}
        with self._flock:
            self.calls.append((name, None))
            return fn()

    # ---- info
    def info(self) -> JsonDict:
        doc = super().info()
        doc["mode"] = self.mode
        doc["connection"] = self.connection
        doc["agents"] = {"paused": self.paused, "escalated": self.escalated}
        doc["txn"] = copy.deepcopy(self.txn)
        doc["checkpoints"] = list(self.checkpoints)
        doc["board"]["locked"] = len(self.locked)
        doc["board"]["held"] = len(self.held)
        doc["overlays"] = {"layer": self.overlay_layer, "count": self.overlay_count, "stale": False}
        doc["queued_commands"] = len(self.queue)
        doc["board"]["path"] = str(self._spec.board_path)
        return doc

    def history(self) -> list[JsonDict]:
        return [*super().history(), *self.history_points]

    def log(self, after_seq: int, limit: int) -> list[JsonDict]:
        return [e for e in self.log_entries if e["seq"] > after_seq][:limit]

    def kicad_selection(self) -> dict[str, Any]:
        return {"ids": list(self.selected), "at": "2026-01-01T00:00:00.000Z", "schematic_open": None}

    def selection(self) -> list[str]:
        return list(self.selected)

    def board_meta(self, side: str, shapes: str | None = None) -> JsonDict:
        import re

        from copperlint.render.svg import footprint_bbox

        svg = self.board_svg(side, None, 1400)
        m = re.search(r'data-view="([-0-9. ]+)"', svg)
        assert m and self._static is not None
        x0, y0, x1, y1 = (float(v) for v in m.group(1).split())
        fps = []
        for i, fp in enumerate(self._static.footprints):
            b = footprint_bbox(self._static, self._placement, i)
            fps.append(
                {
                    "ref": fp.ref,
                    "id": fp.fp_uuid,
                    "side": "bottom" if int(self._placement.side[i]) else "top",
                    "bbox_mm": [b[0] / 1e6, b[1] / 1e6, b[2] / 1e6, b[3] / 1e6],
                }
            )
        return {
            "frame": {
                "origin_mm": [0, 0],
                "mirror": side == "bottom",
                "view_box": [x0, y0, x1 - x0, y1 - y0],
            },
            "footprints": fps,
        }

    def job(self, job: str) -> JsonDict:
        if job not in self.jobs:
            raise ServiceError("not_found", "no such job", http_status=404)
        return self.jobs[job]

    # ---- writes
    def select(
        self,
        ids: Sequence[str],
        refs: Sequence[str],
        violation_id: str | None,
        zoom: bool,
        cluster: str | None = None,
        sheet: str | None = None,
    ) -> JsonDict:
        if self.mode != "live":
            raise ServiceError("unavailable", "selection needs a live KiCad session")

        def go() -> JsonDict:
            sel = list(ids)
            rs = list(refs)
            if violation_id:
                v = next((v for v in self._report["body"]["violations"] if v["id"] == violation_id), None)
                if v is None:
                    raise ServiceError("unknown_violation", "unknown violation")
                rs = list(v.get("refs", []))
                sel = list(rs)
            self.selected = sel
            self.ctx_emit("selection", ids=sel, refs=rs, origin="ui")
            self.calls.append(
                (
                    "select_args",
                    {"ids": list(ids), "refs": list(refs), "violation_id": violation_id, "zoom": zoom},
                )
            )
            return {"selected": sel, "zoomed": zoom}

        return self._write("select", go)

    def pause_agents(self) -> JsonDict:
        def go() -> JsonDict:
            self.paused = True
            self.ctx_emit("agents", paused=True, escalated=self.escalated)
            return self.info()

        return self._write("pause", go)

    def resume_agents(self) -> JsonDict:
        def go() -> JsonDict:
            self.paused = False
            self.escalated = False
            self.ctx_emit("agents", paused=False, escalated=False)
            return self.info()

        return self._write("resume", go)

    def commit(self, actor: str, note: str | None = None) -> JsonDict:
        if not self.txn:
            raise ServiceError("no_transaction", "no open transaction")
        txn, self.txn = self.txn, None
        self.ctx_emit("txn", id=txn["id"], owner=txn["owner"], state="committed", hard_before=3, hard_after=2)
        return {"committed": True, "hard_before": 3, "hard_after": 2, "rollback": None}

    def rollback(self, actor: str) -> JsonDict:
        if not self.txn:
            raise ServiceError("no_transaction", "no open transaction")
        txn, self.txn = self.txn, None
        self.ctx_emit("txn", id=txn["id"], owner=txn["owner"], state="rolled_back")
        return {"committed": False, "rollback": {"restored_refs": ["C1"]}}

    def revert_to(self, checkpoint: int, actor: str) -> JsonDict:
        if checkpoint not in {c["id"] for c in self.checkpoints}:
            raise ServiceError("invalid_arguments", "unknown checkpoint")
        return self._write(
            "revert", lambda: {"committed": True, "hard_before": 2, "hard_after": 3, "rollback": None}
        )

    def lock(self, ids: Sequence[str], actor: str) -> JsonDict:
        def go() -> JsonDict:
            self.locked.update(ids)
            self.held.update(ids)
            return {"locked": list(ids)}

        return self._write("lock", go)

    def held_parts(self) -> JsonDict:
        return {"session": self.sid, "parts": [{"id": i, "ref": i} for i in sorted(self.held)], "pending": 0}

    def release_hold(self, ids: Sequence[str]) -> JsonDict:
        def go() -> JsonDict:
            gone = [i for i in ids if i in self.held]
            self.held.difference_update(ids)  # locks stay: a hold release never unlocks in KiCad
            return {"released": gone}

        return self._write("release", go)

    def decide_bulk_change(self, decision: str) -> JsonDict:
        def go() -> JsonDict:
            pending = self.pending_bulk
            if not pending:
                raise ServiceError("no_pending_bulk_change", "there is no pending bulk change to decide")
            self.pending_bulk = None
            if decision == "hold":
                self.held.update(pending)
            return {"decision": decision, "count": len(pending)}

        return self._write("bulk", go)

    def release_all_holds(self) -> JsonDict:
        def go() -> JsonDict:
            gone = sorted(self.held)
            self.held.clear()  # locks stay: a hold release never unlocks in KiCad
            self.pending_bulk = None
            return {"released": gone}

        return self._write("release_all", go)

    def lint_now(self) -> JsonDict:
        def go() -> JsonDict:
            self._lint()
            self.ctx_emit("report", state_hash=self._summary().get("state_hash"), body_hash="x", drc=False)
            return self.info()

        return self._write("lint", go)

    def set_overlay_layer(self, layer: str) -> JsonDict:
        if not layer.startswith("User."):
            raise ServiceError("layer_not_allowed", "only user layers are allowed")
        self.overlay_layer = layer
        self.ctx_emit("overlays", layer=layer, count=self.overlay_count, stale=False)
        return self.info()

    def render_overlays(self, spec: Mapping[str, Any], actor: str) -> JsonDict:
        if self.overlay_layer is None:
            raise ServiceError("overlay_layer_not_set", "choose an overlay layer first")

        def go() -> JsonDict:
            self.overlay_count = len(self._report["body"]["violations"])
            self.ctx_emit("overlays", layer=self.overlay_layer, count=self.overlay_count, stale=False)
            return {"count": self.overlay_count}

        return self._write("overlays_refresh", go)

    def clear_overlays(self, actor: str) -> JsonDict:
        def go() -> JsonDict:
            self.overlay_count = 0
            self.ctx_emit("overlays", layer=self.overlay_layer, count=0, stale=False)
            return {"count": 0}

        return self._write("overlays_clear", go)

    def run_drc(self) -> str:
        self.jobs["job-1"] = {"job": "job-1", "kind": "drc", "status": "done"}
        self.ctx_emit("job", job="job-1", kind="drc", status="done")
        return "job-1"

    def flow(self) -> JsonDict:
        self.calls.append(("flow", None))
        return {"schema": "copperlint/flow@0", "current": "plan", "stages": [], "skips": dict(self.skips)}

    def skip_stage(self, stage: str, by: str | None, note: str, skip: bool) -> JsonDict:
        self.calls.append(("skip_stage", (stage, by, note, skip)))
        if skip:
            self.skips[stage] = by or ""
        else:
            self.skips.pop(stage, None)
        return self.flow()

    def run_placer(self, mode: str, seed: int, actor: str) -> str:
        self.calls.append(("run_placer", (mode, seed, actor)))
        self.jobs["job-3"] = {"job": "job-3", "kind": "place", "status": "done", "result": {"mode": mode}}
        self.ctx_emit("job", job="job-3", kind="place", status="done")
        return "job-3"

    def request_checkpoint(self, kind: str, message: str, actor: str) -> str:
        self.jobs["job-2"] = {"job": "job-2", "kind": kind, "status": "waiting"}
        self.ctx_emit("checkpoint_request", job="job-2", kind=kind, message=message, actor=actor)
        return "job-2"

    def decide_checkpoint(self, job: str, decision: str, note: str | None) -> JsonDict:
        if job not in self.jobs:
            raise ServiceError("not_found", "no such job", http_status=404)
        self.jobs[job] = {"job": job, "kind": "checkpoint", "status": decision, "note": note}
        return self.jobs[job]

    def export_copy(self, dest: Path | None) -> JsonDict:
        if self.mode != "offline":
            raise ServiceError("unavailable", "export is for offline sessions")
        return {"path": str(dest or "export-dir")}

    def reload(self, discard: bool) -> JsonDict:
        if self.mode != "offline":
            raise ServiceError("unavailable", "reload is for offline sessions")
        self.calls.append(("reload", discard))
        return self.info()

    def cancel_command(self, n: int) -> JsonDict:
        if n not in self.queue:
            raise ServiceError("not_found", "no such command", http_status=404)
        del self.queue[n]
        self.ctx_emit("command", n=n, status="cancelled")
        return {"cancelled": n}

    def set_ui_visible(self, visible: bool, window: str | None = None) -> None:
        self.calls.append(("visible", visible))

    def close(self) -> None:
        self.closed += 1


def create_live_fake(spec: SessionSpec, ctx: SessionContext) -> LiveFakeSession:
    return LiveFakeSession(spec, ctx)
