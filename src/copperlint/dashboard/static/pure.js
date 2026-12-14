// Pure logic of the live UI: no DOM, no network, no clock. Tested with node (tests/js).

export const fmt = (n, d = 3) => (typeof n === "number" && Number.isFinite(n) ? String(Number(n.toFixed(d))) : "-");

export const PAGE_SIZE = 25;
export const REPORT_PAGE = 500;
export const MAX_REPORT_PAGES = 20;
export const LOG_KEEP = 400;

// ---- connection ----------------------------------------------------------------------------------------

const CONNECTION = {
  connected: ["Connected to KiCad", "ok"],
  busy: ["KiCad busy", "warn"],
  no_board: ["No board open in KiCad", "warn"],
  disconnected: ["KiCad disconnected", "bad"],
  reconnecting: ["Reconnecting to KiCad", "warn"],
  offline: ["Offline copy (no KiCad)", "idle"],
  report: ["Saved report (read only)", "idle"],
  unavailable: ["KiCad unavailable", "bad"],
};

/** What the always-visible connection badge shows. `stream` is the state of the event stream. */
export function connectionView(info, stream) {
  if (stream === "signed_out") return { label: "Signed out", level: "bad", detail: "This window's login was ended in Active logins. Start again from KiCad or run copperlint app." };
  if (stream === "expired") return { label: "Login expired", level: "bad", detail: "Start again from KiCad or run copperlint app." };
  if (stream === "gone") return { label: "Daemon stopped", level: "bad", detail: "The copperlint daemon is not running." };
  const lost = stream === "lost" || stream === "connecting";
  if (!info) return { label: lost ? "Connecting to copperlint" : "No session", level: lost ? "warn" : "idle", detail: "" };
  const [label, level] = CONNECTION[info.connection] ?? [String(info.connection ?? "unknown"), "warn"];
  const parts = [];
  if (lost) parts.push("event stream lost, reconnecting");
  if (info.agents?.paused) parts.push("agents paused");
  if (info.agents?.escalated) parts.push("agent escalated");
  if (info.queued_commands) parts.push(`${info.queued_commands} queued`);
  if (info.base_file_changed) parts.push("board file changed on disk");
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
  if (!points.length) return "No history yet";
  const a = points[0], b = points[points.length - 1];
  return `${points.length} points. HARD ${a.hard} to ${b.hard}, soft cost ${fmt(a.soft_cost, 2)} to ${fmt(b.soft_cost, 2)}`;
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
  { key: "tier", label: "Tier", get: (v) => v.tier },
  { key: "rule", label: "Rule", get: (v) => v.rule },
  { key: "priority", label: "Prio", get: (v) => v.priority || "" },
  { key: "refs", label: "Refs", get: (v) => (v.refs || []).join(", ") },
  { key: "excess", label: "Measured / limit", get: excess, num: true },
  { key: "cost", label: "Cost", get: costOf, num: true },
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
  const none = no("No session open");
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
  const why = (s) => (live ? `KiCad is ${conn === "no_board" ? "showing no board" : conn}` : s);
  const txn = info.txn && info.txn.state === "open" ? info.txn : null;
  const hasSel = (ctx.selection ?? 0) > 0;
  return {
    select: reachable ? yes : no(live ? why("") : "Needs a live KiCad session"),
    pause: readOnly ? no("Read-only report") : info.agents?.paused ? no("Already paused") : yes,
    resume: readOnly ? no("Read-only report") : info.agents?.paused || info.agents?.escalated ? yes : no("Agents are not paused"),
    commit: txn ? yes : no("No open transaction"),
    rollback: txn ? yes : no("No open transaction"),
    revert: !live ? no("Needs a live KiCad session") : !(info.checkpoints || []).length ? no("No checkpoints yet") : yes,
    lock: readOnly ? no("Read-only report") : !hasSel ? no("Select parts first") : yes,
    release: readOnly ? no("Read-only report") : !(info.board?.held > 0) ? no("No held parts") : !hasSel ? no("Select the held parts first") : yes,
    releaseAll: readOnly ? no("Read-only report") : !(info.board?.held > 0) ? no("No held parts") : yes,
    lint: readOnly ? no("Read-only report") : yes,
    drc: readOnly ? no("Read-only report") : info.drc?.state === "running" ? no("DRC is running") : yes,
    overlayToggle: reachable ? yes : no(live ? why("") : "Needs a live KiCad session"),
    overlayRefresh: reachable ? yes : no(live ? why("") : "Needs a live KiCad session"),
    overlayClear: reachable ? yes : no(live ? why("") : "Needs a live KiCad session"),
    overlayLayer: live ? yes : no("Needs a live KiCad session"),
    export: mode === "offline" ? yes : no("Offline sessions only"),
    reload: mode === "offline" ? yes : no("Offline sessions only"),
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
  const who = d.actor ? `${d.actor} ` : "";
  switch (type) {
    case "step":
      return `${who}step: ${clip(d.message) || "(no message)"}${d.moved_refs?.length ? ` [${d.moved_refs.join(", ")}]` : ""}`;
    case "txn":
      return `transaction ${d.id ?? ""} ${d.state}${d.owner ? ` (${d.owner})` : ""}${d.hard_before != null ? `, HARD ${d.hard_before} to ${d.hard_after ?? "?"}` : ""}`;
    case "user_changes":
      return `you moved ${(d.moved_refs || []).join(", ") || "parts"}${d.newly_held_refs?.length ? `; now held: ${d.newly_held_refs.join(", ")}` : ""}`;
    case "revert_detected":
      return `undo detected: board equals checkpoint ${d.checkpoint}${d.label ? ` (${clip(d.label, 60)})` : ""}`;
    case "command":
      return `queued command ${d.n} ${d.status}${d.error ? `: ${clip(d.error)}` : ""}`;
    case "agents":
      return d.paused ? "agents paused" : d.escalated ? `agent escalated${d.reason ? `: ${clip(d.reason)}` : ""}` : "agents resumed";
    case "job":
      return `job ${d.job} (${d.kind}) ${d.status}`;
    case "checkpoint_request":
      return `${d.actor || "agent"} asks for a decision: ${clip(d.message)}`;
    case "file_changed":
      return `${d.path_kind} file changed on disk`;
    case "copper_changed": {
      const c = d.counts || {};
      return `you edited copper or the outline (${c.tracks ?? 0} tracks, ${c.vias ?? 0} vias, ${c.zones ?? 0} zones); linting again`;
    }
    case "overlays":
      return `overlays on ${d.layer ?? "no layer"}: ${d.count}${d.stale ? " (stale)" : ""}`;
    case "connection":
      return `KiCad ${d.state}${d.detail ? `: ${clip(d.detail)}` : ""}`;
    case "resync":
      return "event history was too old; reloaded";
    case "login":
      return `window login ${d.id} started (${loginOrigin(d.origin)})`;
    case "login_revoked":
      return `window login ${d.login} ended${d.reason ? ` (${clip(d.reason, 80)})` : ""}`;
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
      if (info) info.connection = d.state;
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
      if (mine) effects.push("state", "toast:KiCad undo detected: the board matches an earlier checkpoint.");
      break;
    case "txn":
      if (info) {
        info.txn = d.state === "open" ? { id: d.id, owner: d.owner, steps: info.txn?.steps ?? 0, state: "open" } : null;
      }
      effects.push("state");
      if (d.state === "rolled_back") effects.push("toast:Transaction rolled back (HARD count rose).");
      break;
    case "step":
      if (info?.txn) info.txn.steps = (info.txn.steps ?? 0) + 1;
      if (mine) effects.push("state");
      break;
    case "busy":
      if (mine) model.busy = d.busy ? d.operation || "busy" : null;
      break;
    case "agents":
      if (info) info.agents = { ...info.agents, paused: !!d.paused, escalated: !!d.escalated };
      break;
    case "overlays":
      if (info) info.overlays = { ...info.overlays, layer: d.layer, count: d.count, stale: !!d.stale, ...(Array.isArray(d.layers) ? { layers: d.layers } : {}), ...("suggested" in d ? { suggested: d.suggested } : {}), ...("auto" in d ? { auto: !!d.auto } : {}) };
      break;
    case "job":
      model.jobs[d.job] = { kind: d.kind, status: d.status };
      if (d.kind === "drc" && d.status === "done" && mine) effects.push("state", "report", "flow");
      if (d.kind === "place" && mine && d.status !== "running") effects.push("state", "report", "board", "history", "flow");
      if (d.kind === "assembly" && mine) effects.push("assembly");
      if (d.kind === "place" && mine && d.status === "failed") effects.push(`toast:The placer failed; open the Flow tab or the log for the reason`);
      break;
    case "flow":
      if (mine) effects.push("flow");
      break;
    case "assembly":
      if (info) info.assembly = { plan_hash: d.plan_hash ?? null, current: d.current ?? null, counts: d.counts || {}, needs_person: !!d.needs_person };
      if (mine) effects.push("assembly");
      break;
    case "command": {
      const label = model.queued[d.n];
      delete model.queued[d.n];
      effects.push(`toast:${label || `Command ${d.n}`} ${d.status}${d.error ? `: ${clip(d.error)}` : ""}`, "state");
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
  const k = vw / width;
  let x = vx + px * k;
  if (meta.frame.mirror) x = 2 * vx + vw - x;
  return [x, vy + py * k];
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
  const k = width / vw;
  const x0 = meta.frame.mirror ? 2 * vx + vw - bbox[2] : bbox[0];
  const x1 = meta.frame.mirror ? 2 * vx + vw - bbox[0] : bbox[2];
  return { left: (x0 - vx) * k, top: (bbox[1] - vy) * k, width: (x1 - x0) * k, height: (bbox[3] - bbox[1]) * k };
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
  const k = width / vw;
  return [((meta.frame.mirror ? 2 * vx + vw - pt[0] : pt[0]) - vx) * k, (pt[1] - vy) * k];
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
    pkg: fp.pkg || "",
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
  if (!err) return "Request failed";
  const base = err.message || err.code || "Request failed";
  return err.code && !base.includes(err.code) ? `${base} (${err.code})` : base;
}

export function resultText(kind, res) {
  if (res?.queued) return `Queued behind a busy KiCad (command ${res.command})`;
  switch (kind) {
    case "commit":
    case "rollback":
    case "revert": {
      if (res?.rollback) return `HARD count rose (${res.hard_before} to ${res.hard_after}): rolled back`;
      if (res?.committed === false) return "Nothing to commit";
      const delta = res?.hard_before != null ? ` (HARD ${res.hard_before} to ${res.hard_after})` : "";
      return `${kind === "commit" ? "Committed" : kind === "rollback" ? "Rolled back" : "Reverted"}${delta}`;
    }
    case "select":
      return res?.selected?.length ? `Selected ${res.selected.length} in KiCad${res.zoomed ? " and zoomed" : ""}` : "Nothing matched in KiCad";
    case "lock":
      return "Locked";
    case "overlays":
      return res?.note || "Done";
    case "release":
      return `Released ${res?.released?.length ?? res?.released ?? 0} hold(s)`;
    case "releaseAll":
      return `Released all holds (${res?.released?.length ?? 0} part(s))`;
    case "bulk":
      return res?.decision === "hold" ? `Holding ${res.count} part(s)` : `${res?.count ?? 0} part(s) left movable`;
    case "cancelJob":
      return res?.status === "cancelled" ? `Cancelled ${res.job}; nothing was applied` : `${res?.job ?? "The job"} is ${res?.status ?? "not running"}`;
    case "place":
      return res?.job ? `Placer started (${res.job}); the result arrives as one undoable step` : "Done";
    case "skip":
      return "Flow updated";
    case "asmStep":
      return asmStepText(res);
    case "asmPlan":
      return res?.written === false ? (res?.diff ? "Checked: nothing was written" : "Nothing changed") : "Plan saved";
    case "asmReview":
      return reviewOf(res?.review).state === "reviewed" ? "Marked as reviewed" : "Review skipped";
    case "asmOverlays":
      return res?.note || (res?.created !== undefined ? `Drew ${res.created} assembly shape(s) in KiCad` : `Cleared ${res?.deleted ?? 0} assembly shape(s)`);
    case "stop":
      return "copperlint is stopping. Start it again with the copperlint button in KiCad.";
    default:
      return "Done";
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
    text: `${count} part${count === 1 ? "" : "s"} changed in KiCad at once${when}: Update PCB from Schematic, or a move of many parts. copperlint will not move them until you decide. Hold them so they stay where they are, or leave them movable?`,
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
  return `${info.session} ${b.name || "board"} (${info.mode})`;
}

// ---- window logins ---------------------------------------------------------------------------------------

const LOGIN_ORIGINS = {
  "daemon-opened": "opened by copperlint",
  "window-link": "link for another browser",
  console: "link from the daemon console",
};

/** How a login's one-time link reached its browser, in words. */
export function loginOrigin(origin) {
  return LOGIN_ORIGINS[origin] ?? String(origin ?? "unknown");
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
  return { id: d.id, text: `New window login ${d.id}, ${loginTime(d.started)} (${loginOrigin(d.origin)}). If you did not open it, sign it out.` };
}

/** Rows of the Active logins list, newest first; `me` is this window's login id. */
export function loginRows(list, me) {
  return [...(list || [])]
    .sort((a, b) => String(b.started).localeCompare(String(a.started)) || String(a.id).localeCompare(String(b.id)))
    .map((l) => ({
      id: l.id,
      mine: l.id === me,
      cells: [
        l.id === me ? `${l.id} (this window)` : l.id,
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

const FLOW_STATUS = {
  done: ["Done", "ok"],
  todo: ["To do", "warn"],
  optional: ["Optional", "idle"],
  waiting: ["Waiting", "idle"],
  skipped: ["Skipped", "idle"],
};
const FLOW_OPS = { place: "placer", drc: "drc" };

/** What copying an action puts on the clipboard: the command, or how to start the prompt or tool. */
export function flowCopyText(a) {
  if (a.command) return a.command;
  if (a.prompt) return `/mcp__copperlint__${a.prompt}`;
  if (a.tool) return a.tool;
  return "";
}

/**
 * The chat setup fields that only some chats have: `job_cap_s` for every role but ask (10 to 600), `think`
 * (false = off, true = on) for Ollama only; absent when left at the default.
 */
export function chatExtras({ role, provider, jobCap, think, showDefault, maxSteps }) {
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
  }
  return out;
}

const CHAT_ROLE_LABELS = {
  placer: "Placer: fix the lint report in undoable steps",
  planner: "Planner: propose cited design intent",
  flow: "Flow: schematic to placed board",
  ask: "Ask only: no board changes",
  assembler: "Assembler: answer the assembly steps one by one",
};

/** The role select's options from the daemon's role list (`[]`/missing: the five the window knows). */
export function chatRoleOptions(roles) {
  const list = Array.isArray(roles) && roles.length ? roles.filter((r) => typeof r === "string") : Object.keys(CHAT_ROLE_LABELS);
  return list.map((value) => ({ value, label: CHAT_ROLE_LABELS[value] ?? value }));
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
  if (idle && (RUN_STOPPED.includes(run.state) || run.state === "blocked")) out.push({ action: "resume", label: "Resume", title: "Read the step again and go on" });
  if (idle && atPerson) out.push({ action: "decide", person: true, label: "Let copperlint decide this step", title: "Copperlint's pick for this step, sent as your answer" });
  if (idle && RUN_STOPPED.includes(run.state)) {
    out.push({ action: "decide_rest", person: atPerson, label: "Let copperlint decide the rest", title: atPerson ? "Copperlint's pick for this step as your answer, then the default policy answers the steps after it" : "The default policy answers every remaining step" });
  }
  if (run.state !== "done") out.push(run.policy_mode ? { action: "model", label: "Back to model", title: "The model answers the steps again" } : { action: "policy", label: "Switch to policy", title: "The default policy answers the next steps instead of the model" });
  return out;
}

const BY_TEXT = { model: "the model", policy: "copperlint's policy", "policy:invalid": "copperlint's policy (the model's answer was not valid)", person: "you" };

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
  const prog = Number.isFinite(m.step_n) ? (Number.isFinite(m.of) ? `Step ${m.step_n} of ${m.of}` : `Step ${m.step_n}`) : "Step";
  const menu = (m.menu || []).map((x) => ({ i: x.i, text: plainOption(x.text), chosen: m.kind === "step" && x.i === m.choice, isDefault: x.i === m.default }));
  const out = {
    kind: m.kind, title: `${prog}${m.phase ? `, ${m.phase}` : ""}${where ? `: ${where}` : ""}`, stepId: m.step_id ?? "", menu,
    by: "", byText: "", reply: "", result: "", hard: "", local: "", invalid: 0, text: m.text || "",
  };
  if (m.kind === "needs_person") return out;
  out.by = m.by ?? "";
  out.byText = BY_TEXT[m.by] ? `answered by ${BY_TEXT[m.by]}` : m.by ? `answered by ${m.by}` : "";
  if (m.requested_by === "person" && out.byText) out.byText += ", requested by the person";
  out.reply = typeof m.reply === "string" ? m.reply : "";
  out.result = m.result ? String(m.result).replace(/_/g, " ") : "";
  if (Number.isFinite(m.hard_before) && Number.isFinite(m.hard_after)) out.hard = `HARD ${m.hard_before} -> ${m.hard_after}`;
  if (m.local && typeof m.local === "object") out.local = `local HARD ${m.local.hard ?? "?"}, soft ${fmt(m.local.soft ?? 0, 2)}`;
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
    out.push({ i: x.i, label: `${plainOption(x.text)}${isDefault ? " (copperlint's pick)" : ""}`, isDefault, body });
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
  return { text: `${text} The chat shows the current card.`, stale: true };
}

/** The extra line a notice of an assembler run carries (`kind` plan_changed ...), or "". */
export function chatNoticeExtra(m) {
  if (m.kind === "plan_changed") {
    const bit = (h) => (typeof h === "string" ? h.replace(/^sha256:/, "").slice(0, 8) : "?");
    return `plan ${bit(m.plan_hash_before)} -> ${bit(m.plan_hash_after)}${m.by ? `, by ${m.by}` : ""}${m.tool ? ` (${m.tool})` : ""}`;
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
    next: cur ? `Next: ${cur.title}. ${cur.summary}` : flow.next,
    stages: flow.stages.map((st, i) => {
      const [label, level] = FLOW_STATUS[st.status] ?? [String(st.status), "idle"];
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
        needs: st.needs?.length ? `Waits for: ${st.needs.map((n) => titles[n] ?? n).join(", ")}` : "",
        skippedText: sk ? `Skipped by ${sk.by} on ${String(sk.at).slice(0, 10)}${sk.note ? `: ${sk.note}` : ""}` : "",
        skip: st.skippable && st.status !== "done" && st.status !== "skipped"
          ? { enabled: !!who, reason: who ? "" : "Enter your name above first: a skip records who skipped" }
          : null,
        unskip: st.status === "skipped" && !!sk,
        buttons: actions.filter((a) => a.kind === "ui").map((a) => {
          const busy = running[a.op === "place" ? "place" : a.op] ? `the ${FLOW_OPS[a.op] ?? a.op} is running` : "";
          const blocked = st.status === "waiting" ? "an earlier stage comes first" : "";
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
  missing: { label: "What is missing", text: "What does this board still need before placement? Do not change anything.", writes: false, roles: null },
  datasheets: { label: "Which datasheets", text: "Which parts need a datasheet for layout limits, and which are stored? Do not change anything.", writes: false, roles: null },
  plan: { label: "Plan this board", text: "Propose cited design intent for the key parts, one section at a time.", writes: true, roles: ["planner", "flow"] },
  approve: { label: "What needs my approval", text: "List the proposed intent entries I still need to approve, most important first. Do not change anything.", writes: false, roles: null },
  assemble: { label: "Assemble", text: "Assemble the board from the plan, step by step.", writes: true, roles: ["assembler"] },
  assemble10: { label: "Assemble 10 steps", text: "Assemble 10 steps from the plan, then stop.", writes: true, roles: ["assembler"] },
  asmPlan: { label: "Make an assembly plan", text: "Make an assembly plan: start from the proposal, nest functional blocks, order by criticality, add regions; say what you changed and why. Do not mark the review skipped unless I say so.", writes: true, roles: ["planner"] },
  asmAuto: { label: "Assemble with the default policy", text: "Run the assembly with the default policy (assembly_step auto), wait for it, then tell me what was skipped and why.", writes: true, roles: Q_WRITES_ROLES },
  place: { label: "Place the board", text: "Run the placer and let copperlint choose the mode, wait for it, then tell me the score and which parts are still off the board.", writes: true, roles: Q_WRITES_ROLES },
  fixHard: { label: "Fix HARD", text: "Fix the HARD findings first, one small step at a time. Tell me the score before and after.", writes: true, roles: null },
  polish: { label: "Place, then polish", text: "Run the placer and let copperlint choose the mode, wait for it, then fix what the lint report still shows.", writes: true, roles: Q_WRITES_ROLES },
  edges: { label: "Edge connectors", text: "Which edge connectors are not on their edge yet, and what would fix them? Do not change anything.", writes: false, roles: null },
  drc: { label: "Run DRC", text: "Run the KiCad DRC, wait for it, and summarise the errors that need me.", writes: false, roles: Q_WRITES_ROLES },
  worst: { label: "Worst finding", text: "Which finding matters most on this board right now, and why? Do not change anything yet.", writes: false, roles: null },
  where: { label: "Where are we", text: "Where does this board stand in the flow, and what is the next step for me?", writes: false, roles: null },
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
    const art = /^[aeiou]/.test(start ?? "") ? "an" : "a";
    out.push({ id, label: start ? `Start ${art} ${start} chat` : q.label, title: start ? `${q.label}: needs a ${start} chat` : q.text, text: q.text, writes: q.writes, start });
  }
  return out;
}

/** A running job as one line: `{text, cancel}`; Cancel for a placer or an assembly job (the daemon stops nothing else). */
export function jobLine(job) {
  if (!job || (job.status !== "running" && job.status !== "queued")) return null;
  const p = job.progress || {};
  const what = job.kind === "place" ? "Placer" : job.kind === "drc" ? "KiCad DRC" : job.kind === "assembly" ? "Assembly" : job.kind;
  const bits = [];
  if (p.stage) bits.push(p.stages ? `${p.stage} (${(p.stage_index ?? 0) + 1} of ${p.stages})` : p.stage);
  if (p.candidates_max) bits.push(`${p.candidates_used ?? 0} of ${p.candidates_max} candidates`);
  if (job.kind === "assembly") {
    if (Number.isFinite(p.steps)) bits.push(`${p.steps} step${p.steps === 1 ? "" : "s"} done`);
    if (Number.isFinite(p.n) && Number.isFinite(p.of) && p.of > 0) bits.push(`step ${p.n} of ${p.of}`);
  }
  if (Number.isFinite(p.elapsed_s)) bits.push(`${Math.round(p.elapsed_s)} s`);
  let frac = p.candidates_max ? Math.min(1, (p.candidates_used ?? 0) / p.candidates_max) : null;
  if (frac === null && job.kind === "assembly" && Number.isFinite(p.n) && p.of > 0) frac = Math.min(1, p.n / p.of);
  return { id: job.job, text: `${what} ${job.job} ${job.status}${bits.length ? `: ${bits.join(", ")}` : ""}`, fraction: frac, cancel: job.kind === "place" || job.kind === "assembly" };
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
    text: `Only ${b.movable} of ${b.footprints} parts can move: ${b.held ?? 0} held, ${b.locked ?? 0} locked in KiCad. Holds keep parts you moved by hand.`,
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
    return error ? "failed" : "done";
  }
  if (!out || typeof out !== "object") return "done";
  if (out.error) return `${out.error.code}: ${out.error.message}`;
  if (out.dropped) return "(older result dropped to fit the context)";
  const before = out.score_before;
  const after = out.score_after;
  if (before && after) {
    const tag = out.applied === false ? " (not applied)" : out.committed === false ? " (rolled back)" : "";
    return `${scoreText(before)} -> ${scoreText(after)}${out.would_raise_hard ? ", would raise HARD" : ""}${tag}`;
  }
  if (out.summary && typeof out.summary === "object" && "hard" in out.summary) {
    return `${scoreText(out.summary)}; ${(out.violations || []).length} findings shown`;
  }
  if (out.score) return scoreText(out.score);
  if (out.job) return `job ${out.job}${out.status ? ` ${out.status}` : ""}`;
  if (out.current !== undefined) return `flow: ${out.current ?? "done"}`;
  return "done";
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
      slackText: own === null ? `default ${slackText(def)}` : slackText(own),
      local, localText: local ? `HARD ${local.hard}, soft ${fmt(local.soft, 2)}` : "",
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
  const bits = ["todo", "staged", "placed", "skipped"].map((k) => `${k} ${c[k] ?? 0}`);
  bits.push(`loose ${summary.loose ?? 0}`);
  const cu = summary.copper_held;
  const copper = cu?.parts ? `; ${cu.parts} part(s) stay where their tracks hold them` : "";
  const next = summary.blocked === "copper" ? "; stopped: nothing left to move" : summary.current ? `; next step ${summary.current}` : "; no step left";
  return `${bits.join(", ")}${next}${copper}`;
}

const PHASES = { stage: "Stage the cluster beside the board", floor: "Place the staged cluster on the board", fill: "Place the loose parts" };
const BLOCKED = {
  no_plan: "There is no plan yet. Make one from the proposal first.",
  no_outline: "The board has no outline, so there is nowhere to stage clusters.",
  held: "Most parts are held or locked, so there is little to move. Release holds first.",
  copper: "Tracks hold every part copperlint could move, so the run stopped.",
};
const BUTTONS = { accept: "Accept", choose: "Place at the chosen candidate", retry: "Retry", split: "Split", skip: "Skip", merge_into: "Merge into..." };

const signed = (v) => (v > 0 ? `+${fmt(v, 2)}` : fmt(v, 2));

/**
 * The current step card as a view: buttons only for `card.answers`; "Place" needs a chosen candidate, "Merge
 * into" a target. `chosen` is the picked candidate index, `into` the picked cluster id.
 */
export function asmCardView(card, { chosen = null, into = "" } = {}) {
  if (!card) return null;
  const v = { status: card.status ?? "", stepId: card.step_id ?? null, needsPerson: !!card.needs_person, buttons: [], candidates: [], text: "", auto: null, timeCapped: !!card.time_capped };
  if (card.status === "preparing") {
    v.text = `Preparing the next step${card.job ? ` (job ${card.job})` : ""}...`;
    return v;
  }
  if (card.status === "blocked") {
    v.text = BLOCKED[card.blocked] ?? `The next step is blocked: ${card.blocked ?? "unknown reason"}.`;
    if (card.blocked === "copper" && card.note) v.text += ` ${card.note}.`;
    return v;
  }
  if (card.status === "done") {
    v.text = "Every step is done.";
    return v;
  }
  v.phase = card.phase ?? "";
  v.title = PHASES[card.phase] ?? card.phase ?? "";
  v.progress = Number.isFinite(card.n) && Number.isFinite(card.of) ? `step ${card.n} of ${card.of}` : "";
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
    i: c.i, at: `${fmt(c.at_mm?.[0], 2)}, ${fmt(c.at_mm?.[1], 2)}`, rot: `${fmt(c.rot_deg, 1)} deg`,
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
  for (const answer of card.answers || []) {
    if (!BUTTONS[answer]) continue;
    const b = { answer, label: BUTTONS[answer], isDefault: card.default === answer, enabled: true, reason: "", body: bound({ answer, step_id: card.step_id }) };
    if (answer === "choose") {
      b.enabled = picked;
      b.reason = picked ? "" : "Pick a candidate first";
      if (picked) b.body.index = chosen;
    }
    if (answer === "merge_into") {
      b.enabled = !!into;
      b.reason = into ? "" : "Pick the cluster to merge into";
      if (into) b.body.into = into;
    }
    v.buttons.push(b);
  }
  // a step kept for a person is never decided by copperlint's own run (it stops there); the person may take
  // copperlint's pick as their own answer instead
  v.auto = v.needsPerson ? null : { min: 1, max: ASM_AUTO_MAX, def: 10 };
  v.personPick = v.needsPerson ? personPick(card, bound) : null;
  v.needsPersonText = v.needsPerson ? `Copperlint stopped on ${stepCluster(card.step_id) || "this step"}: it failed there too often, or a region has no room for its parts. Decide this step yourself${v.personPick ? ", or take copperlint's pick as your answer" : ""}.` : "";
  return v;
}

/** The "take copperlint's pick" button of a step kept for a person: the card's default as the person's answer, or null. */
function personPick(card, bound) {
  const answer = card.default;
  if (!BUTTONS[answer] || answer === "merge_into" || !(card.answers || []).includes(answer)) return null;
  const body = { answer, step_id: card.step_id };
  if (answer === "choose") {
    if (!Number.isInteger(card.default_index)) return null;
    body.index = card.default_index;
  }
  return { label: `Take copperlint's pick: ${BUTTONS[answer]}${answer === "choose" ? ` ${card.default_index}` : ""}`, body: bound(body) };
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
  if (!res) return "Done";
  if (res.result === "running") return `Copperlint is deciding the steps (job ${res.job}); the line above shows how far it is`;
  if (res.answer === "auto") {
    const a = res.auto || {};
    return `Copperlint decided ${a.steps ?? 0} step(s): ${a.committed ?? 0} committed, ${a.rolled_back ?? 0} rolled back, ${a.skipped ?? 0} skipped`;
  }
  if (res.result === "committed") return `Step ${res.step_id ?? ""} committed${res.moved ? ` (${res.moved} part(s) moved)` : ""}`.replace("  ", " ");
  if (res.result === "rolled_back") return `Step ${res.step_id ?? ""} rolled back: the HARD count would have risen`.replace("  ", " ");
  if (res.result === "skipped") return `Step ${res.step_id ?? ""} skipped`.replace("  ", " ");
  return "Done";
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
  const who = r.by ? ` by ${r.by}` : "";
  const when = r.at ? ` at ${r.at}` : "";
  const badge = state === "reviewed" ? `Reviewed${who}${when}` : state === "skipped" ? `Review skipped${who}${when}` : "Not reviewed";
  const hasName = !!String(name).trim();
  const why = hasName ? "" : "Type your name first";
  return {
    state, badge, level: state === "reviewed" ? "ok" : state === "skipped" ? "warn" : "info", hash: summary.plan_hash ?? "",
    offer: state === "none" && dismissed !== summary.plan_hash,
    offerText: "Review the plan? It is optional; the run does not wait for it.",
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
  const [vx, vy, vw] = meta.frame.view_box;
  const k = width / vw;
  return (shapes || []).filter((s) => Array.isArray(s.points_mm) && s.points_mm.length >= 3).map((s) => {
    const pts = s.points_mm.map(([x, y]) => [((meta.frame.mirror ? 2 * vx + vw - x : x) - vx) * k, (y - vy) * k]);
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
