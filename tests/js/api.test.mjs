import assert from "node:assert/strict";
import { test } from "node:test";
import { ApiError, createApi, openEvents } from "../../src/copperlint/dashboard/static/api.js";

function fakeFetch(status, doc) {
  const calls = [];
  const fn = async (path, init) => {
    calls.push({ path, init });
    return { ok: status < 400, status, json: async () => doc };
  };
  fn.calls = calls;
  return fn;
}

test("every write carries the JSON type, the CSRF value and same-origin credentials", async () => {
  const f = fakeFetch(200, { ok: true });
  const api = createApi({ fetchImpl: f, getCsrf: () => "CSRF1" });
  await api.select("s1", { violation_id: "v", zoom: true });
  await api.closeSession("s1");
  await api.state("s1");
  const [post, del, get] = f.calls;
  assert.equal(post.path, "/api/v1/sessions/s1/select");
  assert.equal(post.init.method, "POST");
  assert.equal(post.init.headers["X-Copperlint-CSRF"], "CSRF1");
  assert.equal(post.init.headers["Content-Type"], "application/json");
  assert.equal(post.init.credentials, "same-origin");
  assert.deepEqual(JSON.parse(post.init.body), { violation_id: "v", zoom: true });
  assert.equal(del.init.method, "DELETE");
  assert.equal(del.init.headers["X-Copperlint-CSRF"], "CSRF1");
  assert.equal(get.init.headers["X-Copperlint-CSRF"], undefined);
  for (const c of f.calls) assert.ok(c.path.startsWith("/"), "same origin only");
});

test("errors carry code, details and retry flag; 202 is marked queued", async () => {
  const bad = createApi({ fetchImpl: fakeFetch(409, { error: { code: "transaction_open", message: "open", retryable: false, details: { owner: "agent:x" } } }) });
  await assert.rejects(bad.lint("s1"), (e) => e instanceof ApiError && e.status === 409 && e.code === "transaction_open" && e.details.owner === "agent:x");
  const html = createApi({ fetchImpl: async () => ({ ok: false, status: 502, json: async () => { throw new Error("no json"); } }) });
  await assert.rejects(html.lint("s1"), (e) => e.status === 502 && e.code === "http_error");
  const q = createApi({ fetchImpl: fakeFetch(202, { queued: true, command: 7 }) });
  assert.deepEqual(await q.lock("s1", ["a"]), { queued: true, command: 7 });
});

test("urls: filters skip empty values and encode job ids", () => {
  const api = createApi({ fetchImpl: fakeFetch(200, {}) });
  assert.equal(api.boardSvgUrl("s1", { focus: "R:1", width: 640 }), "/api/v1/sessions/s1/board.svg?side=both&focus=R%3A1&width=640");
  assert.equal(api.boardSvgUrl("s1", {}), "/api/v1/sessions/s1/board.svg?side=both");
  assert.equal(api.boardSvgUrl("s1", { omit: "g1" }), "/api/v1/sessions/s1/board.svg?side=both&omit=g1");
});

class FakeES {
  static all = [];
  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.listeners = {};
    FakeES.all.push(this);
  }
  addEventListener(t, f) { this.listeners[t] = f; }
  close() { this.readyState = 2; }
  emit(t, data) { this.listeners[t]({ data: JSON.stringify(data), lastEventId: "1" }); }
}

test("event stream: states, parsing, reopen with backoff and a resync after a reopen", () => {
  FakeES.all = [];
  const states = [], events = [], timers = [];
  let resyncs = 0;
  openEvents({
    EventSourceImpl: FakeES, setTimer: (fn, ms) => timers.push([fn, ms]),
    onEvent: (t, d) => events.push([t, d.x]), onState: (s) => states.push(s), onResync: () => resyncs++,
  });
  const a = FakeES.all[0];
  assert.equal(a.url, "/events");
  a.onopen();
  a.emit("state", { x: 1 });
  a.listeners.step({ data: "not json" });
  assert.deepEqual(events, [["state", 1]]);
  a.readyState = 0; a.onerror();  // the browser retries by itself
  assert.equal(timers.length, 0);
  a.readyState = 2; a.onerror();  // gave up: reopen after 1 s, then 2 s
  assert.deepEqual(timers.map((t) => t[1]), [1000]);
  timers[0][0]();
  const b = FakeES.all[1];
  b.readyState = 2; b.onerror();
  assert.equal(timers[1][1], 2000);
  timers[1][0]();
  const c = FakeES.all[2];
  c.onopen();
  assert.equal(resyncs, 1);
  assert.deepEqual(states.filter((s) => s === "lost").length, 3);
  c.onopen();
  assert.equal(resyncs, 1, "no resync unless the stream was reopened");
});

test("flow calls: read, skip with a name, take back, start the placer", async () => {
  const f = fakeFetch(200, { ok: true });
  const api = createApi({ fetchImpl: f, getCsrf: () => "C" });
  await api.flow("s2");
  await api.flowSkip("s2", "plan", true, "A. Designer", "later");
  await api.flowSkip("s2", "plan", false);
  await api.place("s2", "scratch");
  const [get, skip, unskip, place] = f.calls;
  assert.equal(get.path, "/api/v1/sessions/s2/flow");
  assert.equal(get.init.method, "GET");
  assert.deepEqual(JSON.parse(skip.init.body), { stage: "plan", skip: true, by: "A. Designer", note: "later" });
  assert.deepEqual(JSON.parse(unskip.init.body), { stage: "plan", skip: false });
  assert.equal(place.path, "/api/v1/sessions/s2/place");
  assert.deepEqual(JSON.parse(place.init.body), { mode: "scratch", seed: 1 });
});

test("visibility names the window so a hidden window does not hide a visible one", async () => {
  const f = fakeFetch(200, { ok: true });
  const api = createApi({ fetchImpl: f, getCsrf: () => "C" });
  await api.visibility(true, "s1", "w1");
  await api.visibility(false);
  assert.deepEqual(JSON.parse(f.calls[0].init.body), { visible: true, session: "s1", window: "w1" });
  assert.deepEqual(JSON.parse(f.calls[1].init.body), { visible: false });
});
