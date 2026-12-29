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
