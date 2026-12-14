// What copperlint classified on the board (net kinds and planes, decoupling classes, part roles, packages and
// heights), each with its reason, and the person's corrections of it. Shown in the first stage of the Flow tab.
import { t } from "./i18n.js";
import { clear, el } from "./dom.js";

const NET_FIELDS = ["net_kind", "plane_net"];
const DECAP_FIELDS = ["decap_class"];
const PART_FIELDS = ["role", "package_class", "height_mm"];

// ---- pure: rows and request bodies ----------------------------------------------------------------------------

/** The panel's rows from the facts view: nets, capacitors and parts, each with the corrections that apply. */
export function factRows(data) {
  const applying = (on, target, fields) => (data?.overrides || []).filter((o) => o.on === on && o.target === target && fields.includes(o.field));
  const nets = (data?.nets || []).map((x) => ({
    title: x.name,
    on: { net: x.name },
    fields: NET_FIELDS,
    values: { net_kind: x.kind, plane_net: !!x.plane_net },
    evidence: x.evidence || "",
    overrides: applying("net", x.name, NET_FIELDS),
  }));
  const decaps = (data?.decaps || []).map((x) => ({
    title: x.ref,
    nets: x.nets || [],
    on: { part: x.id },
    fields: DECAP_FIELDS,
    values: { decap_class: x.class },
    evidence: x.evidence || "",
    overrides: applying("part", x.id, DECAP_FIELDS),
  }));
  const parts = (data?.parts || []).map((x) => ({
    title: x.value ? `${x.ref} (${x.value})` : x.ref,
    on: { part: x.id },
    fields: PART_FIELDS,
    values: { role: x.role, package_class: x.package_class, height_mm: x.height_mm },
    evidence: x.role_evidence || "",
    heightSource: x.height_source || "",
    overrides: applying("part", x.id, PART_FIELDS),
  }));
  return { nets, decaps, parts };
}

/** The body of the override request, or null while something is missing or the value is not usable. */
export function overrideRequest(on, field, raw, reason, by) {
  const text = String(raw ?? "").trim();
  let value = text;
  if (field === "plane_net") value = text === "true" ? true : text === "false" ? false : "";
  if (field === "height_mm") value = Number(text) > 0 ? Number(text) : "";
  const why = String(reason ?? "").trim();
  const name = String(by ?? "").trim();
  if (value === "" || !why || !name) return null;
  return { on, field, value, reason: why, by: name };
}

// ---- the panel ------------------------------------------------------------------------------------------------

let ctx = null; // { api, sid, name, setName, toast, errorText, redraw }
let data = null;
let dataFor = "";
let stale = true;
let loading = false;
let failed = "";
const open = { panel: false, nets: false, decaps: false, parts: false };

export function initFacts(context) {
  ctx = context;
}

export function resetFacts() {
  data = null;
  dataFor = "";
  stale = true;
  failed = "";
}

/** The board or the intent changed: read again (now when the panel is open). */
export function invalidateFacts() {
  stale = true;
  if (open.panel) load();
}

async function load() {
  const id = ctx?.sid();
  if (!id || loading) return;
  loading = true;
  stale = false;
  try {
    const doc = await ctx.api().facts(id);
    if (id === ctx.sid()) {
      data = doc;
      dataFor = id;
      failed = "";
    }
  } catch (e) {
    failed = ctx.errorText(e);
  }
  loading = false;
  if (stale) await load();
  else ctx.redraw();
}

function fieldLabel(field) {
  return {
    net_kind: t("facts.field.net-kind", "Net kind"),
    plane_net: t("facts.field.plane-net", "Plane net"),
    decap_class: t("facts.field.decap-class", "Capacitor class"),
    role: t("facts.field.role", "Role"),
    package_class: t("facts.field.package", "Package"),
    height_mm: t("facts.field.height", "Height, mm"),
  }[field] ?? field;
}

function valueText(value) {
  if (value === true) return t("facts.yes", "yes");
  if (value === false) return t("facts.no", "no");
  return value === null || value === undefined ? t("facts.unknown", "unknown") : String(value);
}

async function removeOverride(override) {
  const by = ctx.name();
  if (!by) return ctx.toast(t("facts.need-name", "Enter your name above: it is recorded with the correction."), true);
  try {
    await ctx.api().factOverrideRemove(ctx.sid(), { ref: override.ref, by });
    ctx.toast(t("facts.removed", "Correction removed."));
    invalidateFacts();
  } catch (e) {
    ctx.toast(ctx.errorText(e), true);
  }
}

function overrideLine(o) {
  const remove = el("button", { type: "button", text: t("facts.remove", "Remove") });
  remove.addEventListener("click", () => removeOverride(o));
  const state = o.status === "approved"
    ? t("facts.set-by", "set by {name}", { name: o.approved_by })
    : t("facts.not-in-force", "{status}, not in use", { status: o.status });
  return el("p", { class: "facts-ovr" }, el("span", { text: `${o.label}: ${fieldLabel(o.field)} = ${valueText(o.value)} (${state}) ${o.reason}` }), " ", remove);
}

function openDialog(row) {
  document.getElementById("facts-ovr-dlg")?.remove();
  const field = el("select", { id: "facts-ovr-field" }, ...row.fields.map((f) => el("option", { value: f, text: fieldLabel(f) })));
  const slot = el("span", {});
  let input = null;
  const drawValue = () => {
    const choices = data?.choices?.[field.value];
    input = choices
      ? el("select", { id: "facts-ovr-value" }, ...choices.map((v) => el("option", { value: String(v), text: valueText(v) })))
      : el("input", { id: "facts-ovr-value", type: "number", min: "0", step: "any" });
    const now = row.values[field.value];
    if (now !== null && now !== undefined) input.value = String(now);
    clear(slot).append(input);
  };
  field.addEventListener("change", drawValue);
  drawValue();
  const reason = el("input", { id: "facts-ovr-reason", type: "text", maxlength: "300" });
  const name = el("input", { id: "facts-ovr-name", type: "text", maxlength: "200", autocomplete: "name" });
  name.value = ctx.name();
  const error = el("p", { class: "bad", role: "alert" });
  const save = el("button", { type: "submit", text: t("facts.save", "Save correction") });
  const cancel = el("button", { type: "button", text: t("facts.cancel", "Cancel") });
  const label = (text, control) => el("label", { class: "lbl" }, el("span", { text }), control);
  const form = el("form", {},
    el("h3", { text: t("facts.dialog-title", "Correct {target}", { target: row.title }) }),
    label(t("facts.what", "What"), field),
    label(t("facts.value", "Value"), slot),
    label(t("facts.reason", "Why"), reason),
    label(t("facts.name", "Your name"), name),
    error,
    el("div", { class: "row-actions" }, save, cancel));
  const dlg = el("dialog", { id: "facts-ovr-dlg" }, form);
  cancel.addEventListener("click", () => dlg.close());
  dlg.addEventListener("close", () => dlg.remove());
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const body = overrideRequest(row.on, field.value, input.value, reason.value, name.value);
    if (!body) {
      error.textContent = t("facts.incomplete", "Give a value, the reason and your name.");
      return;
    }
    save.disabled = true;
    try {
      await ctx.api().factOverride(ctx.sid(), body);
      ctx.setName(body.by);
      dlg.close();
      ctx.toast(t("facts.saved", "Correction saved."));
      invalidateFacts();
    } catch (e) {
      error.textContent = ctx.errorText(e);
      save.disabled = false;
    }
  });
  document.body.append(dlg);
  dlg.showModal();
}

function rowView(kind, row, n) {
  const button = el("button", { type: "button", text: t("facts.override", "Override...") });
  button.addEventListener("click", () => openDialog(row));
  const values = row.fields.map((f) => `${fieldLabel(f)}: ${valueText(row.values[f])}`).join(", ");
  const why = [
    row.nets?.length ? row.nets.join(" / ") : "",
    row.evidence,
    row.heightSource ? t("facts.height-from", "height from: {source}", { source: row.heightSource }) : "",
  ].filter(Boolean).join("; ");
  return el("div", { class: "facts-row", id: `facts-row-${kind}-${n}` },
    el("div", {}, el("strong", { text: row.title }), ` ${values} `, button),
    el("div", { class: "muted", text: why }),
    ...row.overrides.map(overrideLine));
}

function group(kind, title, rows) {
  const box = el("details", {}, el("summary", { text: `${title} (${rows.length})` }));
  box.open = open[kind];
  box.addEventListener("toggle", () => {
    open[kind] = box.open;
  });
  box.append(...rows.map((row, n) => rowView(kind, row, n)));
  return box;
}

/** The collapsible "What copperlint classified" panel. */
export function factsBlock() {
  const panel = el("details", { id: "facts-panel" }, el("summary", { text: t("facts.title", "What copperlint classified") }));
  panel.open = open.panel;
  panel.addEventListener("toggle", () => {
    open.panel = panel.open;
    if (panel.open && (stale || dataFor !== ctx.sid())) load();
  });
  if (failed) panel.append(el("p", { class: "bad", text: failed }));
  if (!data || dataFor !== ctx.sid()) {
    if (!failed) panel.append(el("p", { class: "muted", text: t("facts.reading", "Reading the board facts...") }));
    return panel;
  }
  const rows = factRows(data);
  panel.append(el("p", { class: "muted", text: t("facts.intro", "A correction is recorded with your name and the reason in the plan file; the board is not changed.") }));
  if (data.overrides.length) {
    panel.append(el("h4", { text: t("facts.corrections", "Corrections") }), ...data.overrides.map(overrideLine));
  }
  panel.append(
    group("nets", t("facts.nets", "Nets"), rows.nets),
    group("decaps", t("facts.decaps", "Capacitors between power and ground"), rows.decaps),
    group("parts", t("facts.parts", "Parts"), rows.parts),
  );
  return panel;
}
