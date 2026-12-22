import assert from "node:assert/strict";
import { test } from "node:test";
import { setLanguage } from "../../src/copperlint/dashboard/static/i18n.js";
import { connectionView, controlsState, resultText, trendLabel } from "../../src/copperlint/dashboard/static/pure.js";
import { documentFileProblem, reviewHeadline, settingsRows } from "../../src/copperlint/dashboard/static/toolsview.js";

function inKorean(fn) {
  setLanguage("ko");
  try {
    return fn();
  } finally {
    setLanguage("en");
  }
}

test("Korean: the connection badge, results and disabled reasons", () => {
  inKorean(() => {
    assert.equal(connectionView({ connection: "connected" }, "open").label, "KiCad에 연결됨");
    assert.equal(resultText("lock", {}), "잠갔습니다");
    assert.equal(resultText("release", { released: [1, 2] }), "홀드 2개를 해제했습니다");
    assert.equal(controlsState(null).select.reason, "열린 세션 없음");
    assert.equal(trendLabel([]), "이력 없음");
  });
  assert.equal(resultText("lock", {}), "Locked");
});

test("Korean: tool texts keep daemon values and fill placeholders", () => {
  inKorean(() => {
    assert.match(reviewHeadline({ exists: true, proposed: 3, approvable: 2, counts: {} }), /3개/);
    assert.equal(documentFileProblem({ name: "a.txt", size: 10 }), "a.txt은(는) PDF나 HTML 파일이 아닙니다.");
    const rows = settingsRows({ settings: [{ key: "window.language", value: "ko", default: "auto", choices: ["auto", "en", "ko"] }] });
    assert.deepEqual(rows[0].options.map((o) => o.label), ["자동(시스템 언어를 따름)", "English", "한국어"]);
  });
  assert.equal(documentFileProblem(null), "Choose a file first.");
});

test("Korean: the force-closed warning keys exist", async () => {
  const ko = (await import("../../src/copperlint/dashboard/static/i18n-ko.js")).default;
  for (const k of ["var.route.forced", "var.route.forced.item", "var.route.forced.item0", "var.route.forced.more", "var.route.forced.nonet"]) {
    assert.equal(typeof ko[k], "string", k);
  }
});
