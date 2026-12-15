// What a person sees and decides before anything changes: the preview of a placer run, an assembly step or a fix
// (with the part boxes drawn on the board) and Apply / Discard; the part menu; waiving a SOFT finding; allowing a
// HARD one by specification. DOM code only: the shapes and texts are in pure.js.
import { ApiError } from "./api.js";
import { t } from "./i18n.js";
import { $, clear, el } from "./dom.js";
import { allowRequest, ghostBoxes, partMenuItems, previewLines, previewModel, waiveTarget } from "./pure.js";

let ctx = null; // { api, sid, info, name, setName, toast, errorText, redraw, report, meta, refresh }
let cur = null; // the preview on show: { kind, model, apply, discard, key }
let timer = 0;

export function initPreview(context) {
  ctx = context;
}

// ---- the preview bar ------------------------------------------------------------------------------------------

function stale() {
  return !!cur && !!cur.model.hash && ctx.info()?.state_hash !== cur.model.hash;
}

export function previewOn() {
  return !!cur;
}

function title(kind) {
  if (kind === "place") return t("preview.title-place", "Preview of the placer run");
  if (kind === "step") return t("preview.title-step", "Preview of the assembly step");
  return t("preview.title-fix", "Preview of the fix");
}

/** Draw the bar again (also when the board changed under it: then Apply is off and the text says why). */
export function renderPreviewBar() {
  const box = $("preview-bar");
  clear(box);
  box.hidden = !cur;
  if (!cur) return;
  const old = stale();
  const apply = el("button", { type: "button", id: "preview-apply", text: t("preview.apply", "Apply"), disabled: old || !cur.model.moves.length || cur.model.newHard.length > 0, title: cur.model.newHard.length ? t("preview.apply-off", "Apply is off while the preview adds HARD findings.") : "" });
  const discard = el("button", { type: "button", id: "preview-discard", text: t("preview.discard", "Discard") });
  apply.addEventListener("click", () => applyNow(apply));
  discard.addEventListener("click", () => discardNow());
  const lines = old ? [t("preview.stale", "The board changed since this preview. Nothing was applied; run it again.")] : previewLines(cur.model);
  box.append(el("strong", { text: title(cur.kind) }), ...lines.map((x) => el("span", { class: "grow", text: x })), apply, discard);
}

/** The ghost boxes of the preview on show, appended to the board's hit layer. */
export function drawGhosts(layer, meta, width) {
  if (!cur || !meta || stale()) return;
  for (const g of ghostBoxes(meta, cur.model.moves, width)) {
    for (const [kind, b] of [["from", g.from], ["to", g.to]]) {
      const d = el("div", { class: `hit ghost-${kind}`, title: `${g.ref} (${kind === "from" ? t("preview.now", "now") : t("preview.after", "after")})` });
      Object.assign(d.style, { left: `${b.left}px`, top: `${b.top}px`, width: `${b.width}px`, height: `${b.height}px` });
      layer.append(d);
    }
  }
}

function show(next) {
  cur = next;
  renderPreviewBar();
  ctx.redraw();
}

async function discardNow() {
  const key = cur?.key;
  cur = null;
  renderPreviewBar();
  ctx.redraw();
  if (key) await ctx.api().previewDiscard(ctx.sid(), key).catch(() => {});
}

async function applyNow(button) {
  const now = cur;
  if (!now) return;
  button.disabled = true;
  try {
    await now.apply();
    ctx.toast(t("preview.applied", "Applied as one step. Undo in KiCad (Ctrl+Z) takes it back."));
  } catch (e) {
    ctx.toast(e instanceof ApiError && e.code === "board_changed" ? t("preview.stale", "The board changed since this preview. Nothing was applied; run it again.") : ctx.errorText(e), true);
  }
  cur = null;
  renderPreviewBar();
  ctx.redraw();
  ctx.refresh();
}

/** Drop the preview when the session changes. */
export function resetPreview() {
  clearTimeout(timer);
  cur = null;
  if ($("preview-bar")) renderPreviewBar();
}

// ---- starting a preview ---------------------------------------------------------------------------------------

/** Run the placer as a preview: nothing moves until Apply. */
export async function previewPlace(mode, seed) {
  const sid = ctx.sid();
  const { job } = await ctx.api().placePreview(sid, mode, seed);
  const bar = $("preview-bar");
  clear(bar);
  bar.hidden = false;
  const cancel = el("button", { type: "button", text: t("preview.cancel", "Cancel") });
  cancel.addEventListener("click", () => {
    clearTimeout(timer);
    ctx.api().cancelJob(sid, job).catch(() => {});
    renderPreviewBar();
  });
  bar.append(el("strong", { text: title("place") }), el("span", { class: "grow", text: t("preview.running", "The placer is running; nothing is applied.") }), cancel);
  const poll = async () => {
    if (sid !== ctx.sid()) return;
    let v;
    try {
      v = await ctx.api().job(sid, job);
    } catch (e) {
      ctx.toast(ctx.errorText(e), true);
      return renderPreviewBar();
    }
    if (v.status === "queued" || v.status === "running") {
      timer = setTimeout(poll, 700);
      return;
    }
    if (v.status !== "done") {
      ctx.toast(v.error?.message || t("preview.failed", "The placer did not finish."), true);
      return renderPreviewBar();
    }
    const model = previewModel("place", v.result);
    if (!model.moves.length) {
      ctx.toast(t("preview.nothing", "Nothing would move."));
      return renderPreviewBar();
    }
    show({ kind: "place", model, key: job, apply: () => ctx.api().placeApply(sid, job, model.hash) });
  };
  poll();
}

/** An assembly step as a preview; `body` is the answer the person chose (accept or choose). */
export async function previewStep(body) {
  const sid = ctx.sid();
  const res = await ctx.api().assemblyStep(sid, { ...body, preview: true });
  const model = previewModel("step", res);
  if (!model.moves.length) {
    ctx.toast(t("preview.nothing", "Nothing would move."));
    return null;
  }
  show({ kind: "step", model, key: res.preview_id, apply: () => ctx.api().assemblyStepApply(sid, res.preview_id, model.hash) });
  return res;
}

/** One fix entry of a finding as a preview. */
export async function previewFix(v, index) {
  const sid = ctx.sid();
  const res = await ctx.api().fixPreview(sid, { violation: v.id, index });
  const model = previewModel("fix", res);
  show({ kind: "fix", model, apply: () => ctx.api().fixApply(sid, { violation: v.id, index, expected_state_hash: model.hash }) });
}

// ---- dialogs ----------------------------------------------------------------------------------------------------

const label = (text, control) => el("label", { class: "lbl" }, el("span", { text }), control);

function dialog(id, children) {
  const dlg = el("dialog", { id }, ...children);
  dlg.addEventListener("close", () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
  return dlg;
}

/** Waive one SOFT finding: the limit it was measured against becomes what was measured, with the person's reason. */
export function openWaive(v) {
  const target = waiveTarget(v);
  if (!target.ok) return ctx.toast(target.reason, true);
  const reason = el("input", { id: "waive-reason", type: "text", maxlength: "300" });
  const name = el("input", { id: "waive-name", type: "text", maxlength: "200", autocomplete: "name" });
  name.value = ctx.name();
  const error = el("p", { class: "bad", role: "alert" });
  const go = el("button", { type: "submit", text: t("waive.go", "Waive") });
  const cancel = el("button", { type: "button", text: t("waive.cancel", "Cancel") });
  const form = el("form", {},
    el("h3", { text: t("waive.title", "Waive {rule}", { rule: v.rule }) }),
    el("p", { class: "muted", text: t("waive.intro", "Sets the limit {param} here to what was measured ({value} {unit}), rounded outward, so the finding goes. The plan file records it with your name and reason; the board is not changed.", { param: v.limit_source.param, value: v.measured, unit: v.unit || "" }) }),
    label(t("waive.reason", "Why"), reason), label(t("waive.name", "Your name"), name), error,
    el("div", { class: "row-actions" }, go, cancel));
  const dlg = dialog("waive-dlg", [form]);
  cancel.addEventListener("click", () => dlg.close());
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!reason.value.trim() || !name.value.trim()) {
      error.textContent = t("waive.incomplete", "Give the reason and your name.");
      return;
    }
    go.disabled = true;
    try {
      await ctx.api().intentWaive(ctx.sid(), { violation: v.id, reason: reason.value.trim(), by: name.value.trim() });
      ctx.setName(name.value.trim());
      dlg.close();
      ctx.toast(t("waive.done", "Waived. The limit is in the plan file."));
      ctx.refresh();
    } catch (e) {
      error.textContent = ctx.errorText(e);
      go.disabled = false;
    }
  });
}

let allowable = null;

/** Allow one HARD finding by specification: a basis, a citation or note, then a second confirmation. */
export async function openAllow(v) {
  try {
    allowable ??= await ctx.api().intentAllowable(ctx.sid());
  } catch (e) {
    return ctx.toast(ctx.errorText(e), true);
  }
  const spec = allowable.rules[v.rule];
  if (!spec) return ctx.toast(t("allow.not-allowable", "{rule} takes no allowance: only the rules that list one can be allowed by specification.", { rule: v.rule }), true);
  const basis = el("select", { id: "allow-basis" }, ...spec.bases.map((b) => el("option", { value: b, text: basisLabel(b) })));
  const scope = el("select", { id: "allow-scope" }, ...spec.scopes.map((s) => el("option", { value: s, text: scopeLabel(s) })));
  const docs = allowable.documents || [];
  const doc = el("input", { id: "allow-doc", type: "text", list: "allow-docs", placeholder: t("allow.doc-ph", "document (sha256:...) or reference text") });
  const docList = el("datalist", { id: "allow-docs" }, ...docs.map((d) => el("option", { value: d.doc, text: `${d.mpn || d.title || d.kind}` })));
  const page = el("input", { id: "allow-page", type: "number", min: "1", step: "1" });
  const quote = el("input", { id: "allow-quote", type: "text", maxlength: "300" });
  const note = el("input", { id: "allow-note", type: "text", maxlength: "300" });
  const within = el("input", { id: "allow-within", type: "text", maxlength: "200", placeholder: t("allow.within-ph", "keepout label or keepouts/<id>") });
  const process = el("input", { id: "allow-process", type: "text", maxlength: "200" });
  const cost = el("input", { id: "allow-cost", type: "text", maxlength: "100" });
  const name = el("input", { id: "allow-name", type: "text", maxlength: "200", autocomplete: "name" });
  name.value = ctx.name();
  const fab = ctx.report()?.fab_applied?.via_in_pad_policy?.source;
  const useFab = fab && v.rule === "VIA-IN-PAD" ? el("button", { type: "button", id: "allow-fab", text: t("allow.use-fab", "Use the fab profile's text as the source") }) : null;
  useFab?.addEventListener("click", () => {
    doc.value = String(fab);
    quote.value = String(fab).slice(0, 300);
  });
  const error = el("p", { class: "bad", role: "alert" });
  const preview = el("pre", { id: "allow-entry", hidden: true });
  const effect = el("p", { id: "allow-effect", hidden: true });
  const check = el("button", { type: "submit", text: t("allow.check", "Check and show the entry") });
  const confirm = el("button", { type: "button", id: "allow-confirm", text: t("allow.confirm", "Confirm: allow this"), hidden: true });
  const cancel = el("button", { type: "button", text: t("allow.cancel", "Cancel") });
  const cited = () => allowable.cited.includes(basis.value);
  const sync = () => {
    row.cite.hidden = !cited();
    row.note.hidden = cited();
    row.within.hidden = v.rule !== "HARD-KEEPOUT";
  };
  const row = {
    cite: el("div", {}, label(t("allow.doc", "Source"), doc), docList, label(t("allow.page", "Page"), page), label(t("allow.quote", "Quote from the source"), quote), useFab),
    note: label(t("allow.note", "Why (at least 12 characters)"), note),
    within: label(t("allow.within", "Keepout area it is allowed in"), within),
  };
  basis.addEventListener("change", sync);
  const form = el("form", {},
    el("h3", { text: t("allow.title", "Allow {rule} by specification", { rule: v.rule }) }),
    el("p", { class: "muted", text: t("allow.intro", "A HARD finding stays a finding until a person allows it on a stated basis. It then moves to the report's allowed list, with this basis, source and consequence. Nothing is approved for you.") }),
    label(t("allow.basis", "Basis"), basis), label(t("allow.scope", "Applies to"), scope), row.cite, row.note, row.within,
    label(t("allow.process", "Process it needs (optional)"), process), label(t("allow.cost", "Extra cost (optional)"), cost),
    label(t("allow.name", "Your name"), name), error, preview, effect,
    el("div", { class: "row-actions" }, check, confirm, cancel));
  sync();
  const dlg = dialog("allow-dlg", [form]);
  cancel.addEventListener("click", () => dlg.close());
  let code = "";
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const body = allowRequest({
      violation: v.id, basis: basis.value, scope: scope.value, by: name.value, note: note.value,
      doc: doc.value, page: page.value, quote: quote.value, within: within.value, process: process.value, extra_cost: cost.value,
    });
    if (!body || (cited() && !body.citations)) {
      error.textContent = cited() ? t("allow.incomplete-cited", "This basis needs a source and a quote, and your name.") : t("allow.incomplete", "Give a note and your name.");
      return;
    }
    check.disabled = true;
    error.textContent = "";
    try {
      const res = await ctx.api().intentAllow(ctx.sid(), body);
      code = res.confirm;
      preview.textContent = res.text;
      preview.hidden = false;
      effect.textContent = t("allow.effect", "HARD findings now {before}; with this entry {after}.", { before: res.effect?.hard_before ?? "?", after: res.effect?.hard_after ?? "?" });
      effect.hidden = false;
      confirm.hidden = false;
      for (const c of [basis, scope, doc, page, quote, note, within, process, cost, name]) c.disabled = true;
    } catch (e) {
      error.textContent = ctx.errorText(e);
    }
    check.disabled = false;
  });
  confirm.addEventListener("click", async () => {
    confirm.disabled = true;
    try {
      await ctx.api().intentAllow(ctx.sid(), { confirm: code, by: name.value.trim() });
      ctx.setName(name.value.trim());
      dlg.close();
      ctx.toast(t("allow.done", "Allowed. The finding is listed under allowed, with its basis."));
      ctx.refresh();
    } catch (e) {
      error.textContent = ctx.errorText(e);
      confirm.disabled = false;
    }
  });
}

function basisLabel(b) {
  switch (b) {
    case "fab_process": return t("allow.basis-fab", "Fab process (cited)");
    case "datasheet": return t("allow.basis-datasheet", "Datasheet (cited)");
    case "mechanical": return t("allow.basis-mechanical", "Mechanical (a note)");
    default: return t("allow.basis-engineering", "Engineering judgment (a note)");
  }
}

function scopeLabel(s) {
  switch (s) {
    case "pin": return t("allow.scope-pin", "this pin");
    case "pair": return t("allow.scope-pair", "this pair of parts");
    default: return t("allow.scope-part", "this part");
  }
}

// ---- the part menu ------------------------------------------------------------------------------------------------

let menuClose = null;

export function closePartMenu() {
  menuClose?.();
}

/** The menu of a part, at the pointer (x, y in page pixels). `part` is a footprint of the board meta. */
export function openPartMenu(part, x, y, { lock, parts }) {
  closePartMenu();
  const box = el("div", { id: "partmenu", role: "menu", class: "partmenu" });
  const done = () => {
    box.remove();
    document.removeEventListener("pointerdown", away, true);
    document.removeEventListener("keydown", esc, true);
    menuClose = null;
  };
  const away = (ev) => {
    if (!box.contains(ev.target)) done();
  };
  const esc = (ev) => {
    if (ev.key === "Escape") done();
  };
  for (const item of partMenuItems(part)) {
    const b = el("button", { type: "button", role: "menuitem", text: item.label, disabled: !!item.disabled });
    b.addEventListener("click", async () => {
      done();
      try {
        if (item.kind === "lock") return await lock(part);
        await makeConstraint(part, item.kind, parts);
      } catch (e) {
        ctx.toast(ctx.errorText(e), true);
      }
    });
    box.append(b);
  }
  document.body.append(box);
  Object.assign(box.style, { left: `${Math.min(x, window.innerWidth - 260)}px`, top: `${Math.min(y, window.innerHeight - 220)}px` });
  document.addEventListener("pointerdown", away, true);
  document.addEventListener("keydown", esc, true);
  menuClose = done;
  box.querySelector("button:not([disabled])")?.focus();
}

async function makeConstraint(part, kind, parts) {
  let name = ctx.name();
  if (!name) {
    name = await askName();
    if (!name) return;
  }
  const body = { part: part.id, kind, by: name };
  if (kind === "next_to") {
    const other = await pickOther(part, parts);
    if (!other) return;
    body.other = other.id;
  }
  const res = await ctx.api().intentPart(ctx.sid(), body);
  ctx.setName(name);
  ctx.toast(t("partmenu.done", "Added {entry}: {purpose}", { entry: res.entry, purpose: res.purpose }));
  ctx.refresh();
}

function askName() {
  return new Promise((resolve) => {
    const name = el("input", { id: "partmenu-name", type: "text", maxlength: "200", autocomplete: "name" });
    const ok = el("button", { type: "submit", text: t("partmenu.ok", "Continue") });
    const cancel = el("button", { type: "button", text: t("partmenu.cancel", "Cancel") });
    const form = el("form", {}, el("p", { text: t("partmenu.who", "A constraint from this menu is approved at once under your name.") }), label(t("partmenu.name", "Your name"), name), el("div", { class: "row-actions" }, ok, cancel));
    const dlg = dialog("partmenu-dlg", [form]);
    let value = "";
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      value = name.value.trim();
      if (value) dlg.close();
    });
    cancel.addEventListener("click", () => dlg.close());
    dlg.addEventListener("close", () => resolve(value));
  });
}

function pickOther(part, parts) {
  return new Promise((resolve) => {
    const refs = parts.filter((f) => f.ref !== part.ref);
    const pick = el("select", { id: "partmenu-other" }, ...refs.map((f) => el("option", { value: f.ref, text: f.value ? `${f.ref} (${f.value})` : f.ref })));
    const ok = el("button", { type: "submit", text: t("partmenu.next-ok", "Keep close") });
    const cancel = el("button", { type: "button", text: t("partmenu.next-cancel", "Cancel") });
    const form = el("form", {}, el("p", { text: t("partmenu.next-text", "Keep {ref} within its current pad distance (rounded up to 0.1 mm) of:", { ref: part.ref }) }), pick, el("div", { class: "row-actions" }, ok, cancel));
    const dlg = dialog("partmenu-next-dlg", [form]);
    let chosen = null;
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      chosen = refs.find((f) => f.ref === pick.value) ?? null;
      dlg.close();
    });
    cancel.addEventListener("click", () => dlg.close());
    dlg.addEventListener("close", () => resolve(chosen));
  });
}
