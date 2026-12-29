import assert from "node:assert/strict";
import test from "node:test";
import {setImmediate} from "node:timers/promises";
import {helperStats, startStatsRequest, watchHelpers} from "../nodehq/static/helper-stats.js";
import {createHostDisplay, watchHost} from "../nodehq/static/hardware-health.js";
import {requestHardware} from "../nodehq/static/stats-request.js";

function element() {
  let children = [];
  return {
    append(...items) { children.push(...items); },
    replaceChildren(...items) { children = items; },
    setAttribute() {},
    set textContent(value) { children = [value]; },
    get textContent() { return children.map(item => item.textContent ?? item).join(" "); },
  };
}

const live = (cpu_pct, timestamp, series = "first") =>
  ({state: "live", cpu_pct, timestamp, series, fresh_ms: 20000});

// Exercise the real polling and expiry callbacks without a browser or network.
function fixture(t, {legacy = false} = {}) {
  globalThis.window = new EventTarget();
  globalThis.document = new EventTarget();
  document.createElement = element;
  const timers = new Map();
  t.mock.method(globalThis, "setTimeout", (fn, ms) => {
    timers.set(ms, fn);
    return ms;
  });
  t.mock.method(globalThis, "clearTimeout", id => timers.delete(id));
  const responses = [];
  t.mock.method(globalThis, "fetch", async () => {
    if (!responses.length) return new Promise(() => {});
    const result = responses.shift();
    return {ok: !!result, json: async () => result};
  });
  const cards = [];
  const grid = {
    querySelector: () => cards[0],
    querySelectorAll(selector) {
      if (legacy && selector.includes(":has(")) throw new SyntaxError("Unsupported selector");
      return selector === ".helper-stats" || selector === ".hw-live" ? cards : [];
    },
    getClientRects: () => [{}],
  };
  t.after(() => {
    cards.length = 0;
    watchHelpers(grid, {devices: []});
    delete globalThis.window;
    delete globalThis.document;
  });

  async function render(devices, started) {
    cards.length = 0;
    for (const {id, helper} of devices) {
      const messages = [];
      const status = {
        get textContent() { return messages.at(-1) || ""; },
        set textContent(value) { messages.push(value); },
      };
      const note = {textContent: ""};
      const hardware = element();
      const values = {innerHTML: helperStats(helper)};
      cards.push({
        note, values, messages, hardware,
        closest: () => ({dataset: {deviceId: id}}),
        querySelector(selector) {
          if (selector === ".helper-stats") return this;
          if (selector === ".hardware-health") return hardware;
          if (selector === ".helper-note") return note;
          if (selector === ".helper-values") return values;
          if (selector === '[role="status"]') return status;
          throw new Error(selector);
        },
      });
    }
    watchHelpers(grid, {mode: "live", devices}, undefined, started);
    await setImmediate();
  }
  async function poll(result) {
    responses.push(result);
    await timers.get(5000)();
  }
  return {cards, render, responses, poll, timers};
}

test("delayed fleet cannot undo a successful poll", async function newestObservation(t) {
  const {cards, render, responses} = fixture(t);
  const peer = helper => ({id: "peer", name: "Peer", helper});
  const delayed = peer(live(12, 100));
  responses.push({peer: {...live(65, 101), smart_status: "failing", smart_warnings: ["disk7 failing"]}});
  await render([peer(live(12, 100))]);
  assert.match(cards[0].values.innerHTML, /65%/);
  await render([peer(live(12, 100))]);
  assert.match(cards[0].values.innerHTML, /65%/);
  assert.match(cards[0].hardware.textContent, /disk7 failing/);
  responses.push(null);
  await render([delayed]);
  assert.equal(delayed.helper.state, "offline");
  assert.equal(delayed.helper.cpu_pct, 65);
  assert.match(cards[0].values.innerHTML, /65%/);
  await render([peer(live(9, 98, "replacement"))]);
  assert.match(cards[0].values.innerHTML, /9%/);
  await render([]);
  await render([peer(live(7, 97, "replacement"))]);
  assert.match(cards[0].values.innerHTML, /7%/);
});

test("a late repeat keeps the earliest expiry across requests", async function overlappingExpiry(t) {
  const {cards, render, responses} = fixture(t);
  let wall = 100000;
  t.mock.method(Date, "now", () => wall);
  t.mock.method(performance, "now", () => 100);
  const delayed = startStatsRequest();
  const peer = helper => ({id: "peer", name: "Peer", helper});
  wall += 1000;
  responses.push({peer: live(65, 101)});
  await render([peer({state: "pending"})]);
  await render([peer({...live(65, 101), fresh_ms: 500})], delayed);
  assert.equal(cards[0].note.textContent, "Stale");
});

test("a wall clock correction cannot extend freshness", async function monotonicExpiry(t) {
  const {cards, render} = fixture(t);
  let elapsed = 0;
  t.mock.method(Date, "now", () => 100000 - elapsed);
  t.mock.method(performance, "now", () => elapsed);
  await render([{id: "peer", name: "Peer", helper: live(20, 100)}]);
  elapsed = 21000;
  window.dispatchEvent(new Event("pageshow"));
  assert.equal(cards[0].note.textContent, "Stale");
});

for (const event of ["visibilitychange", "pageshow"]) {
  test("sleep expiry on " + event, async function sleepExpiry(t) {
    const {cards, render} = fixture(t);
    let wall = 1234567890000;
    t.mock.method(Date, "now", () => wall);
    t.mock.method(performance, "now", () => 100);
    const peer = () => ({id: "peer", name: "Peer", helper: live(10, 100)});
    await render([peer()]);
    assert.equal(cards[0].note.textContent, "");
    wall += 80000;
    const target = event === "pageshow" ? window : document;
    target.dispatchEvent(new Event(event));
    assert.equal(cards[0].note.textContent, "Stale");
    wall -= 90000;
    await render([peer()]);
    assert.equal(cards[0].note.textContent, "Stale");
  });
}

test("Live cards initialize without relational selectors", async function legacySelector(t) {
  const {cards, render, responses} = fixture(t, {legacy: true});
  responses.push({peer: live(41, 100)});
  await render([{id: "peer", name: "Peer", helper: {state: "pending"}}]);
  assert.match(cards[0].values.innerHTML, /41%/);
});

test("announce each device's outage and recovery once", async function statusTransitions(t) {
  const {cards, render, poll, responses} = fixture(t);
  const devices = ["East", "West"].map(name => ({name, id: name, helper: live(10, 100)}));
  assert.match(helperStats(devices[0].helper), /class="hardware-health"/);
  assert.match(helperStats(devices[0].helper), /role="status" aria-atomic="true"/);
  responses.push(null);
  await render(devices);
  for (const [i, {name}] of devices.entries()) {
    assert.match(cards[i].messages.at(-1), new RegExp(name + ".*offline", "i"));
  }
  await poll({East: live(65, 101), West: live(22, 101)});
  for (const [i, {name}] of devices.entries()) {
    assert.match(cards[i].messages.at(-1), new RegExp(name + ".*live", "i"));
  }
  const announcements = cards.map(card => [...card.messages]);
  await poll({East: live(67, 102), West: live(24, 102)});
  assert.deepEqual(cards.map(card => card.messages), announcements);
  assert.match(cards[0].values.innerHTML, /67%/);
});

const healthy = generation => ({generation, smart_status: "healthy", fresh_ms: 30000});
const failing = generation => ({...healthy(generation), smart_status: "failing", smart_warnings: ["disk7 failing"]});

test("Live and Local AI share samples and expiry but recover separately", function hostPanels(t) {
  fixture(t);
  let mono = 100;
  t.mock.method(performance, "now", () => mono);
  t.mock.method(Date, "now", () => 100000);
  const live = element(), local = element();
  const showLive = createHostDisplay(live), showLocal = createHostDisplay(local);
  showLocal(healthy(1), startStatsRequest());
  const delayed = startStatsRequest();
  showLive(failing(3), startStatsRequest());
  assert.match(local.textContent, /disk7 failing/);
  showLocal(healthy(2), delayed);
  assert.match(local.textContent, /disk7 failing/);
  showLocal({...failing(3), fresh_ms: 500}, startStatsRequest());
  showLive(failing(3), startStatsRequest());
  mono += 501;
  window.dispatchEvent(new Event("pageshow"));
  for (const panel of [live, local]) assert.match(panel.textContent, /unavailable/);

  showLocal(healthy(4), startStatsRequest());
  assert.match(live.textContent, /Healthy/);
  showLocal(null, startStatsRequest());
  showLive(failing(5), startStatsRequest());
  assert.match(live.textContent, /disk7 failing/);
  assert.match(local.textContent, /unavailable/);
  showLive(null, startStatsRequest());
  showLocal(failing(5), startStatsRequest());
  assert.match(local.textContent, /disk7 failing/);
  assert.match(live.textContent, /unavailable/);
});

test("a restarted host supersedes higher generations from old servers", function hostRestart(t) {
  fixture(t);
  const live = element(), local = element();
  const showLive = createHostDisplay(live), showLocal = createHostDisplay(local);
  const unseen = startStatsRequest();
  showLocal({...healthy(100), instance_id: "before"}, startStatsRequest());
  const delayed = startStatsRequest();
  showLive({...failing(1), instance_id: "after"}, startStatsRequest());
  assert.match(local.textContent, /disk7 failing/);
  showLocal({...healthy(101), instance_id: "before"}, delayed);
  showLive({...healthy(102), instance_id: "older"}, unseen);
  showLocal({...healthy(103), instance_id: "before"}, startStatsRequest());
  for (const panel of [live, local]) assert.match(panel.textContent, /disk7 failing/);
  showLocal({instance_id: "next", pending: true}, startStatsRequest());
  assert.match(live.textContent, /Checking host/);
  showLive({...healthy(1), instance_id: "next"}, startStatsRequest());
  assert.match(local.textContent, /Healthy/);
});

for (const event of ["pageshow", "visibilitychange"]) {
  test("host expires across sleep on " + event, function hostSleep(t) {
    fixture(t);
    const target = element();
    const display = createHostDisplay(target);
    let wall = 100000;
    t.mock.method(Date, "now", () => wall);
    t.mock.method(performance, "now", () => 10);
    display(healthy(1), startStatsRequest());
    assert.match(target.textContent, /Healthy/);
    wall += 80000;
    (event === "pageshow" ? window : document).dispatchEvent(new Event(event));
    assert.match(target.textContent, /unavailable/);
    wall -= 90000;
    display(healthy(1), startStatsRequest());
    assert.match(target.textContent, /unavailable/);
    display(healthy(2), startStatsRequest());
    assert.match(target.textContent, /Healthy/);
  });
}

test("host repeats keep the earlier deadline including transit", function hostRepeat(t) {
  fixture(t);
  let mono = 100;
  t.mock.method(performance, "now", () => mono);
  t.mock.method(Date, "now", () => 100000 - mono);
  const target = element();
  const display = createHostDisplay(target);
  const delayed = startStatsRequest();
  mono += 600;
  display(healthy(7), startStatsRequest());
  display({...healthy(7), fresh_ms: 500}, delayed);
  assert.match(target.textContent, /unavailable/);
  display(healthy(8), startStatsRequest());
  mono += 30000;
  window.dispatchEvent(new Event("pageshow"));
  assert.match(target.textContent, /unavailable/);
});

test("late fleet cannot replace a newer host disk failure", async function hostOrder(t) {
  const {responses} = fixture(t);
  const target = element();
  const panel = {
    getClientRects: () => [{}],
    querySelector: selector => selector === ".hardware-health" ? target : element(),
  };
  const fleet = {mode: "live", hardware: healthy(1)};
  const delayed = startStatsRequest();
  responses.push(failing(3));
  watchHost(panel, fleet, true, startStatsRequest());
  await setImmediate();
  assert.match(target.textContent, /disk7 failing/);
  watchHost(panel, {...fleet, hardware: healthy(2)}, true, delayed);
  assert.match(target.textContent, /disk7 failing/);
  responses.push(healthy(2));
  watchHost(panel, fleet, true, startStatsRequest());
  await setImmediate();
  assert.match(target.textContent, /disk7 failing/);
  watchHost(panel, fleet, false);
});

test("hardware requests bound stalled bodies and reject late responses", async function hostTimeout(t) {
  const {timers} = fixture(t);
  let signal;
  const stalled = requestHardware(async s => {
    signal = s;
    return {ok: true, json: () => new Promise(() => {})};
  }, startStatsRequest());
  await setImmediate();
  timers.get(3000)();
  await assert.rejects(stalled, {name: "AbortError"});
  assert.ok(signal.aborted);
  await assert.rejects(requestHardware(async () => ({ok: false}), startStatsRequest()));
  const start = startStatsRequest();
  start.wall -= 80000;
  await assert.rejects(requestHardware(async () => ({ok: true, json: () => healthy(1)}), start));
});
