// Approved design intent on the board picture: one outline per shape and a switch per kind.
import { $, clear, el } from "./dom.js";
import { t } from "./i18n.js";
import { intentKinds, intentOnPicture } from "./pure.js";

const KEY = "copperlint-board-intent-hidden";
const hidden = new Set();
let shown = "";
let redraw = () => {};

const labels = () => ({
  group: t("board.intent.group", "Groups"),
  anchor: t("board.intent.anchor", "Anchors"),
  partition: t("board.intent.partition", "Partitions"),
  region: t("board.intent.region", "Regions"),
  keepout: t("board.intent.keepout", "Keepouts"),
});

export function initIntentView(onChange) {
  redraw = onChange;
  try {
    for (const k of (localStorage.getItem(KEY) || "").split(",")) if (k) hidden.add(k);
  } catch { /* storage may be disabled */ }
}

function toggle(kind, on) {
  if (on) hidden.delete(kind);
  else hidden.add(kind);
  try {
    localStorage.setItem(KEY, [...hidden].join(","));
  } catch { /* storage may be disabled */ }
  redraw();
}

/** The switches, rebuilt only when the kinds on the board (or the language) change. */
function renderToggles(kinds) {
  const bar = $("b-intent");
  const names = labels();
  const sig = kinds.map((k) => names[k]).join("|");
  bar.hidden = !kinds.length;
  if (sig === shown) return;
  shown = sig;
  clear(bar);
  bar.append(el("span", { class: "muted", text: t("board.intent.title", "Approved intent") }));
  for (const kind of kinds) {
    const box = el("input", { type: "checkbox", id: `b-intent-${kind}` });
    box.checked = !hidden.has(kind);
    box.addEventListener("change", () => toggle(kind, box.checked));
    bar.append(el("label", {}, box, ` ${names[kind]}`));
  }
}

export function renderIntent(meta, width, height) {
  const svg = $("pic-intent");
  clear(svg);
  renderToggles(intentKinds(meta?.intent_shapes));
  if (!meta || !width) return;
  svg.setAttribute("width", String(width));
  svg.setAttribute("height", String(height));
  for (const s of intentOnPicture(meta, meta.intent_shapes, width, hidden)) {
    const path = document.createElementNS(svg.namespaceURI, "path");
    path.setAttribute("d", s.d);
    path.setAttribute("class", s.kind);
    svg.append(path);
  }
}
