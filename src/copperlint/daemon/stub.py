"""A stand-in board session: serves a static report for a board file or a saved report.

It lets the server, event bus and security be tested end to end before the real session exists. Reads
work; every write raises ``not_implemented``. The real session replaces it through ``create_session`` in
``board.py``.
"""

from __future__ import annotations

import copy
import json
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn

from copperlint.daemon.errors import ServiceError
from copperlint.daemon.service import BoardSessionService, PlannerInputs, SessionContext, SessionSpec

JsonDict = dict[str, Any]


def _nope(what: str) -> NoReturn:
    raise ServiceError("not_implemented", f"{what} is not available in the stub session")


class StubSession:
    def __init__(self, spec: SessionSpec, ctx: SessionContext) -> None:
        self.sid = ctx.sid
        self._ctx = ctx
        self._spec = spec
        self._lock = threading.Lock()
        self._svg_cache: dict[tuple[str, str, str | None, int], str] = {}
        self._static: Any = None
        self._placement: Any = None
        self._routing: Any = None
        self._report: JsonDict = {}
        self._name = ""
        self._footprints = 0
        if spec.mode == "live":
            raise ServiceError("unavailable", "live sessions need the board session (KiCad bridge)")
        if spec.mode == "report":
            assert spec.report_path is not None
            self._name = spec.report_path.name
            self._load_report_file(spec.report_path)
        else:
            assert spec.board_path is not None
            self._name = spec.board_path.name
            self._lint()

    def _load_report_file(self, path: Path) -> None:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ServiceError("bad_path", f"cannot read report: {exc}") from exc
        if not isinstance(doc, dict) or not str(doc.get("schema", "")).startswith("copperlint/report@"):  # pyright: ignore[reportUnknownMemberType]
            raise ServiceError("bad_path", "not a copperlint report (schema copperlint/report@N expected)")
        self._report = doc  # pyright: ignore[reportUnknownVariableType]

    def _lint(self) -> None:
        from copperlint.io.kicad_file.reader import load_board
        from copperlint.pipeline import PipelineError, lint_board

        assert self._spec.board_path is not None
        try:
            res = lint_board(self._spec.board_path, fab=self._spec.fab, intent=self._spec.intent_path)
            read = load_board(self._spec.board_path)
        except PipelineError as exc:
            raise ServiceError("bad_path", str(exc)) from exc
        report = copy.deepcopy(dict(res.report))
        report["envelope"]["session"] = self.sid
        with self._lock:
            self._report = report
            self._static, self._placement, self._routing = read.static, read.placement, read.routing
            self._footprints = len(read.static.footprints)
            self._svg_cache.clear()

    # ---- reads
    def _summary(self) -> JsonDict:
        return self._report["body"]["summary"]

    def info(self) -> JsonDict:
        s = self._summary()
        body = self._report["body"]
        return {
            "session": self.sid,
            "mode": self._spec.mode,
            "board": {
                "name": self._name,
                "path": str(self._spec.board_path or self._spec.report_path),
                "footprints": self._footprints,
                "nets": 0,
                "locked": 0,
                "held": 0,
                "movable": self._footprints,
            },
            "pending_bulk_change": None,
            "connection": "offline" if self._spec.mode == "offline" else "report",
            "agents": {"paused": False, "escalated": False},
            "state_hash": body.get("state_hash"),
            "placement_hash": body.get("placement_hash"),
            "score": {
                "hard": s["hard"],
                "hard_magnitude_mm": s["hard_magnitude"],
                "soft_cost": s["soft_cost"],
            },
            "txn": None,
            "checkpoints": [],
            "overlays": {"layer": None, "count": 0, "stale": False},
            "drc": {"state": "none"},
            "base_file_changed": False,
            "queued_commands": 0,
        }

    def report(self, *, drc: bool = False, state_hash: str | None = None) -> Mapping[str, Any]:
        return self._report

    def components(self) -> list[JsonDict]:
        _nope("components")

    def facts(self) -> Mapping[str, Any]:
        _nope("facts")

    def board_svg(
        self, side: str, focus: str | None, width: int, omit: str | None = None, actor: str = "human:ui"
    ) -> str:
        if self._static is None:
            raise ServiceError("unavailable", "no board geometry in a report-only session")
        state = str(self._report["body"].get("state_hash"))
        key = (state, side, focus, width)
        with self._lock:
            hit = self._svg_cache.get(key)
        if hit is not None:
            return hit
        from copperlint.render.report import marks_from_report
        from copperlint.render.svg import RenderOptions, render_svg

        marks = marks_from_report(self._report)
        try:
            svg = render_svg(
                self._static,
                self._placement,
                self._routing,
                marks,
                RenderOptions(side=side, focus=focus, width_px=width),
            )
        except ValueError as exc:
            raise ServiceError("unknown_violation", str(exc)) from exc
        with self._lock:
            self._svg_cache[key] = svg
        return svg

    def board_meta(self, side: str, shapes: str | None = None) -> JsonDict:
        _nope("board-meta")

    def history(self) -> list[JsonDict]:
        s = self.info()
        return [
            {
                "seq": 1,
                "state_hash": s["state_hash"],
                "hard": s["score"]["hard"],
                "hard_magnitude_mm": s["score"]["hard_magnitude_mm"],
                "soft_cost": s["score"]["soft_cost"],
                "source": "initial",
                "t": self._report["envelope"].get("generated_at"),
            }
        ]

    def log(self, after_seq: int, limit: int) -> list[JsonDict]:
        return []

    def job(self, job: str) -> JsonDict:
        raise ServiceError("not_implemented", "jobs are not available in the stub session", http_status=404)

    def selection(self) -> list[str]:
        return []

    def kicad_selection(self) -> JsonDict:
        raise ServiceError("unavailable", "the KiCad selection needs a live KiCad session")

    # ---- writes
    def preview(
        self,
        actions: Sequence[Mapping[str, Any]],
        expected_state_hash: str | None,
        auto_legalise: bool,
        actor: str | None = None,
    ) -> JsonDict:
        _nope("preview")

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
        if self._spec.mode == "report":
            raise ServiceError("read_only", "report sessions are read only")
        _nope("apply")

    def begin(self, label: str | None, actor: str) -> JsonDict:
        _nope("begin")

    def commit(self, actor: str, note: str | None = None) -> JsonDict:
        _nope("commit")

    def approve_commits(self, on: bool) -> JsonDict:
        _nope("commit approval")

    def accept_txn(self, txn: int) -> JsonDict:
        _nope("commit approval")

    def reject_txn(self, txn: int, reason: str) -> JsonDict:
        _nope("commit approval")

    def limit_hit(self, actor: str, which: str, value: int) -> None:
        pass

    def rollback(self, actor: str) -> JsonDict:
        _nope("rollback")

    def revert_to(self, checkpoint: int, actor: str) -> JsonDict:
        _nope("revert")

    def render_overlays(self, spec: Mapping[str, Any], actor: str) -> JsonDict:
        _nope("overlays")

    def clear_overlays(self, actor: str) -> JsonDict:
        _nope("overlays")

    def set_overlay_layer(self, layer: str) -> JsonDict:
        _nope("overlay layer")

    def set_overlay_auto(self, on: bool) -> JsonDict:
        _nope("overlays")

    def select(
        self,
        ids: Sequence[str],
        refs: Sequence[str],
        violation_id: str | None,
        zoom: bool,
        cluster: str | None = None,
        sheet: str | None = None,
    ) -> JsonDict:
        raise ServiceError("unavailable", "selection needs a live KiCad session")

    def lock(self, ids: Sequence[str], actor: str) -> JsonDict:
        _nope("lock")

    def lint_now(self) -> JsonDict:
        if self._spec.mode == "report":
            raise ServiceError("read_only", "report sessions are read only")
        self._lint()
        s = self._summary()
        self._ctx.emit(
            "report",
            state_hash=self._report["body"].get("state_hash"),
            body_hash=self._report["envelope"].get("body_hash"),
            drc=False,
        )
        self._ctx.emit(
            "state",
            state_hash=self._report["body"].get("state_hash"),
            score={"hard": s["hard"], "hard_magnitude_mm": s["hard_magnitude"], "soft_cost": s["soft_cost"]},
            source="user",
            exact=True,
        )
        return self.info()

    def run_drc(self) -> str:
        _nope("DRC")

    def export_copy(self, dest: Path | None) -> JsonDict:
        _nope("export")

    def reload(self, discard: bool) -> JsonDict:
        _nope("reload")

    def flow(self) -> JsonDict:
        _nope("the flow")

    def skip_stage(self, stage: str, by: str | None, note: str, skip: bool) -> JsonDict:
        _nope("the flow")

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
        _nope("the placer")

    def apply_place_preview(self, job: str, expected_state_hash: str, actor: str) -> JsonDict:
        _nope("the placer")

    def discard_preview(self, key: str) -> JsonDict:
        _nope("previews")

    def assembly_step_apply(
        self, preview_id: str, expected_state_hash: str, actor: str, source: str | None, login: str | None
    ) -> JsonDict:
        _nope("assembly")

    def hand_preview(
        self, cid: str, actions: Sequence[Mapping[str, Any]], expected_state_hash: str | None, actor: str
    ) -> JsonDict:
        _nope("hand placement")

    def hand_apply(
        self, cid: str, actions: Sequence[Mapping[str, Any]], expected_state_hash: str | None, actor: str,
        login: str | None = None,
    ) -> JsonDict:  # fmt: skip
        _nope("hand placement")

    def hand_done(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        _nope("hand placement")

    def hand_state(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        _nope("hand placement")

    def hand_suggest(
        self, cid: str, mode: str, seed: int, may_move_mine: bool, expected_state_hash: str | None, actor: str
    ) -> str:
        _nope("hand placement")

    def current_hash(self) -> str:
        _nope("the board state")

    def part_pose(self, token: str, other: str | None = None) -> JsonDict:
        _nope("parts")

    def hard_under_intent(self, doc: Mapping[str, Any]) -> JsonDict:
        _nope("the lint")

    def cancel_job(self, job: str, actor: str = "human") -> JsonDict:
        raise ServiceError("not_implemented", "jobs are not available in the stub session", http_status=404)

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
        _nope("the assembly plan")

    def assembly_step(
        self,
        args: Mapping[str, Any],
        actor: str,
        source: str | None = None,
        on_step: Callable[[], None] | None = None,
        should_yield: Callable[[], bool] | None = None,
    ) -> JsonDict:
        _nope("the assembly plan")

    def propose_assembly(
        self, args: Mapping[str, Any], actor: str, should_yield: Callable[[], bool] | None = None
    ) -> JsonDict:
        _nope("the assembly plan")

    def placement_map(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        """A fixed small map (3 x 2 cells at 0.5 mm) so a window can be built without a board."""
        return {
            "session": self.sid,
            "schema": "copperlint/placement-map@0",
            "map_version": 0,
            "state_hash": "stub",
            "ref": str(args.get("ref") or args.get("id") or "U1"),
            "row": 0,
            "pose": {"x": 0, "y": 0, "rot": 0, "side": 0},
            "rot": 0,
            "origin": [0, 0],
            "pitch_nm": 500_000,
            "pitch_raised_from": None,
            "i0": -1,
            "j0": 0,
            "nx": 3,
            "ny": 2,
            "state": [2, 2, 3, 2, 3, 2],
            "dc": [0, 0, 0, 1, 0, 0],
            "dm": [0, 0, 0, 100_000, 0, 0],
            "ds": [-4_000, 0, 2_000, 0, -1_000, 8_000],
            "dh": [0] * 6,
            "colour": [1, 4, 5, -1, 3, 8],
            "hard_down": [],
            "here": 1,
            "clip": 8_000,
            "exact": [{"cell": 2, "why": []}, {"cell": 4, "why": []}],
            "not_repriced": [],
            "spent_predict": 6,
            "spent_exact": 2,
            "hard_drift": 0,
            "soft_gap_max": 0,
        }

    def variants_run(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        _nope("placement variants")

    def variants_route(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        _nope("placement variants")

    def variants_route_doc(self, scope: str, vid: str) -> JsonDict:
        _nope("placement variants")

    def variants_svg(self, scope: str, vid: str, opts: Mapping[str, Any]) -> str:
        _nope("placement variants")

    def variants_preview(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        _nope("placement variants")

    def variants_pick(self, args: Mapping[str, Any], actor: str, login: str | None = None) -> JsonDict:
        _nope("placement variants")

    def set_assembly_review(self, state: str, by: str, actor: str) -> JsonDict:
        _nope("the assembly plan")

    def assembly_shapes(self, focus: str | None = None) -> JsonDict:
        _nope("the assembly plan")

    def render_assembly_overlays(self, parts: Sequence[str], focus: str | None, actor: str) -> JsonDict:
        _nope("the assembly plan")

    def clear_assembly_overlays(self, actor: str) -> JsonDict:
        _nope("the assembly plan")

    def assembly_plan_doc(self) -> JsonDict | None:
        _nope("the assembly plan")

    def assembly_held_rows(self) -> frozenset[int]:
        _nope("the assembly plan")

    def planner_inputs(self) -> PlannerInputs:
        _nope("planner tools")

    def write_intent(self, write: Callable[[], JsonDict]) -> JsonDict:
        _nope("planner tools")

    def refuse_open_transaction(self) -> None:
        _nope("planner tools")

    def intent_written(self, path: Path) -> None:
        _nope("planner tools")

    def note_person(self, event: str, **fields: Any) -> None:
        _nope("the session log")

    def pause_agents(self) -> JsonDict:
        _nope("pause")

    def resume_agents(self) -> JsonDict:
        _nope("resume")

    def held_parts(self) -> JsonDict:
        _nope("holds")

    def clear_board(self, release: Sequence[str], actor: str) -> JsonDict:
        _nope("clear the board")

    def release_hold(self, ids: Sequence[str]) -> JsonDict:
        _nope("holds")

    def decide_bulk_change(self, decision: str) -> JsonDict:
        _nope("holds")

    def release_all_holds(self) -> JsonDict:
        _nope("holds")

    def decide_checkpoint(self, job: str, decision: str, note: str | None) -> JsonDict:
        _nope("checkpoints")

    def request_checkpoint(self, kind: str, message: str, actor: str) -> str:
        _nope("checkpoints")

    def cancel_command(self, n: int) -> JsonDict:
        raise ServiceError("not_implemented", "no queued commands", http_status=404)

    def set_ui_visible(self, visible: bool, window: str | None = None) -> None:
        return None

    def is_idle(self) -> bool:
        return True

    def close(self) -> None:
        return None


def create_stub_session(spec: SessionSpec, ctx: SessionContext) -> BoardSessionService:
    return StubSession(spec, ctx)
