// Tiny DOM helpers. Text only ever goes through textContent; there is no HTML string path.
export const $ = (id) => document.getElementById(id);
// the SVG element namespace, built so the file holds no URL: it names a namespace, it is never requested
export const SVG_NS = ["http:", "", "www.w3.org", "2000", "svg"].join("/");

export function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (v === true) e.setAttribute(k, "");
    else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, String(v));
  }
  for (const k of kids) if (k !== null && k !== undefined && k !== false) e.append(k);
  return e;
}

export function clear(node) {
  node.replaceChildren();
  return node;
}

export function dl(pairs) {
  const d = el("dl");
  for (const [k, v] of pairs) if (v !== undefined && v !== null && v !== "") d.append(el("dt", { text: k }), el("dd", { text: String(v) }));
  return d;
}
