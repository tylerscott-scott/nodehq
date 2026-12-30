import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const script = file => readFileSync(new URL("../nodehq/static/" + file, import.meta.url), "utf8");

test("a live notification skips demo windows and opens a fresh live dashboard if necessary", async () => {
  let click;
  const actions = [];
  const tabs = ["/?demo=1", "/?demo=0&demo=1", "/?demo=true", "/docs", "/?demo=0#device=lab"];
  const self = {
    addEventListener(name, handler) {
      assert.equal(name, "notificationclick");
      click = handler;
    },
    clients: {
      matchAll: async () => tabs.map(path => ({
        url: "https://dashboard.invalid" + path, focus: () => actions.push(path),
      })),
      openWindow: path => actions.push("open " + path),
    },
  };
  runInNewContext(script("alert-worker.js"), { self, URL });
  let completion;
  const event = { notification: { close() {} }, waitUntil(promise) { completion = promise; } };
  click(event);
  await completion;
  tabs.pop();
  click(event);
  await completion;
  assert.deepEqual(actions, ["/?demo=0#device=lab", "open /"]);
});

test("a slow poll completes before scheduling another, and a hung request aborts and retries", async () => {
  const elements = new Map();
  const timers = new Map();
  const requests = [];
  const document = {
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, { addEventListener() {}, setAttribute() {} });
      return elements.get(id);
    },
  };
  const sandbox = {
    document, window: { addEventListener() {} }, AbortController,
    setTimeout(fn, ms) { timers.set(fn, ms); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
    fetch(url, { signal }) {
      return new Promise((resolve, reject) => {
        requests.push({ signal, resolve });
        signal.addEventListener("abort", () => reject(signal.reason));
      });
    },
  };
  runInNewContext(script("alerts-timeline.js").replace("export function", "function"), sandbox);
  sandbox.initActivity({ apiUrl: path => path, demo: false, fleetDevices: () => [] });
  assert.equal(requests.length, 1);
  assert.deepEqual([...timers.values()], [30000], "no 15s timer while waiting for the server");
  requests[0].resolve({ ok: true, json: async () => ({ alerts: [{ id: "a" }], config: {}, mode: "live" }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(elements.get("activity-badge").textContent, 1);
  assert.deepEqual([...timers.values()], [15000]);
  const [poll] = timers.keys();
  const completion = poll();
  assert.equal(requests.length, 2);
  const [expire] = timers.keys();
  expire();
  await completion;
  assert.ok(requests[1].signal.aborted);
  assert.match(elements.get("activity-error").textContent, /Retrying/);
  assert.deepEqual([...timers.values()], [15000]);
});

test("dashboard and worker agree on every demo parameter, including mixed values", async () => {
  const app = { createPoll: () => ({}), initJobControls: () => ({}), window: { addEventListener() {} } };
  runInNewContext(script("app.js").replace(/^import .*$/gm, "").replace(/^init\(\);$/m, ""), app);
  for (const [query, demo] of [
    ["", false], ["demo=0", false], ["demo=false&demo=off", false],
    ["demo=true", true], ["demo=0&demo=1", true], ["demo=YES&demo=0", true],
    ["demo=On", true], ["demo=t", true], ["demo=y", true], ["demo=unknown", true],
  ]) {
    assert.equal(app.demoRequested(new URLSearchParams(query)), demo, query);
    let click;
    const self = {
      addEventListener(_, fn) { click = fn; },
      clients: {
        matchAll: async () => [{ url: "https://dashboard.invalid/?" + query, focus: () => "focused" }],
        openWindow: () => "opened",
      },
    };
    runInNewContext(script("alert-worker.js"), { self, URL });
    let completion;
    click({ notification: { close() {} }, waitUntil(promise) { completion = promise; } });
    assert.equal(await completion, demo ? "opened" : "focused", query);
  }
});

test("notifications wait for the preceding alert and keep observation order across polls", async () => {
  const Notification = { permission: "granted" };
  const seen = [];
  let release, poll;
  const first = new Promise(resolve => { release = resolve; });
  const alerts = [{ id: "existing" }];
  const registration = {
    active: true,
    async showNotification(_, options) {
      seen.push(options.body);
      if (seen.length === 1) await first;
    },
  };
  const sandbox = {
    window: { Notification, isSecureContext: true, addEventListener() {} }, Notification,
    document: { getElementById: () => ({ addEventListener() {}, setAttribute() {} }) },
    navigator: { serviceWorker: { register: async () => registration } },
    localStorage: { getItem: () => "on" }, AbortController,
    setTimeout(fn, ms) { if (ms === 15000) poll = fn; }, clearTimeout() {},
    fetch: async () => ({ ok: true, json: async () => ({ alerts, mode: "live", config: {} }) }),
  };
  const flush = () => new Promise(resolve => setImmediate(resolve));
  runInNewContext(script("alerts-timeline.js").replace("export function", "function"), sandbox);
  sandbox.initActivity({ apiUrl: path => path, demo: false, fleetDevices: () => [] });
  await flush();
  assert.deepEqual(seen, []);
  alerts.unshift({ id: "up", message: "Device back online", time: 1 },
    { id: "read", acked: true }, { id: "down", message: "Device offline", time: 1 });
  await poll();
  await flush();
  assert.deepEqual(seen, ["Device offline"]);
  alerts.unshift({ id: "disk", message: "Disk nearly full", time: 2 });
  await poll();
  await flush();
  assert.deepEqual(seen, ["Device offline"]);
  release();
  await flush();
  assert.deepEqual(seen, ["Device offline", "Device back online", "Disk nearly full"]);
});
