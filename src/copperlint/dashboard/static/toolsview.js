// Pure view helpers for the window's tools (plan review, plan import, datasheets, coding agent setup).
// No DOM, no fetch: the node tests import this file directly.
import { LANGUAGES, t } from "./i18n.js";

/** The word for a finding's severity (a daemon value: error, warning, info). */
export function severityText(severity) {
  if (severity === "error") return t("tools.severity.error", "Error");
  if (severity === "warning") return t("tools.severity.warning", "Warning");
  if (severity === "info") return t("tools.severity.info", "Note");
  return String(severity);
}

/** Rows of the plan review. `show` is "proposed" (default), "approved", "rejected", "policy" or "all". */
export function reviewRows(review, { show = "proposed" } = {}) {
  if (!review || !Array.isArray(review.entries)) return [];
  return review.entries
    .filter((e) => inFilter(e, show))
    .map((e) => {
      const errors = (e.findings || []).filter((f) => f.severity === "error");
      const proposed = e.status === "proposed";
      return {
        ref: e.ref,
        kind: e.kind,
        status: e.status,
        by: e.by || "",
        approvedBy: e.approved_by || "",
        summary: e.summary || "",
        note: e.note || "",
        text: e.text || "",
        checkable: proposed && !e.blocked,
        policy: e.status === "approved" && (e.approved_by || "").startsWith("policy:") ? e.approved_by.slice("policy:".length) : "",
        reject: e.reject?.reason ? e.reject : null,
        fields: e.fields || {},
        editable: proposed && !!e.editable,
        rejectable: proposed && !["priorities", "board", "decap"].includes(e.kind),
        citations: e.checkable_citations ? (e.citations || []).map((c, index) => ({ index, text: citeText(c), checkedBy: c.checked_by || "" })) : [],
        why: !proposed ? t("tools.review.already-approved", "already approved") : e.blocked ? t("tools.review.fix-first", "fix first: {errors}", { errors: errors.map((f) => f.message).join("; ") }) : "",
        findings: (e.findings || []).map((f) => ({ level: f.severity, text: t("tools.finding", "{severity}: {message}", { severity: severityText(f.severity), message: f.message }) })),
        cites: (e.citations || []).map((c) => citeText(c)),
      };
    });
}

/** Whether an entry of the review belongs under the filter `show`. */
export function inFilter(e, show) {
  if (show === "all") return true;
  if (show === "policy") return e.status === "approved" && (e.approved_by || "").startsWith("policy:");
  return e.status === show;
}

export function citeText(c) {
  const doc = c.mpn || shortDoc(c.doc);
  const where = c.doc ? (c.page ? t("tools.cite.page", "{doc}, page {page}", { doc, page: c.page }) : doc) : t("tools.cite.no-doc", "no document");
  const store = c.doc && !c.in_store ? ` ${t("tools.cite.not-stored", "(not in the local store)")}` : "";
  return `${where}${store}: "${c.quote || ""}"`;
}

export function shortDoc(doc) {
  return typeof doc === "string" && doc.startsWith("sha256:") ? doc.slice(0, 19) : String(doc ?? "");
}

/** The headline of the review: what waits for a person, and whether the file itself has problems. */
export function reviewHeadline(review) {
  if (!review) return "";
  if (!review.exists) return t("tools.review.no-file", "There is no intent file yet: plan the board or import a plan first.");
  const n = review.proposed;
  const ok = review.approvable;
  const errs = review.counts?.error ?? 0;
  const parts = [];
  if (n === 1) parts.push(t("tools.review.waits-one", "1 proposed entry waits for you; {ok} can be approved now.", { ok }));
  else if (n) parts.push(t("tools.review.waits-many", "{n} proposed entries wait for you; {ok} can be approved now.", { n, ok }));
  else parts.push(t("tools.review.nothing-waits", "Nothing waits for approval."));
  if (errs === 1) parts.push(t("tools.review.error-one", "The file has 1 error: entries with errors cannot be approved until they are fixed."));
  else if (errs) parts.push(t("tools.review.errors-many", "The file has {n} errors: entries with errors cannot be approved until they are fixed.", { n: errs }));
  return parts.join(" ");
}

/** What bringing in a plan did or would do, for a person to read before writing it. */
export function mergeView(res) {
  if (!res) return null;
  const n = (a) => (Array.isArray(a) ? a.length : a || 0);
  const lines = [];
  lines.push(t("tools.merge.counts", "New entries: {added}. Updated proposed entries: {updated}. Already present: {present}.", { added: n(res.added), updated: n(res.updated), present: res.duplicates ?? 0 }));
  for (const r of res.refused || []) lines.push(t("tools.merge.refused", "Refused {ref}: {why}", { ref: r.ref, why: r.why }));
  for (const s of res.ignored_sections || []) lines.push(t("tools.merge.ignored", "Ignored section {section}: a plan cannot set it", { section: s }));
  if (res.errors || res.warnings) lines.push(t("tools.merge.after", "After the merge the file has {errors} errors and {warnings} warnings.", { errors: res.errors, warnings: res.warnings }));
  const changes = (res.changes || []).map((c) => `${c.op} ${c.ref}${c.detail ? `: ${c.detail}` : ""}`);
  let headline;
  if (res.written) headline = t("tools.merge.written", "Brought in. The new entries are proposed: review and approve them in the next stage.");
  else if (!res.valid) headline = t("tools.merge.invalid", "The merged file would not be valid, so it cannot be brought in.");
  else if (!res.changed) headline = t("tools.merge.nothing-new", "Nothing new: every entry of this plan is already in the intent file.");
  else headline = t("tools.merge.check", "Check the changes below, then bring the plan in. Nothing is approved on the way in.");
  return { headline, lines, changes, canWrite: !res.written && !!res.valid && !!res.changed };
}

/** Rows of the datasheet list: one per part group, missing first. */
export function documentRows(docs) {
  if (!docs || !Array.isArray(docs.parts)) return [];
  return docs.parts
    .map((p) => ({
      part: p.part || p.lib_id || "",
      mpn: p.mpn || "",
      refs: (p.refs || []).join(", "),
      missing: p.status === "missing",
      docs: (p.docs || []).map(shortDoc).join(", "),
      link: typeof p.datasheet === "string" && /^https?:\/\//i.test(p.datasheet) ? p.datasheet : "",
    }))
    .sort((a, b) => Number(b.missing) - Number(a.missing) || a.part.localeCompare(b.part));
}

export const MAX_DOCUMENT_BYTES = 25 * 1024 * 1024;

/** Why a picked file cannot be sent, or "" when it can. */
export function documentFileProblem(file) {
  if (!file) return t("tools.doc.choose-first", "Choose a file first.");
  if (file.size > MAX_DOCUMENT_BYTES) return t("tools.doc.too-large", "{name} is larger than 25 MB.", { name: file.name });
  if (!/\.(pdf|html?)$/i.test(file.name || "")) return t("tools.doc.not-pdf", "{name} is not a PDF or HTML file.", { name: file.name });
  return "";
}

function settingText() {
  return {
    "mcp.stage_profiles": {
      label: t("settings.stage-profiles.label", "Stage tool sets for coding agents (MCP)"),
      help: t("settings.stage-profiles.help", "A model that sees only the tools of its stage chooses better and reads a shorter tool list. Applies to agents that connect after the change."),
      options: {
        off: t("settings.stage-profiles.off", "Off: every agent sees every tool"),
        connect: t("settings.stage-profiles.connect", "On: an agent connected with --profile planner, placer or assembly sees only that stage's tools"),
        dynamic: t("settings.stage-profiles.dynamic", "Follow the flow: as On, and an agent connected without a profile sees the tools of the board's current stage"),
      },
    },
    "chat.confirm_send": {
      label: t("settings.confirm-send.label", "AI chat: ask before sending"),
      help: t("settings.confirm-send.help", "On the first message of a board session and the first one to an endpoint not used before, the window shows what would be sent. Cancel sends nothing."),
    },
    "window.open_in": {
      label: t("settings.open-in.label", "Open the copperlint window in"),
      help: t("settings.open-in.help", "Where the next window opens. Without the desktop app it is always the browser."),
      options: {
        auto: t("settings.open-in.auto", "Automatic: the desktop app when it is installed and copperlint is not run by the KiCad plugin"),
        app: t("settings.open-in.app", "The desktop app"),
        browser: t("settings.open-in.browser", "The web browser"),
      },
    },
    "window.language": {
      label: t("settings.language.label", "Language of the copperlint window"),
      help: t("settings.language.help", "The window reloads to apply the change."),
      options: {
        auto: t("settings.language.auto", "Automatic (follows the system)"),
        ...LANGUAGES,
      },
    },
    "chat.stage_tools": {
      label: t("settings.stage-tools.label", "AI chat: offer each role only the tools of its stage"),
      help: t("settings.stage-tools.help", "Off: each role is offered every tool it may use. The Flow role follows the board's current stage. Applies from the next message."),
    },
  };
}

/** The rows of the Settings dialog from GET /api/v1/settings: a select for a setting with choices, else a
 * checkbox. Unknown settings show with the daemon's own description. A structured setting (kind `table`,
 * such as the model of each flow stage) is edited in its own panel and is not listed. */
export function settingsRows(doc) {
  if (!doc || !Array.isArray(doc.settings)) return [];
  return doc.settings.filter((s) => s.kind !== "table").map((s) => {
    const text = settingText()[s.key] || {};
    const choices = Array.isArray(s.choices) ? s.choices : null;
    return {
      key: s.key,
      kind: choices ? "select" : "check",
      label: text.label || s.key,
      help: text.help || s.description || "",
      value: s.value,
      changed: s.value !== s.default,
      defaultText: choices ? t("settings.default-value", "Default: {value}.", { value: s.default }) : s.default ? t("settings.default-on", "Default: on.") : t("settings.default-off", "Default: off."),
      options: choices ? choices.map((c) => ({ value: c, label: text.options?.[c] || c })) : [],
    };
  });
}

function hostLabel(host) {
  if (host === "plugin") return t("daemon.host.plugin", "KiCad plugin");
  if (host === "app") return t("daemon.host.app", "desktop app");
  if (host === "cli") return t("daemon.host.cli", "command line");
  if (host === "unknown") return t("daemon.host.unknown", "older copperlint");
  return host;
}

/** The "copperlint daemon" section of the Settings dialog, from the `daemon` block of GET /api/v1/settings. */
export function daemonView(doc) {
  const d = doc?.daemon;
  if (!d) return null;
  const setting = d.setting_host;
  const appVersion = d.app_version ? t("daemon.app-version", "version {version}", { version: d.app_version }) : t("daemon.app-missing", "not installed on this computer");
  let problem = "";
  if (d.mismatch === "host") problem = t("daemon.problem.host", "The running copperlint comes from the {host}, not the one you chose. Stop it to switch.", { host: hostLabel(d.host) });
  else if (d.mismatch === "version") problem = t("daemon.problem.version", "The running copperlint has another version than the desktop app ({version}). Stop it to switch.", { version: d.app_version });
  return {
    running: t("daemon.running", "Running now: {host}.", { host: hostLabel(d.host) }),
    chosen: setting ? t("daemon.chosen", "Your choice: {host}.", { host: hostLabel(setting) }) : t("daemon.not-chosen", "You have not chosen yet."),
    problem,
    explain: [
      t("daemon.explain.app", "Desktop app (recommended): the desktop app starts copperlint's background program from its own copy ({version}). The KiCad button, this app and AI coding tools (MCP) all use it.", { version: appVersion }),
      t("daemon.explain.plugin", "KiCad plugin: KiCad's plugin starts copperlint's background program from KiCad's plugin environment (version as installed in KiCad). The app only shows its window, when the versions match."),
      t("daemon.explain.later", "You can change this later in copperlint's Settings or in the copperlint status window in KiCad."),
    ],
    choices: [
      { host: "app", label: t("daemon.use-app", "Use the desktop app"), disabled: setting === "app" || !d.app_installed },
      { host: "plugin", label: t("daemon.use-plugin", "Use the KiCad plugin"), disabled: setting === "plugin" },
    ],
    stopHost: problem ? setting : null,
  };
}

/** What to tell the person after POST /api/v1/daemon-host. */
export function daemonHostResult(res) {
  if (res?.busy) return t("daemon.saved-busy", "Saved. copperlint is busy with a board: press Stop now again when it finishes.");
  if (res?.stopped) return t("daemon.saved-stopping", "Saved. copperlint is stopping.");
  return t("daemon.saved", "Saved.");
}

/** The coding agent setup panel from GET /api/v1/agent-setup. */
export function agentSetupView(st) {
  if (!st) return null;
  const skills = st.skills || [];
  const missing = skills.filter((s) => !s.installed).map((s) => s.name);
  let claude;
  if (!st.claude) claude = { state: "absent", text: t("agent.claude.absent", "Claude Code was not found on this computer. Install it, then press Check again. Other MCP clients: copy the configuration below.") };
  else if (st.registered) claude = { state: "done", text: t("agent.claude.done", "Claude Code has copperlint.") };
  else claude = { state: "todo", text: t("agent.claude.todo", "Claude Code is installed but does not have copperlint yet.") };
  return {
    claude,
    note: st.note || "",
    skills: missing.length
      ? { state: "todo", text: t("agent.skills.todo", "Skills not installed: {names}.", { names: missing.join(", ") }), missing }
      : { state: "done", text: skills.length ? t("agent.skills.done", "Every copperlint skill is installed.") : t("agent.skills.none", "No skills found in this copperlint."), missing },
    json: JSON.stringify(st.json ?? {}, null, 2),
    command: st.claude_command || "",
    profiles: t("agent.profiles", "Stage tool sets: add \"--profile\", \"planner\" (or {others}) to the args to give a client only that stage's tools. It takes effect when Settings > Stage tool sets for coding agents is on.", { others: (st.profiles || ["placer", "assembly"]).filter((p) => p !== "planner" && p !== "all").join(", ") }),
  };
}
