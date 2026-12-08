// Pure view helpers for the window's tools (plan review, plan import, datasheets, coding agent setup).
// No DOM, no fetch: the node tests import this file directly.

const SEVERITY = { error: "Error", warning: "Warning", info: "Note" };

/** Rows of the plan review. `show` is "proposed" (default) or "all". */
export function reviewRows(review, { show = "proposed" } = {}) {
  if (!review || !Array.isArray(review.entries)) return [];
  return review.entries
    .filter((e) => show === "all" || e.status === "proposed")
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
        why: !proposed ? "already approved" : e.blocked ? `fix first: ${errors.map((f) => f.message).join("; ")}` : "",
        findings: (e.findings || []).map((f) => ({ level: f.severity, text: `${SEVERITY[f.severity] ?? f.severity}: ${f.message}` })),
        cites: (e.citations || []).map((c) => citeText(c)),
      };
    });
}

export function citeText(c) {
  const where = c.doc ? `${c.mpn || shortDoc(c.doc)}${c.page ? `, page ${c.page}` : ""}` : "no document";
  const store = c.doc && !c.in_store ? " (not in the local store)" : "";
  return `${where}${store}: "${c.quote || ""}"`;
}

export function shortDoc(doc) {
  return typeof doc === "string" && doc.startsWith("sha256:") ? doc.slice(0, 19) : String(doc ?? "");
}

/** The headline of the review: what waits for a person, and whether the file itself has problems. */
export function reviewHeadline(review) {
  if (!review) return "";
  if (!review.exists) return "There is no intent file yet: plan the board or import a plan first.";
  const n = review.proposed;
  const ok = review.approvable;
  const errs = review.counts?.error ?? 0;
  const parts = [];
  parts.push(n ? `${n} proposed ${n === 1 ? "entry waits" : "entries wait"} for you; ${ok} can be approved now.` : "Nothing waits for approval.");
  if (errs) parts.push(`The file has ${errs} ${errs === 1 ? "error" : "errors"}: entries with errors cannot be approved until they are fixed.`);
  return parts.join(" ");
}

/** What bringing in a plan did or would do, for a person to read before writing it. */
export function mergeView(res) {
  if (!res) return null;
  const n = (a) => (Array.isArray(a) ? a.length : a || 0);
  const lines = [];
  lines.push(`New entries: ${n(res.added)}. Updated proposed entries: ${n(res.updated)}. Already present: ${res.duplicates ?? 0}.`);
  for (const r of res.refused || []) lines.push(`Refused ${r.ref}: ${r.why}`);
  for (const s of res.ignored_sections || []) lines.push(`Ignored section ${s}: a plan cannot set it`);
  if (res.errors || res.warnings) lines.push(`After the merge the file has ${res.errors} errors and ${res.warnings} warnings.`);
  const changes = (res.changes || []).map((c) => `${c.op} ${c.ref}${c.detail ? `: ${c.detail}` : ""}`);
  let headline;
  if (res.written) headline = `Brought in. The new entries are proposed: review and approve them in the next stage.`;
  else if (!res.valid) headline = "The merged file would not be valid, so it cannot be brought in.";
  else if (!res.changed) headline = "Nothing new: every entry of this plan is already in the intent file.";
  else headline = "Check the changes below, then bring the plan in. Nothing is approved on the way in.";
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
  if (!file) return "Choose a file first.";
  if (file.size > MAX_DOCUMENT_BYTES) return `${file.name} is larger than 25 MB.`;
  if (!/\.(pdf|html?)$/i.test(file.name || "")) return `${file.name} is not a PDF or HTML file.`;
  return "";
}

/** The coding agent setup panel from GET /api/v1/agent-setup. */
export function agentSetupView(st) {
  if (!st) return null;
  const skills = st.skills || [];
  const missing = skills.filter((s) => !s.installed).map((s) => s.name);
  let claude;
  if (!st.claude) claude = { state: "absent", text: "Claude Code was not found on this computer. Install it, then press Check again. Other MCP clients: copy the configuration below." };
  else if (st.registered) claude = { state: "done", text: "Claude Code has copperlint." };
  else claude = { state: "todo", text: "Claude Code is installed but does not have copperlint yet." };
  return {
    claude,
    skills: missing.length
      ? { state: "todo", text: `Skills not installed: ${missing.join(", ")}.`, missing }
      : { state: "done", text: skills.length ? "Every copperlint skill is installed." : "No skills found in this copperlint.", missing },
    json: JSON.stringify(st.json ?? {}, null, 2),
    command: st.claude_command || "",
  };
}
