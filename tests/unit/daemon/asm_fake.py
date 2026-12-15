"""A live fake session with an assembly plan: clusters, a step card that walks stage then floor per cluster,
slack edits, the review state and shapes. It answers like the daemon's assembly service (same field names) so the
window and the routes can be exercised without KiCad."""

# ruff: noqa: E501

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.daemon.errors import ServiceError
from copperlint.daemon.service import SessionContext, SessionSpec

from .ui_fake import LiveFakeSession

JsonDict = dict[str, Any]

CLUSTERS: list[JsonDict] = [
    {
        "id": "cl-1",
        "parent": None,
        "kind": "block",
        "domain": "power",
        "seed_ref": "U1",
        "own": 1,
        "order": 1,
        "region": "edge-n",
        "label": "Buck converter",
    },  # noqa: E501
    {
        "id": "cl-2",
        "parent": "cl-1",
        "kind": "leaf",
        "domain": "power",
        "seed_ref": "U1",
        "own": 3,
        "order": 1,
        "region": None,
        "label": "Input caps",
    },  # noqa: E501
    {
        "id": "cl-3",
        "parent": "cl-1",
        "kind": "leaf",
        "domain": "power",
        "seed_ref": "L1",
        "own": 2,
        "order": 2,
        "region": None,
        "label": "Inductor and output caps",
    },  # noqa: E501
    {
        "id": "cl-4",
        "parent": None,
        "kind": "leaf",
        "domain": "digital",
        "seed_ref": "J1",
        "own": 2,
        "order": 2,
        "region": None,
        "label": "Connector",
    },  # noqa: E501
]
NO_REVIEW: JsonDict = {"state": "none", "by": None, "at": None}
"""The plan summary's ``review`` is an object ``{state, by, at}`` (``state``: none, reviewed or skipped)."""
MEMBERS = {
    "cl-1": ["U1"],
    "cl-2": ["C1", "C2", "C3"],
    "cl-3": ["L1", "C4"],
    "cl-4": ["J1", "R1"],
}


class AsmFakeSession(LiveFakeSession):
    def __init__(self, spec: SessionSpec, ctx: SessionContext) -> None:
        super().__init__(spec, ctx)
        self.plan: JsonDict | None = None
        self.asm_calls: list[tuple[str, Any]] = []
        self.review: JsonDict = dict(NO_REVIEW)
        self.status: dict[str, str] = {}
        self.slack: dict[str, float | None] = {}
        self.member_slack: dict[str, dict[str, float | None]] = {}
        self.version = 1
        self.needs_person = False
        self.shape_overlays = 0
        self.auto_hold = threading.Event()
        self.auto_hold.set()
        self.failures: dict[str, int] = {}

    # ---- helpers
    def make_plan(self) -> None:
        self.plan = {
            "changed": {"by": "agent:mcp1", "at": "2026-12-08T10:00:00Z", "tool": "propose_assembly"}
        }
        self.status = {c["id"]: "todo" for c in CLUSTERS}
        self.slack = {c["id"]: None for c in CLUSTERS}
        self.review = dict(NO_REVIEW)
        self.version = 1

    def plan_hash(self) -> str:
        doc = json.dumps([self.status, self.slack, self.member_slack, self.version], sort_keys=True)
        return "sha256:" + hashlib.sha256(doc.encode()).hexdigest()

    def _order(self) -> list[str]:
        return [c["id"] for c in sorted(CLUSTERS, key=lambda c: (c["parent"] is not None, c["order"]))]

    def _next(self) -> tuple[str, str] | None:
        for cid in ("cl-2", "cl-3", "cl-1", "cl-4"):
            st = self.status.get(cid)
            if st == "todo":
                return ("stage", cid)
            if st == "staged":
                return ("floor", cid)
        return None

    def _step_id(self, nxt: tuple[str, str]) -> str:
        return f"{nxt[0]}:{nxt[1]}:{self.failures.get(nxt[1], 0) + 1}"

    def _emit_asm(self) -> None:
        nxt = self._next()
        self.ctx_emit(
            "assembly",
            plan_hash=self.plan_hash(),
            current=self._step_id(nxt) if nxt else None,
            counts=self._counts(),
            needs_person=self.needs_person,
        )

    def _counts(self) -> JsonDict:
        out: JsonDict = dict.fromkeys(("todo", "staged", "placed", "skipped"), 0)
        for v in self.status.values():
            out[v] += 1
        return out

    def _require(self) -> None:
        if self.plan is None:
            raise ServiceError("no_plan", "there is no assembly plan")

    # ---- reads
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
        self.asm_calls.append(("get", (kind, cluster, cursor, actor)))
        if kind == "hand":
            return {
                "kind": "hand",
                "plan_hash": "sha256:p",
                "state_hash": "sha256:s",
                "open": [],
                "waiting": False,
                "rows": [],
            }
        if kind == "proposal":
            rows = [
                {k: c[k] for k in ("id", "parent", "kind", "domain", "seed_ref", "own", "order")}
                for c in CLUSTERS
            ]
            return {"kind": "proposal", "plan_hash": None, "draft_hash": "sha256:draft", "loose": 4, "clusters": rows,
                    "page": {"total": len(rows), "returned": len(rows), "next_cursor": None}}  # fmt: skip
        self._require()
        nxt = self._next()
        if kind == "summary":
            return {"kind": "summary", "plan_hash": self.plan_hash(), "state_hash": "x", "counts": self._counts(), "loose": 4,
                    "current": self._step_id(nxt) if nxt else None, "last": [], "review": self.review, "warnings": []}  # fmt: skip
        if kind == "plan":
            rows = []
            for c in CLUSTERS:
                sl = self.slack[c["id"]]
                rows.append({**{k: c[k] for k in ("id", "parent", "kind", "domain", "seed_ref", "own", "order", "region", "label")},
                             "total": 6 if c["id"] == "cl-1" else c["own"], "status": self.status[c["id"]], "slack_mm": sl,
                             **({"local": {"hard": 0, "soft": 1.25}} if self.status[c["id"]] != "todo" else {})})  # fmt: skip
            head = {"plan_path": "copperlint/assembly.yaml", "plan_hash": self.plan_hash(), "counts": self._counts(),
                    "review": self.review, "changed": (self.plan or {}).get("changed"), "params": {"slack_mm": 1.0}, "regions": ["edge-n"], "warnings": []}  # fmt: skip
            return {"kind": "plan", **head, "clusters": rows, "page": {"total": len(rows), "returned": len(rows), "next_cursor": None}}  # fmt: skip
        if kind == "cluster":
            c = next((c for c in CLUSTERS if c["id"] == cluster), None)
            if c is None:
                raise ServiceError("unknown_cluster", f"no cluster {cluster}")
            ms = self.member_slack.get(c["id"], {})
            members = [{"ref": r, "id": f"k-{r}", "tie": "PWR" if i else "seed", "via": None, "slack_mm": ms.get(f"k-{r}")}
                       for i, r in enumerate(MEMBERS[c["id"]])]  # fmt: skip
            return {"kind": "cluster", "plan_hash": self.plan_hash(), "cluster": {**{k: c[k] for k in ("id", "label", "kind", "domain", "parent", "order", "region")}, "status": self.status[c["id"]], "note": "", "origin": "agent"}, "members": members, "ties_lost": [], "body": None}  # fmt: skip
        return self._card(nxt)

    def _card(self, nxt: tuple[str, str] | None) -> JsonDict:
        base: JsonDict = {"kind": "card", "plan_hash": self.plan_hash(), "state_hash": "x"}
        if nxt is None:
            return {**base, "step_id": None, "status": "done", "phase": "fill", "answers": [], "default": "", "attempt": 0, "needs_person": False, "time_capped": False, "note": ""}  # fmt: skip
        phase, cid = nxt
        c = next(c for c in CLUSTERS if c["id"] == cid)
        card: JsonDict = {
            **base,
            "step_id": self._step_id(nxt),
            "n": 1 + sum(1 for v in self.status.values() if v != "todo"),
            "of": 8,
            "phase": phase,
            "status": "ready",
            "attempt": self.failures.get(cid, 0) + 1,
            "time_capped": False,
            "note": "",
            "needs_person": self.needs_person,
            "held_members": ["C9"] if cid == "cl-4" else [],
            "cluster": {
                "id": cid,
                "label": c["label"],
                "kind": c["kind"],
                "domain": c["domain"],
                "parent": c["parent"],
                "parts": c["own"],
                "members": [[r, "100n", "0402"] for r in MEMBERS[cid]],
                "more": 0,
                "ext_nets": ["VIN", "GND"],
                "slack_mm": self.slack[cid] or 1.0,
            },  # fmt: skip
        }
        if phase == "stage":
            card.update(answers=["accept", "retry", "split", "merge_into", "skip"], default="accept",
                        local={"hard": 0, "soft": 1.25, "by_rule": {"PROX-DECAP": 1}})  # fmt: skip
        else:
            card.update(answers=["choose", "retry", "split", "skip"], default="choose", default_index=1,
                        candidates=[{"i": i, "at_mm": [10.0 + i * 2.5, 22.0], "rot_deg": 90 * (i % 2), "d": {"hard": 0, "soft": -0.5 * i},
                                     "new_hard": 0, "out_of_slack": 1 if i == 2 else 0, "near": "J1" if i else None} for i in range(3)])  # fmt: skip
        return card

    # ---- writes
    def assembly_step(self, args: Mapping[str, Any], actor: str, source: str | None = None) -> JsonDict:
        self.asm_calls.append(("step", (dict(args), actor, source)))
        self._require()
        answer = args["answer"]
        if answer == "auto":
            n = int(args.get("max_steps", 1))
            job = "job-7"
            self.jobs[job] = {
                "job": job,
                "kind": "assembly",
                "status": "running",
                "progress": {"steps": 0, "n": 1, "of": 8},
            }
            self.ctx_emit("job", job=job, kind="assembly", status="running")

            def work() -> None:
                self.auto_hold.wait(30)
                if self.jobs[job]["status"] != "running":
                    return
                for _ in range(n):
                    nxt = self._next()
                    if nxt is None:
                        break
                    self.status[nxt[1]] = "staged" if nxt[0] == "stage" else "placed"
                self.jobs[job] = {"job": job, "kind": "assembly", "status": "done"}
                self.ctx_emit("job", job=job, kind="assembly", status="done")
                self._emit_asm()

            if args.get("wait_s", 25) and self.auto_hold.is_set():
                work()
                nxt = self._next()
                card = self._card(nxt)
                return {"kind": "step", "step_id": None, "answer": "auto", "result": "committed", "job": job, "moved": 0,
                        "auto": {"steps": n, "committed": n, "rolled_back": 0, "skipped": 0}, "card": card, "plan_hash": card["plan_hash"]}  # fmt: skip
            threading.Thread(target=work, daemon=True).start()
            return {
                "kind": "step",
                "step_id": None,
                "answer": "auto",
                "result": "running",
                "job": job,
                "moved": 0,
            }
        nxt = self._next()
        if nxt is None or args.get("step_id") != self._step_id(nxt):
            raise ServiceError("stale_step", "the step changed; read the card again")
        cid = nxt[1]
        if answer == "skip":
            self.status[cid] = "skipped"
        elif answer == "accept":
            self.status[cid] = "staged"
        elif answer == "choose":
            self.status[cid] = "placed"
        elif answer == "retry":
            self.failures[cid] = self.failures.get(cid, 0) + 1
        elif answer == "merge_into":
            self.status[cid] = "skipped"
        self.version += 1
        self._emit_asm()
        return {
            "kind": "step",
            "step_id": args["step_id"],
            "answer": answer,
            "result": "committed",
            "moved": 3,
            "job": None,
        }

    def _plan_result(self, before: str, written: bool, dry_run: bool) -> JsonDict:
        """What ``propose_assembly`` returns: the hashes before and after, not a single ``plan_hash``."""
        return {
            "plan_path": "copperlint/assembly.yaml",
            "plan_hash_before": before,
            "plan_hash_after": self.plan_hash(),
            "written": written,
            "dry_run": dry_run,
            "results": [],
            "diff": {},
            "warnings": [],
            "review": self.review,
        }

    def propose_assembly(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        self.asm_calls.append(("plan", (dict(args), actor)))
        before = self.plan_hash() if self.plan is not None else ""
        if args.get("start") == "proposal":
            if self.plan is not None and not args.get("replace"):
                raise ServiceError("plan_exists", "a plan exists; pass replace with expected_plan_hash")
            self.make_plan()
            self._emit_asm()
            return self._plan_result(before, True, False)
        self._require()
        exp = args.get("expected_plan_hash")
        if exp is not None and exp != before:
            raise ServiceError("stale_plan", "the plan changed since you read it")
        dry = bool(args.get("dry_run"))
        saved = (dict(self.status), dict(self.slack), {k: dict(v) for k, v in self.member_slack.items()})
        for op in args.get("ops", []):
            if op.get("op") == "set":
                fields = op["fields"]
                if "slack_mm" in fields:
                    self.slack[op["cluster"]] = fields["slack_mm"]
                if "member_slack_mm" in fields:
                    ms = self.member_slack.setdefault(op["cluster"], {})
                    for tok, mm in fields["member_slack_mm"].items():  # an id or a ref, kept by id
                        key = tok if tok.startswith("k-") else f"k-{tok}"
                        if mm is None:
                            ms.pop(key, None)
                        else:
                            ms[key] = mm
            elif op.get("op") == "reset":
                self.status[op["cluster"]] = "todo"
            elif op.get("op") == "review" and op.get("state") == "reviewed":
                raise ServiceError("forbidden_review", "only a person sets the review to reviewed")
        if dry:
            out = self._plan_result(before, False, True)
            self.status, self.slack, self.member_slack = saved
            return out
        if self.review.get("state") == "reviewed":
            self.review = dict(NO_REVIEW)
        self.version += 1
        self._emit_asm()
        return self._plan_result(before, True, False)

    def set_assembly_review(self, state: str, by: str, actor: str) -> JsonDict:
        self.asm_calls.append(("review", (state, by, actor)))
        self._require()
        if state == "reviewed" and not actor.startswith("human:"):
            raise ServiceError("forbidden_review", "only a person sets the review to reviewed")
        self.review = {"state": state, "by": by, "at": "2026-12-08T11:00:00Z"}
        self._emit_asm()
        return {"review": self.review, "plan_hash": self.plan_hash()}

    def assembly_shapes(self, focus: str | None = None) -> JsonDict:
        self.asm_calls.append(("shapes", focus))
        self._require()
        boxes = [f["bbox_mm"] for f in self.board_meta("both")["footprints"]][:12]
        x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
        x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
        w = (x1 - x0) / 3

        def rect(a: float, b: float, c: float, d: float) -> list[list[float]]:
            return [[a, b], [c, b], [c, d], [a, d]]

        shapes: list[JsonDict] = [
            {"kind": "region", "id": "edge-n", "points_mm": rect(x0, y0 - 6, x1, y0)},
            {"kind": "body", "id": "cl-2", "points_mm": rect(x0, y0, x0 + w, y1)},
            {"kind": "body", "id": "cl-3", "points_mm": rect(x0 + w + 1, y0, x0 + 2 * w, y1)},
        ]
        return {
            "plan_hash": self.plan_hash(),
            "shapes": [s for s in shapes if focus is None or s["id"] == focus],
        }

    def render_assembly_overlays(self, parts: Sequence[str], focus: str | None, actor: str) -> JsonDict:
        self.asm_calls.append(("overlays", (list(parts), focus, actor)))
        if self.overlay_layer is None:
            raise ServiceError("overlay_layer_not_set", "no overlay layer chosen")
        self.shape_overlays = 3
        return {"session": self.sid, "created": 3, "deleted": 0}

    def clear_assembly_overlays(self, actor: str) -> JsonDict:
        self.asm_calls.append(("clear", actor))
        n, self.shape_overlays = self.shape_overlays, 0
        return {"session": self.sid, "deleted": n, "missing": 0}

    def hand_preview(
        self, cid: str, actions: Sequence[Mapping[str, Any]], expected: str | None, actor: str
    ) -> JsonDict:
        self.asm_calls.append(("hand_preview", (cid, len(actions), expected, actor)))
        return {"session": self.sid, "resolved": []}

    def hand_apply(
        self,
        cid: str,
        actions: Sequence[Mapping[str, Any]],
        expected: str | None,
        actor: str,
        login: str | None = None,
    ) -> JsonDict:
        self.asm_calls.append(("hand_apply", (cid, len(actions), expected, actor, login)))
        return {"session": self.sid, "applied": True, "held": []}

    def hand_done(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        self.asm_calls.append(("hand_done", (dict(args), actor)))
        return {"session": self.sid, "done": True}

    def hand_state(self, args: Mapping[str, Any], actor: str) -> JsonDict:
        self.asm_calls.append(("hand_state", (dict(args), actor)))
        return {"session": self.sid, "status": "todo"}

    def hand_suggest(
        self, cid: str, mode: str, seed: int, mine: bool, expected: str | None, actor: str
    ) -> str:
        self.asm_calls.append(("hand_suggest", (cid, mode, seed, mine, expected, actor)))
        return "job-9"

    def cancel_job(self, job: str, actor: str = "human") -> JsonDict:
        if job not in self.jobs:
            raise ServiceError("unknown_job", "no such job", http_status=404)
        if self.jobs[job]["status"] == "running":
            self.jobs[job] = {"job": job, "kind": self.jobs[job]["kind"], "status": "cancelled"}
            self.ctx_emit("job", job=job, kind=self.jobs[job]["kind"], status="cancelled")
            self.auto_hold.set()
        return self.jobs[job]


def create_asm_fake(spec: SessionSpec, ctx: SessionContext) -> AsmFakeSession:
    return AsmFakeSession(spec, ctx)
