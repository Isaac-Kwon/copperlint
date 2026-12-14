// What the person decides about agents: the commit that waits for them, the approval switch and the limits
// (Agents tab), and the question before a chat message is sent.
import { t } from "./i18n.js";
import { $, clear, el } from "./dom.js";
import { LIMIT_KEYS, limitValues, pendingView, sendPreview } from "./pure.js";

let ctx = null; // { api, sid, info, act, toast, changed }
let drawn = ""; // what #pending-card shows now; redrawn only on a change, so typing a reason is not lost

export function initPending(context) {
  ctx = context;
}

export function renderPendingCard() {
  const box = $("pending-card");
  const v = pendingView(ctx.info());
  const sig = v ? JSON.stringify([ctx.sid(), v]) : "";
  if (sig === drawn) return;
  drawn = sig;
  clear(box);
  box.hidden = !v;
  if (!v) return;
  const reason = el("input", { type: "text", maxlength: "300", "aria-label": t("pending.reason", "Why you reject it (optional)"), placeholder: t("pending.reason", "Why you reject it (optional)") });
  const accept = el("button", { type: "button", id: "pending-accept", text: t("pending.accept", "Accept") });
  const reject = el("button", { type: "button", id: "pending-reject", text: t("pending.reject", "Reject and undo") });
  accept.addEventListener("click", () => ctx.act("accept", () => ctx.api().txnAccept(ctx.sid(), v.txn)));
  reject.addEventListener("click", () => ctx.act("reject", () => ctx.api().txnReject(ctx.sid(), v.txn, reason.value.trim())));
  box.append(el("strong", { text: v.title }), ...v.lines.map((line) => el("p", { text: line })), el("div", { class: "row-actions" }, accept, reason, reject));
}

/** True while the person types in the limits form: the Agents tab must not be redrawn under them. */
export function editingLimits() {
  return !!document.activeElement?.closest?.("#limits-form");
}

function limitLabels() {
  return {
    max_steps: t("limits.max-steps", "Board steps per agent"),
    max_wall_s: t("limits.max-wall", "Seconds per agent, from its first write"),
    max_chars: t("limits.max-chars", "Tool characters per agent connection"),
    stall_steps: t("limits.stall-steps", "Steps without HARD going down"),
    escalate_nonimproving: t("limits.nonimproving", "Commits in a row without a better score"),
    escalate_rollbacks: t("limits.rollbacks", "Rollbacks in a row"),
  };
}

async function saveLimits(inputs) {
  const values = limitValues(Object.fromEntries(Object.entries(inputs).map(([k, i]) => [k, i.value])));
  if (!values) return ctx.toast(t("limits.invalid", "Each limit is a whole number, 0 or more."), true);
  try {
    await ctx.api().settingsSet(values);
    ctx.toast(t("limits.saved", "Limits saved."));
  } catch (e) {
    ctx.toast(e.message, true);
  }
}

/** The approval switch, the limits that were reached and the limits form, appended to the Agents tab. */
export function renderGovernance(root, settings) {
  const i = ctx.info();
  if (i && i.mode !== "report") {
    const box = el("input", { type: "checkbox", id: "pending-approve" });
    box.checked = !!i.agents?.approve_commits;
    box.addEventListener("change", () => ctx.act("approve-commits", () => ctx.api().approveCommits(ctx.sid(), box.checked)).then(ctx.changed));
    root.append(el("label", { class: "lbl" }, box, el("span", { text: t("pending.switch", "I approve agent commits (this session)") })));
  }
  for (const [actor, hit] of Object.entries(i?.agents?.limits_hit ?? {})) {
    root.append(el("p", { class: "limits-hit", text: t("limits.hit", "{actor} reached the limit {which} ({value}). Resume agents to clear.", { actor, which: limitLabels()[hit.which] ?? hit.which, value: hit.value }) }));
  }
  const known = new Map((settings?.settings ?? []).map((s) => [s.key, s.value]));
  const inputs = {};
  const form = el("form", { id: "limits-form" }, el("p", { class: "muted", text: t("limits.intro", "Limits per agent. 0 means no limit.") }));
  const labels = limitLabels();
  for (const [name, key] of Object.entries(LIMIT_KEYS)) {
    if (!known.has(key)) continue;
    inputs[name] = el("input", { type: "number", min: "0", step: "1" });
    inputs[name].value = String(known.get(key));
    form.append(el("label", { class: "lbl" }, el("span", { text: labels[name] }), inputs[name]));
  }
  if (!Object.keys(inputs).length) return;
  form.append(el("button", { type: "submit", text: t("limits.save", "Save limits") }));
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    saveLimits(inputs);
  });
  root.append(el("details", { open: editingLimits() }, el("summary", { text: t("limits.title", "Agent limits") }), form));
}

/** Show what would be sent; resolves true only when the person presses Send. */
export function confirmSend(doc) {
  const dlg = $("send-dlg");
  const v = sendPreview(doc);
  $("send-note").textContent = v.note;
  $("send-body").textContent = v.body;
  dlg.returnValue = "";
  return new Promise((resolve) => {
    $("send-go").onclick = () => dlg.close("send");
    $("send-cancel").onclick = () => dlg.close("");
    dlg.addEventListener("close", () => resolve(dlg.returnValue === "send"), { once: true });
    dlg.showModal();
  });
}
