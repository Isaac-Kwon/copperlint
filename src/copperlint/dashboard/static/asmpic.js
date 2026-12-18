// The Assembly tab's part of the board picture: floor ghosts for a step that waits for a person, region drag and
// the slack halo. live.js owns the data and the saving; this file draws elements into the picture's hit layer and
// turns pointer and keyboard gestures into the ops of pure.js (`regionDragOp`, `slackFromDrag`).
import { t } from "./i18n.js";
import { el } from "./dom.js";
import { boxOnPicture, floorGhosts, pictureDeltaMm, polygonBoxNm, regionDragOp, regionIsRect, slackFromDrag, slackHalo } from "./pure.js";

const place = (node, b) => Object.assign(node.style, { left: `${b.left}px`, top: `${b.top}px`, width: `${b.width}px`, height: `${b.height}px` });
const boxOfPoly = (meta, poly, width) => {
  const b = polygonBoxNm(poly);
  return b ? boxOnPicture(meta, [b[0] / 1e6, b[1] / 1e6, b[2] / 1e6, b[3] / 1e6], width) : null;
};
const halt = (e) => e.stopPropagation();

/** Mark a candidate row and its ghost as the pair under the pointer (or off). */
export function hoverCandidate(i, on) {
  for (const n of document.querySelectorAll(`[data-cand="${i}"]`)) n.classList.toggle("hl", on);
}

/**
 * One pointer drag: `step(dxMm, dyMm)` runs on every move, `done(dxMm, dyMm)` on release, `cancel()` on Escape or a
 * cancelled pointer. Nothing is saved until release.
 */
function drag(e, env, step, done, cancel) {
  e.preventDefault();
  e.stopPropagation();
  const x0 = e.clientX ?? 0;
  const y0 = e.clientY ?? 0;
  const delta = (ev) => pictureDeltaMm(env.meta, env.width, (ev.clientX ?? 0) - x0, (ev.clientY ?? 0) - y0);
  const off = () => {
    window.removeEventListener("pointermove", move);
    window.removeEventListener("pointerup", up);
    window.removeEventListener("pointercancel", abort);
    window.removeEventListener("keydown", key, true);
  };
  const move = (ev) => step(...delta(ev));
  const up = (ev) => {
    off();
    done(...delta(ev));
  };
  const abort = () => {
    off();
    cancel();
  };
  const key = (ev) => {
    if (ev.key !== "Escape") return;
    ev.stopPropagation();
    abort();
  };
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", up);
  window.addEventListener("pointercancel", abort);
  window.addEventListener("keydown", key, true);
}

function drawGhosts(layer, env) {
  const card = env.card;
  const body = env.shapes.find((s) => s.kind === "body" && s.cluster === env.step) ?? env.shapes.find((s) => s.kind === "body" && s.id === env.step);
  if (!card || !body) return;
  for (const g of floorGhosts(env.meta, body.points_mm, card.candidates, env.width, env.chosen)) {
    const d = el("div", { class: `asm-ghost${g.chosen ? " chosen" : ""}${g.bad ? " bad" : ""}`, "data-cand": String(g.i), tabindex: "0", role: "button", title: t("asm.ghost.title", "Candidate {n}: choose it and preview", { n: g.i }), "aria-label": t("asm.ghost.aria", "Candidate {n}, rotation {rot} degrees: choose and preview", { n: g.i, rot: g.rot }) });
    place(d, g.box);
    d.append(el("span", { text: String(g.i) }));
    for (const ev of ["pointerdown", "mousedown", "dblclick"]) d.addEventListener(ev, halt);
    d.addEventListener("click", (e) => {
      e.stopPropagation();
      env.onChoose(g.i);
    });
    d.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" && e.key !== " ") return;
      e.preventDefault();
      e.stopPropagation();
      env.onChoose(g.i);
    });
    d.addEventListener("mouseenter", () => hoverCandidate(g.i, true));
    d.addEventListener("mouseleave", () => hoverCandidate(g.i, false));
    layer.append(d);
  }
}

function drawRegions(layer, env) {
  for (const s of env.shapes) {
    if (s.kind !== "region") continue;
    const b = boxOfPoly(env.meta, s.points_mm, env.width);
    if (!b) continue;
    const body = el("div", { class: `asm-region${s.edge_band ? " fixed" : ""}`, "data-region": s.id, title: s.edge_band ? t("asm.region.band", "{id}: an edge band, set it in the plan", { id: s.id }) : t("asm.region.drag", "{id}: drag to move", { id: s.id }), "aria-hidden": "true" });
    place(body, b);
    body.append(el("span", { text: s.id }));
    layer.append(body);
    if (s.edge_band) continue;
    const handles = [];
    if (regionIsRect(s)) {
      for (const mode of ["nw", "ne", "sw", "se"]) {
        const h = el("div", { class: `asm-handle ${mode}`, "data-mode": mode, title: t("asm.region.corner", "Drag to reshape {id}", { id: s.id }), "aria-hidden": "true" });
        handles.push([mode, h]);
        layer.append(h);
      }
    }
    const fit = (box) => {
      place(body, box);
      for (const [mode, h] of handles) Object.assign(h.style, { left: `${box.left + (mode[1] === "e" ? box.width : 0)}px`, top: `${box.top + (mode[0] === "s" ? box.height : 0)}px` });
    };
    fit(b);
    const start = (mode) => (e) => {
      if (e.button) return;
      if (env.locked()) return env.onLocked();
      drag(e, env,
        (dx, dy) => {
          const poly = regionDragOp(s, mode, dx, dy, null)?.ops[0].region.polygon_mm;
          const nb = poly && boxOfPoly(env.meta, poly, env.width);
          if (nb) fit(nb);
        },
        (dx, dy) => {
          const op = regionDragOp(s, mode, dx, dy, env.planHash);
          if (!op || (dx === 0 && dy === 0)) return fit(b);
          env.onRegion(op, s);
        },
        () => fit(b));
    };
    body.addEventListener("pointerdown", start("move"));
    for (const [mode, h] of handles) h.addEventListener("pointerdown", start(mode));
    for (const n of [body, ...handles.map((x) => x[1])]) for (const ev of ["click", "mousedown", "dblclick"]) n.addEventListener(ev, halt);
  }
}

function drawHalo(layer, env) {
  const cid = env.slackCluster;
  const body = cid ? env.shapes.find((s) => s.kind === "body" && (s.cluster === cid || s.id === cid)) : null;
  if (!body || env.slackMm === null || env.slackMm === undefined) return;
  const halo = el("div", { class: "asm-halo", "data-slack": String(env.slackMm), title: t("asm.halo.title", "{id}: slack {mm} mm", { id: cid, mm: env.slackMm }), "aria-hidden": "true" });
  const handle = el("div", { class: "asm-halo-handle", title: t("asm.halo.drag", "Drag to change the slack of {id}", { id: cid }), "aria-hidden": "true" });
  const fit = (mm) => {
    const b = slackHalo(env.meta, body.points_mm, mm, env.width);
    if (!b) return;
    place(halo, b);
    Object.assign(handle.style, { left: `${b.left + b.width}px`, top: `${b.top + b.height / 2}px` });
  };
  fit(env.slackMm);
  layer.append(halo, handle);
  handle.addEventListener("pointerdown", (e) => {
    if (e.button) return;
    if (env.locked()) return env.onLocked();
    // the handle sits on the picture's right edge, so outward is the pointer's x on screen; `dx` is in board mm
    const outward = (dx) => (env.meta.frame.mirror ? -dx : dx);
    drag(e, env,
      (dx) => fit(slackFromDrag(env.slackMm, outward(dx))),
      (dx) => {
        const mm = slackFromDrag(env.slackMm, outward(dx));
        if (mm === env.slackMm) return fit(env.slackMm);
        env.onSlack(cid, mm);
      },
      () => fit(env.slackMm));
  });
  for (const ev of ["click", "mousedown", "dblclick"]) handle.addEventListener(ev, halt);
}

/** Draw what the Assembly tab adds to the picture into `layer` (the hit layer, redrawn with it). */
export function drawAsmPic(layer, env) {
  if (!env?.meta || !env.shapes?.length) return;
  drawGhosts(layer, env);
  if (env.regionEdit) drawRegions(layer, env);
  drawHalo(layer, env);
}
