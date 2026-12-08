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
  "bye", "chat",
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
      if (d.kind === "place" && mine && d.status === "failed") effects.push(`toast:The placer failed; open the Flow tab or the log for the reason`);
      break;
    case "flow":
      if (mine) effects.push("flow");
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
export function chatExtras({ role, provider, jobCap, think }) {
  const out = {};
  if (role !== "ask") {
    const n = Math.round(Number(jobCap));
    if (Number.isFinite(n) && n > 0) out.job_cap_s = Math.min(600, Math.max(10, n));
  }
  if (provider === "ollama" && (think === "off" || think === "on")) out.think = think === "on";
  return out;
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
const CHAT_ROLES_AVAILABLE = ["placer", "planner", "flow", "ask"];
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

/** A running job as one line: `{text, cancel}`; Cancel only for a placer job (the daemon stops nothing else). */
export function jobLine(job) {
  if (!job || (job.status !== "running" && job.status !== "queued")) return null;
  const p = job.progress || {};
  const what = job.kind === "place" ? "Placer" : job.kind === "drc" ? "KiCad DRC" : job.kind;
  const bits = [];
  if (p.stage) bits.push(p.stages ? `${p.stage} (${(p.stage_index ?? 0) + 1} of ${p.stages})` : p.stage);
  if (p.candidates_max) bits.push(`${p.candidates_used ?? 0} of ${p.candidates_max} candidates`);
  if (Number.isFinite(p.elapsed_s)) bits.push(`${Math.round(p.elapsed_s)} s`);
  const frac = p.candidates_max ? Math.min(1, (p.candidates_used ?? 0) / p.candidates_max) : null;
  return { id: job.job, text: `${what} ${job.job} ${job.status}${bits.length ? `: ${bits.join(", ")}` : ""}`, fraction: frac, cancel: job.kind === "place" };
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
