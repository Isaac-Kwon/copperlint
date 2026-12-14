// The schematic side of the Plan tab, through KiCad's cross-probing: a pick in eeschema arrives as the KiCad
// selection, and a select in KiCad shows in eeschema one sheet at a time. DOM code only; rules live in pure.js.
import { $, clear, el } from "./dom.js";
import { t } from "./i18n.js";
import { planFollows, planHintShown } from "./pure.js";

const FOLLOW_KEY = "copperlint-plan-follow";
const HINT_KEY = "copperlint-plan-sch-hint";

const stored = (key) => {
  try {
    return globalThis.sessionStorage.getItem(key);
  } catch {
    return null;
  }
};

function store(key, value) {
  try {
    globalThis.sessionStorage.setItem(key, value);
  } catch {
    // no storage: the choice lives as long as the page
  }
}

const S = { info: () => null, follow: false, dismissed: false };

const live = () => S.info()?.mode === "live";

export function drawSch() {
  const on = live();
  const open = S.info()?.kicad?.schematic_open;
  $("plan-follow-label").hidden = !on;
  $("plan-follow").checked = S.follow;
  $("plan-follow-note").hidden = !on || !S.follow;
  $("plan-sch-hint").hidden = !planHintShown({ live: on, open, dismissed: S.dismissed });
  $("plan-sch-dismiss").hidden = open !== true;
  if (!on) closeSheetMenu();
}

/** `info()`: the session's info. Called once. */
export function initSch({ info }) {
  S.info = info;
  S.follow = stored(FOLLOW_KEY) === "1";
  S.dismissed = stored(HINT_KEY) === "1";
  $("plan-follow").addEventListener("change", (e) => {
    S.follow = !!e.target.checked;
    store(FOLLOW_KEY, S.follow ? "1" : "0");
    drawSch();
  });
  $("plan-sch-dismiss").addEventListener("click", () => {
    S.dismissed = true;
    store(HINT_KEY, "1");
    drawSch();
  });
  $("plan-sel-menu").addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    e.stopPropagation();
    closeSheetMenu();
  });
}

/** Whether this `selection` event replaces the picks. */
export const followsSelection = (data) => planFollows(data, { on: S.follow, live: live() });

export function closeSheetMenu() {
  clear($("plan-sel-menu")).hidden = true;
}

/** Ask which parts of a group on several sheets to select: all of them, or one sheet's (`planSheetSelects`). */
export function openSheetMenu(all, sheets, sheetName, send) {
  const button = (text, ids) => {
    const node = el("button", { type: "button", text });
    node.addEventListener("click", () => {
      closeSheetMenu();
      if (ids) send(ids);
    });
    return node;
  };
  const menu = clear($("plan-sel-menu"));
  menu.append(
    el("span", { class: "muted", text: t("plan.kicad.sel-label", "These parts are on several sheets; the schematic shows one at a time. Select:") }),
    button(t("plan.kicad.sel-all", "All (board)"), all),
    ...sheets.map((s) => button(t("plan.kicad.sel-sheet", "Sheet {name}: {n} parts", { name: sheetName(s.sheet), n: s.ids.length }), s.ids)),
    button(t("plan.kicad.sel-cancel", "Cancel"), null),
  );
  menu.hidden = false;
  menu.querySelector?.("button")?.focus();
}
