"""UI JSON endpoints under ``/api/v1``. Handlers translate HTTP to the service layer and back."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from copperlint.daemon import desktop
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.security import (
    MAX_BODY,
    ORIGIN_LINK,
    WINDOW_LINK_TTL_S,
    validate_client_path,
    validate_export_dest,
)
from copperlint.daemon.service import SessionSpec
from copperlint.daemon.session_locks import answer_lock
from copperlint.daemon.wire import Request, Response
from copperlint.io.documents import MAX_BYTES as MAX_DOCUMENT_BYTES

if TYPE_CHECKING:
    from copperlint.chat.manager import ChatSettings
    from copperlint.daemon.server import DaemonServer

ACTOR = "human:ui"
PAGE_LIMIT_MAX = 500
PAGE_LIMIT_DEFAULT = 100
SVG_CSP = "default-src 'none'; style-src 'unsafe-inline'"

Handler = Callable[["DaemonServer", Request, "re.Match[str]"], Response]


@dataclass(frozen=True)
class Route:
    method: str
    pattern: re.Pattern[str]
    handler: Handler
    auth: str
    """``api`` (cookie or bearer), ``bearer`` (bearer only) or ``window`` (the window's cookie login only:
    a person's action that an agent holding the bearer token must not take)."""
    max_body: int = MAX_BODY


def _int_param(req: Request, name: str, default: int, lo: int, hi: int) -> int:
    raw = req.q1(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ServiceError("invalid_arguments", f"{name} must be an integer") from None
    if not lo <= value <= hi:
        raise ServiceError("invalid_arguments", f"{name} must be between {lo} and {hi}")
    return value


def _str_list(doc: dict[str, Any], key: str) -> list[str]:
    raw = doc.get(key, [])
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):  # pyright: ignore[reportUnknownVariableType]
        raise ServiceError("invalid_arguments", f"{key} must be a list of strings")
    return list(raw)  # pyright: ignore[reportUnknownArgumentType]


def _result(doc: dict[str, Any]) -> Response:
    return Response.json(doc, 202 if doc.get("queued") else 200)


# ---- daemon level ------------------------------------------------------------------------------------


def _health(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    d = s.daemon
    return Response.json(
        {
            "instance_id": d.instance_id,
            "version": d.version,
            "sessions": len(d.session_ids()),
            "launch": s.launch_mode,
            "host": d.host,
        }
    )


def _status(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    """Counts and states for the app and the plugin's status page: no login id, MCP session id or token."""
    d = s.daemon
    sock = req.q1("kicad_socket")
    if sock is not None and (len(sock) > 1024 or "\x00" in sock):
        raise ServiceError("invalid_arguments", "kicad_socket must be a string of at most 1024 characters")
    sessions: list[dict[str, Any]] = []
    for info in d.session_infos():
        board: Any = info.get("board")
        sessions.append(
            {
                "board": board.get("name") if isinstance(board, dict) else None,  # pyright: ignore[reportUnknownMemberType]
                "connection": info.get("connection"),
                "mode": info.get("mode"),
                "session": info.get("session"),
            }
        )
    busy = d.busy_sessions()
    mcp = d.mcp_sessions.snapshot()
    return Response.json(
        {
            "busy": bool(busy),
            "busy_sessions": busy,
            "exe": d.exe,
            "host": d.host,
            "instance_id": d.instance_id,
            "live_sessions": sum(x["mode"] == "live" for x in sessions),
            "mcp_chats": sum(x.get("protocol_version") == "chat" for x in mcp),
            "mcp_clients": len(mcp),
            "open_in": d.config.window_open_in,
            "pid": os.getpid(),
            "port": s.port,
            "sessions": sessions,
            "setting_host": desktop.read_host_setting(d.paths),
            "started_at": d.started_at,
            "this_kicad_session": d.live_session_for(sock) if sock else None,
            "version": d.version,
            "window_logins": len(s.auth.logins()),
        }
    )


def _bootstrap(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    d = s.daemon
    ids = d.session_ids()
    return Response.json(
        {
            "csrf": req.csrf,
            "login": req.login_id,
            "launch": s.launch_mode,
            "version": d.version,
            "sessions": d.session_infos(),
            "active": ids[-1] if ids else None,
            "limits": {"max_body": MAX_BODY, "page_limit_max": PAGE_LIMIT_MAX},
        }
    )


def _session_arg(s: DaemonServer, doc: dict[str, Any]) -> str | None:
    sid = doc.get("session")
    if sid is not None:
        if not isinstance(sid, str):
            raise ServiceError("invalid_arguments", "session must be a string")
        s.daemon.get_session(sid)
    return sid


def _window(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    """A bearer client (the CLI, the KiCad plugin) asks the daemon to open a window; the daemon puts the
    launch link in the person's browser or desktop app itself and answers only whether and where it did, never
    with the code, the link or a login id."""
    doc = req.json_object()
    open_in = doc.get("open_in")
    if open_in not in (None, "app", "browser"):
        raise ServiceError("invalid_arguments", "open_in must be app or browser")
    return Response.json(s.open_window(_session_arg(s, doc), open_in))


def _launch_link(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    """Window only: a one-time link for another browser, shown to the person in the window that asked."""
    sid = _session_arg(s, req.json_object())
    code = s.auth.new_launch_code(sid, ORIGIN_LINK)
    s.logger.info(
        "launch: window login %s made a link for another browser (session %s)",
        req.login_id or "-",
        sid or "-",
    )
    return Response.json({"url": s.launch_url(code), "expires_s": int(WINDOW_LINK_TTL_S)})


def _logins(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json({"logins": s.auth.logins(), "this": req.login_id, "launch": s.launch_mode})


def _revoke_login(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    lid = m["lid"]
    reason = "signed out" if lid == req.login_id else f"revoked by window login {req.login_id or '-'}"
    if s.auth.revoke(lid, reason) is None:
        raise ServiceError("not_found", f"no active login {lid}")
    return Response.json({"ok": True, "login": lid, "this": lid == req.login_id})


def _bool_field(doc: dict[str, Any], key: str) -> bool:
    value = doc.get(key, False)
    if not isinstance(value, bool):
        raise ServiceError("invalid_arguments", f"{key} must be true or false")
    return value


def _shutdown(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    if_idle, if_no_live = _bool_field(doc, "if_idle"), _bool_field(doc, "if_no_live")
    d = s.daemon
    if if_idle or if_no_live:  # a plain stop asks no session anything: it must work on a broken one
        busy = d.busy_sessions()
        live = [str(x.get("session")) for x in d.session_infos() if x.get("mode") == "live"]
        blocking = (busy if if_idle else []) or (live if if_no_live else [])
        if blocking:
            s.logger.info("shutdown: refused, busy (sessions %s)", ", ".join(blocking))
            raise ServiceError(
                "daemon_busy",
                "copperlint is busy with a board; try again when it finishes",
                details={"busy_sessions": busy, "live_sessions": len(live)},
            )
    s.logger.info("shutdown: requested (if_idle=%d, if_no_live=%d)", if_idle, if_no_live)
    d.request_shutdown()
    return Response.json({"ok": True})


def _daemon_host(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    """Window only: the person chooses which program runs the daemon."""
    doc = req.json_object()
    host = doc.get("host")
    if not isinstance(host, str) or host not in desktop.HOST_CHOICES:
        raise ServiceError("invalid_arguments", "host must be app or plugin")
    stop_now = _bool_field(doc, "stop_now")
    d = s.daemon
    try:
        desktop.write_host_setting(d.paths, host, "window")
    except OSError as exc:
        raise ServiceError("internal", f"cannot save the choice: {type(exc).__name__}") from None
    s.logger.info("host: setting changed to %s by window login %s", host, req.login_id or "-")
    app = desktop.read_desktop(d.paths)
    wrong = desktop.mismatch(host, d.host, d.version, app.version if app else None)
    stopped = busy = False
    if stop_now and wrong:
        busy = d.busy()
        if not busy:
            if host == "app" and app is not None:
                exe = app.exe
                d.before_exit.append(lambda: _start_app_after_switch(s, exe))
            s.logger.info("shutdown: requested (if_idle=1, if_no_live=0)")
            d.request_shutdown()
            stopped = True
    return Response.json(
        {"setting_host": host, "daemon_host": d.host, "mismatch": wrong, "stopped": stopped, "busy": busy}
    )


def _start_app_after_switch(s: DaemonServer, exe: str) -> None:
    try:
        desktop.start_app(exe, ["--after-switch"])
    except OSError as exc:
        s.logger.info("host: the desktop app could not be started (%s)", type(exc).__name__)
    else:
        s.logger.info("host: started the desktop app after the switch")


def _instances(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(s.daemon.kicad_instances())


def _mcp_sessions(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json({"mcp_sessions": s.daemon.mcp_sessions.snapshot()})


# ---- sessions ----------------------------------------------------------------------------------------


def _list_sessions(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json({"sessions": s.daemon.session_infos()})


def _create_session(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    mode = doc.get("mode")
    spec: SessionSpec
    if mode == "live":
        sock = doc.get("kicad_socket")
        token = doc.get("kicad_token")
        for name, val in (("kicad_socket", sock), ("kicad_token", token)):
            if val is not None and (not isinstance(val, str) or len(val) > 1024 or "\x00" in val):
                raise ServiceError("invalid_arguments", f"{name} must be a string of at most 1024 characters")
        spec = SessionSpec("live", kicad_socket=sock, kicad_token=token)
    elif mode == "offline":
        board = validate_client_path(doc.get("board_path"), (".kicad_pcb",), "board_path")
        intent = (
            validate_client_path(doc["intent_path"], (".yaml", ".yml"), "intent_path")
            if doc.get("intent_path") is not None
            else None
        )
        fab = doc.get("fab")
        if fab is not None and (not isinstance(fab, str) or len(fab) > 256):
            raise ServiceError("invalid_arguments", "fab must be a string of at most 256 characters")
        excl = doc.get("project_exclusions")
        if excl is not None and not isinstance(excl, bool):
            raise ServiceError("invalid_arguments", "project_exclusions must be a boolean")
        spec = SessionSpec("offline", board_path=board, intent_path=intent, fab=fab, project_exclusions=excl)
    elif mode == "report":
        spec = SessionSpec(
            "report", report_path=validate_client_path(doc.get("report_path"), (".json",), "report_path")
        )
    else:
        raise ServiceError("invalid_arguments", "mode must be live, offline or report")
    return Response.json(s.daemon.open_session(spec))


def _delete_session(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    s.daemon.close_session(m["sid"])
    return Response.json({"ok": True})


def _sess(s: DaemonServer, m: re.Match[str]):  # noqa: ANN202
    return s.daemon.get_session(m["sid"])


def _state(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(_sess(s, m).info())


def _drc_flag(req: Request) -> bool:
    return req.q1("drc", "0") in ("1", "true")


def _report_page(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.rules.report import page

    offset = _int_param(req, "offset", 0, 0, 10**9)
    limit = _int_param(req, "limit", PAGE_LIMIT_DEFAULT, 0, PAGE_LIMIT_MAX)
    full = _sess(s, m).report(drc=_drc_flag(req))
    tiers, rules, prios, refs = (req.query.get(k) for k in ("tier", "rule", "prio", "ref"))
    if any((tiers, rules, prios, refs)):
        keep = [
            v
            for v in full["body"]["violations"]
            if (not tiers or v.get("tier") in tiers)
            and (not rules or v.get("rule") in rules)
            and (not prios or v.get("priority") in prios)
            and (not refs or any(r in refs for r in v.get("refs", ())))
        ]
        body = dict(full["body"])
        body["violations"] = keep
        body["page"] = dict(body["page"], total=len(keep))
        full = {**full, "body": body}
    return Response.json(page(full, offset, limit))


def _report_json(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(_sess(s, m).report(drc=_drc_flag(req)))


def _board_svg(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    side = req.q1("side", "both")
    if side not in ("top", "bottom", "both"):
        raise ServiceError("invalid_arguments", "side must be top, bottom or both")
    width = _int_param(req, "width", 1200, 200, 4000)
    omit = req.q1("omit") or None
    if omit is not None and len(omit) > 200:
        raise ServiceError("invalid_arguments", "omit is too long")
    svg = _sess(s, m).board_svg(side or "both", req.q1("focus"), width, omit, ACTOR)
    return Response(200, svg.encode("utf-8"), "image/svg+xml; charset=utf-8", csp=SVG_CSP)


def _board_meta(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    side = req.q1("side", "both")
    if side not in ("top", "bottom", "both"):
        raise ServiceError("invalid_arguments", "side must be top, bottom or both")
    shapes = req.q1("shapes")
    if shapes not in (None, "intent"):
        raise ServiceError("invalid_arguments", "shapes must be intent")
    return Response.json(_sess(s, m).board_meta(side or "both", shapes))


def _history(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json({"points": _sess(s, m).history()[-500:]})


_WINDOW_ONLY_EVENTS = frozenset({"person_move", "correction_answer", "correction_undo"})


def _log(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    after = _int_param(req, "after_seq", 0, 0, 10**9)
    limit = _int_param(req, "limit", 200, 1, 200)
    sess = _sess(s, m)
    if req.auth == "cookie":
        return Response.json({"events": sess.log(after, limit)})
    events: list[dict[str, Any]] = []
    while len(events) < limit:  # a person's moves and answers are for the window only: hidden before counting
        raw = sess.log(after, limit - len(events))
        events += [e for e in raw if e.get("event") not in _WINDOW_ONLY_EVENTS]
        if not raw:
            break
        after = int(raw[-1].get("seq", after))
    return Response.json({"events": events})


def _job(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(_sess(s, m).job(m["job"]))


# ---- commands ----------------------------------------------------------------------------------------


def _lint(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return _result(_sess(s, m).lint_now())


def _select(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    vid = doc.get("violation_id")
    if vid is not None and not isinstance(vid, str):
        raise ServiceError("invalid_arguments", "violation_id must be a string")
    zoom = doc.get("zoom", False)
    if not isinstance(zoom, bool):
        raise ServiceError("invalid_arguments", "zoom must be a boolean")
    narrow: dict[str, str] = {}
    for key in ("cluster", "sheet"):
        value = doc.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or not value:
            raise ServiceError("invalid_arguments", f"{key} must be a non-empty string")
        narrow[key] = value
    ids, refs = _str_list(doc, "ids"), _str_list(doc, "refs")
    return _result(_sess(s, m).select(ids, refs, vid, zoom, **narrow))


def _pause(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return _result(_sess(s, m).pause_agents())


def _resume(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    s.logger.info("agents: resumed by window login %s", req.login_id or "-")
    return _result(_sess(s, m).resume_agents())


def _txn_commit(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return _result(_sess(s, m).commit(ACTOR))


def _txn_rollback(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return _result(_sess(s, m).rollback(ACTOR))


def _approve_commits(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    on = req.json_object().get("on")
    if not isinstance(on, bool):
        raise ServiceError("invalid_arguments", "on must be true or false")
    s.logger.info("agents: approve commits %s by window login %s", on, req.login_id or "-")
    return _result(_sess(s, m).approve_commits(on))


def _txn_id(doc: dict[str, Any]) -> int:
    txn = doc.get("txn")
    if not isinstance(txn, int) or isinstance(txn, bool) or txn < 0:
        raise ServiceError("invalid_arguments", "txn must be the id of the waiting commit")
    return txn


def _txn_accept(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    txn = _txn_id(req.json_object())
    s.logger.info("agents: commit %d accepted by window login %s", txn, req.login_id or "-")
    return _result(_sess(s, m).accept_txn(txn))


def _txn_reject(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    txn, reason = _txn_id(doc), doc.get("reason", "")
    if not isinstance(reason, str) or len(reason) > 300:
        raise ServiceError("invalid_arguments", "reason must be a string of at most 300 characters")
    s.logger.info("agents: commit %d rejected by window login %s", txn, req.login_id or "-")
    return _result(_sess(s, m).reject_txn(txn, reason.strip()))


def _revert(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    cp = req.json_object().get("checkpoint")
    if not isinstance(cp, int) or isinstance(cp, bool) or cp < 0:
        raise ServiceError("invalid_arguments", "checkpoint must be a non-negative integer")
    return _result(_sess(s, m).revert_to(cp, ACTOR))


def _lock(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    ids = _str_list(req.json_object(), "ids")
    if not ids:
        raise ServiceError("invalid_arguments", "ids must not be empty")
    return _result(_sess(s, m).lock(ids, ACTOR))


def _holds_list(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(_sess(s, m).held_parts())


def _holds_release(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return _result(_sess(s, m).release_hold(_str_list(req.json_object(), "ids")))


def _job_cancel(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return _result(_sess(s, m).cancel_job(m["job"], ACTOR))


def _holds_bulk(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    decision = req.json_object().get("decision")
    if decision not in ("hold", "leave"):
        raise ServiceError("invalid_arguments", "decision must be 'hold' or 'leave'")
    return _result(_sess(s, m).decide_bulk_change(decision))


def _holds_release_all(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return _result(_sess(s, m).release_all_holds())


def _overlay_layer(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    layer = req.json_object().get("layer")
    if not isinstance(layer, str) or not layer or len(layer) > 64:
        raise ServiceError("invalid_arguments", "layer must be a layer name")
    return _result(_sess(s, m).set_overlay_layer(layer))


def _overlay_auto(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    on = req.json_object().get("on")
    if not isinstance(on, bool):
        raise ServiceError("invalid_arguments", "on must be true or false")
    return _result(_sess(s, m).set_overlay_auto(on))


def _overlay_refresh(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return _result(_sess(s, m).render_overlays(req.json_object(), ACTOR))


def _overlay_clear(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return _result(_sess(s, m).clear_overlays(ACTOR))


# ---- staged assembly ---------------------------------------------------------------------------------

ASM_KINDS = ("card", "summary", "plan", "cluster", "proposal", "tree", "hand", "variants")
ASM_STARTS = ("proposal", "empty", "sheets")
ASM_ANSWERS = ("accept", "choose", "retry", "split", "skip", "merge_into", "auto", "let_ai", "restage")
ASM_PARTS = ("slots", "regions", "bodies")
ASM_OPS_MAX = 200
STALE_ANSWER = ("stale_step", "stale_plan", "stale_state")
"""A person's answer to a card that is no longer the current one: refused, and the person answers again."""


def _opt_str(doc: dict[str, Any], key: str, limit: int = 200) -> str | None:
    v = doc.get(key)
    if v is None:
        return None
    if not isinstance(v, str) or not v or len(v) > limit:
        raise ServiceError("invalid_arguments", f"{key} must be a string of 1 to {limit} characters")
    return v


def _opt_int(doc: dict[str, Any], key: str, lo: int, hi: int) -> int | None:
    v = doc.get(key)
    if v is None:
        return None
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        raise ServiceError("invalid_arguments", f"{key} must be an integer between {lo} and {hi}")
    return v


def _opt_bool(doc: dict[str, Any], key: str) -> bool | None:
    v = doc.get(key)
    if v is not None and not isinstance(v, bool):
        raise ServiceError("invalid_arguments", f"{key} must be true or false")
    return v


def _assembly_get(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    kind = req.q1("kind") or "card"
    if kind not in ASM_KINDS:
        raise ServiceError("invalid_arguments", f"kind must be one of {', '.join(ASM_KINDS)}")
    cluster, cursor = req.q1("cluster") or None, req.q1("cursor") or None
    for name, val in (("cluster", cluster), ("cursor", cursor)):
        if val is not None and len(val) > 200:
            raise ServiceError("invalid_arguments", f"{name} is too long")
    if kind == "cluster" and cluster is None:
        raise ServiceError("invalid_arguments", "kind cluster needs a cluster id")
    more: dict[str, Any] = {"ids": True} if kind == "tree" else {}
    return Response.json(_sess(s, m).get_assembly(kind, cluster, cursor, ACTOR, **more))


def _assembly_step(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    answer = doc.get("answer")
    if answer not in ASM_ANSWERS:
        raise ServiceError("invalid_arguments", f"answer must be one of {', '.join(ASM_ANSWERS)}")
    args: dict[str, Any] = {"answer": answer}
    step_id = _opt_str(doc, "step_id")
    if step_id is None and answer != "auto":
        raise ServiceError("invalid_arguments", "step_id is required")
    if answer == "let_ai":  # hand the group of a hand card back to the AI (the same call as hand/state)
        if step_id is None or not step_id.startswith("ha:"):
            raise ServiceError("hand_scope", "let_ai answers the card of a group a person places")
        return _hand_state_call(s, req, m, {"cluster": step_id[3:], "to": "ai"})
    for key, val in (
        ("step_id", step_id),
        ("index", _opt_int(doc, "index", 0, 1000)),
        ("seed", _opt_int(doc, "seed", 0, 2**31 - 1)),
        ("into", _opt_str(doc, "into")),
        ("max_steps", _opt_int(doc, "max_steps", 1, 1000)),
    ):
        if val is not None:
            args[key] = val
    if _opt_bool(doc, "preview"):
        if answer not in ("accept", "choose"):
            raise ServiceError(
                "invalid_arguments", "only accept and choose move parts, so only they have a preview"
            )
        args["preview"] = True
    wait = doc.get("wait_s")
    if wait is not None:
        if not isinstance(wait, (int, float)) or isinstance(wait, bool) or not 0 <= wait <= 120:
            raise ServiceError("invalid_arguments", "wait_s must be a number between 0 and 120")
        args["wait_s"] = wait
    for key in ("expected_plan_hash", "expected_card"):
        expected = _opt_str(doc, key, 100)
        if expected is not None:
            if answer == "auto":
                raise ServiceError("invalid_arguments", f"{key} is for the answer to one step")
            args[key] = expected
    # a person's answer to one step names the card it was given on: an answer to a card from before a board
    # or plan change (or a step answered meanwhile) is refused, so the person answers what they saw
    if answer != "auto" and "expected_card" not in args:
        raise ServiceError(
            "invalid_arguments", "expected_card is required: send the card_id of the card you answered"
        )
    if req.login_id:
        args["login"] = req.login_id
    # this route is window-only (the cookie login with its CSRF value, never the bearer token), so no MCP
    # client or chat model reaches it. No bearer route hands out a launch code (the daemon opens the browser
    # itself), but a process of the same OS user can still tamper with this machine: each login is in the
    # daemon log and in the windows' Active logins with its id, and the id is kept on every answer it gives
    # here (the step log's ``login``), so an unexpected login shows.
    try:
        out = _sess(s, m).assembly_step(args, ACTOR, "person")
    except ServiceError as exc:
        if exc.code not in STALE_ANSWER:
            raise
        raise ServiceError(
            exc.code,
            f"{exc.message.rstrip('.')}. The card you answered is out of date; answer again on the "
            "current step.",
            details=exc.details,
            retryable=exc.retryable,
        ) from None
    if answer != "auto":
        s.logger.info(
            "assembly: person's answer %s to step %s by window login %s (session %s)",
            answer, args.get("step_id"), req.login_id or "-", m["sid"],
        )  # fmt: skip
    return Response.json(out)


HAND_BODY = 256 * 1024
"""Body limit of the hand action routes (a draft of up to 400 actions)."""


def _hand_cluster(doc: dict[str, Any]) -> str:
    cid = _opt_str(doc, "cluster")
    if cid is None:
        raise ServiceError("invalid_arguments", "cluster is required")
    return cid


def _hand_actions(doc: dict[str, Any]) -> list[dict[str, Any]]:
    actions = doc.get("actions")
    if not isinstance(actions, list) or not all(isinstance(a, dict) for a in actions):  # pyright: ignore[reportUnknownVariableType]
        raise ServiceError("invalid_arguments", "actions must be a list of actions")
    return [dict(a) for a in actions]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]


def _hand_log(s: DaemonServer, what: str, req: Request, m: re.Match[str], cid: str) -> None:
    s.logger.info("hand: %s of %s by window login %s (session %s)", what, cid, req.login_id or "-", m["sid"])


def _hand_preview(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    cid = _hand_cluster(doc)
    return Response.json(
        _sess(s, m).hand_preview(cid, _hand_actions(doc), _opt_str(doc, "expected_state_hash", 100), ACTOR)
    )


def _hand_apply(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    cid = _hand_cluster(doc)
    out = _sess(s, m).hand_apply(cid, _hand_actions(doc), _expected_hash(doc), ACTOR, req.login_id or None)
    _hand_log(s, "apply", req, m, cid)
    return Response.json(out)


def _hand_done(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    cid = _hand_cluster(doc)
    args: dict[str, Any] = {"cluster": cid, "anyway": bool(_opt_bool(doc, "anyway"))}
    for key in ("expected_plan_hash", "expected_state_hash"):
        args[key] = _opt_str(doc, key, 100)
    if req.login_id:
        args["login"] = req.login_id
    out = _sess(s, m).hand_done(args, ACTOR)
    _hand_log(s, "done", req, m, cid)
    return Response.json(out)


def _hand_state_call(s: DaemonServer, req: Request, m: re.Match[str], args: dict[str, Any]) -> Response:
    if args.get("to") not in ("open", "ai"):
        raise ServiceError("invalid_arguments", "to must be open or ai")
    if req.login_id:
        args["login"] = req.login_id
    out = _sess(s, m).hand_state(args, ACTOR)
    _hand_log(s, f"state {args['to']}", req, m, str(args["cluster"]))
    return Response.json(out)


def _hand_state(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    return _hand_state_call(
        s, req, m,
        {"cluster": _hand_cluster(doc), "to": doc.get("to"),
         "expected_doc_hash": _opt_str(doc, "expected_doc_hash", 100)},
    )  # fmt: skip


def _hand_suggest(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    cid = _hand_cluster(doc)
    mode = doc.get("mode", "arrange")
    seed = doc.get("seed", 1)
    if not isinstance(mode, str):
        raise ServiceError("invalid_arguments", "mode must be arrange, tidy or stage")
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ServiceError("invalid_arguments", "seed must be an integer")
    job = _sess(s, m).hand_suggest(
        cid,
        mode,
        seed,
        bool(_opt_bool(doc, "may_move_mine")),
        _opt_str(doc, "expected_state_hash", 100),
        ACTOR,
    )
    return Response.json({"job": job})


def _assembly_plan(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    args: dict[str, Any] = {}
    start = doc.get("start")
    if start is not None:
        if start not in ASM_STARTS:
            raise ServiceError("invalid_arguments", f"start must be one of {', '.join(ASM_STARTS)}")
        args["start"] = start
    fill = doc.get("fill")
    if fill is not None:
        if start != "sheets" or not (isinstance(fill, bool) or fill == "graph"):
            raise ServiceError("invalid_arguments", "fill is true, false or 'graph', with start sheets")
        args["fill"] = fill
    view = doc.get("view")
    if view is not None:
        if view != "tree":
            raise ServiceError("invalid_arguments", "view must be 'tree'")
        args["view"] = view
    for key in ("replace", "dry_run", "override_person", "auto_seed", "check"):
        v = _opt_bool(doc, key)
        if v is not None:
            args[key] = v
    ops = doc.get("ops")
    if ops is not None:
        if not isinstance(ops, list) or len(ops) > ASM_OPS_MAX or not all(isinstance(o, dict) for o in ops):  # pyright: ignore[reportUnknownVariableType]
            raise ServiceError("invalid_arguments", f"ops must be a list of at most {ASM_OPS_MAX} objects")
        args["ops"] = ops
    for key in ("expected_plan_hash", "expected_doc_hash"):  # replacing a plan needs the doc hash
        expected = _opt_str(doc, key, 100)
        if expected is not None:
            args[key] = expected
    if not args.get("start") and not args.get("ops"):
        raise ServiceError("invalid_arguments", "give start or ops")
    return Response.json(_sess(s, m).propose_assembly(args, ACTOR))


def _assembly_review(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    state = doc.get("state")
    if state not in ("reviewed", "skipped"):
        raise ServiceError("invalid_arguments", "state must be 'reviewed' or 'skipped'")
    by = doc.get("by")
    if not isinstance(by, str) or not by.strip() or len(by) > 200:
        raise ServiceError("invalid_arguments", "by must be a name of 1 to 200 characters")
    return Response.json(_sess(s, m).set_assembly_review(state, by.strip(), ACTOR))


def _assembly_shapes(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    focus = req.q1("focus") or None
    if focus is not None and len(focus) > 200:
        raise ServiceError("invalid_arguments", "focus is too long")
    return Response.json(_sess(s, m).assembly_shapes(focus))


def _assembly_overlays(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    show = doc.get("show")
    if not isinstance(show, bool):
        raise ServiceError("invalid_arguments", "show must be true or false")
    sess = _sess(s, m)
    # the window's cookie login is the person; a bearer client is an agent: a pause or an escalation applies
    actor = "agent:api" if req.auth == "bearer" else ACTOR
    if not show:
        out = sess.clear_assembly_overlays(actor)
    else:
        parts = doc.get("parts", list(ASM_PARTS))
        if not isinstance(parts, list) or not all(p in ASM_PARTS for p in parts):  # pyright: ignore[reportUnknownVariableType]
            raise ServiceError("invalid_arguments", f"parts must be a list of {', '.join(ASM_PARTS)}")
        out = sess.render_assembly_overlays(list(parts), _opt_str(doc, "focus"), actor)  # pyright: ignore[reportUnknownArgumentType]
    layer = sess.info().get("overlays", {}).get("layer")
    return _result({**out, "layer": layer})


def _drc(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json({"job": _sess(s, m).run_drc()})


def _flow(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(_sess(s, m).flow())


def _flow_skip(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    stage, by, note, skip = doc.get("stage"), doc.get("by"), doc.get("note", ""), doc.get("skip", True)
    if not isinstance(stage, str) or not stage:
        raise ServiceError("invalid_arguments", "stage must be a stage id")
    if by is not None and (not isinstance(by, str) or len(by) > 200):
        raise ServiceError("invalid_arguments", "by must be a name of at most 200 characters")
    if not isinstance(note, str) or len(note) > 500:
        raise ServiceError("invalid_arguments", "note must be a string of at most 500 characters")
    if not isinstance(skip, bool):
        raise ServiceError("invalid_arguments", "skip must be true or false")
    return Response.json(_sess(s, m).skip_stage(stage, by, note, skip))


def _store(s: DaemonServer):  # noqa: ANN202
    from copperlint.daemon.planner import doc_store

    return doc_store(s.daemon.paths.data_dir)


def _intent_review(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import intent_ui

    return Response.json(intent_ui.review(_sess(s, m).planner_inputs(), _store(s)))


def _wrote_intent(s: DaemonServer, m: re.Match[str], path: str) -> None:
    from pathlib import Path

    _sess(s, m).intent_written(Path(path))


def _intent_approve(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import intent_ui

    doc = req.json_object()
    every = doc.get("all_proposed", False)
    if not isinstance(every, bool):
        raise ServiceError("invalid_arguments", "all_proposed must be true or false")
    sess = _sess(s, m)

    def write() -> dict[str, Any]:
        out = intent_ui.approve(sess.planner_inputs(), _str_list(doc, "refs"), every, doc.get("by"))
        if out["approved"]:
            _wrote_intent(s, m, out["path"])
        return out

    return Response.json(sess.write_intent(write))


def _intent_fab(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import intent_ui

    profile = req.json_object().get("profile")
    sess = _sess(s, m)

    def write() -> dict[str, Any]:
        out = intent_ui.set_fab_profile(sess.planner_inputs(), profile)
        _wrote_intent(s, m, out["path"])
        return out

    return Response.json(sess.write_intent(write))


def _intent_found_placement(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    """The person's switch "ignore the current placement", with the question about held parts: ``release``
    lists the holds the person chose to give up (the rest stay held and are respected)."""
    from copperlint.daemon import intent_ui

    doc = req.json_object()
    release = _str_list(doc, "release") if "release" in doc else []
    sess = _sess(s, m)

    def write() -> dict[str, Any]:
        out = intent_ui.set_found_placement(sess.planner_inputs(), doc.get("mode"))
        if out["changed"]:
            _wrote_intent(s, m, out["path"])
        return out

    out = sess.write_intent(write)
    out["released"] = sess.release_hold(release)["released"] if release else []
    return Response.json(out)


def _clear_board(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    """The person's "Clear the board": window login only (no bearer token, so no agent, MCP tool or CLI). One
    transaction that keeps the HARD rise, then the fresh-start switch is turned on through the same intent
    write path as the switch."""
    from copperlint.daemon import intent_ui

    doc = req.json_object()
    release = _str_list(doc, "release") if "release" in doc else []
    sess = _sess(s, m)
    out = sess.clear_board(release, ACTOR)
    if out.get("committed"):

        def switch() -> dict[str, Any]:
            sw = intent_ui.set_found_placement(sess.planner_inputs(), "ignore")
            if sw["changed"]:
                _wrote_intent(s, m, sw["path"])
            return sw

        try:
            sess.write_intent(switch)
            out["found_placement"] = "ignore"
        except ServiceError as exc:
            out["found_placement"] = "keep"
            out["found_placement_error"] = exc.message
    return Response.json(out)


def _intent_merge(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import intent_ui

    doc = req.json_object()
    write = doc.get("write", False)
    if not isinstance(write, bool):
        raise ServiceError("invalid_arguments", "write must be true or false")
    sess = _sess(s, m)

    def run() -> dict[str, Any]:
        out = intent_ui.merge_plan(sess.planner_inputs(), doc.get("text"), write)
        if out["written"]:
            _wrote_intent(s, m, out["path"])
        return out

    return Response.json(sess.write_intent(run) if write else run())


def _documents(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import intent_ui

    return Response.json(intent_ui.documents(_sess(s, m).planner_inputs(), _store(s)))


def _documents_add(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import intent_ui

    sess = _sess(s, m)
    out = intent_ui.add_document(_store(s), req.json_object())
    sess.lint_now()  # the flow's datasheet stage reads the store
    return Response.json(out)


def _agent_setup(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import agent_setup

    return Response.json(agent_setup.status(host=s.daemon.host))


def _agent_setup_claude(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import agent_setup

    return Response.json(agent_setup.register_claude())


def _agent_setup_skills(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import agent_setup

    force = req.json_object().get("force", False)
    if not isinstance(force, bool):
        raise ServiceError("invalid_arguments", "force must be true or false")
    return Response.json(agent_setup.install_skills(force))


def _settings_get(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import settings

    return Response.json(_settings_doc(s, settings.view(s.daemon.paths, s.daemon.config)))


def _settings_set(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import settings

    values = req.json_object().get("values")
    if not isinstance(values, dict):
        raise ServiceError("invalid_arguments", "values must be an object of setting: value")
    doc = settings.update(s.daemon.paths, s.daemon.config, values)  # pyright: ignore[reportUnknownArgumentType]
    return Response.json(_settings_doc(s, doc))


def _settings_doc(s: DaemonServer, view: dict[str, Any]) -> dict[str, Any]:
    d = s.daemon
    return {**view, "daemon": desktop.view(d.paths, d.host, d.version)}


def _place(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    mode, seed = doc.get("mode", "improve"), doc.get("seed", 1)
    if not isinstance(mode, str):
        raise ServiceError("invalid_arguments", "mode must be improve, readjust or scratch")
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ServiceError("invalid_arguments", "seed must be an integer")
    preview = doc.get("preview", False)
    if not isinstance(preview, bool):
        raise ServiceError("invalid_arguments", "preview must be true or false")
    if preview and not req.login_id:
        # a preview waits for a person's Apply, which only the window can give
        raise ServiceError("forbidden", "a preview is for the window", http_status=403)
    sess = _sess(s, m)
    job = sess.run_placer(mode, seed, ACTOR, preview=True) if preview else sess.run_placer(mode, seed, ACTOR)
    return Response.json({"job": job})


def _expected_hash(doc: dict[str, Any]) -> str:
    expected = doc.get("expected_state_hash")
    if not isinstance(expected, str) or not expected or len(expected) > 100:
        raise ServiceError(
            "invalid_arguments", "expected_state_hash is required: the state the preview was made on"
        )
    return expected


def _place_apply(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    job = doc.get("job")
    if not isinstance(job, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job):
        raise ServiceError("invalid_arguments", "job must name the preview")
    out = _sess(s, m).apply_place_preview(job, _expected_hash(doc), ACTOR)
    s.logger.info(
        "place: preview %s applied by window login %s (session %s)", job, req.login_id or "-", m["sid"]
    )
    return Response.json(out)


def _preview_discard(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    key = req.json_object().get("key")
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key):
        raise ServiceError("invalid_arguments", "key must name the preview")
    return Response.json(_sess(s, m).discard_preview(key))


def _assembly_step_apply(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    key = doc.get("preview_id")
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key):
        raise ServiceError("invalid_arguments", "preview_id must name the preview")
    out = _sess(s, m).assembly_step_apply(key, _expected_hash(doc), ACTOR, "person", req.login_id or None)
    s.logger.info(
        "assembly: preview %s applied by window login %s (session %s)", key, req.login_id or "-", m["sid"]
    )
    return Response.json(out)


# ---- placement colour map (read only; the window sends a hand draft, an agent never does) -------------


def _placement_map(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    args: dict[str, Any] = {}
    for key in ("ref", "id", "cluster", "expected_state_hash"):
        v = _opt_str(doc, key, 100)
        if v is not None:
            args[key] = v
    for key in ("rot_mdeg", "pitch_nm", "radius_nm", "exact_cells", "predict_cells"):
        v = doc.get(key)
        if v is not None:
            if isinstance(v, bool) or not isinstance(v, int):
                raise ServiceError("invalid_arguments", f"{key} must be an integer")
            args[key] = v
    centre = doc.get("centre_nm")
    if centre is not None:
        if (
            not isinstance(centre, list)
            or len(centre) != 2  # pyright: ignore[reportUnknownArgumentType]
            or not all(isinstance(c, int) and not isinstance(c, bool) for c in centre)  # pyright: ignore[reportUnknownVariableType]
        ):
            raise ServiceError("invalid_arguments", "centre_nm must be [x, y] in nm")
        args["centre_nm"] = centre
    if doc.get("actions") is not None or doc.get("cluster") is not None:
        if not req.login_id:  # a draft is a person's: the bearer token may only map the board as it is
            raise ServiceError("person_only", "a hand draft needs a window login", http_status=403)
        args["actions"] = _hand_actions(doc)
    return Response.json(_sess(s, m).placement_map(args, ACTOR if req.login_id else "agent:api"))


# ---- placement variants (a person picks; reads and runs are open to the bearer) ------------------------


def _variants_scope(doc: dict[str, Any]) -> str:
    return _opt_str(doc, "scope") or "board"


def _variants_get(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    scope, variant = req.q1("scope") or None, req.q1("variant") or None
    for name, val in (("scope", scope), ("variant", variant)):
        if val is not None and len(val) > 200:
            raise ServiceError("invalid_arguments", f"{name} is too long")
    return Response.json(_sess(s, m).get_assembly("variants", scope, variant, ACTOR))


def _variants_route_get(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    scope = req.q1("scope") or "board"
    if len(scope) > 200:
        raise ServiceError("invalid_arguments", "scope is too long")
    return Response.json(_sess(s, m).variants_route_doc(scope, m["vid"]))


def _variants_run(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    args: dict[str, Any] = {"scope": _variants_scope(doc)}
    for key, lo, hi in (("n", 2, 8), ("route_top_k", 0, 3), ("seed", 0, 2**31 - 1)):
        v = _opt_int(doc, key, lo, hi)
        if v is not None:
            args[key] = v
    if "strategies" in doc:
        args["strategies"] = _str_list(doc, "strategies")
    return Response.json(_sess(s, m).variants_run(args, ACTOR))


def _variants_svg(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    opts = {k: req.q1(k) in ("1", "true") for k in ("tracks", "congestion", "ratsnest", "diff")}
    scope = req.q1("scope") or "board"
    if len(scope) > 200:
        raise ServiceError("invalid_arguments", "scope is too long")
    svg = _sess(s, m).variants_svg(scope, m["vid"], opts)
    return Response(200, svg.encode("utf-8"), "image/svg+xml; charset=utf-8", csp=SVG_CSP)


_SET_ID = re.compile(r"vs-[0-9a-f]{10}")
_VARIANT_ID = re.compile(r"va-[0-9a-f]{10}")


def _variants_route(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    vid = _opt_str(doc, "id")
    if vid is None or not _VARIANT_ID.fullmatch(vid):
        raise ServiceError("invalid_arguments", "id must be a variant id (va- and ten hex digits)")
    return Response.json(_sess(s, m).variants_route({"scope": _variants_scope(doc), "id": vid}, ACTOR))


def _variants_pick_args(doc: dict[str, Any]) -> dict[str, Any]:
    vid = _opt_str(doc, "id")
    if vid is None or not _VARIANT_ID.fullmatch(vid):
        raise ServiceError("invalid_arguments", "id must be a variant id (va- and ten hex digits)")
    set_id = _opt_str(doc, "set")
    if set_id is not None and not _SET_ID.fullmatch(set_id):
        raise ServiceError("invalid_arguments", "set must be a variants set id (vs- and ten hex digits)")
    return {
        "scope": _variants_scope(doc), "id": vid, "set": set_id,
        "expected_state_hash": _expected_hash(doc),
    }  # fmt: skip


def _variants_preview(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(_sess(s, m).variants_preview(_variants_pick_args(req.json_object()), ACTOR))


def _variants_pick(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    out = _sess(s, m).variants_pick(_variants_pick_args(req.json_object()), ACTOR, req.login_id or None)
    s.logger.info(
        "variants: variant %s picked by window login %s (session %s)",
        out.get("id"),
        req.login_id or "-",
        m["sid"],
    )
    return Response.json(out)


def _fix_actions(
    sess: Any, doc: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, Any], list[str] | None]:
    """The actions of one fix entry of one finding, exactly as ``apply_fix`` makes them for an agent."""
    from copperlint.mcp import tools as mt

    vid, index = doc.get("violation"), doc.get("index", 0)
    if not isinstance(vid, str) or not vid or len(vid) > 200:
        raise ServiceError("invalid_arguments", "violation must be the id of a finding")
    if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < 100:
        raise ServiceError("invalid_arguments", "index must be a whole number")
    body = sess.report()["body"]
    v = next((x for x in body["violations"] if x["id"] == vid), None)
    if v is None:
        raise ServiceError("unknown_violation", f"no finding {vid} in the current report")
    fixes = v.get("fix", [])
    if index >= len(fixes):
        raise ServiceError("invalid_arguments", f"index: the finding has {len(fixes)} fixes")
    fix = {"tool": fixes[index]["tool"], "args": dict(fixes[index]["args"])}
    mt._refuse_routing([fix])  # pyright: ignore[reportPrivateUsage]
    members = mt.group_of(fix, mt._crystal_groups(sess))  # pyright: ignore[reportPrivateUsage]
    actions = mt.group_actions(fix, members) if members else [fix]
    mt.check_actions(actions)
    mt.refuse_unsupported(actions)
    return actions, fix, members


def _fix_preview(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    sess = _sess(s, m)
    actions, fix, members = _fix_actions(sess, req.json_object())
    out = sess.preview(actions, None, True)
    out["fix"] = fix
    if members:
        out["group"] = members
    return Response.json(out)


def _fix_apply(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    sess = _sess(s, m)
    expected = _expected_hash(doc)
    actions, fix, members = _fix_actions(sess, doc)
    if sess.current_hash() != expected:
        raise ServiceError(
            "board_changed",
            "the board changed since the preview was made; nothing was applied, run it again",
            details={"current_state_hash": sess.current_hash()},
        )
    out = sess.apply(actions, None, expected, True, ACTOR)
    out["fix"] = fix
    if members:
        out["group"] = members
    s.logger.info(
        "fix: %s applied by window login %s (session %s)", doc.get("violation"), req.login_id or "-", m["sid"]
    )
    return Response.json(out)


def _intent_waive(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import intent_ui

    doc = req.json_object()
    sess = _sess(s, m)

    def write() -> dict[str, Any]:
        out = intent_ui.waive(sess.planner_inputs(), doc)
        _wrote_intent(s, m, out["path"])
        sess.note_person(
            "intent_waive", actor=ACTOR, name=out["by"], refs=out["refs"], violation=doc.get("violation")
        )
        return out

    return Response.json(sess.write_intent(write))


def _corrections_of(sess: Any, limit: int = 500) -> dict[str, Any]:
    """The session's correction rows (a board session only; the service protocol stays as it is)."""
    return sess.corrections(limit=limit)


def _corrections(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(_corrections_of(_sess(s, m)))


_answer_lock = answer_lock


def _correction_answer(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    with _answer_lock(m["sid"]):  # the check and the write are one step: a double click writes one entry
        return _correction_answer_locked(s, req, m)


def _correction_answer_locked(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    """A person's one-click answer on a correction row (local only): the rule is wrong here (waive a SOFT
    finding), a special case (keep the moved parts near where they are), or later (nothing is written)."""
    from copperlint.daemon import intent_ui
    from copperlint.intent.corrections import ANSWERS

    doc = req.json_object()
    sess = _sess(s, m)
    answer, by, rid = doc.get("answer"), doc.get("by"), doc.get("row")
    if answer not in ANSWERS:
        raise ServiceError("invalid_arguments", f"answer must be one of {', '.join(ANSWERS)}")
    if not isinstance(by, str) or not by.strip():
        raise ServiceError("invalid_arguments", "by must name the person")
    by = intent_ui._person(by)  # noqa: SLF001  every answer names a person, also "later"
    row = next((r for r in _corrections_of(sess, limit=10**9)["rows"] if r["id"] == rid), None)
    if row is None:
        raise ServiceError("not_found", f"no correction row {rid}", http_status=404)
    last = row.get("answer") or {}
    # a refused answer is not an answer, unless it already wrote entries: a second click would duplicate them
    prior = None if last.get("refused") and not last.get("entries") else last.get("answer")
    if prior in ("rule_wrong", "special"):
        raise ServiceError("already_answered", f"{rid} is already answered ({prior})", http_status=409)
    out: dict[str, Any] = {"row": rid, "answer": answer, "by": by.strip()}
    refused: tuple[str, str] | None = None
    entries: list[str] = []
    if answer == "rule_wrong" and row["tier"] == "HARD":
        refused = ("hard", "a HARD finding cannot be waived")
        out["allowable"] = intent_ui._catalog_allowance(str(row["rule"])) is not None  # noqa: SLF001
    elif answer == "rule_wrong":
        reason = doc.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            reason = f"moved {', '.join(row['refs'])} against {row['rule']} on purpose (correction {rid})"

        def waive() -> dict[str, Any]:
            res = intent_ui.waive(
                sess.planner_inputs(), {"violation": row["violation"], "by": by, "reason": reason}
            )
            _wrote_intent(s, m, res["path"])
            sess.note_person(
                "intent_waive", actor=ACTOR, name=res["by"], refs=res["refs"], violation=row["violation"]
            )
            return res

        try:
            entries = sess.write_intent(waive)["refs"]
        except ServiceError as exc:
            if exc.code not in ("intent_refused", "unknown_violation"):
                raise
            refused = (exc.code, exc.message)
    elif answer == "special":
        poses: list[dict[str, Any]] = []
        for pid in row["moved_ids"]:
            try:
                poses.append(sess.part_pose(pid))
            except ServiceError:
                refused = ("unknown_component", f"{pid} is no longer on the board")
        if not poses and refused is None:
            refused = ("no_part", "the finding names no moved part")

        done: list[str] = []  # refs written so far, kept for the answer record even when a later part fails

        def keep() -> dict[str, Any]:
            for pose in poses:
                res = intent_ui.part_entry(
                    sess.planner_inputs(), "keep_near_here", {"radius_mm": 5}, pose, by
                )
                _wrote_intent(s, m, res["path"])
                sess.note_person(
                    "intent_part", actor=ACTOR, name=res["by"], refs=res["refs"], part=pose["ref"]
                )
                done.extend(res["refs"])
            return {"refs": done}

        if poses:
            try:
                entries = sess.write_intent(keep)["refs"]
            except ServiceError as exc:
                if exc.code != "intent_refused":
                    raise
                refused = (exc.code, exc.message)
            entries = list(done)
    fields: dict[str, Any] = {"row": rid, "answer": answer, "by": out["by"]}
    if entries:
        fields["entries"] = entries
        out["entries"] = entries
    if refused is not None:
        fields["refused"] = refused[0]
        out["refused"] = refused[0]
        out["message"] = refused[1]
    sess.note_person("correction_answer", **fields)
    return Response.json(out)


def _correction_undo(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    with _answer_lock(m["sid"]):  # the same lock as the answer: an undo and a click are never interleaved
        return _correction_undo_locked(s, req, m)


def _correction_undo_locked(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    """A person takes back the entries one capture answer wrote (window only, never an agent)."""
    from copperlint.daemon import intent_ui

    doc = req.json_object()
    sess = _sess(s, m)
    by, rid = doc.get("by"), doc.get("row")
    row = next((r for r in _corrections_of(sess, limit=10**9)["rows"] if r["id"] == rid), None)
    if row is None:
        raise ServiceError("not_found", f"no correction row {rid}", http_status=404)
    ans = row.get("answer") or {}
    entries = [str(e) for e in ans.get("entries") or ()]
    if ans.get("answer") not in ("rule_wrong", "special") or not entries or ans.get("refused"):
        raise ServiceError("nothing_to_undo", f"{rid} has no answer to undo", http_status=409)

    def take_back() -> dict[str, Any]:
        res = intent_ui.undo(sess.planner_inputs(), entries, by, str(ans.get("by")))
        if res["removed"]:
            _wrote_intent(s, m, res["path"])
        return res

    res = sess.write_intent(take_back)
    fields: dict[str, Any] = {"row": rid, "by": res["by"], "entries": entries}
    if res["gone"]:
        fields["gone"] = res["gone"]
    sess.note_person("correction_undo", **fields)
    return Response.json({"row": rid, "by": res["by"], "removed": res["removed"], "gone": res["gone"]})


def _intent_allowable(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import intent_ui

    return Response.json(intent_ui.allowable(_store(s)))


def _intent_part(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import intent_ui

    doc = req.json_object()
    sess = _sess(s, m)
    part, other = doc.get("part"), doc.get("other")
    args = doc.get("args")
    if args is not None and not isinstance(args, dict):
        raise ServiceError("invalid_arguments", "args must be an object")
    if isinstance(args, dict) and isinstance(args.get("other"), str):
        other = args["other"]
    if not isinstance(part, str) or not part or (doc.get("kind") == "next_to" and not isinstance(other, str)):
        raise ServiceError("invalid_arguments", "part (and for next_to, other) must name parts")
    pose = sess.part_pose(part, other if isinstance(other, str) and doc.get("kind") == "next_to" else None)

    def write() -> dict[str, Any]:
        out = intent_ui.part_entry(sess.planner_inputs(), doc.get("kind"), args, pose, doc.get("by"))
        _wrote_intent(s, m, out["path"])
        sess.note_person("intent_part", actor=ACTOR, name=out["by"], refs=out["refs"], part=pose["ref"])
        return out

    return Response.json(sess.write_intent(write))


def _intent_allow(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import intent_ui

    doc = req.json_object()
    sess = _sess(s, m)

    def write() -> dict[str, Any]:
        inputs = sess.planner_inputs()
        out = intent_ui.allow(inputs, doc)
        trial = out.pop("trial_doc", None)
        if out.get("written"):
            _wrote_intent(s, m, out["path"])
            sess.note_person("intent_allow", actor=ACTOR, name=out["by"], refs=out["refs"])
        elif trial is not None:
            out["effect"] = sess.hard_under_intent(trial)
        return out

    return Response.json(sess.write_intent(write))


def _checkpoint(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    decision = doc.get("decision")
    note = doc.get("note")
    if decision not in ("approve", "reject"):
        raise ServiceError("invalid_arguments", "decision must be approve or reject")
    if note is not None and (not isinstance(note, str) or len(note) > 2000):
        raise ServiceError("invalid_arguments", "note must be a string of at most 2000 characters")
    return _result(_sess(s, m).decide_checkpoint(m["job"], decision, note))


def _export(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    sess = _sess(s, m)
    doc = req.json_object()
    dest = None
    if doc.get("dest_dir") is not None:
        info = sess.info()
        if info.get("mode") != "offline":
            raise ServiceError("unavailable", "export is for offline sessions; use KiCad's own save")
        dest = validate_export_dest(
            doc["dest_dir"], validate_client_path(info["board"]["path"], (".kicad_pcb",))
        )
    return _result(sess.export_copy(dest))


def _reload(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    discard = req.json_object().get("discard", False)
    if not isinstance(discard, bool):
        raise ServiceError("invalid_arguments", "discard must be a boolean")
    return _result(_sess(s, m).reload(discard))


def _cancel_command(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return _result(_sess(s, m).cancel_command(int(m["n"])))


def _visibility(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    visible = doc.get("visible")
    if not isinstance(visible, bool):
        raise ServiceError("invalid_arguments", "visible must be a boolean")
    sid = doc.get("session")
    if sid is not None and not isinstance(sid, str):
        raise ServiceError("invalid_arguments", "session must be a string")
    window = doc.get("window")
    if window is not None and not (isinstance(window, str) and len(window) <= 64):
        raise ServiceError("invalid_arguments", "window must be a string of at most 64 characters")
    targets = (
        [s.daemon.get_session(sid)] if sid else [s.daemon.get_session(x) for x in s.daemon.session_ids()]
    )
    for t in targets:
        t.set_ui_visible(visible, window)
    return Response.json({"ok": True})


# ---- chat panel --------------------------------------------------------------------------------------


def _chat_settings(req: Request, *, need_model: bool = True) -> ChatSettings:
    from copperlint.chat.manager import ChatSettings

    return ChatSettings.parse(req.json_object(), need_model=need_model)


def _chat_presets(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.chat.manager import ROLES
    from copperlint.chat.providers import PRESETS
    from copperlint.flow.model import STAGES

    return Response.json({"presets": list(PRESETS), "roles": list(ROLES), "stages": list(STAGES)})


def _chat_models(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(s.chats.models(_chat_settings(req, need_model=False)))


def _chat_list(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    sid = req.q1("session")
    return Response.json({"chats": s.chats.list(sid or None)})


def _chat_create(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(s.chats.create(m["sid"], _chat_settings(req)))


def _chat_view(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(s.chats.view(m["cid"], _int_param(req, "after", 0, 0, 10**9)))


def _chat_send(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    doc = req.json_object()
    text = doc.get("text")
    if not isinstance(text, str):
        raise ServiceError("invalid_arguments", "text must be a string")
    # only the window's person confirms a send (chat.confirm_send); a bearer client's "confirm" is ignored
    confirm = _bool_field(doc, "confirm") and req.auth != "bearer"
    out = s.chats.send(m["cid"], text, confirm=confirm)
    return Response.json(out, 200 if out.get("confirm_required") else 202)


def _chat_stop(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(s.chats.stop(m["cid"]))


def _chat_job_cancel(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(s.chats.cancel_job(m["cid"], m["job"]))


def _chat_sent(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    step = req.q1("step") or None
    if step is not None and len(step) > 200:
        raise ServiceError("invalid_arguments", "step is too long")
    return Response.json(s.chats.sent(m["cid"], step))


CHAT_RUN_ACTIONS = ("resume", "decide", "decide_rest", "policy", "model", "refresh")
"""The buttons of an assembler run; ``decide`` and ``decide_rest`` are a person's decisions; ``refresh``
shows the current card after the window's answer to an out-of-date one was refused."""


def _chat_run(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    action = req.json_object().get("action")
    if not isinstance(action, str) or action not in CHAT_RUN_ACTIONS:
        raise ServiceError("invalid_arguments", f"action must be one of {', '.join(CHAT_RUN_ACTIONS)}")
    return Response.json(s.chats.run_action(m["cid"], action))


def _chat_steps(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.chat.assembler import dumps_log

    run = s.chats.get(m["cid"]).run
    if run is None:
        raise ServiceError("invalid_arguments", "this chat has no assembler run")
    return Response(
        200,
        dumps_log(run).encode("utf-8"),
        "application/x-ndjson; charset=utf-8",
        headers=[
            ("Content-Disposition", f'attachment; filename="steps-{m["cid"]}.jsonl"'),
            ("Cache-Control", "no-store"),
        ],
    )


def _chat_close(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    return Response.json(s.chats.close(m["cid"]))


def _review_post(action: str) -> Handler:
    """A review action on the intent file (``daemon.review_ui``), logged with the person's name."""

    def handler(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
        from copperlint.daemon import review_ui

        sess = _sess(s, m)
        doc = req.json_object()

        def write() -> dict[str, Any]:
            out = getattr(review_ui, action)(sess.planner_inputs(), doc)
            _wrote_intent(s, m, out["path"])
            sess.note_person(f"intent_{action}", actor=ACTOR, name=out["by"], refs=out["refs"])
            return out

        return Response.json(sess.write_intent(write))

    return handler


def _priorities_get(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import review_ui

    return Response.json(review_ui.priorities_view(_sess(s, m).planner_inputs()))


def _policy_get(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import review_ui

    return Response.json(review_ui.policy_view(_sess(s, m).planner_inputs()))


# ---- DRC exclusions, attestation and sign-off: a person's actions, window login only ----------------------


def _signoff_page(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import signoff

    return Response.json(signoff.page(_sess(s, m)))


def _signoff(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import signoff

    doc = req.json_object()
    return Response.json(signoff.sign(_sess(s, m), doc.get("by"), doc.get("note"), doc.get("state_hash")))


def _attest(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import signoff

    return Response.json(signoff.attest(_sess(s, m), req.json_object()))


def _drc_items(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import signoff

    raw = req.q1("baseline")
    baseline = None if raw is None else frozenset(x for x in raw.split(",") if x)
    return Response.json(signoff.drc_items(_sess(s, m), baseline))


def _drc_exclude(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import signoff

    doc = req.json_object()
    return Response.json(signoff.exclude(_sess(s, m), doc.get("id"), doc.get("reason"), doc.get("by")))


def _drc_unexclude(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import signoff

    doc = req.json_object()
    return Response.json(signoff.unexclude(_sess(s, m), doc.get("id"), doc.get("by")))


LOGIN_ROUTES: frozenset[Handler] = frozenset({_launch_link, _revoke_login})
"""Window-only routes that manage logins: not counted as the person's actions on a board."""


def _facts(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import facts_ui

    return Response.json(facts_ui.view(_sess(s, m).planner_inputs()))


def _fact_override(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import facts_ui

    doc = req.json_object()
    sess = _sess(s, m)

    def write() -> dict[str, Any]:
        out = facts_ui.override(
            sess.planner_inputs(),
            doc.get("on"),
            doc.get("field"),
            doc.get("value"),
            doc.get("reason"),
            doc.get("by"),
        )
        _wrote_intent(s, m, out["path"])
        return out

    return Response.json(sess.write_intent(write))


def _fact_override_remove(s: DaemonServer, req: Request, m: re.Match[str]) -> Response:
    from copperlint.daemon import facts_ui

    doc = req.json_object()
    sess = _sess(s, m)

    def write() -> dict[str, Any]:
        out = facts_ui.remove(sess.planner_inputs(), doc.get("ref"), doc.get("by"))
        _wrote_intent(s, m, out["path"])
        return out

    return Response.json(sess.write_intent(write))


def _r(method: str, path: str, handler: Handler, auth: str = "api", max_body: int = MAX_BODY) -> Route:
    pattern = re.sub(r"\{(\w+)\}", lambda mm: _PARAMS[mm.group(1)], path)
    return Route(method, re.compile(pattern + r"\Z"), handler, auth, max_body)


DOCUMENT_BODY = (MAX_DOCUMENT_BYTES * 4) // 3 + 64 * 1024
"""A datasheet travels as base64 inside JSON: a third larger than the file, plus the other fields."""


_PARAMS = {
    "sid": r"(?P<sid>s[1-9][0-9]*)",
    "job": r"(?P<job>[A-Za-z0-9_-]{1,64})",
    "n": r"(?P<n>[0-9]{1,9})",
    "cid": r"(?P<cid>c[1-9][0-9]{0,8})",
    "vid": r"(?P<vid>va-[0-9a-f]{10})",
    "lid": r"(?P<lid>[0-9a-f]{8})",
}
S = "/api/v1/sessions/{sid}"
C = "/api/v1/chats/{cid}"

ROUTES: tuple[Route, ...] = (
    _r("GET", "/api/v1/health", _health),
    _r("GET", "/api/v1/status", _status),
    _r("GET", "/api/v1/bootstrap", _bootstrap),
    _r("POST", "/api/v1/window", _window, "bearer"),
    _r("POST", "/api/v1/launch-link", _launch_link, "window"),
    _r("GET", "/api/v1/logins", _logins, "window"),
    _r("POST", "/api/v1/logins/{lid}/revoke", _revoke_login, "window"),
    _r("POST", "/api/v1/shutdown", _shutdown),
    _r("POST", "/api/v1/daemon-host", _daemon_host, "window"),
    _r("GET", "/api/v1/kicad/instances", _instances),
    _r("GET", "/api/v1/sessions", _list_sessions),
    _r("POST", "/api/v1/sessions", _create_session),
    _r("DELETE", S, _delete_session),
    _r("GET", S + "/state", _state),
    _r("GET", S + "/report", _report_page),
    _r("GET", S + "/report.json", _report_json),
    _r("GET", S + "/board.svg", _board_svg),
    _r("GET", S + "/board-meta", _board_meta),
    _r("GET", S + "/history", _history),
    _r("GET", S + "/log", _log),
    _r("GET", S + "/jobs/{job}", _job),
    _r("GET", "/api/v1/mcp-sessions", _mcp_sessions),
    _r("POST", S + "/jobs/{job}/cancel", _job_cancel, "window"),
    _r("POST", S + "/lint", _lint),
    _r("POST", S + "/select", _select),
    _r("POST", S + "/agents/pause", _pause),
    _r("POST", S + "/agents/resume", _resume, "window"),  # lifts a pause, an escalation and the limits
    _r("POST", S + "/txn/commit", _txn_commit),
    _r("POST", S + "/txn/rollback", _txn_rollback),
    _r("POST", S + "/revert", _revert),
    _r("POST", S + "/lock", _lock),
    _r("GET", S + "/holds", _holds_list),
    _r("POST", S + "/holds/release", _holds_release, "window"),
    _r("POST", S + "/holds/release-all", _holds_release_all, "window"),
    _r("POST", S + "/holds/bulk", _holds_bulk, "window"),
    _r("POST", S + "/overlays/layer", _overlay_layer),
    _r("POST", S + "/overlays/auto", _overlay_auto),
    _r("POST", S + "/overlays/refresh", _overlay_refresh),
    _r("POST", S + "/overlays/clear", _overlay_clear),
    _r("GET", S + "/assembly", _assembly_get),
    _r("POST", S + "/assembly/step", _assembly_step, "window"),
    _r("POST", S + "/assembly/plan", _assembly_plan, "window"),
    _r("POST", S + "/hand/preview", _hand_preview, "window", HAND_BODY),
    _r("POST", S + "/hand/apply", _hand_apply, "window", HAND_BODY),
    _r("POST", S + "/hand/done", _hand_done, "window"),
    _r("POST", S + "/hand/state", _hand_state, "window"),
    _r("POST", S + "/hand/suggest", _hand_suggest, "window"),
    _r("POST", S + "/assembly/review", _assembly_review, "window"),
    _r("GET", S + "/assembly/shapes", _assembly_shapes),
    _r("POST", S + "/assembly/overlays", _assembly_overlays),
    _r("POST", S + "/drc", _drc),
    _r("GET", S + "/flow", _flow),
    _r("POST", S + "/flow/skip", _flow_skip),
    _r("GET", S + "/intent/review", _intent_review),
    _r("POST", S + "/intent/approve", _intent_approve, "window"),
    _r("POST", S + "/intent/fab", _intent_fab, "window"),
    _r("POST", S + "/intent/found-placement", _intent_found_placement, "window"),
    _r("POST", S + "/clear-board", _clear_board, "window"),
    _r("POST", S + "/intent/merge", _intent_merge, "window"),
    _r("GET", S + "/documents", _documents),
    _r("POST", S + "/documents", _documents_add, "window", DOCUMENT_BODY),
    _r("GET", "/api/v1/agent-setup", _agent_setup, "window"),
    _r("POST", "/api/v1/agent-setup/claude", _agent_setup_claude, "window"),
    _r("POST", "/api/v1/agent-setup/skills", _agent_setup_skills, "window"),
    _r("GET", "/api/v1/settings", _settings_get, "window"),
    _r("POST", "/api/v1/settings", _settings_set, "window"),
    _r("POST", S + "/place", _place),
    _r("POST", S + "/place/apply", _place_apply, "window"),
    _r("POST", S + "/preview/discard", _preview_discard, "window"),
    _r("POST", S + "/assembly/step/apply", _assembly_step_apply, "window"),
    _r("POST", S + "/placement-map", _placement_map, "api", HAND_BODY),
    _r("GET", S + "/variants", _variants_get),
    _r("GET", S + "/variants/{vid}/route", _variants_route_get),
    _r("GET", S + "/variants/{vid}/board.svg", _variants_svg),
    _r("POST", S + "/variants/run", _variants_run, "window"),
    _r("POST", S + "/variants/route", _variants_route, "window"),
    _r("POST", S + "/variants/preview", _variants_preview, "window"),
    _r("POST", S + "/variants/pick", _variants_pick, "window"),
    _r("POST", S + "/fix/preview", _fix_preview, "window"),
    _r("POST", S + "/fix/apply", _fix_apply, "window"),
    _r("GET", S + "/intent/allowable", _intent_allowable, "window"),
    _r("POST", S + "/intent/waive", _intent_waive, "window"),
    _r("GET", S + "/corrections", _corrections, "window"),
    _r("POST", S + "/corrections/answer", _correction_answer, "window"),
    _r("POST", S + "/corrections/undo", _correction_undo, "window"),
    _r("POST", S + "/intent/part", _intent_part, "window"),
    _r("POST", S + "/intent/allow", _intent_allow, "window"),
    _r("POST", S + "/checkpoints/{job}", _checkpoint),
    _r("POST", S + "/export", _export),
    _r("POST", S + "/reload", _reload),
    _r("DELETE", S + "/commands/{n}", _cancel_command),
    _r("POST", "/api/v1/ui/visibility", _visibility),
    _r("GET", "/api/v1/chat/presets", _chat_presets),
    _r("POST", "/api/v1/chat/models", _chat_models),
    _r("GET", "/api/v1/chats", _chat_list),
    _r("POST", S + "/chats", _chat_create),
    _r("GET", C, _chat_view),
    _r("DELETE", C, _chat_close),
    _r("POST", C + "/messages", _chat_send),
    _r("POST", C + "/stop", _chat_stop),
    _r("POST", C + "/jobs/{job}/cancel", _chat_job_cancel),
    _r("GET", C + "/sent", _chat_sent),
    _r("POST", C + "/run", _chat_run, "window"),
    _r("GET", C + "/steps.jsonl", _chat_steps, "window"),
    # agent commits that wait for the person
    _r("POST", S + "/agents/approve-commits", _approve_commits, "window"),
    _r("POST", S + "/txn/accept", _txn_accept, "window"),
    _r("POST", S + "/txn/reject", _txn_reject, "window"),
    # what copperlint classified, and a person's corrections of it
    _r("GET", S + "/facts", _facts),
    _r("POST", S + "/intent/fact-override", _fact_override, "window"),
    _r("POST", S + "/intent/fact-override/remove", _fact_override_remove, "window"),
    # review of the intent file: edit, reject, revoke, citations, priorities, approval policy
    _r("POST", S + "/intent/edit-approve", _review_post("edit_approve"), "window"),
    _r("POST", S + "/intent/reject", _review_post("reject"), "window"),
    _r("POST", S + "/intent/unreject", _review_post("unreject"), "window"),
    _r("POST", S + "/intent/revoke", _review_post("revoke"), "window"),
    _r("POST", S + "/intent/cite-check", _review_post("cite_check"), "window"),
    _r("GET", S + "/intent/priorities", _priorities_get, "window"),
    _r("POST", S + "/intent/priorities", _review_post("priorities"), "window"),
    _r("GET", S + "/intent/policy", _policy_get, "window"),
    _r("POST", S + "/intent/policy", _review_post("policy"), "window"),
    # DRC exclusions, attestation and sign-off
    _r("GET", S + "/drc/items", _drc_items, "window"),
    _r("POST", S + "/drc/exclude", _drc_exclude, "window"),
    _r("POST", S + "/drc/unexclude", _drc_unexclude, "window"),
    _r("GET", S + "/signoff", _signoff_page, "window"),
    _r("POST", S + "/signoff", _signoff, "window"),
    _r("POST", S + "/attest", _attest, "window"),
)
