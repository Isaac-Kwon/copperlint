/**
 * The copperlint window's language. `t(key, english, vars)` gives the text of `key` in the chosen language, or the
 * English text written at the call. English lives only in the code; another language is a module of key -> text
 * (i18n-ko.js). Placeholders are `{name}` in both, filled from `vars`.
 *
 * Only the window's own texts are translated. Lint reports, rule messages and texts from the daemon stay English:
 * a report is byte-identical whatever language the window shows.
 *
 * tests/unit/dashboard/test_i18n.py checks the calls against the dictionaries: the key and the English text are
 * string literals, one key always has the same English, and every language has exactly the keys the code uses.
 */
import KO from "./i18n-ko.js";

/** Languages offered, by code, each named in its own language. */
export const LANGUAGES = Object.freeze({ en: "English", ko: "한국어" });

const DICTS = { ko: KO };
let current = "en";

/** The language for a setting (`auto`, `en`, `ko`) and the browser's preferred languages (navigator.languages). */
export function pickLanguage(setting, preferred = []) {
  if (setting && setting !== "auto") return Object.hasOwn(LANGUAGES, setting) ? setting : "en";
  for (const tag of preferred || []) {
    const base = String(tag).toLowerCase().split("-")[0];
    if (Object.hasOwn(LANGUAGES, base)) return base;
  }
  return "en";
}

/** Choose the language; an unknown one is English. Returns the language in use. */
export function setLanguage(lang) {
  current = Object.hasOwn(LANGUAGES, lang) ? lang : "en";
  return current;
}

export function language() {
  return current;
}

/** `{name}` placeholders from `vars`; a placeholder without a value stays as written. */
export function fill(text, vars) {
  if (!vars) return text;
  return text.replace(/\{([a-z0-9_]+)\}/gi, (whole, name) => (Object.hasOwn(vars, name) ? String(vars[name]) : whole));
}

export function t(key, english, vars) {
  const dict = DICTS[current];
  return fill(dict && Object.hasOwn(dict, key) ? dict[key] : english, vars);
}

const PAGE_ATTRS = [
  ["data-i18n-title", "title"],
  ["data-i18n-placeholder", "placeholder"],
  ["data-i18n-aria-label", "aria-label"],
];

/**
 * The static texts of the page: `data-i18n="key"` replaces the element's text (the element holds text only),
 * `data-i18n-title`, `data-i18n-placeholder` and `data-i18n-aria-label` replace that attribute. The English text is
 * what the HTML holds. Run once, after setLanguage; a change of language reloads the window.
 */
export function translatePage(root) {
  for (const node of root.querySelectorAll("[data-i18n]")) {
    node.textContent = t(node.getAttribute("data-i18n"), node.textContent);
  }
  for (const [data, attr] of PAGE_ATTRS) {
    for (const node of root.querySelectorAll(`[${data}]`)) {
      node.setAttribute(attr, t(node.getAttribute(data), node.getAttribute(attr) ?? ""));
    }
  }
}
