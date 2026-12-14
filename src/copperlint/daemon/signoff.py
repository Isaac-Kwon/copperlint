# pyright: reportPrivateUsage=false
"""DRC exclusions and the sign-off page of a board session.

Everything here that writes is a person's action taken in the window (the routes accept only the window's
cookie login). Exclusions and the sign-off go to ``<board dir>/copperlint/flow.yaml``, never to the board;
they do not change the lint report.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from copperlint.daemon import intent_ui
from copperlint.daemon.board import HUMAN_PRIORITY, BoardSession, _file_sig
from copperlint.daemon.errors import ServiceError
from copperlint.flow import state as flow_state
from copperlint.flow.inputs import assemble_min_parts
from copperlint.flow.signoff import DrcExclusion, Signoff, match_exclusions, stale_reason
from copperlint.intent.approval import ApprovalError, parse_log
from copperlint.intent.entries import as_map, entries_by_ref, status_of
from copperlint.intent.evidence import citations_of
from copperlint.session.transaction import SessionLog
from copperlint.solver.assemble import policy

ACTOR: Final = "human:ui"
MAX_REASON = 500
TOP = 10

DROP_WHY: Final[Mapping[str, str]] = {
    "exclusion": "excluded in the KiCad project",
    "unconnected_items": "unrouted connections are not a placement finding",
    "courtyards_overlap": "the HARD-OVERLAP rule reports it",
}
OTHER_DROP_WHY: Final = "a library or text check that says little about placement"


def _board_session(session: object) -> BoardSession:
    if not isinstance(session, BoardSession):
        raise ServiceError("unavailable", "this session has no board to sign off")
    return session


def _state(s: BoardSession) -> flow_state.FlowState:
    if s._board_path is None:
        raise ServiceError("unavailable", "this session has no board folder for the flow file")
    try:
        return flow_state.load_state(s._board_path)
    except flow_state.StateError as exc:
        raise ServiceError("invalid_arguments", str(exc)) from exc


def _body(s: BoardSession) -> Mapping[str, Any]:
    """The current report body, after picking up an intent file that changed since the watcher looked."""
    s._require_board()
    path = s._intent_path
    if path is not None and _file_sig(path) != s._intent_sig:
        s._intent_sig = _file_sig(path)
        s._reload_intent()
    return as_map(s._report.get("body") if s._report else None)


def _last_drc(s: BoardSession, state_hash: object) -> tuple[dict[str, Any] | None, bool]:
    """``(the DRC of the current state, else the latest one; whether it is of the current state)``."""
    if isinstance(state_hash, str) and state_hash in s._drc:
        return s._drc[state_hash], True
    return (list(s._drc.values())[-1] if s._drc else None), False


def _exclusion_view(x: DrcExclusion, item: str | None) -> dict[str, Any]:
    return {
        "id": x.id,
        "type": x.type,
        "refs": list(x.refs),
        "by": x.by,
        "at": x.at,
        "reason": x.reason,
        "item": item,
        "stale": item is None,
    }


def _drc_view(s: BoardSession, state_hash: object, baseline: frozenset[str] | None) -> dict[str, Any]:
    drc, current = _last_drc(s, state_hash)
    exclusions = _state(s).drc_exclusions
    items: list[dict[str, Any]] = list(drc.get("items", [])) if drc is not None else []
    matched, stale = match_exclusions(items, exclusions)
    imported = [
        {
            **i,
            "origin": "current" if baseline is None else ("baseline" if i["id"] in baseline else "new"),
            **({"excluded": _exclusion_view(x, i["id"])} if (x := matched.get(i["id"])) else {}),
        }
        for i in items
    ]
    dropped: Mapping[str, int] = drc.get("dropped", {}) if drc is not None else {}
    listed = [_exclusion_view(x, item) for item, x in sorted(matched.items())]
    # without a DRC run nothing can be called stale
    listed += [{**_exclusion_view(x, None), "stale": drc is not None} for x in stale]
    return {
        "run": drc is not None,
        "current": current,
        "imported": imported,
        "dropped": [
            {"type": t, "count": n, "why": DROP_WHY.get(t, OTHER_DROP_WHY)}
            for t, n in sorted(dropped.items())
        ],
        "exclusions": listed,
        "baseline": baseline is not None,
    }


def drc_items(session: object, baseline: frozenset[str] | None = None) -> dict[str, Any]:
    s = _board_session(session)
    return s._call(lambda: _drc_view(s, _body(s).get("state_hash"), baseline), HUMAN_PRIORITY)


def _log(s: BoardSession, event: str, **data: Any) -> None:
    if s._log is not None:
        s._log.append(event, actor=ACTOR, **data)


def _save(write: Any) -> None:
    try:
        write()
    except flow_state.StateError as exc:
        raise ServiceError("invalid_arguments", str(exc)) from exc
    except OSError as exc:
        raise ServiceError("internal", f"cannot write the flow file: {exc}") from exc


def exclude(session: object, ident: object, reason: object, by: object) -> dict[str, Any]:
    s = _board_session(session)
    name = intent_ui._person(by)
    if not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_REASON:
        raise ServiceError("invalid_arguments", f"give a reason of 1 to {MAX_REASON} characters")

    def run() -> dict[str, Any]:
        drc, _ = _last_drc(s, _body(s).get("state_hash"))
        items: list[dict[str, Any]] = list(drc.get("items", [])) if drc is not None else []
        item = next((i for i in items if i["id"] == ident), None)
        if item is None:
            raise ServiceError("invalid_arguments", "the last DRC run has no item with that id; run DRC")
        state = _state(s)
        matched, _ = match_exclusions(items, state.drc_exclusions)
        old = matched.get(item["id"])
        entry = DrcExclusion(
            item["id"],
            item["type"],
            tuple(item["refs"]),
            tuple(item["items"]),
            name,
            flow_state.now(),
            reason.strip(),
        )
        kept = [x for x in state.drc_exclusions if x != old and x.id != entry.id]
        assert s._board_path is not None
        board = s._board_path
        _save(lambda: flow_state.set_exclusions(board, [*kept, entry]))
        _log(s, "drc_exclude", id=entry.id, type=entry.type, by=name, reason=entry.reason)
        s._emit("flow", stage="check")
        return {"excluded": entry.id, "by": name}

    return s._call(run, HUMAN_PRIORITY)


def unexclude(session: object, ident: object, by: object) -> dict[str, Any]:
    """Take an exclusion back, named by its own id or by the id of the item it is matched to."""
    s = _board_session(session)
    name = intent_ui._person(by)

    def run() -> dict[str, Any]:
        drc, _ = _last_drc(s, _body(s).get("state_hash"))
        state = _state(s)
        matched, _ = match_exclusions(drc.get("items", []) if drc else [], state.drc_exclusions)
        target = matched.get(str(ident)) or next((x for x in state.drc_exclusions if x.id == ident), None)
        if target is None:
            raise ServiceError("invalid_arguments", "there is no exclusion with that id")
        assert s._board_path is not None
        board = s._board_path
        kept = [x for x in state.drc_exclusions if x != target]
        _save(lambda: flow_state.set_exclusions(board, kept))
        _log(s, "drc_unexclude", id=target.id, by=name)
        s._emit("flow", stage="check")
        return {"unexcluded": target.id, "by": name}

    return s._call(run, HUMAN_PRIORITY)


# ---- the page --------------------------------------------------------------------------------------------


def _approval_records(s: BoardSession) -> list[dict[str, Any]]:
    path = s._intent_path
    if path is None:
        return []
    log = path.with_suffix(".approvals.jsonl")
    if not log.is_file():
        return []
    try:
        return parse_log(log.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ApprovalError):
        return []


def waivers(doc: Mapping[str, Any], records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Approved entries that a person wrote as a waiver (approval log ``action: waive``)."""
    approved = {r for r, e in entries_by_ref(doc).items() if status_of(e.entry) == "approved"}
    last: dict[str, dict[str, Any]] = {}
    for r in records:
        if r.get("action") == "waive":
            last[str(r.get("entry"))] = r
    return [
        {"entry": ref, "by": str(r.get("approved_by", "")), "at": str(r.get("at", ""))}
        for ref, r in sorted(last.items())
        if ref in approved
    ]


def unchecked_citations(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for ref, e in sorted(entries_by_ref(doc).items()):
        if status_of(e.entry) != "approved":
            continue
        for c in citations_of(e.entry):
            if not c.get("checked_by"):
                out.append(
                    {
                        "entry": ref,
                        "doc": str(c.get("doc") or c.get("mpn") or ""),
                        "page": c.get("page"),
                        "quote": str(c.get("quote") or c.get("ref_text") or "")[:300],
                    }
                )
    return out


def _thresholds(s: BoardSession) -> list[dict[str, Any]]:
    doc = s._assembly_doc_or_none()
    own = "assemble_min_parts" in as_map(as_map(doc).get("params"))
    return [
        {
            "name": "assemble_min_parts",
            "value": assemble_min_parts(doc),
            "source": "assembly plan" if own else "default (heuristic)",
        },
        {"name": "auto: attempts before a skip", "value": policy.MAX_ATTEMPTS, "source": "auto policy"},
        {"name": "auto: members to split", "value": policy.SPLIT_MIN_MEMBERS, "source": "auto policy"},
    ]


def _files(s: BoardSession) -> dict[str, Any]:
    """The rules file block, the files the session log names and the items created in KiCad."""
    from copperlint.intent.dru import DruError, body_hash, find_block

    out: dict[str, Any] = {"dru": None, "written": [], "created": []}
    if s._board_path is not None:
        dru = s._board_path.with_suffix(".kicad_dru")
        entry: dict[str, Any] = {"path": str(dru), "present": False}
        try:
            region = find_block(dru.read_text(encoding="utf-8")) if dru.is_file() else None
            if region is not None:
                entry.update(present=True, hash=body_hash(region.body), edited=region.edited)
        except (OSError, UnicodeDecodeError, DruError) as exc:
            entry["problem"] = str(exc)
        out["dru"] = entry
    created: dict[str, Any] = {}
    if s._log is not None:
        path = Path(s._log.path)
        for ev in SessionLog.read(path):
            target = ev.get("path") or ev.get("out")
            if ev.get("event") in ("export", "wire", "pour", "route") and target:
                out["written"].append({"kind": ev["event"], "path": str(target), "at": str(ev.get("t", ""))})
        for c in SessionLog.created_items(path):
            created[c.uuid] = c
    if s._bridge is not None:
        for c in s._bridge.created_items():
            created[c.uuid] = c
    out["created"] = [
        {"uuid": c.uuid, "kind": c.kind, "layers": list(c.layers), "name": c.name}
        for _, c in sorted(created.items())
    ]
    return out


def _counts(body: Mapping[str, Any], waived: int, excluded: int) -> dict[str, float]:
    summary = as_map(body.get("summary"))
    manual = as_map(summary.get("manual"))
    return {
        "hard": int(summary.get("hard", 0)),
        "soft_cost": float(summary.get("soft_cost", 0.0)),
        "allowed": int(summary.get("allowed", 0)),
        "waived": waived,
        "unattested": int(manual.get("unattested", 0)) + int(manual.get("stale", 0)),
        "drc_excluded": excluded,
    }


def _signoff_view(signed: Signoff | None, state_hash: str, attested: str) -> dict[str, Any] | None:
    if signed is None:
        return None
    stale = stale_reason(signed, state_hash, attested)
    return {
        "by": signed.by,
        "at": signed.at,
        "note": signed.note,
        "counts": dict(signed.counts),
        "current": stale is None,
        **({"stale_reason": stale} if stale else {}),
    }


def _page(s: BoardSession) -> dict[str, Any]:
    body = _body(s)
    state_hash = str(body.get("state_hash", ""))
    attested = str(as_map(body.get("inputs")).get("attestations_hash", ""))
    doc = s._intent_doc
    drc = _drc_view(s, state_hash, None)
    waived = waivers(doc, _approval_records(s))
    excluded = sum(1 for x in drc["exclusions"] if x["item"] is not None)
    violations: list[Mapping[str, Any]] = list(body.get("violations", []))
    return {
        "state_hash": state_hash,
        "attestations_hash": attested,
        "signoff": _signoff_view(_state(s).signoff, state_hash, attested),
        "counts": _counts(body, len(waived), excluded),
        "top": {
            "hard": [v for v in violations if v.get("tier") == "HARD"][:TOP],
            "soft": sorted(
                (v for v in violations if v.get("tier") != "HARD"),
                key=lambda v: (-float(v.get("cost", 0.0)), str(v.get("id"))),
            )[:TOP],
        },
        "allowed": list(body.get("allowed", [])),
        "waivers": waived,
        "unchecked_citations": unchecked_citations(doc),
        "manual": [
            m
            for m in body.get("manual", [])
            if m.get("state") != "attested" or as_map(m.get("attestation")).get("verdict") == "fail"
        ],
        "thresholds": _thresholds(s),
        "drc": {k: drc[k] for k in ("run", "current", "exclusions")},
        "files": _files(s),
    }


def page(session: object) -> dict[str, Any]:
    s = _board_session(session)
    return s._call(lambda: _page(s), HUMAN_PRIORITY)


def sign(session: object, by: object, note: object, state_hash: object) -> dict[str, Any]:
    """Record the person's sign-off of the state they looked at; refused when the board moved on."""
    s = _board_session(session)
    name = intent_ui._person(by)
    if note is not None and (not isinstance(note, str) or len(note) > MAX_REASON):
        raise ServiceError("invalid_arguments", f"note must be at most {MAX_REASON} characters")

    def run() -> dict[str, Any]:
        if s._session is not None and s._session.open_transaction is not None:
            raise ServiceError("transaction_open", "commit or roll back the open transaction first")
        shown = _page(s)
        if not shown["state_hash"] or state_hash != shown["state_hash"]:
            raise ServiceError("stale_state", "the board changed since the page was read; read it again")
        signed = Signoff(
            name,
            flow_state.now(),
            shown["state_hash"],
            shown["attestations_hash"],
            shown["counts"],
            (note or "").strip(),
        )
        assert s._board_path is not None
        board = s._board_path
        _save(lambda: flow_state.set_signoff(board, signed))
        _log(s, "signoff", by=name, state_hash=signed.state_hash, counts=dict(signed.counts))
        s._emit("flow", stage="signoff")
        return {"signoff": _signoff_view(signed, signed.state_hash, signed.attestations_hash)}

    return s._call(run, HUMAN_PRIORITY)


def attest(session: object, doc: Mapping[str, Any]) -> dict[str, Any]:
    """A person attests a MANUAL item at the current state (``intent_ui.attest`` writes it)."""
    s = _board_session(session)

    def run() -> dict[str, Any]:
        body = _body(s)
        items = {str(m.get("item")) for m in body.get("manual", [])}
        assert s._read is not None
        placement = s._placement_of(s._live) if s._live is not None else s._read.placement
        out = intent_ui.attest(s.planner_inputs(), placement, doc, str(body.get("state_hash", "")), items)
        s.intent_written(Path(out["path"]))
        s._drc_reports.clear()  # they carry the attestation states from before
        _log(s, "attest", item=out["item"], verdict=out["verdict"], by=out["by"])
        return out

    return s._call(run, HUMAN_PRIORITY)
