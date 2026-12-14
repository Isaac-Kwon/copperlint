// The review dialog's further actions: filter the entries, edit then approve, reject and un-reject, revoke a
// policy approval, mark a citation checked, set rule priorities and edit the approval policy. tools.js builds
// the list; every action here posts to a window-only route with the person's name.
import { $, el } from "./dom.js";
import { t } from "./i18n.js";
import { inFilter } from "./toolsview.js";

export const FILTERS = ["proposed", "approved", "rejected", "policy", "all"];

function filterText(f) {
  if (f === "proposed") return t("review.filter.proposed", "Proposed");
  if (f === "approved") return t("review.filter.approved", "Approved");
  if (f === "rejected") return t("review.filter.rejected", "Rejected");
  if (f === "policy") return t("review.filter.policy", "Approved by policy");
  return t("review.filter.all", "All");
}

export function reasonText(reason) {
  if (reason === "wrong") return t("review.reason.wrong", "It is wrong");
  if (reason === "not_here") return t("review.reason.not-here", "Not on this board");
  if (reason === "later") return t("review.reason.later", "Maybe later");
  if (reason === "edited") return t("review.reason.edited", "Replaced by an edited entry");
  return t("review.reason.text", "Other (say why)");
}

/** How many entries of the review fall under each filter. */
export function filterCounts(review) {
  const entries = review?.entries || [];
  return Object.fromEntries(FILTERS.map((f) => [f, entries.filter((e) => inFilter(e, f)).length]));
}

/** One field of an entry as the text of its input: a string as it is, anything else as JSON. */
export function fieldText(value) {
  return typeof value === "string" ? value : JSON.stringify(value);
}

/**
 * The changes of an edit: `inputs` maps a field to the text in its input. Only changed fields are returned; an
 * emptied input removes the field (null). Throws an Error naming the field whose text is not JSON.
 */
export function editChanges(fields, inputs) {
  const out = {};
  for (const [name, text] of Object.entries(inputs)) {
    if (text === fieldText(fields[name])) continue;
    if (!text.trim()) out[name] = null;
    else if (typeof fields[name] === "string") out[name] = text;
    else {
      try {
        out[name] = JSON.parse(text);
      } catch {
        throw new Error(name);
      }
    }
  }
  return out;
}

/** The priority changes to send: rules whose pick differs from the file's; "" means back to the default. */
export function priorityChanges(rules, picks) {
  const out = {};
  for (const r of rules) if (r.id in picks && picks[r.id] !== r.value) out[r.id] = picks[r.id] || null;
  return out;
}

export function filterChips(review, show, pick) {
  const n = filterCounts(review);
  const bar = el("div", { class: "row-actions", id: "review-filters" });
  for (const f of FILTERS) {
    const b = el("button", { type: "button", "aria-pressed": String(f === show), ...(f === show ? { class: "primary" } : {}), text: `${filterText(f)} (${n[f]})` });
    b.addEventListener("click", () => pick(f));
    bar.append(b);
  }
  return bar;
}

export function statusBadge(r) {
  let text;
  if (r.status === "rejected") text = t("review.badge.rejected", "rejected");
  else if (r.policy) text = t("review.badge.policy", "approved by the policy {name}", { name: r.policy });
  else if (r.status === "approved") text = r.approvedBy ? t("tools.review.approved-by", "approved by {name}", { name: r.approvedBy }) : t("tools.review.approved", "approved");
  else text = r.by ? t("tools.review.proposed-by", "proposed by {name}", { name: r.by }) : t("tools.review.proposed", "proposed");
  return el("span", { class: `badge ${r.status === "approved" ? "ok" : "idle"}`, text });
}

/** Run one window action; on success say so and reopen the review. */
async function send(rc, call, done) {
  const name = rc.person();
  if (!name) return false;
  const res = await rc.attempt(() => call(rc.sid(), name));
  if (!res) return false;
  rc.toast(done);
  rc.refresh();
  rc.reopen();
  return true;
}

function button(text, run) {
  const b = el("button", { type: "button", text });
  b.addEventListener("click", run);
  return b;
}

/** The actions of one entry, and why it was rejected. */
export function rowActions(r, rc) {
  const box = el("div", {});
  if (r.reject) {
    const why = r.reject.text ? `${reasonText(r.reject.reason)}: ${r.reject.text}` : reasonText(r.reject.reason);
    box.append(el("div", { class: "muted", text: t("review.rejected-by", "Rejected by {name}. {why}", { name: r.reject.by, why }) }));
  }
  const bar = el("div", { class: "row-actions" });
  if (r.editable) bar.append(button(t("review.edit", "Edit, then approve..."), () => openEdit(r, rc)));
  if (r.rejectable) bar.append(button(t("review.reject", "Reject..."), () => openReject(r, rc)));
  if (r.status === "rejected") bar.append(button(t("review.unreject", "Un-reject"), () => send(rc, (sid, by) => rc.api.intentUnreject(sid, { refs: [r.ref], by }), t("review.unrejected", "{ref} is proposed again.", { ref: r.ref }))));
  if (r.policy) bar.append(button(t("review.revoke", "Revoke"), () => send(rc, (sid, by) => rc.api.intentRevoke(sid, { refs: [r.ref], by }), t("review.revoked", "{ref} is proposed again: the policy approval is taken back.", { ref: r.ref }))));
  if (bar.children.length) box.append(bar);
  return box;
}

/** The citations of one entry, each with the person's "I checked this". */
export function citationRows(r, rc) {
  return r.citations.map((c) => {
    const box = el("input", { type: "checkbox", ...(c.checkedBy ? { checked: true } : {}) });
    box.addEventListener("change", async () => {
      const checked = box.checked;
      const ok = await send(rc, (sid, by) => rc.api.intentCiteCheck(sid, { ref: r.ref, index: c.index, checked, by }), t("review.cite.saved", "Citation check recorded."));
      if (!ok) box.checked = !checked;
    });
    const label = c.checkedBy ? t("review.cite.checked-by", "checked by {name}", { name: c.checkedBy }) : t("review.cite.check", "I checked this");
    return el("div", { class: "cite" }, `${c.text} `, el("label", { class: "chk" }, box, ` ${label}`));
  });
}

function popup(id, title, ...body) {
  let d = $(id);
  if (d) d.remove();
  d = el("dialog", { id, class: "tool-dlg", "aria-labelledby": `${id}-title` });
  d.append(el("h2", { id: `${id}-title`, text: title }), ...body, el("p", { class: "end" }, button(t("common.close", "Close"), () => d.close())));
  ($("live") || document.body).append(d);
  d.showModal();
  return d;
}

function openReject(r, rc) {
  const select = el("select", { "aria-label": t("review.reject.reason", "Reason") });
  for (const reason of ["wrong", "not_here", "later", "text"]) select.append(el("option", { value: reason, text: reasonText(reason) }));
  const words = el("input", { type: "text", maxlength: "300", "aria-label": t("review.reject.note", "Note (optional)") });
  const go = el("button", { type: "button", class: "primary", text: t("review.reject.go", "Reject") });
  const d = popup("review-reject-dlg", t("review.reject.title", "Reject {ref}", { ref: r.ref }),
    el("p", { text: t("review.reject.explain", "A rejected entry has no effect, and an agent cannot propose it again until you un-reject it.") }),
    el("label", { class: "col" }, t("review.reject.reason", "Reason"), select),
    el("label", { class: "col" }, t("review.reject.note", "Note (optional)"), words),
    el("div", { class: "row-actions" }, go));
  go.addEventListener("click", async () => {
    const text = words.value.trim();
    const body = { refs: [r.ref], reason: select.value, ...(text ? { text } : {}) };
    if (await send(rc, (sid, by) => rc.api.intentReject(sid, { ...body, by }), t("review.reject.done", "{ref} is rejected.", { ref: r.ref }))) d.close();
  });
}

function openEdit(r, rc) {
  const inputs = {};
  const rows = Object.entries(r.fields).map(([name, value]) => {
    inputs[name] = el("input", { type: "text", value: fieldText(value), spellcheck: "false" });
    return el("label", { class: "col" }, el("span", { class: "mono", text: name }), inputs[name]);
  });
  const go = el("button", { type: "button", class: "primary", text: t("review.edit.go", "Approve my version") });
  const d = popup("review-edit-dlg", t("review.edit.title", "Edit {ref}", { ref: r.ref }),
    el("p", { text: t("review.edit.explain", "Your version is approved as your own entry and the proposal is rejected. Lists and objects are written as JSON; an emptied field is removed.") }),
    ...rows, el("div", { class: "row-actions" }, go));
  go.addEventListener("click", async () => {
    let changes;
    try {
      changes = editChanges(r.fields, Object.fromEntries(Object.entries(inputs).map(([k, v]) => [k, v.value])));
    } catch (e) {
      rc.toast(t("review.edit.bad-json", "{field} is not valid JSON.", { field: e.message }), true);
      return;
    }
    if (!Object.keys(changes).length) {
      rc.toast(t("review.edit.same", "Nothing was changed: approve the proposal itself."), true);
      return;
    }
    if (await send(rc, (sid, by) => rc.api.intentEditApprove(sid, { ref: r.ref, changes, by }), t("review.edit.done", "Your version of {ref} is approved.", { ref: r.ref }))) d.close();
  });
}

export async function openPolicy(rc) {
  const doc = await rc.attempt(() => rc.api.intentPolicy(rc.sid()));
  if (!doc) return;
  const area = el("textarea", { rows: "14", spellcheck: "false", class: "entry-text", "aria-label": t("review.policy.title", "Approval policy") });
  area.value = doc.text || doc.template;
  const save = el("button", { type: "button", class: "primary", text: t("review.policy.save", "Save the policy") });
  const none = el("button", { type: "button", text: t("review.policy.none", "Approve nothing automatically") });
  const d = popup("review-policy-dlg", t("review.policy.title", "Approval policy"),
    el("p", { text: t("review.policy.explain", "The policy names the entry kinds that may be approved without you. Fact overrides and allowed HARD cases are always yours to approve. Priorities are too.") }),
    el("p", { class: "muted small", text: t("review.policy.ref", "The intent file names: {ref}", { ref: doc.ref }) }),
    ...(doc.problem ? [el("p", { class: "finding warning", text: doc.problem })] : []),
    area, el("div", { class: "row-actions" }, save, none));
  const put = async (text) => {
    if (await send(rc, (sid, by) => rc.api.intentSetPolicy(sid, { text, by }), t("review.policy.saved", "Approval policy saved."))) d.close();
  };
  save.addEventListener("click", () => put(area.value));
  none.addEventListener("click", () => put(""));
}

export async function openPriorities(rc) {
  const doc = await rc.attempt(() => rc.api.intentPriorities(rc.sid()));
  if (!doc) return;
  const picks = {};
  const rows = doc.rules.map((r) => {
    const select = el("select", { "aria-label": t("review.pri.rule", "Priority of {rule}", { rule: r.id }) });
    const byDefault = r.tier === "HARD" ? t("review.pri.hard", "HARD (on)") : t("review.pri.default", "default ({level})", { level: r.default });
    select.append(el("option", { value: "", text: byDefault }));
    for (const level of r.tier === "HARD" ? ["off"] : ["P1", "P2", "P3", "off"]) select.append(el("option", { value: level, text: level === "off" ? t("review.pri.off", "off") : level }));
    select.value = r.value;
    select.addEventListener("change", () => {
      picks[r.id] = select.value;
    });
    return el("li", {}, el("span", { class: "grow mono", text: r.id }), select);
  });
  const save = el("button", { type: "button", class: "primary", text: t("review.pri.save", "Save priorities") });
  const d = popup("review-priorities-dlg", t("review.pri.title", "Rule priorities"),
    el("p", { text: t("review.pri.explain", "P1 weighs 9, P2 3 and P3 1 in the SOFT cost. A rule that is off does not run.") }),
    ...(doc.status === "proposed" ? [el("p", { class: "finding warning", text: t("review.pri.proposed", "The file holds proposed priorities that are not in use. Saving here replaces them.") })] : []),
    el("ul", { class: "plain" }, ...rows), el("div", { class: "row-actions" }, save));
  save.addEventListener("click", async () => {
    const changes = priorityChanges(doc.rules, picks);
    if (!Object.keys(changes).length) {
      d.close();
      return;
    }
    if (await send(rc, (sid, by) => rc.api.intentSetPriorities(sid, { rules: changes, by }), t("review.pri.saved", "Priorities saved."))) d.close();
  });
}
