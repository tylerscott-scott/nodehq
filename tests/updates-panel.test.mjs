import assert from "node:assert/strict";
import test from "node:test";
import {startStatsRequest, watchHelpers} from "../nodehq/static/helper-stats.js";
import {refreshHelperBadge, showUpdateBadges, showUpdates} from "../nodehq/static/updates-panel.js";

const live = (timestamp, pending, fresh_ms = 5000, series = "original") => ({
  state: "live", timestamp, fresh_ms, series,
  updates: {os: {name: "Linux", pending_updates: pending}, tailscale: {update_available: false}},
});

// Library cards have a badge but no helper meters. Exercise the actual fleet
// initialization, then deliver polls and details in a controlled order.
function fixture(t) {
  let mono = 100;
  let wall = 100000;
  const timers = new Map();
  t.mock.method(performance, "now", () => mono);
  t.mock.method(Date, "now", () => wall);
  t.mock.method(globalThis, "setTimeout", (fn, ms) => {
    timers.set(fn, ms);
    return fn;
  });
  t.mock.method(globalThis, "clearTimeout", fn => timers.delete(fn));
  globalThis.window = new EventTarget();
  globalThis.document = new EventTarget();
  const body = {replaceChildren(list) { this.textContent = list?.tag ?? ""; }};
  document.getElementById = id => id === "updates-body" ? body : {};
  document.createElement = tag => ({tag, append() {}});
  let label;
  const name = {
    querySelector: () => label,
    append(node) {
      label = node;
      node.replaceWith = next => name.append(next);
      node.remove = () => { label = null; };
    },
  };
  const card = {dataset: {deviceId: "peer"}, querySelector: () => name};
  const grid = {dataset: {view: "compact"}, querySelector: () => null, querySelectorAll: () => [card]};
  let device;
  function render(helper, started = startStatsRequest()) {
    label = null;
    device = {id: "peer", helper, tailscale: {update_available: true},
      update_count: helper.updates.os.pending_updates};
    showUpdateBadges(grid, [device]);
    watchHelpers(grid, {mode: "live", devices: [device]}, undefined, started);
  }
  function poll(sample, started = startStatsRequest()) {
    device.helper = sample;
    refreshHelperBadge(device, started);
  }
  let respond;
  t.mock.method(globalThis, "fetch", () => new Promise(resolve => { respond = resolve; }));
  async function detail(sample, inFlight = () => {}) {
    const pending = showUpdates(device, path => path);
    inFlight();
    const {updates, ...helper} = sample;
    respond({ok: true, json: async () => ({
      device_id: "peer", helper, update_count: updates.os.pending_updates, ...updates,
    })});
    await pending;
    return body.textContent;
  }
  t.after(() => {
    showUpdates(null);
    showUpdateBadges({querySelectorAll: () => []}, []);
    watchHelpers(grid, {devices: []});
    delete globalThis.document;
    delete globalThis.window;
  });
  return {
    render, poll, detail, timers,
    advance(ms, wallMs = ms) { mono += ms; wall += wallMs; },
    count(n) {
      assert.equal(device.update_count, n);
      assert.equal(label?.textContent, n === 1 ? "1 update" : n + " updates");
    },
  };
}

test("fleet badges charge transit and sleep against both clocks", function badgeClocks(t) {
  const f = fixture(t);
  const started = startStatsRequest();
  f.advance(200, 300);
  f.render(live(10, 6), started);
  f.count(6);
  assert.deepEqual([...f.timers.values()], [4700]);
  f.advance(0, 4800);
  window.dispatchEvent(new Event("pageshow"));
  f.count(1);
  assert.equal(f.timers.size, 0);
});

test("a fleet replacement preserves newer detail and its original timer", async function delayedFleetBadge(t) {
  const f = fixture(t);
  f.render(live(10, 2));
  const delayed = startStatsRequest();
  assert.equal(await f.detail(live(14, 6, 2000)), "dl");
  const [expire] = f.timers.keys();
  f.render(live(11, 3), delayed);
  f.count(6);
  f.poll(live(12, 4));
  assert.match(await f.detail(live(13, 5)), /unavailable/);
  f.count(6);
  assert.deepEqual([...f.timers.keys()], [expire]);
  f.advance(2000);
  expire();
  f.count(1);
  f.render(live(13, 5));
  f.count(1);
});

test("a live badge outranks pending in the same series in either order", function pendingBadge(t) {
  const f = fixture(t);
  f.render(live(100, 6));
  const started = startStatsRequest();
  const pending = {state: "pending", series: "second"};
  f.poll(pending);
  f.count(1);
  f.poll(live(5, 2, 4000, "second"), started);
  f.count(2);
  const [expire] = f.timers.keys();
  f.poll({...pending});
  f.count(2);
  assert.deepEqual([...f.timers.keys()], [expire]);
});

test("an earlier poll cannot block replacement or recovery details", async function earlierPollBadge(t) {
  const f = fixture(t);
  f.render(live(100, 6));
  const original = startStatsRequest();
  const replacement = await f.detail(live(5, 2, 4000, "second"), () => {
    f.poll(live(101, 6), original);
  });
  assert.equal(replacement, "dl");
  f.count(2);
  const outage = startStatsRequest();
  const recovery = await f.detail(live(6, 3, 2000, "second"), () => {
    f.poll({state: "offline", timestamp: 5, series: "second"}, outage);
  });
  assert.equal(recovery, "dl");
  f.count(3);
  assert.deepEqual([...f.timers.values()], [2000]);

  const late = await f.detail(live(7, 4, 2000, "second"), () => {
    f.poll({state: "offline", timestamp: 6, series: "second"});
  });
  assert.match(late, /unavailable/);
  f.count(1);
  assert.equal(f.timers.size, 0);
});

test("new pairings discard the previous clock, count and timer", async function badgePairing(t) {
  const f = fixture(t);
  f.render(live(100, 6));
  const delayed = startStatsRequest();
  assert.equal(await f.detail(live(5, 2, 4000, "second")), "dl");
  f.count(2);
  f.render(live(101, 9), delayed);
  f.count(2);
  assert.deepEqual([...f.timers.values()], [4000]);
  const late = await f.detail(live(102, 7, 5000, "second"), () => {
    f.poll(live(1, 3, 1000, "third"));
  });
  assert.match(late, /unavailable/);
  f.count(3);
  assert.deepEqual([...f.timers.values()], [1000]);
  f.render(live(1, 4, 3000, "fourth"));
  f.count(4);
  assert.deepEqual([...f.timers.values()], [3000]);
});

test("an expired repeat clears the badge immediately", async function expiredDetailBadge(t) {
  const f = fixture(t);
  f.render(live(10, 6));
  const result = await f.detail(live(10, 6, 300), () => f.advance(400));
  assert.match(result, /unavailable/);
  f.count(1);
  assert.equal(f.timers.size, 0);
  f.poll(live(10, 6));
  f.count(1);
  assert.equal(f.timers.size, 0);
});

test("matching poll and detail display readings with the earliest expiry", async function matchingDetailBadge(t) {
  const f = fixture(t);
  f.render(live(10, 2));
  const result = await f.detail(live(11, 6, 2000), () => {
    f.advance(500);
    f.poll(live(11, 6, 5000));
  });
  assert.equal(result, "dl");
  f.count(6);
  assert.deepEqual([...f.timers.values()], [1500]);
  assert.equal(await f.detail(live(11, 6, 5000)), "dl");
  assert.deepEqual([...f.timers.values()], [1500]);
});

test("a 503 detail response leaves a fresh paired badge intact", async function unavailableDetail(t) {
  const f = fixture(t);
  f.render(live(100, 6));
  t.mock.method(globalThis, "fetch", async () => ({ok: false, status: 503}));
  await showUpdates({id: "peer"}, path => path);
  f.count(6);
  assert.deepEqual([...f.timers.values()], [5000]);
});
