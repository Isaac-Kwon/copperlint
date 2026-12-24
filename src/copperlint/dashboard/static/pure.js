// Pure logic of the live UI: no DOM, no network, no clock. Tested with node (tests/js).
import { t } from "./i18n.js";

export const fmt = (n, d = 3) => (typeof n === "number" && Number.isFinite(n) ? String(Number(n.toFixed(d))) : "-");

export const PAGE_SIZE = 25;
export const REPORT_PAGE = 500;
export const MAX_REPORT_PAGES = 20;
export const LOG_KEEP = 400;

// ---- connection ----------------------------------------------------------------------------------------

const connectionTable = () => ({
  connected: [t("conn.connected", "Connected to KiCad"), "ok"],
  busy: [t("conn.busy", "KiCad busy"), "warn"],
  no_board: [t("conn.no-board", "No board open in KiCad"), "warn"],
  disconnected: [t("conn.disconnected", "KiCad disconnected"), "bad"],
  reconnecting: [t("conn.reconnecting", "Reconnecting to KiCad"), "warn"],
  offline: [t("conn.offline", "Offline copy (no KiCad)"), "idle"],
  report: [t("conn.report", "Saved report (read only)"), "idle"],
  unavailable: [t("conn.unavailable", "KiCad unavailable"), "bad"],
});

/** What the always-visible connection badge shows. `stream` is the state of the event stream. */
export function connectionView(info, stream) {
  if (stream === "signed_out") return { label: t("conn.signed-out", "Signed out"), level: "bad", detail: t("conn.signed-out-detail", "This window's login was ended in Active logins. Start again from KiCad or run copperlint app.") };
  if (stream === "expired") return { label: t("conn.expired", "Login expired"), level: "bad", detail: t("conn.expired-detail", "Start again from KiCad or run copperlint app.") };
  if (stream === "gone") return { label: t("conn.gone", "Daemon stopped"), level: "bad", detail: t("conn.gone-detail", "The copperlint daemon is not running.") };
  const lost = stream === "lost" || stream === "connecting";
  if (!info) return { label: lost ? t("conn.connecting", "Connecting to copperlint") : t("conn.no-session", "No session"), level: lost ? "warn" : "idle", detail: "" };
  const [label, level] = connectionTable()[info.connection] ?? [String(info.connection ?? t("conn.unknown", "unknown")), "warn"];
  const parts = [];
  if (lost) parts.push(t("conn.stream-lost", "event stream lost, reconnecting"));
  if (info.agents?.paused) parts.push(t("conn.agents-paused", "agents paused"));
  if (info.agents?.escalated) parts.push(t("conn.agent-escalated", "agent escalated"));
  if (info.queued_commands) parts.push(t("conn.queued", "{n} queued", { n: info.queued_commands }));
  if (info.base_file_changed) parts.push(t("conn.file-changed", "board file changed on disk"));
  return { label, level: lost && level === "ok" ? "warn" : level, detail: parts.join(", ") };
}

// ---- score ---------------------------------------------------------------------------------------------

/** `exact` is false for a provisional (delta) score from a `state` event. */
export function scoreView(score, exact = true, previous = null) {
  if (!score) return { hard: "-", magnitude: "-", soft: "-", exact, hardClass: "idle", trend: "same" };
  let trend = "same";
  if (previous) {
    const dh = score.hard - previous.hard;
    const ds = score.soft_cost - previous.soft_cost;
    trend = dh < 0 || (dh === 0 && ds < -1e-9) ? "better" : dh > 0 || ds > 1e-9 ? "worse" : "same";
  }
  return {
    hard: String(score.hard),
    magnitude: fmt(score.hard_magnitude_mm, 2),
    soft: fmt(score.soft_cost, 2),
    exact: exact !== false,
    hardClass: score.hard ? "hard" : "ok",
    trend,
  };
}

/** Points for the trend canvas: both series scaled to 0..1 of their own range, x evenly spaced. */
export function trendSeries(points) {
  const n = points.length;
  const norm = (key) => {
    const vals = points.map((p) => Number(p[key]) || 0);
    const lo = Math.min(...vals), hi = Math.max(...vals);
    return vals.map((v) => (hi === lo ? 0.5 : (v - lo) / (hi - lo)));
  };
  if (!n) return { hard: [], soft: [], n: 0 };
  const hard = norm("hard"), soft = norm("soft_cost");
  const xs = (i) => (n === 1 ? 0.5 : i / (n - 1));
  return {
    n,
    hard: hard.map((y, i) => [xs(i), y]),
    soft: soft.map((y, i) => [xs(i), y]),
  };
}

export function trendLabel(points) {
  if (!points.length) return t("trend.none", "No history yet");
  const a = points[0], b = points[points.length - 1];
  return t("trend.label", "{n} points. HARD {hard0} to {hard1}, soft cost {soft0} to {soft1}", { n: points.length, hard0: a.hard, hard1: b.hard, soft0: fmt(a.soft_cost, 2), soft1: fmt(b.soft_cost, 2) });
}

// ---- violations ----------------------------------------------------------------------------------------

export function filterViolations(rows, f) {
  const q = (f.ref || "").trim().toLowerCase();
  const sel = f.selectedRefs && f.selectedRefs.length ? new Set(f.selectedRefs) : null;
  return rows.filter(
    (v) =>
      (!f.tier || v.tier === f.tier) &&
      (!f.rule || v.rule === f.rule) &&
      (!f.prio || v.priority === f.prio) &&
      (!q || (v.refs || []).some((r) => r.toLowerCase().includes(q))) &&
      (!f.onlySelected || (sel !== null && (v.refs || []).some((r) => sel.has(r)))),
  );
}

export const excess = (v) => (typeof v.measured === "number" && typeof v.limit === "number" ? v.measured - v.limit : 0);
export const costOf = (v) => (v.tier === "HARD" ? v.magnitude_mm : v.cost) ?? 0;

export const COLUMNS = [
  { key: "tier", get label() { return t("list.col.tier", "Tier"); }, get: (v) => v.tier },
  { key: "rule", get label() { return t("list.col.rule", "Rule"); }, get: (v) => v.rule },
  { key: "priority", get label() { return t("list.col.prio", "Prio"); }, get: (v) => v.priority || "" },
  { key: "refs", get label() { return t("list.col.refs", "Refs"); }, get: (v) => (v.refs || []).join(", ") },
  { key: "excess", get label() { return t("list.col.excess", "Measured / limit"); }, get: excess, num: true },
  { key: "cost", get label() { return t("list.col.cost", "Cost"); }, get: costOf, num: true },
];

/** Stable sort; `key` "default" keeps report order. dir: 1 ascending, -1 descending. */
export function sortViolations(rows, key, dir) {
  if (key === "default") return rows.slice();
  const col = COLUMNS.find((c) => c.key === key);
  if (!col) return rows.slice();
  return rows
    .map((v, i) => [v, i])
    .sort(([a, i], [b, j]) => {
      const x = col.get(a), y = col.get(b);
      const c = col.num ? x - y : String(x).localeCompare(String(y), "en", { numeric: true });
      return c * dir || i - j;
    })
    .map(([v]) => v);
}

export function pageOf(index, size = PAGE_SIZE) {
  return Math.max(0, Math.floor(index / size));
}

export function distinctRules(rows) {
  return [...new Set(rows.map((v) => v.rule))].sort();
}

/** Rows whose refs touch the KiCad selection (reverse sync highlight). */
export function selectedRowIds(rows, refs) {
  const sel = new Set(refs || []);
  const out = new Set();
  if (!sel.size) return out;
  for (const v of rows) if ((v.refs || []).some((r) => sel.has(r))) out.add(v.id);
  return out;
}

// ---- controls ------------------------------------------------------------------------------------------

const yes = { enabled: true, reason: "" };
const no = (reason) => ({ enabled: false, reason });

/** Which controls are usable, with the reason a disabled one shows. `ctx.selection`: number of selected ids/refs. */
export function controlsState(info, ctx = {}) {
  const none = no(t("ctl.no-session", "No session open"));
  const keys = [
    "select", "pause", "resume", "commit", "rollback", "revert", "lock", "release", "releaseAll", "lint", "drc",
    "overlayToggle", "overlayRefresh", "overlayClear", "overlayLayer", "export", "reload",
  ];
  if (!info) return Object.fromEntries(keys.map((k) => [k, none]));
  const mode = info.mode;
  const conn = info.connection;
  const live = mode === "live";
  const reachable = live && (conn === "connected" || conn === "busy");
  const readOnly = mode === "report";
  const why = (s) => (live ? (conn === "no_board" ? t("ctl.kicad-no-board", "KiCad is showing no board") : t("ctl.kicad-is", "KiCad is {state}", { state: conn })) : s);
  const needsLive = t("ctl.needs-live", "Needs a live KiCad session");
  const readOnlyWhy = t("ctl.read-only", "Read-only report");
  const noHeld = t("ctl.no-held", "No held parts");
  const noTxn = t("ctl.no-txn", "No open transaction");
  const offlineOnly = t("ctl.offline-only", "Offline sessions only");
  const txn = info.txn && info.txn.state === "open" ? info.txn : null;
  const hasSel = (ctx.selection ?? 0) > 0;
  return {
    select: reachable ? yes : no(live ? why("") : needsLive),
    pause: readOnly ? no(readOnlyWhy) : info.agents?.paused ? no(t("ctl.already-paused", "Already paused")) : yes,
    resume: readOnly ? no(readOnlyWhy) : info.agents?.paused || info.agents?.escalated || info.agents?.limits_hit ? yes : no(t("ctl.not-paused", "Agents are not paused")),
    commit: txn ? yes : no(noTxn),
    rollback: txn ? yes : no(noTxn),
    revert: !live ? no(needsLive) : !(info.checkpoints || []).length ? no(t("ctl.no-checkpoints", "No checkpoints yet")) : yes,
    lock: readOnly ? no(readOnlyWhy) : !hasSel ? no(t("ctl.select-parts", "Select parts first")) : yes,
    release: readOnly ? no(readOnlyWhy) : !(info.board?.held > 0) ? no(noHeld) : !hasSel ? no(t("ctl.select-held", "Select the held parts first")) : yes,
    releaseAll: readOnly ? no(readOnlyWhy) : !(info.board?.held > 0) ? no(noHeld) : yes,
    lint: readOnly ? no(readOnlyWhy) : yes,
    drc: readOnly ? no(readOnlyWhy) : info.drc?.state === "running" ? no(t("ctl.drc-running", "DRC is running")) : yes,
    overlayToggle: reachable ? yes : no(live ? why("") : needsLive),
    overlayRefresh: reachable ? yes : no(live ? why("") : needsLive),
    overlayClear: reachable ? yes : no(live ? why("") : needsLive),
    overlayLayer: live ? yes : no(needsLive),
    export: mode === "offline" ? yes : no(offlineOnly),
    reload: mode === "offline" ? yes : no(offlineOnly),
  };
}

// ---- events --------------------------------------------------------------------------------------------

export const EVENT_TYPES = [
  "hello", "connection", "state", "report", "selection", "user_changes", "revert_detected", "txn", "step",
  "busy", "agents", "overlays", "job", "command", "checkpoint_request", "file_changed", "copper_changed", "flow", "resync",
  "bye", "chat", "assembly", "login", "login_revoked",
];

export function newModel() {
  return {
    instanceId: null,
    infos: {}, // sid -> SessionInfo
    active: null,
    exact: true,
    prevScore: null,
    selection: { ids: [], refs: [], origin: null },
    queued: {}, // command n -> label
    jobs: {},
    checkpoints: [], // pending checkpoint requests
    log: [],
    busy: null,
    stream: "connecting",
  };
}

const clip = (s, n = 160) => (typeof s === "string" && s.length > n ? `${s.slice(0, n - 1)}...` : s);

/** One line of the action log from an SSE event (null when it needs none) or a /log entry. */
export function logLine(type, d) {
  const line = eventLine(type, d);
  return line && d.note ? `${line} ${t("pending.log-note", "(note: {note})", { note: clip(d.note, 200) })}` : line;
}

function eventLine(type, d) {
  const who = d.actor ? `${d.actor} ` : "";
  switch (type) {
    case "step":
      return who + t("log.step", "step: {message}{moved}", { message: clip(d.message) || t("log.no-message", "(no message)"), moved: d.moved_refs?.length ? ` [${d.moved_refs.join(", ")}]` : "" });
    case "txn":
      return t("log.txn", "transaction {id} {state}{owner}{hard}", { id: d.id ?? "", state: d.state, owner: d.owner ? ` (${d.owner})` : "", hard: d.hard_before != null ? t("log.txn-hard", ", HARD {before} to {after}", { before: d.hard_before, after: d.hard_after ?? "?" }) : "" });
    case "user_changes":
      return t("log.user-moved", "you moved {refs}{held}", { refs: (d.moved_refs || []).join(", ") || t("log.parts", "parts"), held: d.newly_held_refs?.length ? t("log.now-held", "; now held: {refs}", { refs: d.newly_held_refs.join(", ") }) : "" });
    case "revert_detected":
      return t("log.undo", "undo detected: board equals checkpoint {checkpoint}{label}", { checkpoint: d.checkpoint, label: d.label ? ` (${clip(d.label, 60)})` : "" });
    case "command":
      return t("log.command", "queued command {n} {status}{error}", { n: d.n, status: d.status, error: d.error ? `: ${clip(d.error)}` : "" });
    case "agents":
      if (d.limit) return t("limits.log-hit", "{actor} reached the limit {which} ({value})", { actor: d.limit.actor, which: d.limit.which, value: d.limit.value });
      if (d.approve_commits !== undefined) return d.approve_commits ? t("pending.log-on", "you approve agent commits now") : t("pending.log-off", "agent commits no longer wait for you");
      return d.paused ? t("log.agents-paused", "agents paused") : d.escalated ? t("log.agent-escalated", "agent escalated{reason}", { reason: d.reason ? `: ${clip(d.reason)}` : "" }) : t("log.agents-resumed", "agents resumed");
    case "job":
      return t("log.job", "job {job} ({kind}) {status}", { job: d.job, kind: d.kind, status: d.status });
    case "checkpoint_request":
      return t("log.asks", "{actor} asks for a decision: {message}", { actor: d.actor || t("log.agent", "agent"), message: clip(d.message) });
    case "file_changed":
      return t("log.file-changed", "{kind} file changed on disk", { kind: d.path_kind });
    case "copper_changed": {
      const c = d.counts || {};
      return t("log.copper", "you edited copper or the outline ({tracks} tracks, {vias} vias, {zones} zones); linting again", { tracks: c.tracks ?? 0, vias: c.vias ?? 0, zones: c.zones ?? 0 });
    }
    case "overlays":
      return t("log.overlays", "overlays on {layer}: {count}{stale}", { layer: d.layer ?? t("log.no-layer", "no layer"), count: d.count, stale: d.stale ? ` ${t("log.stale", "(stale)")}` : "" });
    case "connection":
      return t("log.connection", "KiCad {state}{detail}", { state: d.state, detail: d.detail ? `: ${clip(d.detail)}` : "" });
    case "resync":
      return t("log.resync", "event history was too old; reloaded");
    case "login":
      return t("log.login", "window login {id} started ({origin})", { id: d.id, origin: loginOrigin(d.origin) });
    case "login_revoked":
      return t("log.login-ended", "window login {id} ended{reason}", { id: d.login, reason: d.reason ? ` (${clip(d.reason, 80)})` : "" });
    default:
      return null;
  }
}

/** A /log entry (session log JSONL record) as a line. */
export function logEntryLine(e) {
  const rest = Object.entries(e)
    .filter(([k, v]) => !["seq", "t", "event"].includes(k) && (typeof v === "string" || typeof v === "number" || typeof v === "boolean"))
    .map(([k, v]) => `${k}=${clip(String(v), 60)}`);
  return `${e.event}${rest.length ? ` ${rest.join(" ")}` : ""}`;
}

/**
 * Fold one SSE event into the model. Returns the effects the caller must run:
 * "state" (refetch SessionInfo), "report" (refetch violations), "history", "board" (reload the pictures),
 * "all" (refetch everything), "close" (daemon says bye), "toast:<text>".
 */
export function reduce(model, type, d, now = "") {
  const effects = [];
  const sid = d.session;
  const info = sid ? model.infos[sid] : undefined;
  const mine = sid === model.active;
  const line = logLine(type, d);
  if (line && (mine || !sid)) {
    model.log.push({ t: d.t || now, text: line, type });
    if (model.log.length > LOG_KEEP) model.log.splice(0, model.log.length - LOG_KEEP);
  }
  switch (type) {
    case "hello":
      if (model.instanceId && model.instanceId !== d.instance_id) effects.push("all");
      model.instanceId = d.instance_id;
      break;
    case "connection":
      if (info) {
        info.connection = d.state;
        if (d.schematic_open !== undefined) info.kicad = { ...info.kicad, schematic_open: d.schematic_open };
      }
      break;
    case "state":
      if (info) {
        model.prevScore = info.score;
        info.score = d.score;
        info.state_hash = d.state_hash;
        info.placement_hash = d.placement_hash ?? info.placement_hash;
      }
      if (mine) {
        model.exact = d.exact !== false;
        effects.push("history", "board");
      }
      effects.push("state");
      break;
    case "report":
      if (mine) effects.push("report", "board");
      break;
    case "selection":
      if (mine) model.selection = { ids: d.ids || [], refs: d.refs || [], origin: d.origin ?? null };
      break;
    case "user_changes":
      if (mine) effects.push("state", "report", "history");
      break;
    case "revert_detected":
      if (mine) effects.push("state", `toast:${t("toast.undo", "KiCad undo detected: the board matches an earlier checkpoint.")}`);
      break;
    case "txn":
      if (info) {
        info.txn = d.state === "open" || d.state === "pending" ? { id: d.id, owner: d.owner, steps: info.txn?.steps ?? 0, state: d.state } : null;
      }
      effects.push("state");
      if (d.state === "pending") effects.push(`toast:${t("pending.toast-waiting", "An agent commit waits for your decision.")}`);
      else if (d.state === "rolled_back" && d.reason === "person_rejected") effects.push(`toast:${t("pending.toast-rejected", "Commit rejected; the changes were undone.")}`);
      else if (d.state === "rolled_back") effects.push(`toast:${t("toast.rolled-back", "Transaction rolled back (HARD count rose).")}`);
      break;
    case "step":
      if (info?.txn) info.txn.steps = (info.txn.steps ?? 0) + 1;
      if (mine) effects.push("state");
      break;
    case "busy":
      if (mine) model.busy = d.busy ? d.operation || "busy" : null;
      break;
    case "agents":
      if (info) {
        info.agents = { ...info.agents, paused: !!d.paused, escalated: !!d.escalated };
        if (d.approve_commits !== undefined) info.agents.approve_commits = d.approve_commits;
        if (d.limit) info.agents.limits_hit = { ...info.agents.limits_hit, [d.limit.actor]: { which: d.limit.which, value: d.limit.value } };
        else if (!d.paused && !d.escalated && d.approve_commits === undefined) delete info.agents.limits_hit;
      }
      if (d.limit || d.approve_commits !== undefined) effects.push("state");
      break;
    case "overlays":
      if (info) info.overlays = { ...info.overlays, layer: d.layer, count: d.count, stale: !!d.stale, ...(Array.isArray(d.layers) ? { layers: d.layers } : {}), ...("suggested" in d ? { suggested: d.suggested } : {}), ...("auto" in d ? { auto: !!d.auto } : {}) };
      break;
    case "job":
      model.jobs[d.job] = { kind: d.kind, status: d.status };
      if (d.kind === "drc" && d.status === "done" && mine) effects.push("state", "report", "flow");
      if (d.kind === "place" && mine && d.status !== "running") effects.push("state", "report", "board", "history", "flow");
      if (d.kind === "assembly" && mine) effects.push("assembly");
      if (d.kind === "place" && mine && d.status === "failed") effects.push(`toast:${t("toast.placer-failed", "The placer failed; open the Flow tab or the log for the reason")}`);
      break;
    case "flow":
      if (mine) effects.push("flow");
      break;
    case "assembly":
      // a change of holds or locks alone says nothing about the run
      if (info && !d.holds) info.assembly = { plan_hash: d.plan_hash ?? null, current: d.current ?? null, counts: d.counts || {}, needs_person: !!d.needs_person };
      if (mine) effects.push("assembly");
      break;
    case "command": {
      const label = model.queued[d.n];
      delete model.queued[d.n];
      effects.push(`toast:${t("toast.command", "{label} {status}{error}", { label: label || t("toast.command-n", "Command {n}", { n: d.n }), status: d.status, error: d.error ? `: ${clip(d.error)}` : "" })}`, "state");
      break;
    }
    case "checkpoint_request":
      if (mine || !sid) model.checkpoints.push({ job: d.job, kind: d.kind, message: d.message, actor: d.actor });
      break;
    case "file_changed":
      if (info) info.base_file_changed = true;
      break;
    case "resync":
      effects.push("all");
      break;
    case "bye":
      effects.push("close");
      break;
    default:
      break;
  }
  return effects;
}

// ---- board picture -------------------------------------------------------------------------------------

/**
 * Board millimetres of a point on the picture. `px, py` are pixels from the picture's top-left, `width` its
 * displayed width: the board fills the picture's top part scaled to the full width, x mirrored for the
 * bottom view (render.svg).
 */
export function pictureToBoard(meta, px, py, width) {
  const [vx, vy, vw] = meta.frame.view_box;
  const [ox, oy] = originOf(meta);
  const k = vw / width;
  let x = vx + px * k;
  if (meta.frame.mirror) x = 2 * vx + vw - x;
  return [x + ox, vy + py * k + oy];
}

/**
 * The picture is drawn in the board-local frame (KiCad coordinates minus `frame.origin_mm`, render.svg), while
 * footprint boxes, finding locations and overlay shapes are KiCad board coordinates: every mapping goes through here.
 */
function originOf(meta) {
  const o = meta.frame.origin_mm;
  return Array.isArray(o) && o.length === 2 ? o : [0, 0];
}

/** Footprints under a picture point, smallest box first (a part sitting inside a bigger one wins). */
export function hitTest(meta, px, py, width) {
  const [x, y] = pictureToBoard(meta, px, py, width);
  return meta.footprints
    .filter((f) => x >= f.bbox_mm[0] && x <= f.bbox_mm[2] && y >= f.bbox_mm[1] && y <= f.bbox_mm[3])
    .sort((a, b) => area(a.bbox_mm) - area(b.bbox_mm) || a.ref.localeCompare(b.ref));
}

const area = (b) => (b[2] - b[0]) * (b[3] - b[1]);

/** Pixel box {left, top, width, height} of a footprint box on the picture. */
export function boxOnPicture(meta, bbox, width) {
  const [vx, vy, vw] = meta.frame.view_box;
  const [ox, oy] = originOf(meta);
  const k = width / vw;
  const b = [bbox[0] - ox, bbox[1] - oy, bbox[2] - ox, bbox[3] - oy];
  const x0 = meta.frame.mirror ? 2 * vx + vw - b[2] : b[0];
  const x1 = meta.frame.mirror ? 2 * vx + vw - b[0] : b[2];
  return { left: (x0 - vx) * k, top: (b[1] - vy) * k, width: (x1 - x0) * k, height: (b[3] - b[1]) * k };
}

// ---- board view: zoom, pan, parts, findings, conditions -------------------------------------------------
// The picture sits in a "stage" of `size.w * view.z` pixels moved by (view.tx, view.ty) inside the viewport
// `vp = {w, h}`. Every box, point and hit below is computed from that one transform, so nothing drifts.

export const ZOOM_MIN = 1;
export const ZOOM_MAX = 16;
export const DRAG_SLOP_PX = 4;

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

/** The board at zoom 1: contained in the viewport (with `pad` pixels around), the aspect of the view box. */
export function fitSize(meta, vp, pad = 8) {
  const [, , vw, vh] = meta.frame.view_box;
  if (!(vw > 0) || !(vh > 0) || !(vp.w > 0) || !(vp.h > 0)) return { w: 0, h: 0 };
  const w = Math.max(1, Math.min(vp.w - 2 * pad, ((vp.h - 2 * pad) * vw) / vh));
  return { w, h: (w * vh) / vw };
}

/** Zoom 1, centred. */
export function fitView(size, vp) {
  return { z: 1, tx: (vp.w - size.w) / 2, ty: (vp.h - size.h) / 2 };
}

/** Keep the picture on screen: a picture smaller than the viewport is centred, a larger one never leaves a gap. */
export function clampView(view, size, vp) {
  const z = clamp(view.z, ZOOM_MIN, ZOOM_MAX);
  const w = size.w * z;
  const h = size.h * z;
  const axis = (t, stage, port) => (stage <= port ? (port - stage) / 2 : clamp(t, port - stage, 0));
  return { z, tx: axis(view.tx, w, vp.w), ty: axis(view.ty, h, vp.h) };
}

/** Zoom by `factor` keeping the board point under the viewport point (px, py) where it is. */
export function zoomAt(view, factor, px, py, size, vp) {
  const z = clamp(view.z * factor, ZOOM_MIN, ZOOM_MAX);
  const k = z / view.z;
  return clampView({ z, tx: px - (px - view.tx) * k, ty: py - (py - view.ty) * k }, size, vp);
}

export function panBy(view, dx, dy, size, vp) {
  return clampView({ ...view, tx: view.tx + dx, ty: view.ty + dy }, size, vp);
}

/** Footprints under a viewport point, smallest first (hitTest on the stage). */
export function viewHit(meta, view, size, px, py) {
  return hitTest(meta, px - view.tx, py - view.ty, size.w * view.z);
}

/** Stage pixel of a board point in mm (the transform of `boxOnPicture`). */
export function pointOnPicture(meta, pt, width) {
  const [vx, vy, vw] = meta.frame.view_box;
  const [ox, oy] = originOf(meta);
  const k = width / vw;
  const x = pt[0] - ox;
  return [((meta.frame.mirror ? 2 * vx + vw - x : x) - vx) * k, (pt[1] - oy - vy) * k];
}

/** Footprints whose box meets the viewport grown by `margin` pixels, each with its stage box. */
export function visibleParts(meta, view, size, vp, margin = 0) {
  const width = size.w * view.z;
  const out = [];
  for (const f of meta.footprints) {
    const b = boxOnPicture(meta, f.bbox_mm, width);
    const l = b.left + view.tx;
    const t = b.top + view.ty;
    if (l > vp.w + margin || t > vp.h + margin || l + b.width < -margin || t + b.height < -margin) continue;
    out.push({ fp: f, box: b });
  }
  return out;
}

/**
 * The view that shows `bboxes` (mm boxes): unchanged when they are already on screen, centred when they fit,
 * zoom 1 when they cannot fit at this zoom. Never zooms by itself otherwise.
 */
export function panToBoxes(meta, view, size, vp, bboxes, inset = 16) {
  if (!bboxes.length) return view;
  const width = size.w * view.z;
  let x0 = Infinity;
  let y0 = Infinity;
  let x1 = -Infinity;
  let y1 = -Infinity;
  for (const bb of bboxes) {
    const b = boxOnPicture(meta, bb, width);
    x0 = Math.min(x0, b.left);
    y0 = Math.min(y0, b.top);
    x1 = Math.max(x1, b.left + b.width);
    y1 = Math.max(y1, b.top + b.height);
  }
  const l = x0 + view.tx;
  const t = y0 + view.ty;
  const r = x1 + view.tx;
  const bt = y1 + view.ty;
  if (l >= 0 && t >= 0 && r <= vp.w && bt <= vp.h) return view;
  if (x1 - x0 > vp.w - 2 * inset || y1 - y0 > vp.h - 2 * inset) return fitView(size, vp);
  return clampView({ ...view, tx: vp.w / 2 - (x0 + x1) / 2, ty: vp.h / 2 - (y0 + y1) / 2 }, size, vp);
}

const TIER_RANK = { HARD: 3, SOFT: 2, MANUAL: 1 };

/** Worst tier of two tier names (unknown tiers rank lowest). */
export function worseTier(a, b) {
  return (TIER_RANK[b] || 0) > (TIER_RANK[a] || 0) ? b : a;
}

/** ref -> {tier (worst), hard, soft, other, rules (distinct, first-seen order), ids} over the findings. */
export function findingsByRef(rows) {
  const out = new Map();
  for (const v of rows || []) {
    for (const ref of new Set(v.refs || [])) {
      let e = out.get(ref);
      if (!e) {
        e = { tier: v.tier, hard: 0, soft: 0, other: 0, rules: [], ids: [] };
        out.set(ref, e);
      }
      e.tier = worseTier(e.tier, v.tier);
      if (v.tier === "HARD") e.hard += 1;
      else if (v.tier === "SOFT") e.soft += 1;
      else e.other += 1;
      if (!e.rules.includes(v.rule)) e.rules.push(v.rule);
      e.ids.push(v.id);
    }
  }
  return out;
}

/** The kind of part from its reference prefix (what a person reads on a board): ic, cap, res, ind, diode ... */
export function partKind(ref) {
  const p = (/^[A-Za-z]+/.exec(String(ref)) || [""])[0].toUpperCase();
  if (p === "FB" || p === "L") return "ind";
  if (p === "C") return "cap";
  if (p === "R" || p === "RN" || p === "RV" || p === "RT") return "res";
  if (p === "D" || p === "LED" || p === "ZD") return "diode";
  if (p === "Q" || p === "T") return "transistor";
  if (p === "Y" || p === "XTAL" || p === "X") return "xtal";
  if (p === "J" || p === "P" || p === "CN" || p === "K" || p === "H" || p === "JP") return "conn";
  if (p === "U" || p === "IC") return "ic";
  return "other";
}

/**
 * The text of a part's label at its pixel box, or null when nothing readable fits. The reference goes first;
 * the value follows (cut with an ellipsis) only when the box is tall enough for a second line.
 */
export function labelPlan(box, ref, value, minFs = 7, maxFs = 14) {
  if (!ref) return null;
  const fs = Math.min(maxFs, box.width / (ref.length * 0.62), box.height * 0.8);
  if (!(fs >= minFs)) return null;
  const out = { ref, value: null, fs, vfs: fs * 0.85 };
  if (value && box.height >= fs * 2.3) {
    const room = Math.floor(box.width / (out.vfs * 0.6));
    if (room >= 3) out.value = value.length <= room ? value : `${value.slice(0, room - 1)}\u2026`;
  }
  return out;
}

/** What a tooltip says about a part: the meta's fields and the findings on it (rules: the first `maxRules`). */
export function partInfo(fp, entry, maxRules = 3) {
  return {
    ref: fp.ref,
    kind: partKind(fp.ref),
    value: fp.value || "",
    pkg: fp.pkg && fp.pkg !== "unknown" ? fp.pkg : "",
    side: fp.side || "",
    locked: !!fp.locked,
    hard: entry?.hard || 0,
    soft: entry?.soft || 0,
    other: entry?.other || 0,
    rules: entry ? entry.rules.slice(0, maxRules) : [],
    moreRules: entry ? Math.max(0, entry.rules.length - maxRules) : 0,
  };
}

const spanGap = (a0, a1, b0, b1) => {
  if (a1 < b0) return [a1, b0];
  if (b1 < a0) return [b1, a0];
  const m = (Math.max(a0, b0) + Math.min(a1, b1)) / 2;
  return [m, m];
};

/**
 * What the rule measured, as geometry in mm drawn from the finding's own numbers (the report holds no per-rule
 * shapes): a `gap` line between the two parts' nearest box edges, an `overlap` box where boxes intersect, a `ring`
 * of the limit around the location of a one-part finding, a `point` at the location, or `parts` (only the
 * parts and the numbers). `measured`, `limit` and `need` are for the label.
 */
export function conditionOf(v, meta) {
  if (!v) return null;
  const by = new Map((meta?.footprints || []).map((f) => [f.ref, f.bbox_mm]));
  const boxes = (v.refs || []).map((r) => by.get(r)).filter(Boolean);
  const num = (x) => (typeof x === "number" && Number.isFinite(x) ? x : null);
  const base = {
    tier: v.tier, rule: v.rule, refs: v.refs || [], unit: v.unit || "", measured: num(v.measured), limit: num(v.limit),
    need: v.tier === "HARD" ? num(v.magnitude_mm) : null, at: Array.isArray(v.at_mm) ? v.at_mm : null,
  };
  if (v.unit === "mm" && boxes.length >= 2) {
    const [a, b] = boxes;
    const [gx0, gx1] = spanGap(a[0], a[2], b[0], b[2]);
    const [gy0, gy1] = spanGap(a[1], a[3], b[1], b[3]);
    if (gx0 === gx1 && gy0 === gy1 && a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3]) {
      return { ...base, kind: "overlap", box: [Math.max(a[0], b[0]), Math.max(a[1], b[1]), Math.min(a[2], b[2]), Math.min(a[3], b[3])] };
    }
    return { ...base, kind: "gap", from: [gx0, gy0], to: [gx1, gy1] };
  }
  if (base.at && v.unit === "mm" && (v.refs || []).length <= 1 && base.limit !== null && base.limit > 0) {
    return { ...base, kind: "ring", radius: base.limit };
  }
  if (base.at) return { ...base, kind: "point" };
  return { ...base, kind: "parts" };
}

// ---- misc ----------------------------------------------------------------------------------------------

export function errorText(err) {
  if (!err) return t("common.request-failed", "Request failed");
  if (err.code === "transaction_open") return `${t("error.transaction-open", "A transaction is open on this board: commit or roll it back first.")} (${err.code})`;
  const base = err.message || err.code || t("common.request-failed", "Request failed");
  return err.code && !base.includes(err.code) ? `${base} (${err.code})` : base;
}

export function resultText(kind, res) {
  if (res?.queued) return t("result.queued", "Queued behind a busy KiCad (command {command})", { command: res.command });
  switch (kind) {
    case "accept":
    case "commit":
    case "rollback":
    case "revert": {
      if (res?.rollback) return t("result.hard-rose", "HARD count rose ({before} to {after}): rolled back", { before: res.hard_before, after: res.hard_after });
      if (res?.committed === false) return t("result.nothing-to-commit", "Nothing to commit");
      const delta = res?.hard_before != null ? ` (HARD ${res.hard_before} to ${res.hard_after})` : "";
      if (kind === "commit" || kind === "accept") return t("result.committed", "Committed{delta}", { delta });
      return kind === "rollback" ? t("result.rolled-back", "Rolled back{delta}", { delta }) : t("result.reverted", "Reverted{delta}", { delta });
    }
    case "select":
      if (!res?.selected?.length) return t("result.select-none", "Nothing matched in KiCad");
      return res.zoomed ? t("result.selected-zoomed", "Selected {n} in KiCad and zoomed", { n: res.selected.length }) : t("result.selected", "Selected {n} in KiCad", { n: res.selected.length });
    case "lock":
      return t("result.locked", "Locked");
    case "overlays":
      return res?.note || t("common.done", "Done");
    case "release":
      return t("result.released", "Released {n} hold(s)", { n: res?.released?.length ?? res?.released ?? 0 });
    case "releaseAll":
      return t("result.released-all", "Released all holds ({n} part(s))", { n: res?.released?.length ?? 0 });
    case "bulk":
      return res?.decision === "hold" ? t("result.holding", "Holding {n} part(s)", { n: res.count }) : t("result.movable", "{n} part(s) left movable", { n: res?.count ?? 0 });
    case "cancelJob":
      return res?.status === "cancelled" ? t("result.cancelled", "Cancelled {job}; nothing was applied", { job: res.job }) : t("result.job-status", "{job} is {status}", { job: res?.job ?? t("result.the-job", "The job"), status: res?.status ?? t("result.not-running", "not running") });
    case "place":
      return res?.job ? t("result.placer-started", "Placer started ({job}); the result arrives as one undoable step", { job: res.job }) : t("common.done", "Done");
    case "skip":
      return t("result.flow-updated", "Flow updated");
    case "asmStep":
      return asmStepText(res);
    case "asmPlan":
      return res?.written === false ? (res?.diff ? t("result.plan-checked", "Checked: nothing was written") : t("result.plan-unchanged", "Nothing changed")) : t("result.plan-saved", "Plan saved");
    case "asmReview":
      return reviewOf(res?.review).state === "reviewed" ? t("result.reviewed", "Marked as reviewed") : t("result.review-skipped", "Review skipped");
    case "asmOverlays":
      return res?.note || (res?.created !== undefined ? t("result.drew", "Drew {n} assembly shape(s) in KiCad", { n: res.created }) : t("result.cleared", "Cleared {n} assembly shape(s)", { n: res?.deleted ?? 0 }));
    case "stop":
      return t("result.stopping", "copperlint is stopping. Start it again with the copperlint button in KiCad.");
    default:
      return t("common.done", "Done");
  }
}

/** The card for a bulk change in KiCad that waits for the person; null when none is pending. */
export function bulkBanner(info) {
  const pb = info?.pending_bulk_change;
  if (!pb) return null;
  const refs = Array.isArray(pb.refs) ? pb.refs : [];
  const count = pb.count ?? refs.length;
  const when = pb.at ? ` (${String(pb.at).slice(11, 19) || pb.at})` : "";
  return {
    count,
    text: count === 1
      ? t("bulk.text-one", "1 part changed in KiCad at once{when}: Update PCB from Schematic, or a move of many parts. copperlint will not move them until you decide. Hold them so they stay where they are, or leave them movable?", { when })
      : t("bulk.text-many", "{count} parts changed in KiCad at once{when}: Update PCB from Schematic, or a move of many parts. copperlint will not move them until you decide. Hold them so they stay where they are, or leave them movable?", { count, when }),
    refs: refs.slice(0, 20),
    more: Math.max(0, refs.length - 20),
  };
}

export function sessionFromSearch(search) {
  const m = /[?&]session=(s[1-9][0-9]*)(?:&|$)/.exec(search || "");
  return m ? m[1] : null;
}

export function sessionLabel(info) {
  const b = info.board || {};
  return `${info.session} ${b.name || t("session.board", "board")} (${info.mode})`;
}

// ---- window logins ---------------------------------------------------------------------------------------

/** How a login's one-time link reached its browser, in words. */
export function loginOrigin(origin) {
  if (origin === "daemon-opened") return t("logins.origin.daemon", "opened by copperlint");
  if (origin === "window-link") return t("logins.origin.link", "link for another browser");
  if (origin === "console") return t("logins.origin.console", "link from the daemon console");
  return String(origin ?? t("logins.origin.unknown", "unknown"));
}

/** Hours and minutes of an ISO time in the browser's time zone ("14:02"), or "-". */
export function loginTime(iso) {
  const d = new Date(iso);
  if (!iso || Number.isNaN(d.getTime())) return "-";
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

/** The non-blocking notice for a login another browser just made; null for this window's own login. */
export function loginNotice(d, me) {
  if (!d || !d.id || d.id === me) return null;
  return { id: d.id, text: t("logins.notice", "New window login {id}, {time} ({origin}). If you did not open it, sign it out.", { id: d.id, time: loginTime(d.started), origin: loginOrigin(d.origin) }) };
}

/** Rows of the Active logins list, newest first; `me` is this window's login id. */
export function loginRows(list, me) {
  return [...(list || [])]
    .sort((a, b) => String(b.started).localeCompare(String(a.started)) || String(a.id).localeCompare(String(b.id)))
    .map((l) => ({
      id: l.id,
      mine: l.id === me,
      cells: [
        l.id === me ? t("logins.this-window", "{id} (this window)", { id: l.id }) : l.id,
        loginOrigin(l.origin),
        `${loginTime(l.started)}${l.session ? `, ${l.session}` : ""}`,
        loginTime(l.last_seen),
        String(l.actions ?? 0),
      ],
    }));
}

/** Fields of an MCP accounting record for the table: [label, value]. */
export function accountingRow(a) {
  const sum = (o) => Object.values(o || {}).reduce((x, y) => x + y, 0);
  return [
    a.mcp_session,
    String(a.calls ?? 0),
    String(sum(a.chars_in)),
    String(sum(a.chars_out)),
    String(a.steps ?? 0),
    `${a.commits ?? 0}/${a.rollbacks ?? 0}`,
    `${fmt(a.wall_time_s, 0)} s`,
  ];
}

export function overlayLayerOptions(info) {
  const given = info?.overlays?.layers;
  if (Array.isArray(given) && given.length) return given;
  return Array.from({ length: 9 }, (_, i) => `User.${i + 1}`);
}

// ---- flow: schematic to placed board ---------------------------------------------------------------------

const flowStatus = () => ({
  done: [t("common.done", "Done"), "ok"],
  todo: [t("flow.status.todo", "To do"), "warn"],
  optional: [t("flow.status.optional", "Optional"), "idle"],
  waiting: [t("flow.status.waiting", "Waiting"), "idle"],
  skipped: [t("flow.status.skipped", "Skipped"), "idle"],
});
const flowOp = (op) => (op === "place" ? t("flow.op.placer", "placer") : op === "drc" ? t("flow.op.drc", "drc") : op);

/** What copying an action puts on the clipboard: the command, or how to start the prompt or tool. */
export function flowCopyText(a) {
  if (a.command) return a.command;
  if (a.prompt) return `/mcp__copperlint__${a.prompt}`;
  if (a.tool) return a.tool;
  return "";
}

/**
 * The chat setup fields that only some chats have: `job_cap_s` for every role but ask (10 to 600), `think`
 * (false = off, true = on) for Ollama only, the assembler's options (`min_confidence` applies when a decision
 * model answers the steps); absent when left at the default.
 */
export function chatExtras({ role, provider, jobCap, think, showDefault, maxSteps, minConfidence }) {
  const out = {};
  if (role !== "ask") {
    const n = Math.round(Number(jobCap));
    if (Number.isFinite(n) && n > 0) out.job_cap_s = Math.min(600, Math.max(10, n));
  }
  if (provider === "ollama" && (think === "off" || think === "on")) out.think = think === "on";
  if (role === "assembler") {
    out.show_default = showDefault !== false;
    out.answer_mode = "choice"; // the "tools" mode is not offered in the window
    const k = Math.round(Number(maxSteps));
    if (maxSteps !== "" && maxSteps !== null && maxSteps !== undefined && Number.isFinite(k) && k > 0) out.max_steps = Math.min(1000, Math.max(1, k));
    const c = Number(minConfidence);
    // also for a chat model: the assemble stage may have a decision model (setting chat.stage_models)
    if (minConfidence !== "" && minConfidence != null && Number.isFinite(c) && c > 0) out.min_confidence = Math.min(1, c);
  }
  return out;
}

/**
 * Whether a service may be the model of a flow stage: a service limited to some roles (a decision model, only
 * the assembler) fits only the stages of those roles.
 */
export function presetFitsStage(preset, stage) {
  if (!preset?.roles) return true;
  return preset.roles.includes("assembler") && stage === "assemble";
}

/** The names of the flow stages, for the "Model per stage" table. */
export function stageNames() {
  return {
    parts: t("chat.stage-name.parts", "Parts from the schematic"),
    outline: t("chat.stage-name.outline", "Board outline"),
    fab: t("chat.stage-name.fab", "Fab profile"),
    datasheets: t("chat.stage-name.datasheets", "Datasheets of the key parts"),
    plan: t("chat.stage-name.plan", "Plan (design intent)"),
    approve: t("chat.stage-name.approve", "Approve the plan"),
    assemble: t("chat.stage-name.assemble", "Assemble large boards in steps"),
    place: t("chat.stage-name.place", "First placement"),
    refine: t("chat.stage-name.refine", "Clear the HARD findings"),
    edges: t("chat.stage-name.edges", "Edge connectors"),
    check: t("chat.stage-name.check", "DRC check"),
    signoff: t("chat.stage-name.signoff", "Sign-off"),
  };
}

/**
 * The rows of the "Model per stage" table from the saved setting `chat.stage_models`: one per flow stage,
 * `preset` "" when the stage uses the chat's own model. A saved entry takes the service whose provider and
 * endpoint match, else the first service of its provider.
 */
export function stageModelRows(table, stages, presets) {
  const names = stageNames();
  return (stages || []).map((stage) => {
    const e = table?.[stage];
    if (!e || !e.provider || !e.model) return { stage, name: names[stage] || stage, preset: "", endpoint: "", model: "", numCtx: "" };
    const ep = e.endpoint || "";
    const p = (presets || []).find((x) => x.provider === e.provider && (x.endpoint || "") === ep)
      || (presets || []).find((x) => x.provider === e.provider);
    return { stage, name: names[stage] || stage, preset: p ? p.id : "", endpoint: ep, model: e.model, numCtx: e.num_ctx ? String(e.num_ctx) : "" };
  });
}

/**
 * The setting `chat.stage_models` from the table rows: a row without a service or a model is left out.
 * The service's key variable goes along (the daemon shares the chat's typed key only with a stage on the
 * chat's own service and endpoint); num_ctx only for Ollama.
 */
export function stageModelTable(rows, presets) {
  const out = {};
  for (const r of rows || []) {
    const p = (presets || []).find((x) => x.id === r.preset);
    const model = (r.model || "").trim();
    if (!p || !model) continue;
    const e = { provider: p.provider, model };
    const ep = (r.endpoint || "").trim();
    if (ep) e.endpoint = ep;
    if (p.provider === "ollama") {
      const n = Math.round(Number(r.numCtx));
      if (r.numCtx !== "" && Number.isFinite(n) && n > 0) e.num_ctx = Math.min(1048576, Math.max(2048, n));
    }
    if (p.key_env) e.api_key_env = p.key_env;
    out[r.stage] = e;
  }
  return out;
}

const chatRoleLabels = () => ({
  placer: t("chat.role.placer", "Placer: fix the lint report in undoable steps"),
  planner: t("chat.role.planner", "Planner: propose cited design intent"),
  flow: t("chat.role.flow", "Flow: schematic to placed board"),
  ask: t("chat.role.ask", "Ask only: no board changes"),
  assembler: t("chat.role.assembler", "Assembler: answer the assembly steps one by one"),
});
const roleName = (role) => ({
  placer: t("chat.role-name.placer", "placer"),
  planner: t("chat.role-name.planner", "planner"),
  flow: t("chat.role-name.flow", "flow"),
  ask: t("chat.role-name.ask", "ask"),
  assembler: t("chat.role-name.assembler", "assembler"),
})[role] ?? role;

/** The role select's options from the daemon's role list (`[]`/missing: the five the window knows). */
export function chatRoleOptions(roles) {
  const labels = chatRoleLabels();
  const list = Array.isArray(roles) && roles.length ? roles.filter((r) => typeof r === "string") : Object.keys(labels);
  return list.map((value) => ({ value, label: labels[value] ?? value }));
}

const RUN_STOPPED = ["waiting_person", "paused", "stopped"];

/**
 * The run buttons of an assembler chat (`info` is the chat summary): only what the run's state allows. Continue
 * and the two "decide" buttons need the chat idle and a run that stopped (or waits for a person); Resume also
 * after a block. The policy switch shows while the model answers, "Back to model" while the policy does.
 */
export function chatRunButtons(info) {
  const run = info?.run;
  if (info?.role !== "assembler" || !run) return [];
  const idle = info.status === "idle";
  const out = [];
  // `person`: the run waits for you, so the window first sends copperlint's pick for that step as your own answer
  // (the window-only step route), then tells the run to go on; the chat itself never answers for a person
  const atPerson = run.state === "waiting_person";
  if (idle && (RUN_STOPPED.includes(run.state) || run.state === "blocked")) out.push({ action: "resume", label: t("chat.run.resume", "Resume"), title: t("chat.run.resume-title", "Read the step again and go on") });
  if (idle && atPerson) out.push({ action: "decide", person: true, label: t("chat.run.decide", "Let copperlint decide this step"), title: t("chat.run.decide-title", "Copperlint's pick for this step, sent as your answer") });
  if (idle && RUN_STOPPED.includes(run.state)) {
    out.push({ action: "decide_rest", person: atPerson, label: t("chat.run.decide-rest", "Let copperlint decide the rest"), title: atPerson ? t("chat.run.decide-rest-person", "Copperlint's pick for this step as your answer, then the default policy answers the steps after it") : t("chat.run.decide-rest-title", "The default policy answers every remaining step") });
  }
  if (run.state !== "done") out.push(run.policy_mode ? { action: "model", label: t("chat.run.back", "Back to model"), title: t("chat.run.back-title", "The model answers the steps again") } : { action: "policy", label: t("chat.run.policy", "Switch to policy"), title: t("chat.run.policy-title", "The default policy answers the next steps instead of the model") });
  return out;
}

const answeredBy = (by) => ({
  model: t("chat.by.model", "answered by the model"),
  policy: t("chat.by.policy", "answered by copperlint's policy"),
  "policy:invalid": t("chat.by.policy-invalid", "answered by copperlint's policy (the model's answer was not valid)"),
  person: t("chat.by.person", "answered by you"),
})[by];

/**
 * A `step` chat item (role "step") as a view: kind `step` (a decided step) or `needs_person` (waiting for you).
 * The menu marks the choice and the default; HARD before and after when the step changed the board.
 */
export function chatStepView(m) {
  const cl = m.cluster || {};
  // next to the person's answer buttons a planner-written label is data: clipped, and quoted
  const label = m.kind === "needs_person" && cl.label ? `"${clipLabel(cl.label)}"` : cl.label;
  const where = cl.label && cl.label !== cl.id ? `${label} (${cl.id})` : cl.id || label || "";
  // `n` is the chat's message number; the step number is `step_n` (left out when the item has none)
  const prog = Number.isFinite(m.step_n) ? (Number.isFinite(m.of) ? t("chat.step-of", "Step {n} of {of}", { n: m.step_n, of: m.of }) : t("chat.step-n", "Step {n}", { n: m.step_n })) : t("chat.step", "Step");
  const menu = (m.menu || []).map((x) => ({ i: x.i, text: plainOption(x.text), chosen: m.kind === "step" && x.i === m.choice, isDefault: x.i === m.default }));
  const out = {
    kind: m.kind, title: `${prog}${m.phase ? `, ${m.phase}` : ""}${where ? `: ${where}` : ""}`, stepId: m.step_id ?? "", menu,
    by: "", byText: "", reply: "", result: "", hard: "", local: "", invalid: 0, text: m.text || "",
  };
  if (m.kind === "needs_person") return out;
  out.by = m.by ?? "";
  out.byText = answeredBy(m.by) ?? (m.by ? t("chat.by.other", "answered by {name}", { name: m.by }) : "");
  if (m.requested_by === "person" && out.byText) out.byText += `, ${t("chat.requested-by-person", "requested by the person")}`;
  out.reply = typeof m.reply === "string" ? m.reply : "";
  out.result = m.result ? String(m.result).replace(/_/g, " ") : "";
  if (Number.isFinite(m.hard_before) && Number.isFinite(m.hard_after)) out.hard = `HARD ${m.hard_before} -> ${m.hard_after}`;
  if (m.local && typeof m.local === "object") out.local = t("chat.local", "local HARD {hard}, soft {soft}", { hard: m.local.hard ?? "?", soft: fmt(m.local.soft ?? 0, 2) });
  out.invalid = m.invalid ?? 0;
  return out;
}

const LABEL_MAX = 60;

/** A planner-written cluster label as data: one line, no double quotes (it is shown quoted), at most 60 characters. */
export function clipLabel(text) {
  const t = String(text ?? "").split(/\s+/).filter(Boolean).join(" ").replaceAll('"', "'");
  return t.length <= LABEL_MAX ? t : `${t.slice(0, LABEL_MAX - 1).trimEnd()}…`;
}

/** A menu option's text without the "(default)" marker the model's menu may carry (the view marks the default itself). */
function plainOption(text) {
  return String(text ?? "").replace(/ \(default\)$/, "");
}

const PERSON_ANSWERS = ["accept", "choose", "retry", "split", "skip"];

/**
 * Your answers on a `needs_person` chat item: one button per option of its menu, copperlint's pick marked.
 * Each `body` goes to the window-only step route (`POST .../assembly/step`, the window's login only) with the
 * card's step id, plan hash and card id, so a card that changed meanwhile (the board, the plan, a step answered)
 * is refused; the chat never carries your answer.
 */
export function personAnswers(m) {
  if (m?.kind !== "needs_person" || typeof m.step_id !== "string" || !m.step_id) return [];
  const out = [];
  for (const x of m.menu || []) {
    if (!x || !PERSON_ANSWERS.includes(x.answer) || !Number.isInteger(x.i)) continue;
    const body = { answer: x.answer, step_id: m.step_id };
    if (x.answer === "choose") {
      if (!Number.isInteger(x.index)) continue;
      body.index = x.index;
    }
    if (typeof m.plan_hash === "string" && m.plan_hash) body.expected_plan_hash = m.plan_hash;
    if (typeof m.card_id === "string" && m.card_id) body.expected_card = m.card_id;
    const isDefault = x.i === m.default;
    out.push({ i: x.i, label: `${plainOption(x.text)}${isDefault ? ` ${t("chat.pick-suffix", "(copperlint's pick)")}` : ""}`, isDefault, body });
  }
  return out;
}

/**
 * Whether the answer buttons on the `needs_person` chat item `m` are live: only on the latest such item
 * (`latest`), while the run waits for you at that very step. Older cards stay in the history with their buttons
 * disabled, so a click can only answer the card the run waits at.
 */
export function personAnswersLive(m, latest, info) {
  if (!m || !latest || m.kind !== "needs_person") return false;
  const same = Number.isInteger(m.n) && Number.isInteger(latest.n) ? m.n === latest.n : m === latest;
  const run = info?.run;
  return same && info?.status === "idle" && run?.state === "waiting_person" && typeof m.step_id === "string" && m.step_id === run.current_step;
}

/** The body of copperlint's pick on a `needs_person` chat item (sent as your answer), or null. */
export function personDefault(m) {
  return personAnswers(m).find((b) => b.isDefault)?.body ?? null;
}

const STALE_ANSWER = ["stale_step", "stale_plan", "stale_state"];

/** The toast for a refused answer from a chat card: a card that is out of date says how to get the current one. */
export function personAnswerError(err) {
  const text = errorText(err);
  if (!STALE_ANSWER.includes(err?.code)) return { text, stale: false };
  return { text: `${text} ${t("chat.stale-card", "The chat shows the current card.")}`, stale: true };
}

/** The extra line a notice of an assembler run carries (`kind` plan_changed ...), or "". */
export function chatNoticeExtra(m) {
  if (m.kind === "plan_changed") {
    const bit = (h) => (typeof h === "string" ? h.replace(/^sha256:/, "").slice(0, 8) : "?");
    return t("chat.plan-changed", "plan {before} -> {after}{by}{tool}", { before: bit(m.plan_hash_before), after: bit(m.plan_hash_after), by: m.by ? t("chat.plan-by", ", by {name}", { name: m.by }) : "", tool: m.tool ? ` (${m.tool})` : "" });
  }
  return "";
}

/** The line already drawn for the job a closing notice (`kind: "job_end"`) is about, else null: draw it new. */
export function chatJobTarget(item, lines) {
  return item?.kind === "job_end" && item.job && Object.hasOwn(lines, item.job) ? lines[item.job] : null;
}

/** The text of the flow alert; empty when the flow has nothing to say. */
export function flowNextText(flow) {
  const v = flowView(flow);
  return v && typeof v.next === "string" ? v.next.trim() : "";
}

// ---- start fresh: "ignore the current placement" -----------------------------------------------------------------

/**
 * The "Start fresh" block of the Flow tab. `flow.found_placement` is only ever `ignore` (absent means keep).
 * The switch moves nothing: it makes the placer, the assembly and the planners treat the positions found on
 * the board as carrying no intent.
 */
export function freshView(flow) {
  const on = flow?.found_placement === "ignore";
  return {
    on,
    title: t("fresh.title", "Start fresh"),
    state: on ? t("fresh.state-on", "Ignoring the current placement") : t("fresh.state-off", "Using the current placement"),
    hint: on
      ? t("fresh.hint-on", "The positions found on the board carry no intent: the placer starts from scratch and the assembly stages every part that is not locked or held anew. Nothing moved by itself.")
      : t("fresh.hint-off", "A partly placed board is taken as intent. To form the concept anew, ignore the current placement: nothing moves, but the placer, the assembly and the planners stop trusting the positions."),
    action: on ? t("fresh.turn-off", "Use the current placement again") : t("fresh.turn-on", "Ignore the current placement..."),
    clear: t("clear.button", "Clear the board..."),
    clearHint: t("clear.hint", "Takes every part that is not locked off the board into a grid beside it, in one undo step. HARD findings rise until the parts are placed again."),
  };
}

/** The held parts of `GET holds` as checkbox rows (by reference), plus the parts of an undecided bulk change. */
export function heldChoices(doc) {
  const rows = (Array.isArray(doc?.parts) ? doc.parts : []).filter((p) => p && typeof p.id === "string").map((p) => ({ id: p.id, ref: String(p.ref ?? p.id) }));
  return { rows, pending: Number(doc?.pending) > 0 ? Number(doc.pending) : 0 };
}

/** The holds to give up when the person picked `picked` (a Set of ids); only listed parts, in list order. */
export function heldRelease(rows, picked) {
  return rows.filter((r) => picked.has(r.id)).map((r) => r.id);
}

/** What the confirm button of the held-parts question says. */
export function heldConfirmText(released, total) {
  if (total === 0) return t("fresh.confirm", "Ignore the current placement");
  if (released === 0) return t("fresh.confirm-keep", "Ignore the placement, keep all holds");
  return t("fresh.confirm-release", "Ignore the placement, release {n} of {total}", { n: released, total });
}

/** What the confirm button of "Clear the board" says about the holds. */
export function clearConfirmText(released, total) {
  if (total === 0) return t("clear.confirm", "Clear the board");
  if (released === 0) return t("clear.confirm-keep", "Clear the board, keep all holds");
  return t("clear.confirm-release", "Clear the board, release {n} of {total}", { n: released, total });
}

/** The toast after "Clear the board" (`POST clear-board` result): how many parts moved and that the HARD rise is expected. */
export function clearToast(res) {
  const n = Array.isArray(res?.moved) ? res.moved.length : 0;
  if (n === 0) return t("clear.toast-none", "Nothing to move: every part is locked or held.");
  return t("clear.toast", "Moved {n} parts off the board. HARD findings are expected to rise until they are placed again.", { n });
}

/**
 * The Flow tab from a `copperlint/flow@0` document. `name` is the person's name for skips; `running` the
 * session's running jobs ({place, drc}). Buttons of the window are `buttons`; everything done elsewhere
 * (KiCad, a terminal, a coding agent) is `steps`.
 */
export function flowView(flow, { name = "", running = {} } = {}) {
  if (!flow || !Array.isArray(flow.stages)) return null;
  const titles = Object.fromEntries(flow.stages.map((s) => [s.id, s.title]));
  const who = name.trim();
  const cur = flow.stages.find((s) => s.id === flow.current);
  return {
    current: flow.current ?? null,
    next: cur ? t("flow.next", "Next: {title}. {summary}", { title: cur.title, summary: cur.summary }) : flow.next,
    stages: flow.stages.map((st, i) => {
      const [label, level] = flowStatus()[st.status] ?? [String(st.status), "idle"];
      const sk = st.skipped;
      const actions = st.actions || [];
      return {
        id: st.id,
        n: i + 1,
        title: st.title,
        status: st.status,
        label,
        level,
        summary: st.summary,
        current: st.id === flow.current,
        needs: st.needs?.length ? t("flow.waits-for", "Waits for: {stages}", { stages: st.needs.map((n) => titles[n] ?? n).join(", ") }) : "",
        skippedText: sk ? t("flow.skipped-by", "Skipped by {by} on {date}{note}", { by: sk.by, date: String(sk.at).slice(0, 10), note: sk.note ? `: ${sk.note}` : "" }) : "",
        skip: st.skippable && st.status !== "done" && st.status !== "skipped"
          ? { enabled: !!who, reason: who ? "" : t("flow.skip-need-name", "Enter your name above first: a skip records who skipped") }
          : null,
        unskip: st.status === "skipped" && !!sk,
        buttons: actions.filter((a) => a.kind === "ui").map((a) => {
          const busy = running[a.op === "place" ? "place" : a.op] ? t("flow.op-running", "the {op} is running", { op: flowOp(a.op) }) : "";
          const blocked = st.status === "waiting" ? t("flow.earlier-first", "an earlier stage comes first") : "";
          return { op: a.op, args: a.args || {}, label: a.label, enabled: !busy && !blocked, reason: busy || blocked };
        }),
        steps: actions.filter((a) => a.kind !== "ui").map((a) => ({
          kind: a.kind,
          label: a.label,
          text: a.text || "",
          copy: flowCopyText(a),
        })),
      };
    }),
  };
}

// ---- AI chat ---------------------------------------------------------------------------------------------------

// Roles the daemon can start today; the quick-action mapping keeps the others for when they exist.
const CHAT_ROLES_AVAILABLE = ["placer", "planner", "flow", "ask", "assembler"];
const Q_WRITES_ROLES = ["placer", "flow"];
const QUICK = {
  missing: { get label() { return t("chat.quick.missing", "What is missing"); }, text: "What does this board still need before placement? Do not change anything.", writes: false, roles: null },
  datasheets: { get label() { return t("chat.quick.datasheets", "Which datasheets"); }, text: "Which parts need a datasheet for layout limits, and which are stored? Do not change anything.", writes: false, roles: null },
  plan: { get label() { return t("chat.quick.plan", "Plan this board"); }, text: "Propose cited design intent for the key parts, one section at a time.", writes: true, roles: ["planner", "flow"] },
  approve: { get label() { return t("chat.quick.approve", "What needs my approval"); }, text: "List the proposed intent entries I still need to approve, most important first. Do not change anything.", writes: false, roles: null },
  assemble: { get label() { return t("chat.quick.assemble", "Assemble"); }, text: "Assemble the board from the plan, step by step.", writes: true, roles: ["assembler"] },
  assemble10: { get label() { return t("chat.quick.assemble10", "Assemble 10 steps"); }, text: "Assemble 10 steps from the plan, then stop.", writes: true, roles: ["assembler"] },
  asmPlan: { get label() { return t("chat.quick.asmplan", "Make an assembly plan"); }, text: "Make an assembly plan: start from the proposal, nest functional blocks, order by criticality, add regions; say what you changed and why. Do not mark the review skipped unless I say so.", writes: true, roles: ["planner"] },
  asmAuto: { get label() { return t("chat.quick.asmauto", "Assemble with the default policy"); }, text: "Run the assembly with the default policy (assembly_step auto), wait for it, then tell me what was skipped and why.", writes: true, roles: Q_WRITES_ROLES },
  place: { get label() { return t("chat.quick.place", "Place the board"); }, text: "Run the placer and let copperlint choose the mode, wait for it, then tell me the score and which parts are still off the board.", writes: true, roles: Q_WRITES_ROLES },
  fixHard: { get label() { return t("chat.quick.fixhard", "Fix HARD"); }, text: "Fix the HARD findings first, one small step at a time. Tell me the score before and after.", writes: true, roles: null },
  polish: { get label() { return t("chat.quick.polish", "Place, then polish"); }, text: "Run the placer and let copperlint choose the mode, wait for it, then fix what the lint report still shows.", writes: true, roles: Q_WRITES_ROLES },
  edges: { get label() { return t("chat.quick.edges", "Edge connectors"); }, text: "Which edge connectors are not on their edge yet, and what would fix them? Do not change anything.", writes: false, roles: null },
  drc: { get label() { return t("chat.quick.drc", "Run DRC"); }, text: "Run the KiCad DRC, wait for it, and summarise the errors that need me.", writes: false, roles: Q_WRITES_ROLES },
  worst: { get label() { return t("chat.quick.worst", "Worst finding"); }, text: "Which finding matters most on this board right now, and why? Do not change anything yet.", writes: false, roles: null },
  where: { get label() { return t("chat.quick.where", "Where are we"); }, text: "Where does this board stand in the flow, and what is the next step for me?", writes: false, roles: null },
};
const QUICK_BY_STAGE = {
  parts: ["missing"], outline: ["missing"], fab: ["datasheets"], datasheets: ["datasheets"], plan: ["plan"], approve: ["approve"],
  assemble: ["assemble", "assemble10", "asmPlan", "asmAuto"], place: ["place"], refine: ["fixHard", "polish"], edges: ["edges"], check: ["drc"],
};

/**
 * Chat quick-action buttons for the flow's current stage (`flow.current`), then "Where are we". `role` is the
 * open chat's role (null before one starts); a button for another role is "Start a <role> chat" and only opens
 * the setup (`start`). The role `ask` and a report session get no writing button. A stage the window does not
 * know (the flow has not reported it yet) falls back to the general buttons.
 */
export function chatQuick(flow, role = null, { report = false } = {}) {
  const known = QUICK_BY_STAGE[flow?.current ?? ""];
  const ids = [...(known ?? ["worst", "fixHard"]).slice(0, 4), "where"];
  const out = [];
  for (const id of ids) {
    const q = QUICK[id];
    if (q.writes && (report || role === "ask")) continue;
    const start = role !== null && q.roles !== null && !q.roles.includes(role) ? q.roles[0] : null;
    if (start && !CHAT_ROLES_AVAILABLE.includes(start)) continue; // the role does not exist yet: no button
    const startRole = roleName(start ?? "");
    const startLabel = /^[aeiou]/.test(start ?? "") ? t("chat.quick.start-an", "Start an {role} chat", { role: startRole }) : t("chat.quick.start-a", "Start a {role} chat", { role: startRole });
    out.push({ id, label: start ? startLabel : q.label, title: start ? t("chat.quick.needs", "{label}: needs a {role} chat", { label: q.label, role: startRole }) : q.text, text: q.text, writes: q.writes, start });
  }
  return out;
}

/** A running job as one line: `{text, cancel}`; Cancel for a placer or an assembly job (the daemon stops nothing else). */
export function jobLine(job) {
  if (!job || (job.status !== "running" && job.status !== "queued")) return null;
  const p = job.progress || {};
  const what = job.kind === "place" ? t("job.placer", "Placer") : job.kind === "drc" ? t("job.drc", "KiCad DRC") : job.kind === "assembly" ? t("job.assembly", "Assembly") : job.kind;
  const bits = [];
  if (p.stage) bits.push(p.stages ? t("job.stage-of", "{stage} ({n} of {total})", { stage: p.stage, n: (p.stage_index ?? 0) + 1, total: p.stages }) : p.stage);
  if (p.candidates_max) bits.push(t("job.candidates", "{used} of {max} candidates", { used: p.candidates_used ?? 0, max: p.candidates_max }));
  if (job.kind === "assembly") {
    if (Number.isFinite(p.steps)) bits.push(p.steps === 1 ? t("job.steps-one", "1 step done") : t("job.steps-many", "{n} steps done", { n: p.steps }));
    if (Number.isFinite(p.n) && Number.isFinite(p.of) && p.of > 0) bits.push(t("job.step-of", "step {n} of {of}", { n: p.n, of: p.of }));
  }
  if (Number.isFinite(p.elapsed_s)) bits.push(`${Math.round(p.elapsed_s)} s`);
  let frac = p.candidates_max ? Math.min(1, (p.candidates_used ?? 0) / p.candidates_max) : null;
  if (frac === null && job.kind === "assembly" && Number.isFinite(p.n) && p.of > 0) frac = Math.min(1, p.n / p.of);
  return { id: job.job, text: t("job.line", "{what} {job} {status}{bits}", { what, job: job.job, status: job.status, bits: bits.length ? `: ${bits.join(", ")}` : "" }), fraction: frac, cancel: job.kind === "place" || job.kind === "assembly" };
}

/** The lines to draw for the running job ids, in id order; a job without a view yet counts as a placer job. */
export function jobLines(ids, views) {
  const out = [];
  for (const id of [...ids].sort()) {
    const v = jobLine(views[id] ?? { job: id, kind: "place", status: "running" });
    if (v) out.push(v);
  }
  return out;
}

/** The low-movable alert: most parts held or locked, so the placer has little to move. */
export function lowMovable(info) {
  const b = info?.board;
  if (!b || info.pending_bulk_change || !(b.footprints > 0) || info.mode === "report") return null;
  if (b.movable * 100 >= b.footprints * 10) return null;
  return {
    held: b.held ?? 0,
    text: t("alert.low-movable", "Only {movable} of {total} parts can move: {held} held, {locked} locked in KiCad. Holds keep parts you moved by hand.", { movable: b.movable, total: b.footprints, held: b.held ?? 0, locked: b.locked ?? 0 }),
  };
}

/** Is the endpoint on this machine (loopback)? */
export function isLocalEndpoint(url) {
  return endpointKind(url) === "local";
}

/**
 * How board data would travel to an endpoint, as far as the page can tell: `local`, `tailnet` (a Tailscale
 * address or *.ts.net name), `name` (a one-word host: the daemon checks whether it is a MagicDNS name),
 * `https`, `http` (plain, to another machine) or `bad`. The daemon decides; this only words the hint.
 */
export function endpointKind(url) {
  let u;
  try {
    u = new URL(url);
  } catch {
    return "bad";
  }
  if (u.protocol !== "http:" && u.protocol !== "https:") return "bad";
  const h = u.hostname.toLowerCase().replace(/\.$/, "");
  if (h === "127.0.0.1" || h === "localhost" || h === "[::1]" || h === "::1") return "local";
  const v4 = h.match(/^(\d+)\.(\d+)\.\d+\.\d+$/);
  if (h.endsWith(".ts.net") || (v4 && Number(v4[1]) === 100 && Number(v4[2]) >= 64 && Number(v4[2]) <= 127) || h.startsWith("[fd7a:115c:a1e0:")) return "tailnet";
  if (u.protocol === "https:") return "https";
  return h.includes(".") || h.startsWith("[") ? "http" : "name";
}

function scoreText(s) {
  return s ? `HARD ${s.hard ?? "?"}${s.hard_magnitude_mm ? ` (${fmt(s.hard_magnitude_mm)} mm)` : ""}, SOFT ${fmt(s.soft_cost ?? 0)}` : "";
}

/** Short argument text of a chat tool call: the parts and actions it names. */
export function chatArgsText(args) {
  if (!args || typeof args !== "object") return "";
  if (Array.isArray(args.actions)) {
    const parts = args.actions.slice(0, 3).map((a) => `${a?.tool ?? "?"}${a?.args?.ref ? ` ${a.args.ref}` : ""}`);
    return parts.join("; ") + (args.actions.length > 3 ? `; +${args.actions.length - 3}` : "");
  }
  const keys = Object.keys(args);
  if (!keys.length) return "";
  const s = keys.map((k) => `${k}=${typeof args[k] === "object" ? JSON.stringify(args[k]) : args[k]}`).join(" ");
  return s.length > 80 ? `${s.slice(0, 79)}...` : s;
}

/** One line for a tool result in the chat: the error, the score change, or what came back. */
export function chatResultText(text, error) {
  let out;
  try {
    out = JSON.parse(text);
  } catch {
    return error ? t("chat.result.failed", "failed") : t("chat.result.done", "done");
  }
  if (!out || typeof out !== "object") return t("chat.result.done", "done");
  if (out.error) return `${out.error.code}: ${out.error.message}`;
  if (out.dropped) return t("chat.result.dropped", "(older result dropped to fit the context)");
  const before = out.score_before;
  const after = out.score_after;
  if (before && after) {
    const tag = out.applied === false ? ` ${t("chat.result.not-applied", "(not applied)")}` : out.committed === false ? ` ${t("chat.result.rolled-back", "(rolled back)")}` : "";
    return `${scoreText(before)} -> ${scoreText(after)}${out.would_raise_hard ? `, ${t("chat.result.would-raise", "would raise HARD")}` : ""}${tag}`;
  }
  if (out.summary && typeof out.summary === "object" && "hard" in out.summary) {
    return t("chat.result.findings", "{score}; {n} findings shown", { score: scoreText(out.summary), n: (out.violations || []).length });
  }
  if (out.score) return scoreText(out.score);
  if (out.job) return t("chat.result.job", "job {job}{status}", { job: out.job, status: out.status ? ` ${out.status}` : "" });
  if (out.current !== undefined) return t("chat.result.flow", "flow: {stage}", { stage: out.current ?? t("chat.result.done", "done") });
  return t("chat.result.done", "done");
}

// ---- assembly tab -------------------------------------------------------------------------------------------

const ASM_STATUS = { todo: "todo", staged: "staged", placed: "placed", skipped: "skipped" };
export const SLACK_MAX_MM = 50;
export const ASM_AUTO_MAX = 1000;
export const ASM_REVIEW_KEY = "copperlint-asm-review-dismissed";

/** `1.0 mm`: one decimal, the way slack is shown. */
export const slackText = (v) => `${Number(v).toFixed(1)} mm`;

/**
 * The cluster tree from the plan pages (`GET .../assembly?kind=plan`, first page first) and the summary: nested
 * as the plan, children in `order` then plan order. A row's own slack is `null` for the plan default.
 */
export function asmTree(pages, summary) {
  const list = (Array.isArray(pages) ? pages : [pages]).filter(Boolean);
  const head = list[0] || {};
  const def = Number(head.params?.slack_mm ?? summary?.params?.slack_mm ?? 1.0);
  const nodes = new Map();
  list.flatMap((p) => p.clusters || []).forEach((r, seq) => {
    const own = r.slack_mm ?? null;
    const local = r.local && typeof r.local === "object" ? { hard: r.local.hard ?? 0, soft: r.local.soft ?? 0 } : null;
    nodes.set(r.id, {
      id: r.id, parent: r.parent ?? null, depth: 0, seq, order: r.order ?? 0, children: [],
      status: ASM_STATUS[r.status] ?? "todo", label: r.label || r.seed_ref || r.id, kind: r.kind ?? "", domain: r.domain ?? "", region: r.region ?? "",
      own: r.own ?? 0, total: r.total ?? r.own ?? 0, attempts: r.attempts ?? 0,
      slackMm: own, slackDefault: own === null, defaultMm: def, slackShown: own === null ? def : own,
      slackText: own === null ? t("asm.slack-default", "default {mm}", { mm: slackText(def) }) : slackText(own),
      ask: !!r.ask_person,
      local, localText: local ? t("asm.local", "HARD {hard}, soft {soft}", { hard: local.hard, soft: fmt(local.soft, 2) }) : "",
    });
  });
  const roots = [];
  for (const n of nodes.values()) {
    const parent = n.parent !== null ? nodes.get(n.parent) : undefined;
    (parent ? parent.children : roots).push(n);
  }
  const byPlan = (a, b) => a.order - b.order || a.seq - b.seq;
  const walk = (list2, depth) => {
    list2.sort(byPlan);
    for (const n of list2) {
      n.depth = depth;
      walk(n.children, depth + 1);
    }
  };
  walk(roots, 0);
  return roots;
}

/** The tree as rows in display order (depth first); the children of an id in `collapsed` are left out. */
export function asmRows(roots, collapsed = new Set()) {
  const out = [];
  const walk = (list) => {
    for (const n of list) {
      out.push(n);
      if (!collapsed.has(n.id)) walk(n.children);
    }
  };
  walk(roots);
  return out;
}

export function asmProgressText(summary) {
  if (!summary) return "";
  const c = summary.counts || {};
  const bits = [
    t("asm.progress.todo", "todo {n}", { n: c.todo ?? 0 }),
    t("asm.progress.staged", "staged {n}", { n: c.staged ?? 0 }),
    t("asm.progress.placed", "placed {n}", { n: c.placed ?? 0 }),
    t("asm.progress.skipped", "skipped {n}", { n: c.skipped ?? 0 }),
    t("asm.progress.loose", "loose {n}", { n: summary.loose ?? 0 }),
  ];
  const cu = summary.copper_held;
  const copper = cu?.parts ? t("asm.progress.copper", "; {n} part(s) stay where their tracks hold them", { n: cu.parts }) : "";
  const next = summary.blocked === "copper" ? t("asm.progress.stopped", "; stopped: nothing left to move") : summary.current ? t("asm.progress.next", "; next step {step}", { step: summary.current }) : t("asm.progress.none", "; no step left");
  return `${bits.join(", ")}${next}${copper}`;
}

const phaseTitles = () => ({ stage: t("asm.phase.stage", "Stage the cluster beside the board"), floor: t("asm.phase.floor", "Place the staged cluster on the board"), fill: t("asm.phase.fill", "Place the loose parts") });
const blockedTexts = () => ({
  no_plan: t("asm.blocked.no-plan", "There is no plan yet. Make one from the proposal first."),
  no_outline: t("asm.blocked.no-outline", "The board has no outline, so there is nowhere to stage clusters."),
  held: t("asm.blocked.held", "Most parts are held or locked, so there is little to move. Release holds first."),
  copper: t("asm.blocked.copper", "Tracks hold every part copperlint could move, so the run stopped."),
});
const BUTTON_ANSWERS = ["accept", "choose", "retry", "split", "skip", "merge_into"];
const buttonLabels = () => ({
  accept: t("asm.btn.accept", "Accept"), choose: t("asm.btn.choose", "Place at the chosen candidate"), retry: t("asm.btn.retry", "Retry"),
  split: t("asm.btn.split", "Split"), skip: t("asm.btn.skip", "Skip"), merge_into: t("asm.btn.merge", "Merge into..."),
});

const signed = (v) => (v > 0 ? `+${fmt(v, 2)}` : fmt(v, 2));

/**
 * The current step card as a view: buttons only for `card.answers`; "Place" needs a chosen candidate, "Merge
 * into" a target. `chosen` is the picked candidate index, `into` the picked cluster id.
 */
export function asmCardView(card, { chosen = null, into = "" } = {}) {
  if (!card) return null;
  const v = { status: card.status ?? "", stepId: card.step_id ?? null, needsPerson: !!card.needs_person, buttons: [], candidates: [], text: "", auto: null, timeCapped: !!card.time_capped };
  if (card.status === "preparing") {
    v.text = card.job ? t("asm.preparing-job", "Preparing the next step (job {job})...", { job: card.job }) : t("asm.preparing", "Preparing the next step...");
    return v;
  }
  if (card.status === "blocked") {
    v.text = blockedTexts()[card.blocked] ?? t("asm.blocked.other", "The next step is blocked: {reason}.", { reason: card.blocked ?? t("asm.blocked.unknown", "unknown reason") });
    if (card.blocked === "copper" && card.note) v.text += ` ${card.note}.`;
    return v;
  }
  if (card.status === "done") {
    v.text = t("asm.all-done", "Every step is done.");
    return v;
  }
  v.phase = card.phase ?? "";
  v.title = phaseTitles()[card.phase] ?? card.phase ?? "";
  v.progress = Number.isFinite(card.n) && Number.isFinite(card.of) ? t("asm.step-of", "step {n} of {of}", { n: card.n, of: card.of }) : "";
  v.attempt = card.attempt ?? 1;
  v.note = card.note || "";
  const cl = card.cluster;
  v.cluster = cl ? {
    id: cl.id, label: cl.label || cl.id, kind: cl.kind ?? "", domain: cl.domain ?? "", parts: cl.parts ?? 0,
    members: (cl.members || []).map((m) => ({ ref: m[0], value: m[1] ?? "", pkg: m[2] ?? "" })), more: cl.more ?? 0,
    extNets: cl.ext_nets || [], slackText: Number.isFinite(cl.slack_mm) ? slackText(cl.slack_mm) : "",
  } : null;
  const loc = card.local;
  v.local = loc ? { hard: loc.hard ?? 0, soft: loc.soft ?? 0, byRule: Object.entries(loc.by_rule || {}).map(([rule, n]) => ({ rule, n })) } : null;
  v.held = card.held_members || [];
  v.copper = card.copper_held || [];
  v.candidates = (card.candidates || []).map((c) => ({
    i: c.i, at: `${fmt(c.at_mm?.[0], 2)}, ${fmt(c.at_mm?.[1], 2)}`, rot: t("asm.deg", "{deg} deg", { deg: fmt(c.rot_deg, 1) }),
    dHard: signed(c.d?.hard ?? 0), dSoft: signed(c.d?.soft ?? 0), newHard: c.new_hard ?? 0, outOfSlack: c.out_of_slack ?? 0, near: c.near || "-",
    chosen: chosen === c.i, isDefault: card.default_index === c.i,
  }));
  const picked = v.candidates.some((c) => c.i === chosen);
  // every answer names the card it was given on (step id, plan hash, card id): a card that changed meanwhile (the
  // board, the plan, a step answered) is refused
  const bound = (body) => {
    const out = { ...body };
    if (typeof card.plan_hash === "string" && card.plan_hash) out.expected_plan_hash = card.plan_hash;
    if (typeof card.card_id === "string" && card.card_id) out.expected_card = card.card_id;
    return out;
  };
  const labels = buttonLabels();
  for (const answer of card.answers || []) {
    if (!BUTTON_ANSWERS.includes(answer)) continue;
    const b = { answer, label: labels[answer], isDefault: card.default === answer, enabled: true, reason: "", body: bound({ answer, step_id: card.step_id }) };
    if (answer === "choose") {
      b.enabled = picked;
      b.reason = picked ? "" : t("asm.pick-candidate", "Pick a candidate first");
      if (picked) b.body.index = chosen;
    }
    if (answer === "merge_into") {
      b.enabled = !!into;
      b.reason = into ? "" : t("asm.pick-cluster", "Pick the cluster to merge into");
      if (into) b.body.into = into;
    }
    v.buttons.push(b);
  }
  // a step kept for a person is never decided by copperlint's own run (it stops there); the person may take
  // copperlint's pick as their own answer instead
  v.auto = v.needsPerson ? null : { min: 1, max: ASM_AUTO_MAX, def: 10 };
  v.personPick = v.needsPerson ? personPick(card, bound) : null;
  const stoppedOn = stepCluster(card.step_id);
  v.needsPersonText = v.needsPerson
    ? (stoppedOn
      ? (v.personPick
        ? t("asm.person.cluster-pick", "Copperlint stopped on {cluster}: it failed there too often, or a region has no room for its parts. Decide this step yourself, or take copperlint's pick as your answer.", { cluster: stoppedOn })
        : t("asm.person.cluster", "Copperlint stopped on {cluster}: it failed there too often, or a region has no room for its parts. Decide this step yourself.", { cluster: stoppedOn }))
      : (v.personPick
        ? t("asm.person.step-pick", "Copperlint stopped on this step: it failed there too often, or a region has no room for its parts. Decide this step yourself, or take copperlint's pick as your answer.")
        : t("asm.person.step", "Copperlint stopped on this step: it failed there too often, or a region has no room for its parts. Decide this step yourself.")))
    : "";
  return v;
}

/** The "take copperlint's pick" button of a step kept for a person: the card's default as the person's answer, or null. */
function personPick(card, bound) {
  const answer = card.default;
  if (!BUTTON_ANSWERS.includes(answer) || answer === "merge_into" || !(card.answers || []).includes(answer)) return null;
  const body = { answer, step_id: card.step_id };
  if (answer === "choose") {
    if (!Number.isInteger(card.default_index)) return null;
    body.index = card.default_index;
  }
  return { label: t("asm.take-pick", "Take copperlint's pick: {answer}", { answer: `${buttonLabels()[answer]}${answer === "choose" ? ` ${card.default_index}` : ""}` }), body: bound(body) };
}

/** The cluster id inside a step id (`phase:cluster:n`), or `""` (the fill step has none: it places the loose parts). */
export function stepCluster(stepId) {
  const p = typeof stepId === "string" ? stepId.split(":") : [];
  return p.length >= 3 && p[0] !== "fill" ? p.slice(1, -1).join(":") : "";
}

/** The body of the "let copperlint decide N steps" call; N is clamped to 1..1000, junk gives the default. */
export function asmAutoBody(n, wait = 2) {
  const k = Math.trunc(Number(n));
  return { answer: "auto", max_steps: Number.isFinite(k) ? Math.min(ASM_AUTO_MAX, Math.max(1, k)) : 10, wait_s: wait };
}

export function asmStepText(res) {
  if (!res) return t("common.done", "Done");
  if (res.result === "running") return t("asm.step.running", "Copperlint is deciding the steps (job {job}); the line above shows how far it is", { job: res.job });
  if (res.answer === "auto") {
    const a = res.auto || {};
    return t("asm.step.auto", "Copperlint decided {steps} step(s): {committed} committed, {rolled} rolled back, {skipped} skipped", { steps: a.steps ?? 0, committed: a.committed ?? 0, rolled: a.rolled_back ?? 0, skipped: a.skipped ?? 0 });
  }
  const step = res.step_id ?? "";
  if (res.result === "committed") return (res.moved ? t("asm.step.committed-moved", "Step {step} committed ({moved} part(s) moved)", { step, moved: res.moved }) : t("asm.step.committed", "Step {step} committed", { step })).replace("  ", " ");
  if (res.result === "pending") return t("pending.step", "Step {step} waits for you to accept its commit", { step }).replace("  ", " ");
  if (res.result === "rolled_back") return t("asm.step.rolled-back", "Step {step} rolled back: the HARD count would have risen", { step }).replace("  ", " ");
  if (res.result === "skipped") return t("asm.step.skipped", "Step {step} skipped", { step }).replace("  ", " ");
  return t("common.done", "Done");
}

/** The review of a plan as `{state, by, at}`: the daemon sends a string (older) or an object (newer). */
export function reviewOf(review) {
  if (typeof review === "string") return { state: review };
  if (review && typeof review === "object") return { ...review, state: typeof review.state === "string" ? review.state : "none" };
  return { state: "none" };
}

/**
 * The review block. `name` is the person's name, `dismissed` the plan hash stored by "Not now".
 * The offer shows while the effective state is `none` and this plan hash was not dismissed.
 */
export function reviewView(summary, name = "", dismissed = "") {
  if (!summary) return null;
  const r = reviewOf(summary.review);
  const state = ["skipped", "reviewed"].includes(r.state) ? r.state : "none";
  const who = r.by ? t("asm.review.by", " by {name}", { name: r.by }) : "";
  const when = r.at ? t("asm.review.at", " at {time}", { time: r.at }) : "";
  const badge = state === "reviewed" ? t("asm.review.reviewed", "Reviewed{who}{when}", { who, when }) : state === "skipped" ? t("asm.review.skipped", "Review skipped{who}{when}", { who, when }) : t("asm.review.none", "Not reviewed");
  const hasName = !!String(name).trim();
  const why = hasName ? "" : t("asm.review.need-name", "Type your name first");
  return {
    state, badge, level: state === "reviewed" ? "ok" : state === "skipped" ? "warn" : "info", hash: summary.plan_hash ?? "",
    offer: state === "none" && dismissed !== summary.plan_hash,
    offerText: t("asm.review.offer", "Review the plan? It is optional; the run does not wait for it."),
    mark: { enabled: hasName, reason: why }, skip: { enabled: hasName, reason: why },
  };
}

/** The `propose_assembly` body that sets one cluster's slack (or one member's); `null`, "" or "default" mean the plan default. */
export function slackOp(cluster, value, planHash, member = null) {
  let v = null;
  if (value !== null && value !== undefined && value !== "" && value !== "default") {
    const n = Number(value);
    v = Number.isFinite(n) ? Math.round(Math.min(SLACK_MAX_MM, Math.max(0, n)) * 1000) / 1000 : null;
  }
  const fields = member ? { member_slack_mm: { [member]: v } } : { slack_mm: v };
  const out = { ops: [{ op: "set", cluster, fields }] };
  if (planHash) out.expected_plan_hash = planHash;
  return out;
}

/** Overlay shapes in mm to polygons in pixels on the picture (the transform of `boxOnPicture`). */
export function shapesOnPicture(meta, shapes, width) {
  return (shapes || []).filter((s) => Array.isArray(s.points_mm) && s.points_mm.length >= 3).map((s) => {
    const pts = s.points_mm.map((p) => pointOnPicture(meta, p, width));
    const cluster = s.cluster ?? s.id ?? "";
    return { kind: s.kind, cluster, focus: !!s.focus, label: s.label || `${s.kind} ${cluster}`.trim(), points: pts, attr: pts.map(([x, y]) => `${x.toFixed(2)},${y.toFixed(2)}`).join(" ") };
  });
}

/**
 * The cluster to show on the board picture when the assembly asks for a person, once per plan hash and step; else
 * null. A fill step has no cluster, so there is nothing to show. Drawing in KiCad stays a click ("Show in KiCad").
 */
export function asmEscalationFocus(d, seen) {
  if (!d?.needs_person || !d.current) return null;
  const focus = stepCluster(d.current);
  if (!focus) return null;
  const key = `${d.plan_hash}|${d.current}`;
  return seen === key ? null : { key, focus };
}

// ---- plan tab -----------------------------------------------------------------------------------------------
// Rows of the daemon's `tree` view: groups {t:"c", id, parent, ...}, parts {t:"p", key|sid, ref, in, ...}, and,
// in the pool only, header rows {t:"h", id, label, n} with their parts carrying `under`.

export const planRowId = (r) => (r.t === "p" ? r.key ?? r.sid : r.id);
const planParentId = (r) => (r.t === "c" ? r.parent ?? null : r.t === "p" ? r.under ?? r.in ?? null : null);

/**
 * The visible rows of a tree, depth first, each with `rid`, `pid`, `level`, `setsize`, `posinset`, `expandable` and
 * `expanded`. A part with no group is not part of a tree. `filter(row)` keeps a row and every group above it.
 */
export function planTreeRows(rows, { collapsed = new Set(), showParts = true, filter } = {}) {
  const groups = new Map(rows.filter((r) => r.t !== "p").map((r) => [r.id, r]));
  const roots = [];
  const kids = new Map();
  for (const r of rows) {
    const pid = planParentId(r);
    if (pid !== null && groups.has(pid)) {
      if (!kids.has(pid)) kids.set(pid, []);
      kids.get(pid).push(r);
    } else if (r.t !== "p") roots.push(r);
  }
  let kept = null;
  if (filter) {
    kept = new Set();
    for (const r of rows) {
      if (!filter(r)) continue;
      for (let n = r; n && !kept.has(n); n = groups.get(planParentId(n))) kept.add(n);
    }
  }
  const out = [];
  const seen = (list) => (kept ? list.filter((r) => kept.has(r)) : list);
  const shown = (list) => (showParts ? seen(list) : seen(list).filter((r) => r.t !== "p"));
  const walk = (list, level, pid) => {
    list.forEach((r, i) => {
      const rid = planRowId(r);
      const under = r.t === "p" ? [] : shown(kids.get(rid) ?? []);
      const expandable = under.length > 0;
      const expanded = expandable && !collapsed.has(rid);
      out.push({ ...r, rid, pid, level, setsize: list.length, posinset: i + 1, expandable, expanded });
      if (expanded) walk(under, level + 1, rid);
    });
  };
  walk(shown(roots), 1, null);
  return out;
}

/** The part ids of a group and of every group below it, in row order. */
export function planGroupParts(rows, id) {
  const inside = new Set([id]);
  for (const r of rows) if (r.t === "c" && inside.has(r.parent)) inside.add(r.id); // rows come in pre-order
  return rows.filter((r) => r.t === "p" && inside.has(r.in)).map(planRowId);
}

/** The ids of every group (or pool header) above the given parts. */
export function planAncestors(rows, partIds) {
  const groups = new Map(rows.filter((r) => r.t !== "p").map((r) => [r.id, r]));
  const out = new Set();
  for (const r of rows) {
    if (r.t !== "p" || !partIds.has(planRowId(r))) continue;
    for (let n = groups.get(planParentId(r)); n && !out.has(n.id); n = groups.get(planParentId(n))) out.add(n.id);
  }
  return out;
}

/** Does a row hold the filter text? */
export function planMatch(row, text, sheetName = (id) => id) {
  const q = String(text ?? "").trim().toLowerCase();
  if (!q) return true;
  const fields = row.t === "c" ? [row.id, row.label, row.kind, row.domain]
    : row.t === "p" ? [row.ref, row.value, row.fp, row.pkg, row.sheet ? sheetName(row.sheet) : "", row.tie, row.via, row.reason, typeof row.ok === "string" ? row.ok : ""]
      : [row.label];
  return fields.some((f) => String(f ?? "").toLowerCase().includes(q));
}

const planKindNames = () => ({
  ic: t("plan.pool.kind.ic", "IC"), cap: t("plan.pool.kind.cap", "Capacitors"), res: t("plan.pool.kind.res", "Resistors"),
  ind: t("plan.pool.kind.ind", "Inductors and ferrites"), conn: t("plan.pool.kind.conn", "Connectors"), xtal: t("plan.pool.kind.xtal", "Crystals"),
  diode: t("plan.pool.kind.diode", "Diodes"), transistor: t("plan.pool.kind.transistor", "Transistors"), other: t("plan.pool.kind.other", "Other"),
});

/**
 * The pool: the parts in no group under header rows, `by` sheet, kind, value or package. Board-only parts have a
 * bucket of their own, the last one.
 */
export function planPool(rows, sheets = [], { by = "sheet", text = "" } = {}) {
  const names = new Map(sheets.map((s) => [s.sheet, s.name || s.sheet]));
  const rank = new Map(sheets.map((s, i) => [s.sheet, i]));
  const sheetName = (id) => names.get(id) ?? id;
  const kinds = planKindNames();
  const buckets = new Map();
  for (const r of rows) {
    if (r.t !== "p" || r.in || !planMatch(r, text, sheetName)) continue;
    const boardOnly = String(planRowId(r)).startsWith("fp:") || (by === "sheet" && !r.sheet);
    let key;
    let label;
    if (boardOnly) [key, label] = ["", t("plan.pool.board-only", "Only on the board")];
    else if (by === "kind") [key, label] = [partKind(r.ref), kinds[partKind(r.ref)]];
    else if (by === "value") [key, label] = [r.value ?? "", r.value || t("plan.pool.no-value", "No value")];
    else if (by === "package") [key, label] = [r.fp ?? r.pkg ?? "", r.fp || r.pkg || t("plan.pool.no-package", "No footprint name")];
    else [key, label] = [r.sheet, sheetName(r.sheet)];
    const id = boardOnly ? "board-only" : `${by}:${key}`;
    if (!buckets.has(id)) buckets.set(id, { id, label, order: rank.get(r.sheet) ?? sheets.length, parts: [] });
    buckets.get(id).parts.push(r);
  }
  const last = (b) => (b.id === "board-only" ? 1 : 0);
  const list = [...buckets.values()].sort((a, b) => last(a) - last(b)
    || (by === "sheet" ? a.order - b.order : String(a.label).localeCompare(String(b.label), "en", { numeric: true })));
  return list.flatMap((b) => [{ t: "h", id: b.id, label: b.label, n: b.parts.length }, ...b.parts.map((p) => ({ ...p, under: b.id }))]);
}

/**
 * The picks after a click or a pick key on `id`: plain picks that row only (or unpicks it when it is the only one),
 * ctrl toggles it, shift takes the range from the anchor over `visibleIds` (added to the picks with ctrl).
 */
export function planPick(picks, id, { shift = false, ctrl = false } = {}, visibleIds = [], anchor = null) {
  const old = new Set(picks);
  const from = visibleIds.indexOf(anchor);
  const to = visibleIds.indexOf(id);
  if (shift && from >= 0 && to >= 0) {
    const range = visibleIds.slice(Math.min(from, to), Math.max(from, to) + 1);
    return { picks: new Set(ctrl ? [...old, ...range] : range), anchor };
  }
  if (ctrl) {
    if (!old.delete(id)) old.add(id);
    return { picks: old, anchor: id };
  }
  return { picks: new Set(old.size === 1 && old.has(id) ? [] : [id]), anchor: id };
}

/** The selection bar's text. `sel` = {source: "here" | "kicad", parts, groups, at}. */
export function planSelectionText(sel) {
  const parts = sel?.parts ?? 0;
  const groups = sel?.groups ?? 0;
  if (!parts && !groups) return t("plan.bar.none", "Nothing picked");
  const what = [
    parts ? (parts === 1 ? t("plan.bar.part-one", "1 part") : t("plan.bar.parts", "{n} parts", { n: parts })) : "",
    groups ? (groups === 1 ? t("plan.bar.group-one", "1 group") : t("plan.bar.groups", "{n} groups", { n: groups })) : "",
  ].filter(Boolean).join(", ");
  return sel.source === "kicad" ? t("plan.bar.kicad", "Selected in KiCad: {what}, at {at}", { what, at: sel.at ?? "-" }) : t("plan.bar.here", "Picked here: {what}", { what });
}

/** Whether a `selection` event replaces the picks: follow is on, and KiCad (not copperlint) selected. */
export function planFollows(data, { on = false, live = false } = {}) {
  return on && live && data?.origin === "kicad";
}

/** The schematic hint: until dismissed, and always while no open schematic is known. */
export function planHintShown({ live = false, open = null, dismissed = false } = {}) {
  return live && (open !== true || !dismissed);
}

/**
 * The parts `ids` of the tree by sheet instance, [{sheet, ids}] in the order they appear, when they lie on more
 * than one; else []. Parts only on the board belong to no sheet.
 */
export function planSheetSelects(rows, ids) {
  const wanted = new Set(ids);
  const by = new Map();
  for (const r of rows) {
    if (r.t !== "p" || !r.sheet || !wanted.has(planRowId(r))) continue;
    if (!by.has(r.sheet)) by.set(r.sheet, []);
    by.get(r.sheet).push(planRowId(r));
  }
  return by.size > 1 ? [...by].map(([sheet, list]) => ({ sheet, ids: list })) : [];
}

/** The counts line of the tree view's head. */
export function planCounts(head) {
  const c = head?.counts;
  if (!c) return "";
  return t("plan.msg.counts", "Groups: {clusters}. Parts: {parts}, in groups {grouped}, not in a group {loose}, left out on purpose {accepted}.", {
    clusters: c.clusters ?? 0, parts: c.parts ?? 0, grouped: c.grouped ?? 0, loose: c.loose ?? 0, accepted: c.accepted ?? 0,
  });
}

// ---- plan tab: editing ---------------------------------------------------------------------------------------
// Each gesture of the Plan tab as the ops it sends (`propose_assembly`). Members are part keys.

export const PLAN_CHUNK = 60;
export const PLAN_KINDS = [
  "block", "power", "clock", "analog_fe", "converter", "reference", "digital", "connector", "glue", "protection",
  "switch", "relay", "driver", "indicator", "passive_network",
];
export const PLAN_DOMAINS = ["analog", "digital", "power", "mixed"];

const planChunks = (list, n = PLAN_CHUNK) => Array.from({ length: Math.ceil(list.length / n) }, (_, i) => list.slice(i * n, (i + 1) * n));
const planMoves = (ids, to) => planChunks(ids).map((members) => ({ op: "move_members", members, to }));
const planGroups = (rows) => new Map(rows.filter((r) => r.t === "c").map((r) => [r.id, r]));
const planParts = (rows) => new Map(rows.filter((r) => r.t === "p").map((r) => [planRowId(r), r]));

/** A group and every group below it. */
export function planSubtree(rows, id) {
  const inside = new Set([id]);
  // group rows come parents first, so one pass is enough
  for (const r of rows) if (r.t === "c" && inside.has(r.parent)) inside.add(r.id);
  return inside;
}

/** The picks without what already travels with a picked group: {clusters: topmost ids, parts: ids outside them}. */
function planTop(rows, picks) {
  const groups = planGroups(rows);
  const parts = planParts(rows);
  const picked = new Set((picks?.clusters ?? []).filter((id) => groups.has(id)));
  const under = (id) => {
    for (let n = id; n; n = groups.get(n)?.parent) if (picked.has(n)) return true;
    return false;
  };
  return {
    clusters: [...picked].filter((id) => !under(groups.get(id).parent)),
    parts: [...new Set(picks?.parts ?? [])].filter((id) => parts.has(id) && !under(parts.get(id).in)),
  };
}

export const planSlug = (text) => String(text ?? "").toLowerCase().replace(/[^a-z0-9_.:]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40);

/** A free group id from the label, else from the first part's reference. */
export function planNewId(rows, label, firstRef = "") {
  const taken = planGroups(rows);
  const stem = `g-${planSlug(label) || planSlug(firstRef) || "group"}`;
  let id = stem;
  for (let n = 2; taken.has(id); n++) id = `${stem}-${n}`;
  return id;
}

export const planFirstRef = (rows, picks) => planParts(rows).get(picks?.parts?.[0])?.ref ?? "";

/** A new group from the picks: parts in other groups go to the pool first, picked groups become its children. */
export function planNewGroupOps(rows, { id, label = "", kind = "block", domain = null, parent = null }, picks) {
  const top = planTop(rows, picks);
  if (!top.parts.length && !top.clusters.length) return [];
  const parts = planParts(rows);
  const grouped = top.parts.filter((p) => parts.get(p).in);
  const [first = [], ...rest] = planChunks(top.parts);
  const add = { op: "add", id, parent, kind, members: first };
  const children = top.clusters.slice(0, PLAN_CHUNK);
  if (children.length) add.children = children;
  const fields = { ...(label ? { label } : {}), ...(domain ? { domain } : {}) };
  return [
    ...planMoves(grouped, null),
    add,
    ...rest.map((members) => ({ op: "move_members", members, to: id })),
    ...top.clusters.slice(PLAN_CHUNK).map((cluster) => ({ op: "set_parent", cluster, parent: id })),
    ...(Object.keys(fields).length ? [{ op: "set", cluster: id, fields }] : []),
  ];
}

/** Picked groups under `to` and picked parts into it (`to` null: groups to the top level, parts to the pool). */
export function planMoveOps(rows, picks, to) {
  const top = planTop(rows, picks);
  const groups = planGroups(rows);
  const parts = planParts(rows);
  return [
    ...top.clusters.filter((id) => id !== to && (groups.get(id).parent ?? null) !== to).map((cluster) => ({ op: "set_parent", cluster, parent: to })),
    ...planMoves(top.parts.filter((id) => (parts.get(id).in ?? null) !== to), to),
  ];
}

/** `set` with the fields of `next` that differ from the row; `note` is not in the rows, so only a new one is sent. */
export function planEditOps(row, next) {
  const fields = {};
  for (const name of ["label", "kind", "domain", "region", "slack_mm"]) {
    if (name in next && (next[name] ?? null) !== (row[name] ?? (name === "label" ? "" : null))) fields[name] = next[name];
  }
  if (next.note) fields.note = next.note;
  return Object.keys(fields).length ? [{ op: "set", cluster: row.id, fields }] : [];
}

/** One place up (-1) or down (+1) among the siblings; equal orders renumber them 10, 20, ... */
export function planOrderOps(rows, id, step) {
  const groups = planGroups(rows);
  const row = groups.get(id);
  if (!row) return [];
  const sibs = [...groups.values()].filter((r) => (r.parent ?? null) === (row.parent ?? null));
  const at = sibs.findIndex((r) => r.id === id);
  const to = at + step;
  if (to < 0 || to >= sibs.length) return [];
  const distinct = sibs.every((r, i) => i === 0 || (r.order ?? 0) > (sibs[i - 1].order ?? 0));
  const next = [...sibs];
  [next[at], next[to]] = [next[to], next[at]];
  const set = (cluster, order) => ({ op: "set", cluster, fields: { order } });
  if (distinct) return [set(row.id, sibs[to].order ?? 0), set(sibs[to].id, row.order ?? 0)];
  return next.map((r, i) => [r, (i + 1) * 10]).filter(([r, order]) => (r.order ?? 0) !== order).map(([r, order]) => set(r.id, order));
}

export const planMergeOps = (cluster, into) => [{ op: "merge_into", cluster, into }];
export const planDissolveOps = (cluster, membersTo) => [{ op: "remove", cluster, members_to: membersTo }];

/** Leave parts out of every group on purpose: those in a group go to the pool first. */
export function planUnassignOps(rows, ids, reason = "") {
  const parts = planParts(rows);
  const known = ids.filter((id) => parts.has(id));
  if (!known.length) return [];
  return [
    ...planMoves(known.filter((id) => parts.get(id).in), null),
    ...planChunks(known, 500).map((members) => ({ op: "set_unassigned", members, ok: true, ...(reason ? { reason } : {}) })),
  ];
}

export function planUnmarkOps(rows, ids) {
  const parts = planParts(rows);
  return planChunks(ids.filter((id) => parts.get(id)?.ok), 500).map((members) => ({ op: "set_unassigned", members, ok: false }));
}

/** What tells each group apart between two trees: its own fields and members, not what is derived from others. */
function planSignatures(rows) {
  const members = new Map();
  for (const r of rows) if (r.t === "p" && r.in) members.set(r.in, [...(members.get(r.in) ?? []), planRowId(r)]);
  return new Map(rows.filter((r) => r.t === "c").map((r) => [r.id, JSON.stringify([
    r.parent ?? null, r.label ?? "", r.kind, r.domain ?? null, r.region ?? null, r.order ?? 0, r.slack_mm ?? null,
    r.seed ?? null, !!r.single, r.origin ?? null, (members.get(r.id) ?? []).sort(),
  ])]));
}

/** Ids of the groups added, removed or changed between two trees. */
export function planTreeDiff(oldRows, newRows) {
  const a = planSignatures(oldRows);
  const b = planSignatures(newRows);
  return new Set([...a.keys(), ...b.keys()].filter((id) => a.get(id) !== b.get(id)));
}

/** The groups a step concerns: those its ops name and those it changed. */
export function planTouched(ops, before, after) {
  const out = planTreeDiff(before, after);
  for (const op of ops) {
    for (const id of [op.cluster, op.into, op.to, op.parent, op.id, ...(op.children ?? [])]) if (id) out.add(id);
  }
  return [...out].sort();
}

export const INTENT_KINDS = ["group", "anchor", "partition", "region", "keepout"];

/** The kinds that have a shape, in the order of the toggles. */
export function intentKinds(shapes) {
  const found = new Set((shapes || []).map((s) => s.kind));
  return INTENT_KINDS.filter((k) => found.has(k));
}

/** Path data of the approved-intent shapes on the picture, without the hidden kinds. */
export function intentOnPicture(meta, shapes, width, hidden = new Set()) {
  return (shapes || []).filter((s) => !hidden.has(s.kind)).map((s) => {
    const pts = s.points_mm.map((p) => pointOnPicture(meta, p, width).map((v) => v.toFixed(2)).join(" "));
    return { kind: s.kind, entry: s.entry, d: `M${pts.join("L")}${s.closed ? "Z" : ""}` };
  });
}


// ---- agents: waiting commit, limits, confirm before send ---------------------------------------------------

/** The names of the agent limits and their settings. */
export const LIMIT_KEYS = Object.freeze(
  Object.fromEntries(["max_steps", "max_wall_s", "max_chars", "stall_steps", "escalate_nonimproving", "escalate_rollbacks"].map((n) => [n, `agents.limits.${n}`])),
);

/** `{setting key: number}` of the limits form's texts, or null when one is not a whole number, 0 or more. */
export function limitValues(texts) {
  const out = {};
  for (const [name, text] of Object.entries(texts)) {
    const n = Number(text);
    if (!String(text).trim() || !Number.isInteger(n) || n < 0 || !LIMIT_KEYS[name]) return null;
    out[LIMIT_KEYS[name]] = n;
  }
  return out;
}

/** The card of the commit that waits for the person, from SessionInfo, or null when none waits. */
export function pendingView(info) {
  const p = info?.txn?.state === "pending" ? info.txn.pending : null;
  if (!p) return null;
  const refs = (list) => (list || []).join(", ");
  const soft = (s) => (s?.soft_cost === undefined ? "?" : Number(s.soft_cost).toFixed(2));
  const lines = [
    t("pending.moved", "Moved: {refs}", { refs: refs(p.moved_refs) || "-" }),
    t("pending.score", "HARD {before} to {after}; soft {softbefore} to {softafter}", { before: p.hard_before, after: p.hard_now, softbefore: soft(p.score_before), softafter: soft(p.score_now) }),
  ];
  if (p.note) lines.push(t("pending.note", "The agent's note: {note}", { note: p.note }));
  if (p.moved_since_refs?.length) lines.push(t("pending.moved-since", "You moved {refs} since; they stay where you put them.", { refs: refs(p.moved_since_refs) }));
  return { txn: p.txn, title: t("pending.title", "{owner} asks you to accept its commit", { owner: p.owner }), lines };
}

/** The texts of the dialog that asks before a chat message is sent. */
export function sendPreview(doc) {
  return {
    note: t("send.note", "Nothing is sent yet. Send gives this to {endpoint}; Cancel sends nothing.", { endpoint: doc.endpoint }),
    body: JSON.stringify(doc.body, null, 1),
  };
}

// ---- preview before apply, waive, allow and the part menu (preview.js) ---------------------------------------------

/** Fix tools that change copper: a placement preview cannot show them, so the window offers no button. */
export const FIX_NEEDS_ROUTING = Object.freeze(["move_via", "widen_track", "reroute_hint", "route_net", "flip"]);

/** The fix entries of a finding that can be previewed here: `{index, tool, args}`. */
export function fixButtons(v) {
  return (v?.fix || []).map((f, index) => ({ index, tool: f.tool, args: f.args })).filter((f) => !FIX_NEEDS_ROUTING.includes(f.tool));
}

const poseOf = (p) => (Array.isArray(p) ? p : [p.x_mm, p.y_mm]);

/**
 * One shape for what a placer run, an assembly step or a fix would do: `{kind, moves, hardBefore, hardAfter,
 * softBefore, softAfter, newHard, wouldRaise, hash}`. `res` is the job result (place), the step preview (step) or
 * the fix preview (fix), as the daemon sends it.
 */
export function previewModel(kind, res) {
  if (kind === "fix") {
    const byRef = new Map();
    for (const r of res?.resolved || []) {
      for (const m of r.moves || []) {
        const prev = byRef.get(m.ref);
        byRef.set(m.ref, { ref: m.ref, from: prev?.from ?? poseOf(m.from), to: poseOf(m.to), rotFrom: prev?.rotFrom ?? m.from.rot_deg, rotTo: m.to.rot_deg });
      }
    }
    const moves = [...byRef.values()].map((m) => ({ ...m, dist: Math.hypot(m.to[0] - m.from[0], m.to[1] - m.from[1]) }));
    return {
      kind, moves, hash: res?.state_hash_before || "",
      hardBefore: res?.score_before?.hard, hardAfter: res?.score_after?.hard,
      softBefore: res?.score_before?.soft_cost, softAfter: res?.score_after?.soft_cost,
      newHard: (res?.violations?.new || []).filter((v) => v.tier === "HARD"), wouldRaise: !!res?.would_raise_hard,
    };
  }
  const p = res?.preview || {};
  return {
    kind, hash: res?.start_state_hash || "",
    moves: (p.moves || []).map((m) => ({ ref: m.ref, from: m.from_mm, to: m.to_mm, rotFrom: m.rot_from, rotTo: m.rot_to, dist: m.dist_mm })),
    hardBefore: p.score_before?.hard, hardAfter: p.score_after_est?.hard,
    softBefore: p.score_before?.soft_cost, softAfter: p.score_after_est?.soft_cost,
    newHard: p.new_hard || [], wouldRaise: !!p.would_raise_hard,
  };
}

/** The lines of the preview bar. Every number is one the lint reports (HARD count, soft cost, moved parts). */
export function previewLines(m) {
  if (!m.moves.length) return [t("preview.nothing", "Nothing would move.")];
  const far = Math.max(...m.moves.map((x) => x.dist));
  const lines = [t("preview.moves", "{n} parts move; the farthest by {dist} mm: {refs}", { n: m.moves.length, dist: fmt(far, 1), refs: m.moves.slice(0, 8).map((x) => x.ref).join(", ") + (m.moves.length > 8 ? ", ..." : "") })];
  if (m.hardBefore !== undefined && m.hardAfter !== undefined) {
    lines.push(t("preview.score", "HARD {hb} to {ha}; soft cost {sb} to {sa} (estimate from the lint of the result)", { hb: m.hardBefore, ha: m.hardAfter, sb: fmt(m.softBefore, 2), sa: fmt(m.softAfter, 2) }));
  }
  if (m.newHard.length) lines.push(t("preview.new-hard", "It would add HARD findings: {rules}. Apply is off: the HARD gate refuses a step that raises the count.", { rules: [...new Set(m.newHard.map((v) => v.rule))].join(", ") }));
  return lines;
}

/**
 * The boxes to draw for a preview: for each part that moves its box now and where it would stand, in picture pixels
 * (`width` as for `boxOnPicture`). A quarter turn swaps the box's width and height about its centre.
 */
export function ghostBoxes(meta, moves, width) {
  const by = new Map((meta?.footprints || []).map((f) => [f.ref, f.bbox_mm]));
  const out = [];
  for (const m of moves || []) {
    const b = by.get(m.ref);
    if (!b) continue;
    const dx = m.to[0] - m.from[0];
    const dy = m.to[1] - m.from[1];
    const cx = (b[0] + b[2]) / 2 + dx;
    const cy = (b[1] + b[3]) / 2 + dy;
    const turned = Math.abs(Math.round(((m.rotTo ?? 0) - (m.rotFrom ?? 0)) / 90)) % 2 === 1;
    const hw = (turned ? b[3] - b[1] : b[2] - b[0]) / 2;
    const hh = (turned ? b[2] - b[0] : b[3] - b[1]) / 2;
    out.push({ ref: m.ref, from: boxOnPicture(meta, b, width), to: boxOnPicture(meta, [cx - hw, cy - hh, cx + hw, cy + hh], width) });
  }
  return out;
}

/** Whether a finding can be waived here: SOFT, with a limit and a key to set it on, and no entry setting it yet. */
export function waiveTarget(v) {
  if (!v || v.tier !== "SOFT") return { ok: false, reason: "" };
  const src = v.limit_source;
  if (!src) return { ok: false, reason: t("waive.no-limit", "This finding has no limit to change.") };
  if (src.layer === "instance") return { ok: false, reason: t("waive.has-entry", "An entry sets this limit: edit {entry}.", { entry: src.entry || "" }) };
  if (!(src.keys || []).length) return { ok: false, reason: t("waive.board-only", "The limit is board-wide: change it in the rules.") };
  if (typeof v.measured !== "number") return { ok: false, reason: t("waive.not-number", "The finding has no measured number.") };
  return { ok: true, reason: "" };
}

/** What the part menu offers for a part of the board picture (`{ref, locked}`) and the other part picked, if any. */
export function partMenuItems(part) {
  const ref = part?.ref || "";
  return [
    { kind: "keep_near_here", label: t("partmenu.near", "Keep {ref} near here", { ref }) },
    { kind: "keep_side", label: t("partmenu.side", "Keep {ref} on this side", { ref }) },
    { kind: "keep_rotation", label: t("partmenu.rotation", "Keep {ref} at this rotation", { ref }) },
    { kind: "next_to", label: t("partmenu.next-to", "Keep {ref} next to another part...", { ref }) },
    { kind: "lock", label: part?.locked ? t("partmenu.locked", "{ref} is locked", { ref }) : t("partmenu.lock", "Lock {ref}", { ref }), disabled: !!part?.locked },
  ];
}

/** The body of the allow request's first step, or null while the form is incomplete or a field is not usable. */
export function allowRequest(form) {
  const name = String(form.by ?? "").trim();
  if (!form.violation || !form.basis || !form.scope || !name) return null;
  const body = { violation: form.violation, basis: form.basis, scope: form.scope, by: name };
  const note = String(form.note ?? "").trim();
  if (note) body.note = note;
  const quote = String(form.quote ?? "").trim();
  if (quote) {
    const cite = { quote };
    const doc = String(form.doc ?? "").trim();
    if (doc.startsWith("sha256:")) cite.doc = doc;
    else if (doc) cite.ref_text = doc;
    else if (form.ref_text) cite.ref_text = String(form.ref_text).trim();
    const page = Number(form.page);
    if (cite.doc && Number.isInteger(page) && page >= 1) cite.page = page;
    body.citations = [cite];
  }
  const within = String(form.within ?? "").trim();
  if (within) body.within = within;
  const cons = { process: String(form.process ?? "").trim(), extra_cost: String(form.extra_cost ?? "").trim(), note: String(form.consequence_note ?? "").trim() };
  if (Object.values(cons).some(Boolean)) {
    if (!cons.process) return null; // a consequence names the process it needs
    body.consequence = Object.fromEntries(Object.entries(cons).filter(([, v]) => v));
  }
  return body;
}

// ---- hand placement pane ------------------------------------------------------------------------------------
// Read only helpers of the placement pane (hand.js): the tree order of the Hand tab, the zoom on a group, which parts
// to dim, the ratsnest and the arrows to pads outside the group. Everything is in KiCad board mm, as the daemon sends it.

/** The state of a hand root from an index row (`kind: hand`): "todo", "started" or "done"; null for any other row. */
export function handRootState(row) {
  if (!row || row.state === undefined || row.state === null) return null;
  return row.state === "done" ? "done" : row.state === "started" ? "started" : "todo";
}

/**
 * The tree rows of the Hand tab: the top level groups that hold a hand group still to do (or started) first, the
 * rest after them, each group's rows kept in their order. `index`: the rows of the hand index.
 */
export function handTreeOrder(rows, index) {
  const open = new Set((index ?? []).filter((r) => ["todo", "started"].includes(handRootState(r))).map((r) => r.id));
  const parent = new Map(rows.filter((r) => r.t === "c").map((r) => [r.id, r.parent ?? null]));
  const top = (id) => {
    let at = id;
    for (let n = 0; n < 1000 && parent.get(at) !== null && parent.get(at) !== undefined; n++) at = parent.get(at);
    return at;
  };
  const blocks = new Map();
  const loose = [];
  for (const r of rows) {
    const owner = r.t === "c" ? top(r.id) : r.t === "p" && (r.in ?? r.under) ? top(r.in ?? r.under) : null;
    if (owner === null) {
      loose.push(r);
      continue;
    }
    if (!blocks.has(owner)) blocks.set(owner, { rows: [], hand: false });
    const b = blocks.get(owner);
    b.rows.push(r);
    if (r.t === "c" && open.has(r.id)) b.hand = true;
  }
  const all = [...blocks.values()];
  return [...all.filter((b) => b.hand), ...all.filter((b) => !b.hand)].flatMap((b) => b.rows).concat(loose);
}

const validBox = (b) => Array.isArray(b) && b.length === 4 && b.every(Number.isFinite) && b[2] > b[0] && b[3] > b[1];
const unionBox = (boxes) => boxes.reduce((u, b) => (u ? [Math.min(u[0], b[0]), Math.min(u[1], b[1]), Math.max(u[2], b[2]), Math.max(u[3], b[3])] : [...b]), null);
const growBox = (b, f, min) => {
  const gx = Math.max(min, (b[2] - b[0]) * f);
  const gy = Math.max(min, (b[3] - b[1]) * f);
  return [b[0] - gx, b[1] - gy, b[2] + gx, b[3] + gy];
};

/** The whole board as a KiCad mm box, from a board-meta frame. */
export function handBoardBox(meta) {
  const [vx, vy, vw, vh] = meta.frame.view_box;
  const [ox, oy] = originOf(meta);
  return [vx + ox, vy + oy, vx + vw + ox, vy + vh + oy];
}

/**
 * The box (mm) to zoom on for a group detail: its region, else the box of its members, else the staged body box,
 * grown by 10 %; the whole board when none is known. `shapes`: the group's overlay shapes (region / body polygons),
 * used when the detail itself names no box.
 */
export function handZoomBox(detail, meta, shapes = []) {
  const poly = (kind) => unionBox((shapes ?? []).filter((s) => s.kind === kind && Array.isArray(s.points_mm) && s.points_mm.length >= 3)
    .map((s) => unionBox(s.points_mm.map((p) => [p[0], p[1], p[0], p[1]]))));
  const members = unionBox((detail?.rows ?? []).filter((r) => r.t === "m" && validBox(r.box_mm)).map((r) => r.box_mm));
  const regionBox = validBox(detail?.region_box_mm) ? detail.region_box_mm : poly("region");
  const slotBox = validBox(detail?.slot_box_mm) ? detail.slot_box_mm : poly("body");
  const base = [regionBox, members, slotBox].find(validBox);
  return base ? growBox(base, 0.1, 1) : meta ? handBoardBox(meta) : null;
}

/**
 * Where to put the picture (drawn `width` px wide) so that `box` fills the viewport `vp = {w, h}`: the stage width
 * and the offset of its top-left corner.
 */
export function handZoomStage(meta, box, vp) {
  const whole = fitSize(meta, vp, 0);
  if (!validBox(box) || !(vp.w > 0) || !(vp.h > 0)) return { width: whole.w, left: (vp.w - whole.w) / 2, top: (vp.h - whole.h) / 2 };
  const unit = boxOnPicture(meta, box, 1000);
  if (!(unit.width > 0) || !(unit.height > 0)) return { width: whole.w, left: (vp.w - whole.w) / 2, top: (vp.h - whole.h) / 2 };
  const s = Math.min(vp.w / unit.width, vp.h / unit.height);
  return { width: 1000 * s, left: (vp.w - unit.width * s) / 2 - unit.left * s, top: (vp.h - unit.height * s) / 2 - unit.top * s };
}

const meets = (a, b) => a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1];

/**
 * The footprints to dim: the board's parts that are not members of the group (`keys`, component keys) and that meet
 * `box`. Each is a board-meta footprint.
 */
export function handDimSet(meta, keys, box = null) {
  const own = keys instanceof Set ? keys : new Set(keys);
  return (meta?.footprints ?? []).filter((f) => !own.has(f.id) && (!validBox(box) || meets(f.bbox_mm, box)));
}

const byText = (a, b) => String(a).localeCompare(String(b), "en", { numeric: true });
const padOrder = (a, b) => byText(a.ref, b.ref) || byText(a.pad, b.pad);
const nm = (mm) => Math.round(mm * 1e6);

/** The pads of a net row at the shown poses; `moved`: ref -> [dx, dy] mm of a part shown away from its board pose. */
function innerPads(net, moved) {
  return (net.inner ?? []).map(([ref, pad, x, y]) => {
    const [dx, dy] = moved?.get(ref) ?? [0, 0];
    return { ref, pad: String(pad), x: x + dx, y: y + dy };
  }).sort(padOrder);
}

/**
 * The ratsnest of a group: for each net that is not a rail, a minimum spanning tree over its pads in the group
 * (Prim from the first pad by (ref, pad); distances in integer nm; ties by the pair's (ref, pad)). Returns lines
 * `{net, a: [x, y], b: [x, y], from, to}` in net order, then tree order. Rails (no pad list) give none.
 */
export function handRatsnest(nets, moved = null) {
  const out = [];
  for (const net of [...(nets ?? [])].sort((a, b) => byText(a.net, b.net))) {
    if (net.rail) continue;
    const pads = innerPads(net, moved);
    if (pads.length < 2) continue;
    const near = (p, q) => (nm(p.x) - nm(q.x)) ** 2 + (nm(p.y) - nm(q.y)) ** 2;
    const inTree = [pads[0]];
    const rest = pads.slice(1);
    while (rest.length) {
      let best = null;
      for (const q of rest) {
        for (const p of inTree) {
          const d = near(p, q);
          if (!best || d < best.d || (d === best.d && (padOrder(q, best.q) || padOrder(p, best.p)) < 0)) best = { d, p, q };
        }
      }
      out.push({ net: net.net, a: [best.p.x, best.p.y], b: [best.q.x, best.q.y], from: `${best.p.ref}.${best.p.pad}`, to: `${best.q.ref}.${best.q.pad}` });
      inTree.push(best.q);
      rest.splice(rest.indexOf(best.q), 1);
    }
  }
  return out;
}

/** The point where the segment from `a` (inside `box`) towards `b` leaves `box`, or `b` when it is inside. */
function clipToBox(a, b, box) {
  let k = 1;
  for (const [i, lo, hi] of [[0, box[0], box[2]], [1, box[1], box[3]]]) {
    const d = b[i] - a[i];
    if (d > 0 && b[i] > hi) k = Math.min(k, (hi - a[i]) / d);
    else if (d < 0 && b[i] < lo) k = Math.min(k, (lo - a[i]) / d);
  }
  return [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, k < 1];
}

/**
 * One arrow per net that reaches outside the group: from the group's pad nearest to any listed outside pad towards
 * that pad, labelled "-> U3"; clipped to `box` (the view) when the target lies outside it. Rails have no arrows.
 */
export function handExtArrows(nets, box = null, moved = null) {
  const out = [];
  for (const net of [...(nets ?? [])].sort((a, b) => byText(a.net, b.net))) {
    if (net.rail || !(net.ext ?? []).length) continue;
    const pads = innerPads(net, moved);
    let best = null;
    for (const p of pads) {
      for (const e of net.ext) {
        const d = (nm(p.x) - nm(e.x_mm)) ** 2 + (nm(p.y) - nm(e.y_mm)) ** 2;
        const tie = best && d === best.d ? padOrder(p, best.p) || padOrder({ ref: e.ref, pad: e.pad }, { ref: best.e.ref, pad: best.e.pad }) : 0;
        if (!best || d < best.d || tie < 0) best = { d, p, e };
      }
    }
    if (!best) continue;
    const from = [best.p.x, best.p.y];
    const to = [best.e.x_mm, best.e.y_mm];
    const [x, y, clipped] = validBox(box) ? clipToBox(from, to, box) : [...to, false];
    out.push({ net: net.net, from, to: [x, y], target: to, label: `-> ${best.e.ref}`, pad: `${best.p.ref}.${best.p.pad}`, clipped });
  }
  return out;
}

/** A footprint-local point (mm) on the board: `pose = [x, y, rot_deg]`; the bottom side flips local y, as the lint does. */
export function fpToBoard(pose, side, lx, ly) {
  const a = (pose[2] * Math.PI) / 180;
  const u = lx;
  const v = side ? -ly : ly;
  const c = Math.round(Math.cos(a) * 1e12) / 1e12;
  const s = Math.round(Math.sin(a) * 1e12) / 1e12;
  return [pose[0] + u * c + v * s, pose[1] - u * s + v * c];
}

/** A list of footprint-local points on the board. */
export const fpPolygon = (pose, side, points) => points.map(([x, y]) => fpToBoard(pose, side, x, y));

/**
 * The members of a group whose centre lies outside the board outline box `[x0, y0, x1, y1]` (staged or never
 * placed), in the order given; none when the outline is not known (nothing is claimed).
 */
export function handBin(members, outline) {
  if (!validBox(outline)) return [];
  return (members ?? []).filter((m) => {
    const b = m.box_mm;
    const c = validBox(b) ? [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2] : [m.pose?.[0], m.pose?.[1]];
    return !(c[0] >= outline[0] && c[0] <= outline[2] && c[1] >= outline[1] && c[1] <= outline[3]);
  });
}

/** The group's members that the KiCad selection names (`ids`: component keys, `refs`: reference designators). */
export function handSelected(members, ids = [], refs = []) {
  const keys = new Set(ids);
  const names = new Set(refs);
  return (members ?? []).filter((m) => keys.has(m.key) || keys.has(m.sid) || (!m.key && names.has(m.ref))).map((m) => m.key ?? m.sid);
}

// ---- hand placement: the person's draft ------------------------------------------------------------------------
// The draft of the Hand tab is window-internal (not a copperlint/<kind> file). Poses are int nm / int millidegrees
// ([x, y, rot]); mm and degrees appear only in `handActions` and when a pose is drawn. A pointer position becomes nm
// through one Math.round.

export const HAND_GRIDS_NM = [50000, 100000, 250000, 500000, 1000000];
export const HAND_GRID_DEFAULT = 100000;
export const HAND_MAX_ACTIONS = 400;
export const HAND_DRAFT_VERSION = 1;

const NM = 1e6;
const zero = (v) => v + 0; // no negative zero

/** Round `v` (int nm) to the grid (int nm); a grid of 0 only rounds. */
export const handSnap = (v, grid) => zero(grid > 0 ? Math.round(v / grid) * grid : Math.round(v));

/** An angle in int mdeg brought to (-180000, 180000]. */
export function handNormRot(rot) {
  let r = Math.round(rot) % 360000;
  if (r > 180000) r -= 360000;
  else if (r <= -180000) r += 360000;
  return zero(r);
}

/** The poses `{key: [x_nm, y_nm, rot_mdeg]}` of the member rows of a hand detail (mm / deg to int, once). */
export function handBaseOf(rows) {
  const out = {};
  for (const m of rows ?? []) {
    if (m.t !== "m" || !Array.isArray(m.pose)) continue;
    out[m.key ?? m.sid] = [Math.round(m.pose[0] * NM), Math.round(m.pose[1] * NM), handNormRot(m.pose[2] * 1000)];
  }
  return out;
}

/** A new, empty draft for group `cluster`; `base` from `handBaseOf`. */
export function handNewDraft(cluster, base, hashes = {}) {
  return {
    v: HAND_DRAFT_VERSION, cluster, base_state_hash: hashes.state ?? null, base_plan_hash: hashes.plan ?? null, base, steps: [], undone: [],
  };
}

export const handSamePose = (a, b) =>
  !!a && !!b && a[0] === b[0] && a[1] === b[1] && a[2] === b[2];
const samePose = handSamePose;

/** The draft's pose of every key: the base with every step laid over it, in order. */
export function handPoses(draft) {
  const out = { ...(draft?.base ?? {}) };
  for (const s of draft?.steps ?? []) for (const [k, p] of Object.entries(s.moves)) out[k] = p;
  return out;
}

/**
 * The draft with one more step (`label`, `moves: {key: pose}`). Moves that leave a key where it already is are dropped;
 * a step with no move left is not pushed (the same draft comes back). A new step clears `undone`.
 */
export function handPushStep(draft, label, moves) {
  const now = handPoses(draft);
  const kept = {};
  for (const k of Object.keys(moves ?? {}).sort()) {
    const p = [Math.round(moves[k][0]), Math.round(moves[k][1]), handNormRot(moves[k][2])];
    if (!samePose(now[k], p)) kept[k] = p;
  }
  if (!Object.keys(kept).length) return draft;
  return { ...draft, steps: [...draft.steps, { label, moves: kept }], undone: [] };
}

export function handUndo(draft) {
  if (!draft?.steps?.length) return draft;
  const steps = draft.steps.slice(0, -1);
  return { ...draft, steps, undone: [...draft.undone, draft.steps[draft.steps.length - 1]] };
}

export function handRedo(draft) {
  if (!draft?.undone?.length) return draft;
  const undone = draft.undone.slice(0, -1);
  return { ...draft, steps: [...draft.steps, draft.undone[draft.undone.length - 1]], undone };
}

/** The keys the draft moved away from the base, sorted. */
export function handChanged(draft) {
  const now = handPoses(draft);
  return Object.keys(now).filter((k) => !samePose(now[k], draft.base[k])).sort();
}

/**
 * The `move_to` actions of a draft: for every key the last pose, keys equal to the base dropped, sorted by key. mm to 6
 * decimals, degrees to 3 (the only place mm / deg appear).
 */
export function handActions(draft) {
  const now = handPoses(draft);
  const keys = [...new Set((draft?.steps ?? []).flatMap((s) => Object.keys(s.moves)))].sort();
  return keys.filter((k) => !samePose(now[k], draft.base[k])).map((k) => ({
    tool: "move_to",
    args: { id: k, x_mm: Number((now[k][0] / NM).toFixed(6)), y_mm: Number((now[k][1] / NM).toFixed(6)), rot_deg: Number((now[k][2] / 1000).toFixed(3)) },
  }));
}

const turn = (dx, dy, mdeg) => {
  const q = ((mdeg % 360000) + 360000) % 360000;
  if (q === 0) return [dx, dy];
  if (q === 90000) return [dy, -dx];
  if (q === 180000) return [-dx, -dy];
  if (q === 270000) return [-dy, dx];
  const a = (mdeg / 1000) * (Math.PI / 180);
  const c = Math.cos(a);
  const s = Math.sin(a);
  return [Math.round(dx * c + dy * s), Math.round(-dx * s + dy * c)];
};

/** A point (nm) carried along by a part moving from pose `a` to pose `b` (rigid: shift and turn about the origin). */
export function handCarry(pt, a, b) {
  const [dx, dy] = turn(pt[0] - a[0], pt[1] - a[1], b[2] - a[2]);
  return [b[0] + dx, b[1] + dy];
}

/** A box `[x0, y0, x1, y1]` (nm) of a part at pose `a` as it stands at pose `b` (axis aligned bound). */
export function handBoxAt(box, a, b) {
  const cs = [[box[0], box[1]], [box[2], box[1]], [box[2], box[3]], [box[0], box[3]]].map((c) => handCarry(c, a, b));
  return [Math.min(...cs.map((c) => c[0])), Math.min(...cs.map((c) => c[1])), Math.max(...cs.map((c) => c[0])), Math.max(...cs.map((c) => c[1]))];
}

/**
 * Rotate the picks by `delta` mdeg about the centre of their boxes (one part: about its origin). `items`:
 * `[{key, pose, box}]` (box in nm); the result `{key: pose}` is on the grid (positions) in nm.
 */
export function handRotate(items, delta, grid = 0) {
  const out = {};
  const sorted = [...items].sort((p, q) => (p.key < q.key ? -1 : p.key > q.key ? 1 : 0));
  if (sorted.length === 1) {
    const [it] = sorted;
    out[it.key] = [it.pose[0], it.pose[1], handNormRot(it.pose[2] + delta)];
    return out;
  }
  const cx = Math.round((Math.min(...sorted.map((i) => i.box[0])) + Math.max(...sorted.map((i) => i.box[2]))) / 2);
  const cy = Math.round((Math.min(...sorted.map((i) => i.box[1])) + Math.max(...sorted.map((i) => i.box[3]))) / 2);
  for (const it of sorted) {
    const [dx, dy] = turn(it.pose[0] - cx, it.pose[1] - cy, delta);
    out[it.key] = [handSnap(cx + dx, grid), handSnap(cy + dy, grid), handNormRot(it.pose[2] + delta)];
  }
  return out;
}

const byKey = (a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0);
const centreOf = (b, axis) => (axis === 0 ? (b[0] + b[2]) / 2 : (b[1] + b[3]) / 2);
const shifted = (it, d, axis, grid) => {
  const p = [...it.pose];
  p[axis] = handSnap(p[axis] + d, grid);
  return p;
};

/** Align the picks' courtyard boxes: mode left | right | top | bottom | hcentre | vcentre. `{key: pose}` for the parts that move. */
export function handAlign(items, mode, grid = 0) {
  const list = [...items].sort(byKey);
  const out = {};
  if (list.length < 2) return out;
  const axis = ["left", "right", "hcentre"].includes(mode) ? 0 : 1;
  const lo = Math.min(...list.map((i) => i.box[axis]));
  const hi = Math.max(...list.map((i) => i.box[axis + 2]));
  for (const it of list) {
    const target = mode === "left" || mode === "top" ? lo - it.box[axis]
      : mode === "right" || mode === "bottom" ? hi - it.box[axis + 2]
        : (lo + hi) / 2 - centreOf(it.box, axis);
    const p = shifted(it, Math.round(target), axis, grid);
    if (p[axis] !== it.pose[axis]) out[it.key] = p;
  }
  return out;
}

/** Equal gaps between the boxes along `axis` ("h": x, "v": y); the outer two stay. Needs three or more. */
export function handDistribute(items, axis, grid = 0) {
  const a = axis === "h" ? 0 : 1;
  const list = [...items].sort((p, q) => centreOf(p.box, a) - centreOf(q.box, a) || byKey(p, q));
  const out = {};
  if (list.length < 3) return out;
  const first = list[0];
  const last = list[list.length - 1];
  const span = last.box[a + 2] - first.box[a];
  const sizes = list.reduce((n, i) => n + (i.box[a + 2] - i.box[a]), 0);
  const gap = (span - sizes) / (list.length - 1);
  let at = first.box[a] + (first.box[a + 2] - first.box[a]) + gap;
  for (const it of list.slice(1, -1)) {
    const p = shifted(it, Math.round(at - it.box[a]), a, grid);
    if (p[a] !== it.pose[a]) out[it.key] = p;
    at += it.box[a + 2] - it.box[a] + gap;
  }
  return out;
}

/**
 * Put the picks in a row ("row": along x) or a column ("col": along y): in order of their centres (ties by key), the
 * courtyard gap `gap` (nm) apart, centres of the cross axis on the first part's. Origins are on the grid; the pitch
 * only grows when a position is rounded, so the gap is kept.
 */
export function handRowCol(items, mode, grid = 0, gap = 0) {
  const a = mode === "row" ? 0 : 1;
  const b = 1 - a;
  const list = [...items].sort((p, q) => centreOf(p.box, a) - centreOf(q.box, a) || byKey(p, q));
  const out = {};
  if (list.length < 2) return out;
  const cross = centreOf(list[0].box, b);
  let at = list[0].box[a];
  for (const it of list) {
    const want = [0, 0];
    want[a] = at - it.box[a];
    want[b] = Math.round(cross - centreOf(it.box, b));
    const p = [...it.pose];
    p[a] = grid > 0 ? zero(Math.ceil((it.pose[a] + want[a]) / grid) * grid) : it.pose[a] + want[a];
    p[b] = handSnap(it.pose[b] + want[b], grid);
    if (!samePose(p, it.pose)) out[it.key] = p;
    at = it.box[a + 2] + (p[a] - it.pose[a]) + gap;
  }
  return out;
}

/**
 * A stale draft against the group as the board is now (`rows`: the member rows of a fresh hand detail). `same`: touched
 * keys that stand where they stood; `changed`: touched keys that moved on the board `{key, mine, board}`; `left`: touched
 * keys that are no longer members; `base`: the new base poses; `quiet`: nothing touched changed or left.
 */
export function handStale(draft, rows) {
  const base = handBaseOf(rows);
  const touched = [...new Set(draft.steps.flatMap((s) => Object.keys(s.moves)))].sort();
  const now = handPoses(draft);
  const same = [];
  const changed = [];
  const left = [];
  for (const k of touched) {
    if (!base[k]) left.push(k);
    else if (samePose(base[k], draft.base[k])) same.push(k);
    else changed.push({ key: k, mine: now[k], board: base[k] });
  }
  return { same, changed, left, base, quiet: !changed.length && !left.length };
}

/** The draft laid on a new base: keys in `drop` lose every move (empty steps go); a pose now equal to the board's goes too. */
export function handRebase(draft, base, drop = [], hashes = {}) {
  const gone = new Set(drop);
  const clean = (s) => {
    const moves = Object.fromEntries(Object.entries(s.moves).filter(([k, p]) => !gone.has(k) && base[k] && !samePose(p, base[k])));
    return Object.keys(moves).length ? { ...s, moves } : null;
  };
  return {
    ...draft, base, base_state_hash: hashes.state ?? draft.base_state_hash, base_plan_hash: hashes.plan ?? draft.base_plan_hash,
    steps: draft.steps.map(clean).filter(Boolean), undone: draft.undone.map(clean).filter(Boolean),
  };
}

/** The saved draft text (`v: 1`) or null; a draft with another version is dropped by the caller. */
export function handDraftParse(text) {
  if (!text) return { draft: null, dropped: false };
  try {
    const d = JSON.parse(text);
    if (!d || typeof d !== "object") return { draft: null, dropped: true };
    if (d.v !== HAND_DRAFT_VERSION) return { draft: null, dropped: true };
    if (!d.cluster || typeof d.base !== "object" || !Array.isArray(d.steps) || !Array.isArray(d.undone)) return { draft: null, dropped: true };
    return { draft: d, dropped: false };
  } catch {
    return { draft: null, dropped: true };
  }
}

/**
 * The ghosts of a Suggest result (`result`: the job result with `preview.moves` of the placer). A ghost is the pose the
 * part would stand at: the board's pose plus the move (mm to nm once). `members`: hand detail rows. `{key, ref, pose,
 * move}` sorted by ref; `move` as `ghostBoxes` takes it.
 */
export function handGhosts(result, members, base) {
  const byRef = new Map((members ?? []).filter((m) => m.t === "m").map((m) => [m.ref, m.key ?? m.sid]));
  const byBox = new Map((members ?? []).filter((m) => m.t === "m").map((m) => [m.ref, m.box_mm]));
  const out = [];
  for (const mv of result?.preview?.moves ?? []) {
    const key = byRef.get(mv.ref);
    const p = key ? base[key] : null;
    if (!p) continue;
    const box = byBox.get(mv.ref);
    // the move is a shift of the part's centre as it stood when the job started; a part that moved since gets no ghost
    if (!box || Math.abs((box[0] + box[2]) / 2 - mv.from_mm[0]) > 0.002 || Math.abs((box[1] + box[3]) / 2 - mv.from_mm[1]) > 0.002) continue;
    const dx = Math.round((mv.to_mm[0] - mv.from_mm[0]) * NM);
    const dy = Math.round((mv.to_mm[1] - mv.from_mm[1]) * NM);
    out.push({
      key, ref: mv.ref, pose: [p[0] + dx, p[1] + dy, handNormRot(mv.rot_to * 1000)],
      move: { ref: mv.ref, from: mv.from_mm, to: mv.to_mm, rotFrom: mv.rot_from, rotTo: mv.rot_to },
    });
  }
  return out.sort((a, b) => (a.ref < b.ref ? -1 : a.ref > b.ref ? 1 : 0));
}

/** The part to pick for `[` (-1) / `]` (+1): natural ref order, wrapping; the first / last one when none is picked. */
export function handStepPick(members, current, dir) {
  const list = [...(members ?? [])].sort((a, b) => a.ref.localeCompare(b.ref, "en", { numeric: true }) || (a.key < b.key ? -1 : 1));
  if (!list.length) return null;
  const at = list.findIndex((m) => (m.key ?? m.sid) === current);
  const i = at < 0 ? (dir > 0 ? 0 : list.length - 1) : (at + dir + list.length) % list.length;
  return list[i].key ?? list[i].sid;
}

// ---- placement per group: choices, ops and the whole-run switch (Assembly and Plan tabs) ---------------------------

/** The values a person may give a group: "" inherits (the key is removed), the others are the stored values. */
export const PLACEMENT_VALUES = Object.freeze(["", "ai", "person", "person_inside"]);

/**
 * `set` ops that give group `id` the own placement `value` ("" or null: inherit). Nothing when it is the value
 * already. `groups`: [{id, parent, placement}], own values only.
 */
export function placementOps(groups, id, value) {
  const g = groups.find((x) => x.id === id);
  const next = value || null;
  if (!g || !PLACEMENT_VALUES.includes(value ?? "") || (g.placement ?? null) === next) return [];
  return [{ op: "set", cluster: id, fields: { placement: next } }];
}

/**
 * The whole-run choice as ops. "ai": every own placement is removed (the run places everything); "person": every top
 * group is set to `person` and the own values below it are removed, so the person places all of it. Anything else
 * is "per group": no ops, the person uses the column.
 */
export function placementAllOps(groups, mode) {
  const top = (g) => g.parent === null || g.parent === undefined || !groups.some((x) => x.id === g.parent);
  if (mode === "ai") return groups.filter((g) => g.placement).map((g) => ({ op: "set", cluster: g.id, fields: { placement: null } }));
  if (mode !== "person") return [];
  return groups.flatMap((g) => {
    const want = top(g) ? "person" : null;
    return (g.placement ?? null) === want ? [] : [{ op: "set", cluster: g.id, fields: { placement: want } }];
  });
}

/** "ai" (no group is a person's), "person" (every top group is), else "group". Empty plan: "ai". */
export function placementMode(groups) {
  if (!groups.some((g) => g.placement && g.placement !== "ai")) return "ai";
  const top = groups.filter((g) => g.parent === null || g.parent === undefined || !groups.some((x) => x.id === g.parent));
  const clean = groups.every((g) => !g.placement || top.includes(g));
  return clean && top.every((g) => g.placement === "person") ? "person" : "group";
}

/** The effective placement of group `id`: its own value, else the nearest ancestor's, else "ai". */
export function placementEff(groups, id) {
  const by = new Map(groups.map((g) => [g.id, g]));
  for (let cur = by.get(id), n = 0; cur && n < 1000; cur = by.get(cur.parent), n++) if (cur.placement) return cur.placement;
  return "ai";
}

// ---- assembly picture: floor ghosts, region drag, slack halo (lengths in int nm, mm only at the edges) ----------

export const REGION_SNAP_NM = 100000; // 0.1 mm
export const REGION_MIN_NM = 500000; // a region keeps at least 0.5 mm each way
const nmOf = (mm) => Math.round(Number(mm) * 1e6);
const snapNm = (v) => Math.round(v / REGION_SNAP_NM) * REGION_SNAP_NM;
const mmOfNm = (nm) => Math.round(nm / 1000) / 1000; // 3 dp

/** The box `[x0, y0, x1, y1]` in nm round a polygon given in mm, or null for fewer than three points. */
export function polygonBoxNm(points) {
  if (!Array.isArray(points) || points.length < 3) return null;
  const xs = points.map((p) => nmOf(p[0]));
  const ys = points.map((p) => nmOf(p[1]));
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}

/**
 * One ghost per candidate of a floor card: the staged cluster's box (its body on the board picture) set down at the
 * candidate's `at_mm`, numbered as in the candidates table. The box is drawn centred on `at`, the same size as the
 * body now; it shows where the cluster would land, the preview after a click shows the parts exactly.
 */
export function floorGhosts(meta, bodyPoints, candidates, width, chosen = null) {
  const b = polygonBoxNm(bodyPoints);
  if (!b || !meta?.frame) return [];
  const hw = Math.floor((b[2] - b[0]) / 2);
  const hh = Math.floor((b[3] - b[1]) / 2);
  return (candidates || []).filter((c) => Array.isArray(c.at_mm)).map((c) => {
    const cx = nmOf(c.at_mm[0]);
    const cy = nmOf(c.at_mm[1]);
    const box = boxOnPicture(meta, [(cx - hw) / 1e6, (cy - hh) / 1e6, (cx + hw) / 1e6, (cy + hh) / 1e6], width);
    return { i: c.i, box, rot: c.rot_deg ?? 0, chosen: c.i === chosen, bad: (c.new_hard ?? 0) > 0 };
  });
}

/** Picture pixels to board mm for a pointer movement (the picture may be mirrored). */
export function pictureDeltaMm(meta, width, dx, dy) {
  const [, , vw] = meta.frame.view_box;
  const k = vw / width;
  return [(meta.frame.mirror ? -dx : dx) * k, dy * k];
}

const polyOf = (b) => [[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]]].map((p) => [mmOfNm(p[0]), mmOfNm(p[1])]);

/** Whether a region shape is an axis-aligned rectangle (the only kind whose corners can be dragged). */
export function regionIsRect(shape) {
  const p = shape?.points_mm;
  if (!Array.isArray(p) || p.length !== 4 || shape.edge_band) return false;
  return p.every((a, i) => { const n = p[(i + 1) % 4]; return a[0] === n[0] || a[1] === n[1]; });
}

/** The `propose_assembly` body that stores a region at `box` (nm) with the plan hash it was read at. */
function regionBody(shape, polygon, planHash) {
  const region = { id: shape.id, polygon_mm: polygon };
  if (typeof shape.domain === "string") region.domain = shape.domain;
  const out = { ops: [{ op: "set_region", region }] };
  if (planHash) out.expected_plan_hash = planHash;
  return out;
}

/**
 * The op for dragging a region: `mode` "move" shifts it (every polygon), "nw" / "ne" / "sw" / "se" move one corner of
 * a rectangle. `dxMm` / `dyMm` is the pointer movement in board mm. Edges snap to 0.1 mm; null when the drag does not apply.
 */
export function regionDragOp(shape, mode, dxMm, dyMm, planHash) {
  const b = polygonBoxNm(shape?.points_mm);
  if (!b || shape.edge_band) return null;
  if (mode === "move") {
    const dx = snapNm(b[0] + nmOf(dxMm)) - b[0];
    const dy = snapNm(b[1] + nmOf(dyMm)) - b[1];
    const polygon = shape.points_mm.map((p) => [mmOfNm(nmOf(p[0]) + dx), mmOfNm(nmOf(p[1]) + dy)]);
    return regionBody(shape, polygon, planHash);
  }
  if (!regionIsRect(shape) || !/^[ns][we]$/.test(mode)) return null;
  const n = [...b];
  if (mode[1] === "w") n[0] = Math.min(snapNm(b[0] + nmOf(dxMm)), b[2] - REGION_MIN_NM);
  else n[2] = Math.max(snapNm(b[2] + nmOf(dxMm)), b[0] + REGION_MIN_NM);
  if (mode[0] === "n") n[1] = Math.min(snapNm(b[1] + nmOf(dyMm)), b[3] - REGION_MIN_NM);
  else n[3] = Math.max(snapNm(b[3] + nmOf(dyMm)), b[1] + REGION_MIN_NM);
  return regionBody(shape, polyOf(n), planHash);
}

/** x, y, w, h of a rectangle region in mm (3 dp) for the keyboard fields, or null. */
export function regionFields(shape) {
  const b = regionIsRect(shape) ? polygonBoxNm(shape.points_mm) : null;
  return b ? { x: mmOfNm(b[0]), y: mmOfNm(b[1]), w: mmOfNm(b[2] - b[0]), h: mmOfNm(b[3] - b[1]) } : null;
}

/** The op for typed x / y / w / h of a rectangle region (same snapping and minimum as the drag); null when a field is not a number. */
export function regionFieldsOp(shape, f, planHash) {
  if (!regionIsRect(shape)) return null;
  const v = ["x", "y", "w", "h"].map((k) => Number(f?.[k]));
  if (v.some((n) => !Number.isFinite(n)) || f.x === "" || f.y === "" || f.w === "" || f.h === "") return null;
  const x0 = snapNm(nmOf(v[0]));
  const y0 = snapNm(nmOf(v[1]));
  const x1 = x0 + Math.max(REGION_MIN_NM, snapNm(nmOf(v[2])));
  const y1 = y0 + Math.max(REGION_MIN_NM, snapNm(nmOf(v[3])));
  return regionBody(shape, polyOf([x0, y0, x1, y1]), planHash);
}

/** The slack in mm after dragging the halo's edge `outwardMm` outward from `slackMm`: 0.1 mm steps within 0 to the maximum. */
export function slackFromDrag(slackMm, outwardMm) {
  const nm = Math.round((nmOf(slackMm) + nmOf(outwardMm)) / REGION_SNAP_NM) * REGION_SNAP_NM;
  return Math.min(SLACK_MAX_MM, Math.max(0, nm / 1e6));
}

/** The halo of a cluster: its body box grown by the slack (picture pixels), or null. */
export function slackHalo(meta, bodyPoints, slackMm, width) {
  const b = polygonBoxNm(bodyPoints);
  if (!b || !meta?.frame) return null;
  const g = nmOf(slackMm);
  return boxOnPicture(meta, [(b[0] - g) / 1e6, (b[1] - g) / 1e6, (b[2] + g) / 1e6, (b[3] + g) / 1e6], width);
}

/** The `propose_assembly` body that sets or clears a cluster's `ask_person` flag. */
export function askPersonOp(cluster, on, planHash) {
  const out = { ops: [{ op: "set", cluster, fields: { ask_person: !!on } }] };
  if (planHash) out.expected_plan_hash = planHash;
  return out;
}

// ---- placement colour map (read only layer; response shape of the daemon's placement-map route) ---------------
// The view is the engine body in int nm plus `session` and `draft_hash`: {state_hash, draft_hash, ref, pitch_nm,
// i0, j0, nx, ny, state[], colour[], dc[], dm[], ds[], dh[], hard_down[], here, clip, exact: [[cell, why]],
// not_repriced[], pitch_raised_from, counts?}. Arrays are row-major, j ascending then i ascending. A compact
// `rows` form (one char per cell) is accepted in place of `state` / `colour`. Floats appear only in drawing.

/** ColorBrewer 2.0: blue half of 9-class RdBu, orange half of 9-class PuOr; index 4 (no change) is not filled. */
export const MAP_PALETTE = Object.freeze(["#2166ac", "#4393c3", "#92c5de", "#d1e5f0", "", "#fee0b6", "#fdb863", "#e08214", "#b35806"]);
export const MAP_STATE = Object.freeze({ none: 0, off: 1, predicted: 2, exact: 3 });
export const MAP_OPACITY = Object.freeze({ exact: 0.7, predicted: 0.3, stale: 0.15, hatchPredicted: 0.5, hatchExact: 1 });
/** The route of the daemon, relative to the session. 404 and 501 mean the daemon has no map. */
export const MAP_ROUTE = "placement-map";

/** The colour index 0..8 of a SOFT change `ds` (int) for `clip` (int), as the engine's colour_index. */
export function mapColour(ds, clip) {
  if (!ds || !clip) return 4;
  const a = Math.min(Math.abs(ds), clip);
  const k = 64 * a <= clip ? 1 : 16 * a <= clip ? 2 : 4 * a <= clip ? 3 : 4;
  return ds < 0 ? 4 - k : 4 + k;
}

/**
 * Row strings to cells. `0`-`8` predicted colour, `a`-`i` exact colour, `x` HARD-up predicted, `X` HARD-up exact,
 * `+` HARD-down, `.` not computed, space off board. Gives {nx, ny, state[], colour[], up[], down[]}.
 */
export function mapDecodeRows(rows) {
  const list = Array.isArray(rows) ? rows : [];
  const ny = list.length;
  const nx = list.reduce((m, r) => Math.max(m, String(r).length), 0);
  const out = { nx, ny, state: [], colour: [], up: [], down: [] };
  for (const r of list) {
    const row = String(r).padEnd(nx, " ");
    for (const ch of row) {
      let s = MAP_STATE.off, c = 4, up = false, down = false;
      if (ch >= "0" && ch <= "8") { s = MAP_STATE.predicted; c = ch.charCodeAt(0) - 48; }
      else if (ch >= "a" && ch <= "i") { s = MAP_STATE.exact; c = ch.charCodeAt(0) - 97; }
      else if (ch === "x") { s = MAP_STATE.predicted; up = true; }
      else if (ch === "X") { s = MAP_STATE.exact; up = true; }
      else if (ch === "+") { s = MAP_STATE.predicted; c = 0; down = true; }
      else if (ch === ".") s = MAP_STATE.none;
      out.state.push(s);
      out.colour.push(c);
      out.up.push(up);
      out.down.push(down);
    }
  }
  return out;
}

const isIntList = (a) => Array.isArray(a) && a.every(Number.isInteger);

/** Is a response usable as a map view? (shape check only; nothing is repaired). */
export function mapValid(v) {
  if (!v || typeof v !== "object" || !Number.isInteger(v.nx) || !Number.isInteger(v.ny) || v.nx < 1 || v.ny < 1) return false;
  if (!Number.isInteger(v.pitch_nm) || v.pitch_nm <= 0 || !Number.isInteger(v.i0) || !Number.isInteger(v.j0)) return false;
  const n = v.nx * v.ny;
  if (Array.isArray(v.rows)) return v.rows.length === v.ny;
  return isIntList(v.state) && isIntList(v.colour) && v.state.length === n && v.colour.length === n;
}

/** The cells of a view in row-major order: {col, row, state, colour, up, down, dc, dm, ds, dh, here, why}. */
export function mapCells(v) {
  if (!mapValid(v)) return [];
  const n = v.nx * v.ny;
  const dec = Array.isArray(v.rows) ? mapDecodeRows(v.rows) : null;
  const down = new Set(v.hard_down ?? []);
  const why = new Map((v.exact ?? []).map((e) => [e[0], e[1]]));
  const at = (a, k) => (Array.isArray(a) ? a[k] ?? 0 : 0);
  const cells = [];
  for (let k = 0; k < n; k++) {
    const colour = dec ? dec.colour[k] : v.colour[k];
    const state = dec ? dec.state[k] : v.state[k];
    const up = dec ? dec.up[k] : colour < 0 || at(v.dc, k) > 0 || (at(v.dc, k) === 0 && at(v.dm, k) > 0);
    const isDown = dec ? dec.down[k] : down.has(k);
    cells.push({
      col: k % v.nx, row: Math.floor(k / v.nx), state, colour: colour < 0 ? 4 : colour, up: up && state >= MAP_STATE.predicted, down: isDown,
      dc: at(v.dc, k), dm: at(v.dm, k), ds: at(v.ds, k), dh: at(v.dh, k), here: v.here === k, why: why.get(k) ?? [],
    });
  }
  return cells;
}

/** Box of a cell in mm, [x0, y0, x1, y1] in the KiCad frame, to hand to boxOnPicture. Division only here. */
export function mapCellBox(v, col, row) {
  const p = v.pitch_nm;
  const cx = (v.i0 + col) * p;
  const cy = (v.j0 + row) * p;
  return [(cx - p / 2) / 1e6, (cy - p / 2) / 1e6, (cx + p / 2) / 1e6, (cy + p / 2) / 1e6];
}

/** Centre of a cell in int nm (a hand-snap point). */
export const mapCellCentre = (v, col, row) => [(v.i0 + col) * v.pitch_nm, (v.j0 + row) * v.pitch_nm];

/** Legend numbers and notes of a view; texts are made by the caller. */
export function mapLegend(v) {
  const cells = mapCells(v);
  const counts = { exact: 0, predicted: 0, hard: 0, none: 0, off: 0 };
  for (const c of cells) {
    if (c.state === MAP_STATE.exact) counts.exact++;
    else if (c.state === MAP_STATE.predicted) counts.predicted++;
    else if (c.state === MAP_STATE.none) counts.none++;
    else counts.off++;
    if (c.up) counts.hard++;
  }
  const clip = Number.isInteger(v?.clip) ? v.clip : 0;
  return {
    counts,
    clipText: (clip / 1e6).toFixed(6).replace(/\.?0+$/, ""),
    notRepriced: [...(v?.not_repriced ?? [])].sort(),
    raisedFromMm: Number.isInteger(v?.pitch_raised_from) ? v.pitch_raised_from / 1e6 : null,
    pitchMm: v?.pitch_nm / 1e6,
  };
}

/** A map is stale when the board state or the draft moved on since it was made. */
export function mapStale(v, stateHash, draftHash = "") {
  if (!v) return false;
  return (v.state_hash || "") !== (stateHash || "") || (v.draft_hash || "") !== (draftHash || "");
}

/** The route said it has no map (old daemon): 404 or 501. */
export const mapUnavailable = (status) => status === 404 || status === 501;

/** Words for a cell's tooltip as numbers: [x_mm, y_mm, ΔHARD count, ΔHARD mm, ΔSOFT, Δshaping] (6 decimals). */
export function mapCellFacts(v, c) {
  const [x, y] = mapCellCentre(v, c.col, c.row);
  return { x: (x / 1e6).toFixed(3), y: (y / 1e6).toFixed(3), dc: c.dc, dm: (c.dm / 1e6).toFixed(3), ds: (c.ds / 1e6).toFixed(6), dh: (c.dh / 1e6).toFixed(6) };
}

// ---- placement variants panel: rows, keys, pictures from the daemon's variants documents ---------------
// The daemon's table row: {id, rank, label, strategy, status, hard, hard_mag, soft, moved, coarse_open, basis,
// route?: {completion, vias, open}, error?}; a failed row has null numbers and its reason in `error`. A route document: {coarse, rudy: {tile_mm, grid: [nx, ny], origin_mm, util_permille},
// full: null | {completion, vias, layers, tracks: [[layer_i, x0, y0, x1, y1, w]], open: [[net, x0, y0, x1, y1]]}}.

/** The valid rows of a variants answer (an array, possibly empty). */
export function varRows(doc) {
  const rows = Array.isArray(doc?.rows) ? doc.rows : [];
  return rows.filter((r) => r && typeof r.id === "string" && Number.isFinite(r.rank));
}

export const VAR_COLUMNS = Object.freeze(["rank", "label", "strategy", "hard", "soft", "moved", "coarse_open", "completion", "vias", "open"]);

const VAR_NUMBERS = Object.freeze(["hard", "hard_mag", "soft", "moved", "coarse_open"]);

/**
 * One cell value of a row for sorting and showing; null when the row has no such number (a route not made, or a
 * candidate that did not finish: it has no score, so it is never shown as clean nor sorted first).
 */
export function varCell(row, col) {
  if (col === "completion" || col === "vias" || col === "open") return row.route && Number.isFinite(row.route[col]) ? row.route[col] : null;
  if (row.status === "failed" && VAR_NUMBERS.includes(col)) return null;
  const v = row[col];
  return v === undefined ? null : v;
}

/** Rows sorted by a column (`dir` 1 up, -1 down); empty cells last, ties by rank. Failed variants sort last on rank. */
export function varSort(rows, col = "rank", dir = 1) {
  const key = VAR_COLUMNS.includes(col) ? col : "rank";
  return rows.slice().sort((a, b) => {
    const x = varCell(a, key);
    const y = varCell(b, key);
    if (x === null && y === null) return a.rank - b.rank;
    if (x === null) return 1;
    if (y === null) return -1;
    const c = typeof x === "string" ? x.localeCompare(y) : x - y;
    return c !== 0 ? c * dir : a.rank - b.rank;
  });
}

/** `completion` is 0..1 or a percent already; the table shows a whole percent. */
export const varPercent = (c) => (Number.isFinite(c) ? `${Math.round(c <= 1 ? c * 100 : c)}%` : "");

/** Next selected index for an arrow step, clamped. */
export const varStep = (sel, n, delta) => (n <= 0 ? -1 : Math.min(n - 1, Math.max(0, (sel < 0 ? 0 : sel) + delta)));

/**
 * The action of a key while the Variants panel has focus, or null (let it be). Plain keys only: with Ctrl, Alt or Meta
 * nothing here, so browser shortcuts keep working. `typing` is true in an input or select.
 */
export function varKeyAction(e, typing = false) {
  if (typing || e.ctrlKey || e.altKey || e.metaKey) return null;
  const k = e.key;
  if (k === "ArrowDown" || k === "j" || k === "J") return { act: "step", by: 1 };
  if (k === "ArrowUp" || k === "k" || k === "K") return { act: "step", by: -1 };
  if (/^[1-9]$/.test(k)) return { act: "jump", at: Number(k) - 1 };
  if (k === " " || k === "Spacebar") return { act: "toB" };
  if (k === "Enter") return { act: "preview" };
  if (k === "Escape") return { act: "discard" };
  const l = k.length === 1 ? k.toLowerCase() : "";
  const map = { x: "swap", t: "tracks", c: "heat", n: "ratsnest", d: "diff", r: "route" };
  return map[l] ? { act: map[l] } : null;
}

const rotBox = (b, ox, oy, turns) => {
  let [x0, y0, x1, y1] = [b[0] - ox, b[1] - oy, b[2] - ox, b[3] - oy];
  for (let i = 0; i < ((turns % 4) + 4) % 4; i += 1) [x0, y0, x1, y1] = [-y1, x0, -y0, x1];
  return [x0 + ox, y0 + oy, x1 + ox, y1 + oy];
};

/**
 * Part boxes (mm) of a variant: every board footprint at its place, a moved one with its box centred on the move's
 * pose (the daemon's pose is the part origin; the picture is a picture, the numbers are the daemon's).
 * `moves`: [{id, pose: [x_mm, y_mm, rot_deg]}]. Returns [{id, ref, box, moved, locked, from}] with `from` the box
 * before the move (moved parts only).
 */
export function varBoxes(footprints, moves) {
  const by = new Map((Array.isArray(moves) ? moves : []).map((m) => [m.id, m.pose]));
  const out = [];
  for (const f of Array.isArray(footprints) ? footprints : []) {
    const b = f?.bbox_mm;
    if (!Array.isArray(b) || b.length < 4) continue;
    const p = by.get(f.id);
    if (!p) {
      out.push({ id: f.id, ref: f.ref, box: b, moved: false, locked: !!f.locked });
      continue;
    }
    const w = b[2] - b[0];
    const h = b[3] - b[1];
    const turn = Math.round((Number(p[2]) || 0) / 90);
    const sw = turn % 2 !== 0 ? [h, w] : [w, h];
    out.push({ id: f.id, ref: f.ref, box: [p[0] - sw[0] / 2, p[1] - sw[1] / 2, p[0] + sw[0] / 2, p[1] + sw[1] / 2], moved: true, locked: !!f.locked, from: b });
  }
  return out;
}

/** [x, y, w, h] around every box and the optional outline box, with a margin. */
export function varViewBox(boxes, outline = null, margin = 2) {
  const all = boxes.map((b) => b.box).concat(Array.isArray(outline) && outline.length >= 4 ? [outline] : []);
  if (!all.length) return [0, 0, 100, 100];
  const x0 = Math.min(...all.map((b) => b[0])) - margin;
  const y0 = Math.min(...all.map((b) => b[1])) - margin;
  const x1 = Math.max(...all.map((b) => b[2])) + margin;
  const y1 = Math.max(...all.map((b) => b[3])) + margin;
  return [x0, y0, Math.max(1, x1 - x0), Math.max(1, y1 - y0)];
}

/** Ghost track segments of a routing preview: [{layer, x0, y0, x1, y1, w}] (mm); none without a full route. */
export function varGhostTracks(route) {
  const f = route?.full;
  if (!f || !Array.isArray(f.tracks)) return [];
  const layers = Array.isArray(f.layers) ? f.layers : [];
  return f.tracks.filter((t) => Array.isArray(t) && t.length >= 6).map((t) => ({ layer: layers[t[0]] ?? String(t[0]), x0: t[1], y0: t[2], x1: t[3], y1: t[4], w: t[5] }));
}

/** Open connections of a full route as segments [{net, x0, y0, x1, y1}]. */
export function varOpenLines(route) {
  const o = route?.full?.open;
  return Array.isArray(o) ? o.filter((l) => Array.isArray(l) && l.length >= 5).map((l) => ({ net: l[0], x0: l[1], y0: l[2], x1: l[3], y1: l[4] })) : [];
}

/** Heat tiles of the RUDY grid worth drawing: level 1 from 50 % use, 2 from 80 %, 3 from 100 % (a number of permille). */
export function varHeatTiles(route) {
  const r = route?.rudy;
  if (!r || !Array.isArray(r.grid) || !Array.isArray(r.util_permille) || !Array.isArray(r.origin_mm)) return [];
  const [nx] = r.grid;
  const tile = Number(r.tile_mm);
  if (!(nx > 0) || !(tile > 0)) return [];
  const out = [];
  r.util_permille.forEach((u, i) => {
    const level = u >= 1000 ? 3 : u >= 800 ? 2 : u >= 500 ? 1 : 0;
    if (level) out.push({ x: r.origin_mm[0] + (i % nx) * tile, y: r.origin_mm[1] + Math.floor(i / nx) * tile, w: tile, level, util: u });
  });
  return out;
}

/** Connections named by force-closed entries, each net counted once (the entry count when that is 0): the CLI's rule. */
export function varForcedCount(items) {
  const perNet = new Map();
  for (const it of items) if (it.net != null) perNet.set(it.net, Number(it.connections) || 0);
  let sum = 0;
  for (const n of perNet.values()) sum += n;
  return sum || items.length;
}

/** Under a picture: what the routing preview knows ("coarse" without a full route). */
export function varRouteLine(row, route) {
  const f = route?.full;
  if (f) {
    const items = Array.isArray(f.force_closed) ? f.force_closed : [];
    const more = Number(f.force_closed_more) || 0;
    const total = Number(row?.route?.force_closed) || 0;
    // the row counts every entry (connections); the document keeps only the first few
    const forced = more > 0 && total > 0 ? total : varForcedCount(items) || total;
    return { kind: "full", completion: f.completion, vias: Array.isArray(f.vias) ? f.vias.length : f.vias, open: Array.isArray(f.open) ? f.open.length : f.open, stale: !!route.stale, forced, forcedItems: items, forcedMore: more };
  }
  if (row?.route) return { kind: "full", completion: row.route.completion, vias: row.route.vias, open: row.route.open, stale: false, forced: Number(row.route.force_closed) || 0, forcedItems: [], forcedMore: 0 };
  // `note`: why the set made no full route of this candidate (the route document's full_note), or ""
  const note = typeof route?.full_note === "string" ? route.full_note : "";
  return { kind: "coarse", open: route?.coarse?.open ?? row?.coarse_open ?? null, stale: !!route?.stale, forced: 0, forcedItems: [], forcedMore: 0, note };
}

/**
 * The last variants job of the scope when it failed, from `body.failed_job`: {what: "run" | "route", code, message,
 * reason, parts}; null when there is none. `reason` and `parts` come from the refusal's details.
 */
export function varFailedJob(doc) {
  const f = doc?.body?.failed_job;
  if (!f || typeof f !== "object") return null;
  const d = f.details && typeof f.details === "object" ? f.details : {};
  const parts = Array.isArray(d.parts) ? d.parts.map(String) : d.parts && typeof d.parts === "object" ? Object.values(d.parts).flat().map(String) : [];
  const kept = Array.isArray(d.kept) ? d.kept.filter((k) => k && typeof k.cluster === "string").map((k) => k.cluster) : [];
  return {
    what: f.what === "route" ? "route" : "run",
    code: String(f.code || "failed"),
    message: String(f.message || ""),
    reason: typeof d.reason === "string" ? d.reason : "",
    parts: parts.concat(kept).slice(0, 12),
  };
}

/** The board as it is, from the table answer's `body.reference`, as a row-shaped object; null when the set has none. */
export function varReference(doc) {
  const r = doc?.body?.reference;
  if (!r || typeof r !== "object") return null;
  return { label: String(r.label ?? ""), hard: r.hard ?? null, soft: r.soft ?? null, coarse_open: r.coarse_open ?? null, moved: 0 };
}

const VAR_KEPT_REASONS = Object.freeze(["copper", "hand_group", "invalid_plan"]);

/** Groups the runs left in place, from `body.kept`: [{cluster, reason}] (reason is the daemon's code, or "other"). */
export function varKept(doc) {
  const k = Array.isArray(doc?.body?.kept) ? doc.body.kept : [];
  return k
    .filter((x) => x && typeof x.cluster === "string" && x.cluster)
    .map((x) => ({ cluster: x.cluster, reason: VAR_KEPT_REASONS.includes(x.reason) ? x.reason : "other" }));
}

/**
 * Coupled runs of a variant's routed copy that the lint passes but does not judge, from the route document's
 * `full.needs_sim` (first 50) and `full.needs_sim_more` (how many came after those). `total` counts both.
 * Items: [{rule, victim, aggressor, coupledMm, allowMm, gapMm}]; null when there is no full route to ask.
 */
export function varNeedsSim(route) {
  const f = route?.full;
  if (!f || (f.needs_sim === undefined && f.needs_sim_more === undefined)) return null; // an older document has no list: say nothing
  const raw = Array.isArray(f.needs_sim) ? f.needs_sim : [];
  const mm = (nm) => (Number.isFinite(nm) ? Math.round(nm / 1e3) / 1e3 : null);
  const items = raw
    .filter((x) => x && typeof x.rule === "string")
    .map((x) => ({ rule: x.rule, victim: x.victim ?? "", aggressor: x.aggressor ?? "", coupledMm: mm(x.coupled_nm), allowMm: mm(x.allow_nm), gapMm: mm(x.gap_nm) }));
  const more = Math.max(0, Number(f.needs_sim_more) || 0);
  return { items, more, total: items.length + more };
}

/** Why a pick or a preview was refused: {code, reason, parts, hardBefore, hardAfter}; every field optional text. No override exists. */
export function varRefusal(e) {
  const d = e?.details && typeof e.details === "object" ? e.details : {};
  const parts = d.parts && typeof d.parts === "object" ? Object.values(d.parts).flat().map(String) : [];
  const found = Array.isArray(d.new_hard) ? d.new_hard : Array.isArray(d.findings) ? d.findings : [];
  return {
    code: e?.code || "error",
    reason: typeof d.reason === "string" ? d.reason : "",
    parts: parts.slice(0, 12),
    hardBefore: d.hard_before ?? null,
    hardAfter: d.hard_after ?? null,
    found: found.slice(0, 8).map((f) => (typeof f === "string" ? f : `${f.rule ?? f.id ?? "?"}${f.refs?.length ? ` ${f.refs.join(", ")}` : ""}`)),
    message: String(e?.message || ""),
    stale: e?.code === "stale_state",
  };
}

/** The set is stale (body.stale), or its base state differs from the window's current state hash. */
export const varStale = (doc, stateHash) => !!doc?.body?.stale || (!!doc?.body?.base?.state_hash && !!stateHash && doc.body.base.state_hash !== stateHash);

/** The next page request of a variant's moves, or null: the daemon's page.next_cursor is `<id>.<offset>`. */
export const varNextPage = (doc) => (typeof doc?.page?.next_cursor === "string" ? doc.page.next_cursor : null);
