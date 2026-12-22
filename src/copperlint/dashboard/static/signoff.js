// The sign-off page: what a person looks at before signing off a board state, with the DRC items they can set
// aside and the MANUAL items they can attest. Every write here is the person's own action (window login).
import { t } from "./i18n.js";
import { $, clear, el } from "./dom.js";
import { errorText, fmt } from "./pure.js";
import { heuristicDefaults } from "./why.js";

let ctx = null; // { api, sid, name, setName, toast, refresh }

export function initSignoff(context) {
  ctx = context;
}

// ---- pure ------------------------------------------------------------------------------------------------------

export function signoffStatus(signed) {
  if (!signed) return t("signoff.none", "Not signed off yet.");
  const vars = { by: signed.by, date: String(signed.at).slice(0, 10) };
  if (signed.current) return t("signoff.current", "Signed off by {by} on {date}.", vars);
  return signed.stale_reason === "attestations_changed"
    ? t("signoff.stale-attest", "Signed off by {by} on {date}; stale: the attestations changed.", vars)
    : t("signoff.stale-board", "Signed off by {by} on {date}; stale: the board or the intent changed.", vars);
}

const refs = (x) => (x?.length ? x.join(", ") : "-");

const finding = (v) => `${v.rule} ${refs(v.refs)}: ${v.hint ?? v.id}`;

function filesLines(files) {
  const out = [];
  const dru = files?.dru;
  if (dru) {
    if (dru.problem) out.push(t("signoff.dru-problem", "{path}: {problem}", { path: dru.path, problem: dru.problem }));
    else if (!dru.present) out.push(t("signoff.dru-none", "No copperlint block in {path}.", { path: dru.path }));
    else {
      out.push(t("signoff.dru", "copperlint block in {path}, hash {hash}.", { path: dru.path, hash: dru.hash }));
      if (dru.edited) out.push(t("signoff.dru-edited", "The block was edited by hand."));
    }
  }
  for (const f of files?.written ?? []) out.push(`${f.kind}: ${f.path}`);
  for (const c of files?.created ?? []) out.push(t("signoff.created", "Created in KiCad: {kind} {name} ({uuid})", { kind: c.kind, name: c.name, uuid: c.uuid }));
  return out;
}

/** The read-only sections of the page as {id, title, lines}. `defaults` comes from heuristicDefaults. */
export function signoffSections(page, defaults = []) {
  const c = page.counts ?? {};
  return [
    {
      id: "hard",
      title: t("signoff.hard", "HARD findings ({n})", { n: c.hard ?? 0 }),
      lines: (page.top?.hard ?? []).map(finding),
    },
    {
      id: "soft",
      title: t("signoff.soft", "Costliest SOFT findings (total cost {n})", { n: fmt(c.soft_cost ?? 0) }),
      lines: (page.top?.soft ?? []).map(finding),
    },
    {
      id: "allowed",
      title: t("signoff.allowed", "Allowed HARD findings"),
      lines: (page.allowed ?? []).map((a) => {
        const q = a.consequence;
        const cost = q ? [q.process, q.extra_cost, q.note].filter(Boolean).join("; ") : "";
        return t("signoff.allowance", "{rule} {refs}: {basis} ({entry}) {consequence}", { rule: a.rule, refs: refs(a.refs), basis: a.basis, entry: a.entry, consequence: cost });
      }),
    },
    {
      id: "waivers",
      title: t("signoff.waivers", "Waivers"),
      lines: (page.waivers ?? []).map((w) => `${w.entry}: ${w.by} ${String(w.at).slice(0, 10)}`),
    },
    {
      id: "citations",
      title: t("signoff.citations", "Citations no person has checked"),
      lines: (page.unchecked_citations ?? []).map((x) => [x.entry, x.doc, x.page ? `p. ${x.page}` : "", x.quote].filter(Boolean).join(" - ")),
    },
    {
      id: "defaults",
      title: t("signoff.defaults", "Heuristic defaults used"),
      lines: [
        ...defaults.map((d) => `${d.rule}.${d.param} = ${d.value} (${d.source})`),
        ...(page.thresholds ?? []).map((x) => `${x.name} = ${x.value} (${x.source})`),
      ],
    },
    { id: "files", title: t("signoff.files", "Files and created items"), lines: filesLines(page.files) },
  ];
}

/**
 * The "needs simulation" section: coupled runs the lint passes but does not judge (report body.needs_sim), one
 * line per item. Returns null when the report lists none, so the page draws no section.
 */
export function needsSimSection(body) {
  const items = body?.needs_sim ?? [];
  if (!items.length) return null;
  return {
    id: "needs-sim",
    title: t("signoff.needs-sim", "Needs simulation"),
    note: t("signoff.needs-sim.note", "The lint passes these coupled runs but does not judge them. Check them in a circuit simulation before you sign off."),
    lines: items.map((n) => {
      const head = t("signoff.needs-sim.item", "{victim} / {aggressor} on {layers}: {len} mm coupled, gap {gap} mm, allowance {allow} mm ({rule})", {
        victim: n.victim, aggressor: n.aggressor, layers: (n.layers ?? []).join(", ") || "-", len: fmt(n.coupled_mm), gap: fmt(n.gap_mm), allow: fmt(n.allow_mm), rule: n.rule,
      });
      const why = (n.reasons ?? []).map((r) => (r === "sensitive_victim"
        ? t("signoff.needs-sim.sensitive", "sensitive net (net_signals {records})", { records: (n.records ?? []).join(", ") || "-" })
        : t("signoff.needs-sim.near", "close to the allowance")));
      return why.length ? `${head}; ${why.join("; ")}` : head;
    }),
  };
}

// ---- the dialog ------------------------------------------------------------------------------------------------

function dialog(id, label) {
  let dlg = $(id);
  if (!dlg) {
    dlg = el("dialog", { class: "wide", "aria-label": label });
    dlg.id = id;
    document.body.append(dlg);
  }
  return dlg;
}

const base = () => `/api/v1/sessions/${ctx.sid()}`;

function button(text, onClick, id) {
  const b = el("button", { type: "button", text, id });
  b.addEventListener("click", onClick);
  return b;
}

function textField(label, value = "") {
  const input = el("input", { type: "text", maxlength: "500", "aria-label": label, placeholder: label });
  input.value = value;
  return input;
}

/** One write with the person's name; reads the page again after it. */
async function write(path, body) {
  const name = ctx.name();
  if (!name) return ctx.toast(t("signoff.need-name", "Enter your name first."), true);
  try {
    await ctx.api().call("POST", `${base()}${path}`, { ...body, by: name });
  } catch (e) {
    ctx.toast(errorText(e), true);
  }
  ctx.refresh();
  await openSignoff();
}

function askAttest(item) {
  const dlg = dialog("attest-dlg", t("attest.title", "Attest a manual item"));
  const verdict = el("select", { "aria-label": t("attest.verdict", "Verdict") },
    el("option", { value: "pass", text: t("attest.pass", "Pass") }),
    el("option", { value: "fail", text: t("attest.fail", "Fail") }),
    el("option", { value: "waived", text: t("attest.waived", "Waived") }));
  const note = textField(t("attest.note", "Note (optional)"));
  clear(dlg).append(
    el("h2", { text: `${item.item}: ${item.title}` }),
    el("p", { text: item.how_to_check ?? "" }),
    el("div", { class: "row-actions" }, verdict, note),
    el("p", { class: "end" },
      button(t("attest.cancel", "Cancel"), () => dlg.close()),
      button(t("attest.save", "Attest"), () => {
        dlg.close();
        write("/attest", { item: item.item, verdict: verdict.value, note: note.value.trim() || undefined });
      })));
  dlg.showModal();
}

function manualSection(page) {
  const rows = (page.manual ?? []).map((m) =>
    el("li", {}, el("span", { text: `${m.item} ${m.title} (${m.state}${m.attestation ? `, ${m.attestation.verdict}` : ""}) ` }), button(t("attest.save", "Attest"), () => askAttest(m))));
  return el("section", {}, el("h3", { text: t("signoff.manual", "Manual items to attest") }), rows.length ? el("ul", {}, ...rows) : el("p", { class: "muted", text: t("signoff.nothing", "None.") }));
}

function drcSection(drc) {
  const list = el("ul", { id: "drcx-list" });
  for (const i of drc.imported ?? []) {
    const x = i.excluded;
    const row = el("li", {}, el("span", { text: `${i.tier} ${i.type} ${refs(i.refs)} [${i.origin}]: ${i.hint} ` }));
    if (x) {
      row.append(el("span", { class: "muted", text: t("drcx.excluded", "Excluded by {by}: {reason}", { by: x.by, reason: x.reason }) }), button(t("drcx.undo", "Take back"), () => write("/drc/unexclude", { id: x.id })));
    } else {
      const reason = textField(t("drcx.reason", "Reason"));
      row.append(reason, button(t("drcx.exclude", "Exclude"), () => write("/drc/exclude", { id: i.id, reason: reason.value.trim() })));
    }
    list.append(row);
  }
  for (const x of (drc.exclusions ?? []).filter((x) => !x.item)) {
    list.append(el("li", {}, el("span", { text: t("drcx.unmatched", "Exclusion without an item: {type} {refs}, {by}: {reason}", { type: x.type, refs: refs(x.refs), by: x.by, reason: x.reason }) }), button(t("drcx.undo", "Take back"), () => write("/drc/unexclude", { id: x.id }))));
  }
  const head = !drc.run
    ? t("drcx.not-run", "DRC has not run in this session.")
    : drc.current ? "" : t("drcx.old", "These items are from a DRC run before the last change; run DRC again.");
  const dropped = (drc.dropped ?? []).map((d) => el("li", { text: `${d.type} x${d.count}: ${d.why}` }));
  return el("section", {}, el("h3", { text: t("drcx.title", "DRC items") }), el("p", { class: "muted", text: head }), list,
    dropped.length ? el("details", {}, el("summary", { text: t("drcx.dropped", "Dropped by the import") }), el("ul", {}, ...dropped)) : null);
}

export async function openSignoff() {
  const dlg = dialog("signoff-page", t("signoff.title", "Sign-off"));
  let page, drc, report;
  try {
    [page, drc, report] = await Promise.all([
      ctx.api().call("GET", `${base()}/signoff`),
      ctx.api().call("GET", `${base()}/drc/items`),
      ctx.api().call("GET", `${base()}/report?limit=500`),
    ]);
  } catch (e) {
    return ctx.toast(e.message, true);
  }
  const name = textField(t("signoff.name", "Your name"), ctx.name());
  name.addEventListener("change", () => ctx.setName(name.value.trim()));
  const note = textField(t("signoff.note", "Note (optional)"));
  const sections = signoffSections(page, heuristicDefaults(report.body, report.body?.violations)).map((s) =>
    el("section", {}, el("h3", { text: s.title }), s.lines.length ? el("ul", {}, ...s.lines.map((line) => el("li", { text: line }))) : el("p", { class: "muted", text: t("signoff.nothing", "None.") })));
  const sim = needsSimSection(report.body);
  const simEl = sim ? [el("section", { id: "needs-sim" }, el("h3", { text: sim.title }), el("p", { class: "muted", text: sim.note }), el("ul", {}, ...sim.lines.map((line) => el("li", { text: line }))))] : [];
  clear(dlg).append(
    el("h2", { text: t("signoff.title", "Sign-off") }),
    el("p", {}, el("strong", { text: t("signoff.state-hash", "State hash") }), el("code", { text: ` ${page.state_hash}` })),
    el("p", { text: signoffStatus(page.signoff) }),
    ...sections,
    manualSection(page),
    drcSection(drc),
    ...simEl,
    el("div", { class: "row-actions" }, name, note,
      button(t("signoff.sign", "Sign off this state"), () => write("/signoff", { note: note.value.trim() || undefined, state_hash: page.state_hash }), "signoff-btn")),
    el("p", { class: "end" }, button(t("signoff.close", "Close"), () => dlg.close())));
  if (!dlg.open) dlg.showModal();
}
