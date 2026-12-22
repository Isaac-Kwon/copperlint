// Client of the daemon's UI API and event stream. Same origin only; the cookie rides along automatically.
import { EVENT_TYPES } from "./pure.js";

export class ApiError extends Error {
  constructor(status, body) {
    const e = body && typeof body.error === "object" && body.error ? body.error : {};
    super(e.message || `HTTP ${status}`);
    this.status = status;
    this.code = e.code || "http_error";
    this.retryable = !!e.retryable;
    this.details = e.details || {};
  }
}

/** `fetchImpl` and `getCsrf` are injected so node tests need no browser. */
export function createApi({ fetchImpl = (...a) => fetch(...a), getCsrf = () => null } = {}) {
  async function call(method, path, body) {
    const headers = {};
    const init = { method, credentials: "same-origin", cache: "no-store", headers };
    if (method !== "GET") {
      headers["Content-Type"] = "application/json";
      headers["X-Copperlint-CSRF"] = getCsrf() || "";
      if (method === "POST") init.body = JSON.stringify(body ?? {});
    }
    const r = await fetchImpl(path, init);
    let doc = {};
    try {
      doc = await r.json();
    } catch {
      doc = {};
    }
    if (!r.ok) throw new ApiError(r.status, doc);
    if (r.status === 202 && doc && typeof doc === "object") doc.queued = true;
    return doc;
  }
  const S = (sid) => `/api/v1/sessions/${sid}`;
  const q = (params) => {
    const u = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") u.set(k, String(v));
    const s = u.toString();
    return s ? `?${s}` : "";
  };
  return {
    call,
    bootstrap: () => call("GET", "/api/v1/bootstrap"),
    health: () => call("GET", "/api/v1/health"),
    sessions: () => call("GET", "/api/v1/sessions"),
    instances: () => call("GET", "/api/v1/kicad/instances"),
    openSession: (spec) => call("POST", "/api/v1/sessions", spec),
    closeSession: (sid) => call("DELETE", S(sid)),
    state: (sid) => call("GET", `${S(sid)}/state`),
    reportPage: (sid, offset, limit, drc) => call("GET", `${S(sid)}/report${q({ offset, limit, drc: drc ? 1 : "" })}`),
    boardMeta: (sid, side, shapes) => call("GET", `${S(sid)}/board-meta${q({ side, shapes })}`),
    history: (sid) => call("GET", `${S(sid)}/history`),
    log: (sid, afterSeq) => call("GET", `${S(sid)}/log${q({ after_seq: afterSeq, limit: 200 })}`),
    mcpSessions: () => call("GET", "/api/v1/mcp-sessions"),
    boardSvgUrl: (sid, { side = "both", focus, width, v, omit } = {}) => `${S(sid)}/board.svg${q({ side, focus, width, v, omit })}`,
    lint: (sid) => call("POST", `${S(sid)}/lint`),
    select: (sid, body) => call("POST", `${S(sid)}/select`, body),
    pause: (sid) => call("POST", `${S(sid)}/agents/pause`),
    resume: (sid) => call("POST", `${S(sid)}/agents/resume`),
    commit: (sid) => call("POST", `${S(sid)}/txn/commit`),
    rollback: (sid) => call("POST", `${S(sid)}/txn/rollback`),
    approveCommits: (sid, on) => call("POST", `${S(sid)}/agents/approve-commits`, { on: !!on }),
    txnAccept: (sid, txn) => call("POST", `${S(sid)}/txn/accept`, { txn }),
    txnReject: (sid, txn, reason) => call("POST", `${S(sid)}/txn/reject`, { txn, reason: reason || "" }),
    revert: (sid, checkpoint) => call("POST", `${S(sid)}/revert`, { checkpoint }),
    lock: (sid, ids) => call("POST", `${S(sid)}/lock`, { ids }),
    holds: (sid) => call("GET", `${S(sid)}/holds`),
    foundPlacement: (sid, mode, release) => call("POST", `${S(sid)}/intent/found-placement`, release?.length ? { mode, release } : { mode }),
    clearBoard: (sid, release) => call("POST", `${S(sid)}/clear-board`, release?.length ? { release } : {}),
    release: (sid, ids) => call("POST", `${S(sid)}/holds/release`, { ids }),
    releaseAll: (sid) => call("POST", `${S(sid)}/holds/release-all`),
    bulkDecide: (sid, decision) => call("POST", `${S(sid)}/holds/bulk`, { decision }),
    overlayLayer: (sid, layer) => call("POST", `${S(sid)}/overlays/layer`, { layer }),
    overlayAuto: (sid, on) => call("POST", `${S(sid)}/overlays/auto`, { on }),
    overlayRefresh: (sid) => call("POST", `${S(sid)}/overlays/refresh`),
    overlayClear: (sid) => call("POST", `${S(sid)}/overlays/clear`),
    assembly: (sid, kind, { cluster, cursor } = {}) => call("GET", `${S(sid)}/assembly${q({ kind, cluster, cursor })}`),
    assemblyStep: (sid, body) => call("POST", `${S(sid)}/assembly/step`, body),
    assemblyPlan: (sid, body) => call("POST", `${S(sid)}/assembly/plan`, body),
    assemblyReview: (sid, state, by) => call("POST", `${S(sid)}/assembly/review`, { state, by }),
    assemblyShapes: (sid, focus) => call("GET", `${S(sid)}/assembly/shapes${q({ focus })}`),
    assemblyOverlays: (sid, body) => call("POST", `${S(sid)}/assembly/overlays`, body),
    handPreview: (sid, body) => call("POST", `${S(sid)}/hand/preview`, body),
    handApply: (sid, body) => call("POST", `${S(sid)}/hand/apply`, body),
    handDone: (sid, body) => call("POST", `${S(sid)}/hand/done`, body),
    handState: (sid, body) => call("POST", `${S(sid)}/hand/state`, body),
    handSuggest: (sid, body) => call("POST", `${S(sid)}/hand/suggest`, body),
    placementMap: (sid, body) => call("POST", `${S(sid)}/placement-map`, body),
    drc: (sid) => call("POST", `${S(sid)}/drc`),
    flow: (sid) => call("GET", `${S(sid)}/flow`),
    flowSkip: (sid, stage, skip, by, note) => call("POST", `${S(sid)}/flow/skip`, skip ? { stage, skip, by, note: note || "" } : { stage, skip }),
    place: (sid, mode, seed = 1) => call("POST", `${S(sid)}/place`, { mode, seed }),
    placePreview: (sid, mode, seed = 1) => call("POST", `${S(sid)}/place`, { mode, seed, preview: true }),
    placeApply: (sid, job, hash) => call("POST", `${S(sid)}/place/apply`, { job, expected_state_hash: hash }),
    previewDiscard: (sid, key) => call("POST", `${S(sid)}/preview/discard`, { key }),
    variants: (sid, { scope, variant } = {}) => call("GET", `${S(sid)}/variants${q({ scope, variant })}`),
    variantSvgUrl: (sid, vid, { scope, tracks, congestion, ratsnest, diff, v } = {}) => `${S(sid)}/variants/${encodeURIComponent(vid)}/board.svg${q({ scope, tracks: tracks ? 1 : "", congestion: congestion ? 1 : "", ratsnest: ratsnest ? 1 : "", diff: diff ? 1 : "", v })}`,
    variantRoute: (sid, vid, scope) => call("GET", `${S(sid)}/variants/${encodeURIComponent(vid)}/route${q({ scope })}`),
    variantsRun: (sid, body) => call("POST", `${S(sid)}/variants/run`, body),
    variantsRoute: (sid, body) => call("POST", `${S(sid)}/variants/route`, body),
    variantsPreview: (sid, body) => call("POST", `${S(sid)}/variants/preview`, body),
    variantsPick: (sid, body) => call("POST", `${S(sid)}/variants/pick`, body),
    assemblyStepApply: (sid, id, hash) => call("POST", `${S(sid)}/assembly/step/apply`, { preview_id: id, expected_state_hash: hash }),
    fixPreview: (sid, body) => call("POST", `${S(sid)}/fix/preview`, body),
    fixApply: (sid, body) => call("POST", `${S(sid)}/fix/apply`, body),
    corrections: (sid) => call("GET", `${S(sid)}/corrections`),
    correctionAnswer: (sid, body) => call("POST", `${S(sid)}/corrections/answer`, body),
    correctionUndo: (sid, body) => call("POST", `${S(sid)}/corrections/undo`, body),
    intentWaive: (sid, body) => call("POST", `${S(sid)}/intent/waive`, body),
    intentPart: (sid, body) => call("POST", `${S(sid)}/intent/part`, body),
    intentAllowable: (sid) => call("GET", `${S(sid)}/intent/allowable`),
    intentAllow: (sid, body) => call("POST", `${S(sid)}/intent/allow`, body),
    facts: (sid) => call("GET", `${S(sid)}/facts`),
    factOverride: (sid, body) => call("POST", `${S(sid)}/intent/fact-override`, body),
    factOverrideRemove: (sid, body) => call("POST", `${S(sid)}/intent/fact-override/remove`, body),
    intentReview: (sid) => call("GET", `${S(sid)}/intent/review`),
    intentApprove: (sid, body) => call("POST", `${S(sid)}/intent/approve`, body),
    intentReject: (sid, body) => call("POST", `${S(sid)}/intent/reject`, body),
    intentUnreject: (sid, body) => call("POST", `${S(sid)}/intent/unreject`, body),
    intentRevoke: (sid, body) => call("POST", `${S(sid)}/intent/revoke`, body),
    intentEditApprove: (sid, body) => call("POST", `${S(sid)}/intent/edit-approve`, body),
    intentCiteCheck: (sid, body) => call("POST", `${S(sid)}/intent/cite-check`, body),
    intentPriorities: (sid) => call("GET", `${S(sid)}/intent/priorities`),
    intentSetPriorities: (sid, body) => call("POST", `${S(sid)}/intent/priorities`, body),
    intentPolicy: (sid) => call("GET", `${S(sid)}/intent/policy`),
    intentSetPolicy: (sid, body) => call("POST", `${S(sid)}/intent/policy`, body),
    intentFab: (sid, profile) => call("POST", `${S(sid)}/intent/fab`, { profile }),
    intentMerge: (sid, text, write) => call("POST", `${S(sid)}/intent/merge`, { text, write: !!write }),
    documents: (sid) => call("GET", `${S(sid)}/documents`),
    addDocument: (sid, body) => call("POST", `${S(sid)}/documents`, body),
    agentSetup: () => call("GET", "/api/v1/agent-setup"),
    agentSetupClaude: () => call("POST", "/api/v1/agent-setup/claude"),
    agentSetupSkills: (force) => call("POST", "/api/v1/agent-setup/skills", { force: !!force }),
    settings: () => call("GET", "/api/v1/settings"),
    settingsSet: (values) => call("POST", "/api/v1/settings", { values }),
    shutdown: () => call("POST", "/api/v1/shutdown"),
    daemonHost: (host, stopNow) => call("POST", "/api/v1/daemon-host", { host, stop_now: !!stopNow }),
    logins: () => call("GET", "/api/v1/logins"),
    revokeLogin: (id) => call("POST", `/api/v1/logins/${encodeURIComponent(id)}/revoke`),
    launchLink: (sid) => call("POST", "/api/v1/launch-link", sid ? { session: sid } : {}),
    job: (sid, job) => call("GET", `${S(sid)}/jobs/${encodeURIComponent(job)}`),
    checkpoint: (sid, job, decision, note) =>
      call("POST", `${S(sid)}/checkpoints/${encodeURIComponent(job)}`, note ? { decision, note } : { decision }),
    exportCopy: (sid, destDir) => call("POST", `${S(sid)}/export`, destDir ? { dest_dir: destDir } : {}),
    reload: (sid, discard) => call("POST", `${S(sid)}/reload`, { discard: !!discard }),
    cancelJob: (sid, job) => call("POST", `${S(sid)}/jobs/${encodeURIComponent(job)}/cancel`),
    cancelCommand: (sid, n) => call("DELETE", `${S(sid)}/commands/${n}`),
    visibility: (visible, sid, windowId) => call("POST", "/api/v1/ui/visibility", { visible, ...(sid ? { session: sid } : {}), ...(windowId ? { window: windowId } : {}) }),
    chatPresets: () => call("GET", "/api/v1/chat/presets"),
    chatModels: (settings) => call("POST", "/api/v1/chat/models", settings),
    chats: (sid) => call("GET", `/api/v1/chats${q({ session: sid })}`),
    chatCreate: (sid, settings) => call("POST", `${S(sid)}/chats`, settings),
    chatView: (cid, after) => call("GET", `/api/v1/chats/${cid}${q({ after })}`),
    chatSend: (cid, text, confirm) => call("POST", `/api/v1/chats/${cid}/messages`, confirm ? { text, confirm: true } : { text }),
    chatStop: (cid) => call("POST", `/api/v1/chats/${cid}/stop`),
    chatSent: (cid, step) => call("GET", `/api/v1/chats/${cid}/sent${q({ step })}`),
    chatRun: (cid, action) => call("POST", `/api/v1/chats/${cid}/run`, { action }),
    chatClose: (cid) => call("DELETE", `/api/v1/chats/${cid}`),
  };
}

/**
 * The event stream. The browser reconnects by itself (and sends Last-Event-ID); when it gives up, this
 * reopens with a growing delay and tells the caller to refetch everything (`onResync`).
 */
export function openEvents({ url = "/events", EventSourceImpl = globalThis.EventSource, setTimer = setTimeout, onEvent, onState, onResync }) {
  let es = null;
  let stopped = false;
  let delay = 1000;
  let reopened = false;
  const open = () => {
    if (stopped) return;
    onState("connecting");
    es = new EventSourceImpl(url);
    es.onopen = () => {
      delay = 1000;
      onState("open");
      if (reopened) {
        reopened = false;
        onResync();
      }
    };
    es.onerror = () => {
      onState("lost");
      if (es.readyState === 2 && !stopped) {
        es.close();
        reopened = true;
        const wait = delay;
        delay = Math.min(delay * 2, 15000);
        setTimer(open, wait);
      }
    };
    for (const type of EVENT_TYPES) {
      es.addEventListener(type, (ev) => {
        let data = {};
        try {
          data = JSON.parse(ev.data);
        } catch {
          return;
        }
        onEvent(type, data, ev.lastEventId);
      });
    }
  };
  open();
  return {
    close() {
      stopped = true;
      es?.close();
    },
  };
}
