import assert from "node:assert/strict";
import { test } from "node:test";
import { LANGUAGES, fill, language, pickLanguage, setLanguage, t } from "../../src/copperlint/dashboard/static/i18n.js";

test("pickLanguage: a set language wins, auto follows the browser, anything else is English", () => {
  assert.equal(pickLanguage("ko", ["en-US"]), "ko");
  assert.equal(pickLanguage("en", ["ko-KR"]), "en");
  assert.equal(pickLanguage("auto", ["ko-KR", "en"]), "ko");
  assert.equal(pickLanguage("auto", ["de-DE", "ko"]), "ko");
  assert.equal(pickLanguage("auto", ["de-DE"]), "en");
  assert.equal(pickLanguage(undefined, undefined), "en");
  assert.equal(pickLanguage("xx", ["ko"]), "en");
  assert.deepEqual(Object.keys(LANGUAGES).sort(), ["en", "ko"]);
});

test("fill: named placeholders, unknown ones stay", () => {
  assert.equal(fill("{n} parts on {side}", { n: 3, side: "top" }), "3 parts on top");
  assert.equal(fill("{n} and {m}", { n: 0 }), "0 and {m}");
  assert.equal(fill("no vars {x}"), "no vars {x}");
});

test("t: English when the language has no text for the key", () => {
  try {
    assert.equal(setLanguage("ko"), "ko");
    assert.equal(language(), "ko");
    assert.equal(t("test.not-a-key", "Open {what}", { what: "board" }), "Open board");
    assert.equal(setLanguage("xx"), "en");
    assert.equal(t("test.not-a-key", "Close"), "Close");
  } finally {
    setLanguage("en");
  }
});
