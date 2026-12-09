import assert from "node:assert/strict";
import { test } from "node:test";
import { EVENT_TYPES, connectionView, loginNotice, loginOrigin, loginRows, loginTime, newModel, reduce } from "../../src/copperlint/dashboard/static/pure.js";

const at = (h, m) => new Date(2026, 11, 9, h, m).toISOString();

test("the window hears new and ended logins", () => {
  assert.ok(EVENT_TYPES.includes("login") && EVENT_TYPES.includes("login_revoked"));
  const model = newModel();
  reduce(model, "login", { id: "3fa2c1d0", origin: "daemon-opened", started: at(14, 2), session: null });
  reduce(model, "login_revoked", { login: "3fa2c1d0", reason: "revoked by window login 0badc0de", session: null });
  assert.deepEqual(model.log.map((l) => l.text), [
    "window login 3fa2c1d0 started (opened by copperlint)",
    "window login 3fa2c1d0 ended (revoked by window login 0badc0de)",
  ]);
});

test("a new login from another browser gives a notice; this window's own does not", () => {
  const d = { id: "3fa2c1d0", origin: "window-link", started: at(14, 2) };
  const n = loginNotice(d, "aaaaaaaa");
  assert.equal(n.id, "3fa2c1d0");
  assert.match(n.text, /^New window login 3fa2c1d0, 14:02 \(link for another browser\)\. If you did not open it, sign it out\.$/);
  assert.equal(loginNotice(d, "3fa2c1d0"), null);
  assert.equal(loginNotice({}, "x"), null);
});

test("the Active logins list marks this window and shows the person's actions", () => {
  const rows = loginRows(
    [
      { id: "11111111", origin: "daemon-opened", session: "s1", started: at(9, 5), last_seen: at(9, 30), actions: 3 },
      { id: "22222222", origin: "console", session: null, started: at(10, 0), last_seen: at(10, 1), actions: 0 },
    ],
    "11111111",
  );
  assert.deepEqual(rows.map((r) => r.id), ["22222222", "11111111"]); // newest first
  assert.deepEqual(rows[1].cells, ["11111111 (this window)", "opened by copperlint", "09:05, s1", "09:30", "3"]);
  assert.equal(rows[1].mine, true);
  assert.deepEqual(rows[0].cells, ["22222222", "link from the daemon console", "10:00", "10:01", "0"]);
  assert.equal(loginTime("nonsense"), "-");
  assert.equal(loginOrigin("other"), "other");
});

test("a signed-out window says so", () => {
  const v = connectionView(undefined, "signed_out");
  assert.equal(v.label, "Signed out");
  assert.equal(v.level, "bad");
});
