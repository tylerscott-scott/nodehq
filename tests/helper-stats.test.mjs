import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {setImmediate} from "node:timers/promises";
import {runInNewContext} from "node:vm";
import {helperStats, startStatsRequest, watchHelpers} from "../nodehq/static/helper-stats.js";
import {fetchStats} from "../nodehq/static/stats-request.js";

const live = (cpu_pct, timestamp, series = "first") =>
  ({state: "live", cpu_pct, timestamp, series, fresh_ms: 20000});

// Exercise the real polling and expiry callbacks without a browser or network.
function fixture(t, {legacy = false, view = "live"} = {}) {
  globalThis.window = new EventTarget();
  globalThis.document = new EventTarget();
  const timers = new Set();
  t.mock.method(globalThis, "setTimeout", (fn, ms) => {
    const timer = {fn, ms};
    timers.add(timer);
    return timer;
  });
  t.mock.method(globalThis, "clearTimeout", id => timers.delete(id));
  const responses = [];
  t.mock.method(globalThis, "fetch", async () => {
    if (!responses.length) return new Promise(() => {});
    const result = responses.shift();
    return {ok: !!result, json: async () => result};
  });
  const cards = [];
  const reload = t.mock.fn();
  const grid = {
    dataset: {view},
    querySelector: selector => (view === "live" && selector === ".helper-stats" ? cards.find(c => c.hasHelper) ?? null : null),
    querySelectorAll(selector) {
      if (legacy && selector.includes(":has(")) throw new SyntaxError("Unsupported selector");
      if (selector === ".hw-card") return cards;
      if (view === "live" && selector === ".helper-stats") return cards.filter(c => c.hasHelper);
      if (view === "live" && selector === ".hw-live") return cards;
      return [];
    },
    getClientRects: () => [{}],
  };
  t.after(() => {
    cards.length = 0;
    watchHelpers(grid, {devices: []});
    delete globalThis.window;
    delete globalThis.document;
  });

  function paint(devices) {
    cards.length = 0;
    for (const {id, helper, is_self} of devices) {
      if (!helper && !is_self) continue;
      const messages = [];
      const status = {
        get textContent() { return messages.at(-1) || ""; },
        set textContent(value) { messages.push(value); },
      };
      const note = {textContent: ""};
      const values = {innerHTML: helper ? helperStats(helper) : ""};
      const sparklines = {innerHTML: ""};
      cards.push({
        dataset: {deviceId: id},
        hasHelper: Boolean(helper),
        note, values, messages, sparklines,
        closest: () => ({dataset: {deviceId: id}}),
        getClientRects: () => [{}],
        querySelectorAll: () => [],
        querySelector(selector) {
          if (selector === ".helper-stats") return view === "live" && helper ? this : null;
          if (selector === ".helper-note") return note;
          if (selector === ".helper-values") return values;
          if (selector === '[role="status"]') return status;
          if (selector === ".card-sparklines") return sparklines;
          if (selector === "[data-history]") return null;
          throw new Error(selector);
        },
      });
    }
  }
  async function render(devices, started, fleet = {}) {
    paint(devices);
    watchHelpers(grid, {mode: "live", devices, ...fleet}, reload, started);
    await setImmediate();
  }
  async function poll(result) {
    responses.push(result);
    const timer = [...timers].find(timer => timer.ms === 5000);
    timers.delete(timer);
    await timer.fn();
  }
  return {cards, render, responses, poll, timers, grid, paint, reload};
}

// Run the dashboard request and rendering code without starting unrelated tabs.
function dashboard(t) {
  const {cards, responses, timers, grid, paint} = fixture(t);
  const elements = new Map([["fleet-grid", grid]]);
  document.querySelectorAll = () => [];
  document.getElementById = id => {
    if (["wol-device-btn", "other-nodes-toggle"].includes(id)) return null;
    if (!elements.has(id)) elements.set(id, {parentElement: {}, setAttribute() {}});
    return elements.get(id);
  };
  const source = readFileSync(new URL("../nodehq/static/app.js", import.meta.url), "utf8")
    .replace(/^import .*$/gm, "").replace(/\ninit\(\);\s*$/, "");
  const requests = [];
  const fetchFleet = runInNewContext(source + "\nstate.demo = false; fetchFleet;", {
    document, window, helperStats, startStatsRequest, setTimeout, clearTimeout,
    watchHelpers(grid, fleet, ...args) {
      paint(fleet.devices);
      watchHelpers(grid, fleet, ...args);
    },
    localStorage: {getItem: () => "live"}, location: {hash: ""},
    fetch: () => new Promise((resolve, reject) => requests.push({resolve, reject})),
  });
  function retry(expected) {
    assert.equal(timers.size, 1);
    const [timer] = timers;
    assert.equal(timer.ms, expected);
    timers.delete(timer);
    return timer.fn();
  }
  return {fetchFleet, requests, grid, timers, elements, cards, responses, retry};
}

test("inconclusive config keeps offline values and retries until confirmed", async function retryFleet(t) {
  const {fetchFleet, requests, grid, timers, cards, responses, retry} = dashboard(t);
  const peer = {id: "peer", name: "Peer"};
  async function respond(request, device, pending = false) {
    requests.shift().resolve(Response.json({mode: "live", devices: [device], helpers_pending: pending}));
    await request;
    await setImmediate();
  }
  responses.push({peer: live(65, 101)});
  await respond(fetchFleet(), {...peer, helper: live(21, 100)});
  await respond(fetchFleet(), peer, true);
  assert.match(grid.innerHTML, /65%/);
  assert.match(grid.innerHTML, /Helper offline/);
  await respond(retry(5000), peer, true);
  const failed = retry(10000);
  requests.shift().reject(new TypeError("Connection failed"));
  await failed;
  assert.match(cards[0].values.innerHTML, /65%/);
  await respond(retry(20000), peer, true);
  responses.push({peer: live(81, 103)});
  await respond(retry(30000), {...peer, helper: live(72, 102)});
  assert.match(grid.innerHTML, /72%/);
  assert.match(cards[0].values.innerHTML, /81%/);
  assert.equal(cards[0].note.textContent, "");
  await respond(fetchFleet(), peer);
  assert.doesNotMatch(grid.innerHTML, /helper-stats/);
  assert.equal(timers.size, 0);
  await respond(fetchFleet(), peer, true);
  assert.doesNotMatch(grid.innerHTML, /helper-stats/);
  await respond(retry(5000), peer);
  assert.equal(timers.size, 0);
});

test("a paired fleet retries empty discovery until the peer returns", async function retryDiscovery(t) {
  const {fetchFleet, requests, timers, cards, retry} = dashboard(t);
  const peer = {id: "peer", helper: live(65, 101)};
  async function respond(request, device) {
    const fleet = device ? {devices: [device]} : {tailnet: "unavailable", devices: []};
    requests.shift().resolve(Response.json({mode: "live", ...fleet}));
    await request;
    await setImmediate();
  }
  await respond(fetchFleet());
  assert.equal(timers.size, 0); // No helper configured.
  await respond(fetchFleet(), peer);
  await respond(fetchFleet());
  await respond(retry(5000));
  await respond(retry(10000), {...peer, helper: {...peer.helper, state: "offline"}});
  assert.equal(cards[0].note.textContent, "Helper offline");
  assert.match(cards[0].values.innerHTML, /65%/);
});

for (const failure of ["http", "network"]) {
  for (const newestOK of [true, false]) {
    test(`late ${newestOK ? failure + " failure" : "success"} cannot change the new connection state (${failure})`,
      async function fleetRequestOrder(t) {
        const {fetchFleet, requests, elements} = dashboard(t);
        const older = fetchFleet();
        const newer = fetchFleet();
        function complete(request, ok) {
          if (ok) request.resolve(Response.json({mode: "live", devices: []}));
          else if (failure === "http") request.resolve(Response.json({}, {status: 503}));
          else request.reject(new TypeError("Connection failed"));
        }
        complete(requests[1], newestOK);
        await newer;
        const message = elements.get("connection-message").textContent;
        assert.equal(!message, newestOK);
        complete(requests[0], !newestOK);
        await older;
        assert.equal(elements.get("connection-message").textContent, message);
        assert.equal(elements.get("connection-error").hidden, newestOK);
        assert.equal(elements.get("mode-label").textContent, newestOK ? "Live" : "Disconnected");
      });
  }
}

test("late pending cannot erase a poll in the same series", async function delayedPending(t) {
  const {cards, render, responses} = fixture(t);
  const peer = helper => ({id: "peer", name: "Peer", helper});
  const pending = {state: "pending", series: "first"};
  responses.push({peer: live(65, 101)});
  await render([peer(pending)]);
  responses.push(null);
  await render([peer({...pending})]);
  assert.match(cards[0].values.innerHTML, /65%/);
  assert.equal(cards[0].note.textContent, "Helper offline");
  await render([peer({...pending, series: "replacement"})]);
  assert.doesNotMatch(cards[0].values.innerHTML, /65%/);
});

test("only a confirmed removal reloads paired cards", async function retryHelpers(t) {
  const {cards, render, responses, poll, reload} = fixture(t);
  responses.push(null); // Non-OK response, including 503 while config is unreadable.
  await render([{id: "peer", helper: live(20, 100)}]);
  assert.equal(cards[0].note.textContent, "Helper offline");
  assert.match(cards[0].values.innerHTML, /20%/);
  await poll({peer: live(80, 101)});
  assert.match(cards[0].values.innerHTML, /80%/);
  assert.equal(reload.mock.callCount(), 0);
  await poll({});
  assert.equal(reload.mock.callCount(), 1);
});

test("a stale reading cannot follow a reused card ID", async function changedIdentity(t) {
  const {render, cards, responses} = fixture(t);
  const started = startStatsRequest();
  responses.push({peer: live(65, 101)});
  await render([{id: "peer", history_identity: "old", helper: live(21, 100)}]);
  await render([{id: "peer", history_identity: "new", helper: {state: "pending", series: "new"}}], started);
  assert.doesNotMatch(cards[0].values.innerHTML, /65%/);
  assert.equal(cards[0].note.textContent, "Checking helper…");
});

test("an inconclusive fleet retries without helper markup", async function retryAttachment(t) {
  const {fetchFleet, requests, timers, retry} = dashboard(t);
  const pending = fetchFleet();
  requests.shift().resolve(Response.json({mode: "live", devices: [], helpers_unavailable: true}));
  await pending;
  document.hidden = true;
  retry(5000);
  assert.equal(requests.length, 0);
  document.hidden = false;
  const recovered = retry(10000);
  assert.equal(requests.length, 1);
  requests.shift().resolve(Response.json({mode: "live", devices: []}));
  await recovered;
  assert.equal(timers.size, 0);
  const demo = fetchFleet();
  requests.shift().resolve(Response.json({mode: "demo", devices: [], helpers_unavailable: true}));
  await demo;
  assert.equal(timers.size, 0);
});

test("host History survives retries until identity or view changes", async function historyRetry(t) {
  const {grid, render} = fixture(t);
  const sheet = Object.assign(new EventTarget(), {
    querySelectorAll: () => [],
    showModal() { this.open = true; },
    close() { this.open = false; this.dispatchEvent(new Event("close")); },
  });
  const plots = {replaceChildren() {}};
  document.getElementById = id => ({"history-sheet": sheet, "history-plots": plots}[id] ?? {});
  const button = new EventTarget();
  button.focus = t.mock.fn();
  const card = {dataset: {deviceId: "host"}, querySelector: () => button, getClientRects: () => []};
  grid.querySelectorAll = selector => selector === ".hw-live[data-device-id]" ? [card] : [];
  const host = {id: "host", name: "Host", is_self: true, history_identity: "first"};
  const pending = {helpers_unavailable: true, helpers_pending: true};
  await render([host], undefined, pending);
  button.dispatchEvent(new Event("click"));
  assert.equal(sheet.open, true);
  await render([{...host}], undefined, pending);
  await render([{...host}]);
  assert.equal(sheet.open, true);
  sheet.close();
  assert.equal(button.focus.mock.callCount(), 1);
  button.dispatchEvent(new Event("click"));
  assert.equal(sheet.open, true);
  const replacement = {...host, history_identity: "replacement"};
  await render([replacement], undefined, pending);
  assert.equal(sheet.open, false);
  button.dispatchEvent(new Event("click"));
  assert.equal(sheet.open, true);
  grid.dataset.view = "library";
  await render([replacement]);
  assert.equal(sheet.open, false);
});

test("legacy stats requests clean up on success, timeout and cancellation", async function legacyDeadline(t) {
  const descriptor = Object.getOwnPropertyDescriptor(AbortSignal, "any");
  Object.defineProperty(AbortSignal, "any", {value: undefined, configurable: true});
  t.after(() => {
    if (descriptor) Object.defineProperty(AbortSignal, "any", descriptor);
    else delete AbortSignal.any;
  });
  const parent = new AbortController();
  let deadline;
  t.mock.method(globalThis, "setTimeout", (fn, ms) => {
    assert.equal(ms, 9000);
    deadline = fn;
    return 1;
  });
  t.mock.method(globalThis, "clearTimeout", () => { deadline = null; });
  const signals = [];
  t.mock.method(globalThis, "fetch", async (url, {signal}) => {
    signals.push(signal);
    return {ok: true, json: () => {
      if (signals.length === 1) return {cpu_percent: 42};
      return new Promise((resolve, reject) => {
        signal.addEventListener("abort", () => reject(signal.reason), {once: true});
      });
    }};
  });
  const read = () => fetchStats("/api/telemetry/host", parent.signal);
  assert.equal((await read()).data.cpu_percent, 42);
  assert.equal(deadline, null);
  const slow = read();
  await setImmediate();
  deadline();
  await assert.rejects(slow, {name: "AbortError"});
  assert.equal(deadline, null);
  assert.equal(parent.signal.aborted, false);
  const closing = read();
  await setImmediate();
  parent.abort();
  await assert.rejects(closing, {name: "AbortError"});
  assert.equal(deadline, null);
  assert.equal(signals[0].aborted, false, "completed request was still subscribed");
});

test("delayed fleet cannot undo a successful poll", async function newestObservation(t) {
  const {cards, render, responses} = fixture(t);
  const peer = helper => ({id: "peer", name: "Peer", helper});
  const delayed = peer(live(12, 100));
  responses.push({peer: live(65, 101)});
  await render([peer(live(12, 100))]);
  assert.match(cards[0].values.innerHTML, /65%/);
  await render([peer(live(12, 100))]);
  assert.match(cards[0].values.innerHTML, /65%/);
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

test("pairing replacement clears browser-side sparkline series", async function sparklinePairingReset(t) {
  const {cards, render, responses, poll} = fixture(t);
  const device = {
    id: "peer", name: "Peer", status: "online",
    helper: live(20, 100, "gen-a"),
    sparklines: {ts: [100], cpu_percent: [20]},
  };
  responses.push({peer: live(20, 100, "gen-a")});
  await render([device]);
  assert.match(cards[0].sparklines.innerHTML, /CPU <b>20%<\/b>/);
  await poll({peer: live(35, 105, "gen-a")});
  assert.deepEqual(device.sparklines.ts, [100, 105]);
  assert.match(cards[0].sparklines.innerHTML, /range 20% to 35%/);
  await poll({peer: live(80, 110, "gen-b")});
  assert.deepEqual(device.sparklines.ts, [110]);
  assert.deepEqual(device.sparklines.cpu_percent, [80]);
  assert.match(cards[0].sparklines.innerHTML, /range 80% to 80%/);
});

for (const view of ["live", "library"]) {
  test("expired sparklines stay cleared across repeats and delayed responses on " + view, async function sparklineExpiryNoRevive(t) {
    const {cards, render, responses, poll} = fixture(t, {view});
    let elapsed = 0;
    t.mock.method(Date, "now", () => 100000 + elapsed);
    t.mock.method(performance, "now", () => elapsed);
    const makePeer = () => ({
      id: "peer", name: "Peer", status: "online",
      helper: live(20, 100, "gen-a"),
      sparklines: {ts: [100], cpu_percent: [20]},
    });
    responses.push({peer: live(20, 100, "gen-a")});
    await render([makePeer()]);
    assert.match(cards[0].sparklines.innerHTML, /CPU <b>20%<\/b>/);
    elapsed = 21000;
    window.dispatchEvent(new Event("pageshow"));
    assert.equal(cards[0].sparklines.innerHTML, "");
    // Repeating the expired sample cannot revive the sparkline.
    await poll({peer: live(20, 100, "gen-a")});
    assert.equal(cards[0].sparklines.innerHTML, "");
    await render([makePeer()]);
    assert.equal(cards[0].sparklines.innerHTML, "");
    // A delayed fleet response started before expiry cannot revive it either.
    const delayed = startStatsRequest();
    elapsed += 1000;
    await render([{
      id: "peer", name: "Peer", status: "online",
      helper: {...live(45, 105, "gen-a"), fresh_ms: 500},
      sparklines: {ts: [105], cpu_percent: [45]},
    }], delayed);
    assert.equal(cards[0].sparklines.innerHTML, "");
  });
}

for (const view of ["live", "library"]) {
  test("unpaired host sparklines enforce request-start deadlines and sleep expiry on " + view, async function hostSparklineFreshness(t) {
    const {cards, render} = fixture(t, {view});
    let wall = 100000;
    let mono = 100;
    t.mock.method(Date, "now", () => wall);
    t.mock.method(performance, "now", () => mono);
    const makeHost = (ts, cpu, freshMs = 20000) => ({
      id: "host", name: "Host", is_self: true, status: "online", history_identity: "h1",
      sparklines: {ts: [ts], cpu_percent: [cpu]},
      sparklines_fresh_ms: freshMs,
    });
    // An 80-second-delayed fleet response must not render an expired host chart.
    const delayed = startStatsRequest();
    wall += 80000;
    mono += 80000;
    await render([makeHost(100, 25, 20000)], delayed);
    assert.equal(cards[0].sparklines.innerHTML, "");
    // A fresh fleet response renders, then expires when visibility returns after sleep.
    await render([makeHost(110, 30, 20000)]);
    assert.match(cards[0].sparklines.innerHTML, /CPU <b>30%<\/b>/);
    wall += 80000;
    const event = view === "live" ? "visibilitychange" : "pageshow";
    (event === "pageshow" ? window : document).dispatchEvent(new Event(event));
    assert.equal(cards[0].sparklines.innerHTML, "");
    // A wall-clock rollback and repeat cannot revive the expired host chart.
    wall -= 90000;
    await render([makeHost(110, 30, 20000)]);
    assert.equal(cards[0].sparklines.innerHTML, "");
    // A newer fresh reading restores the host sparkline.
    await render([makeHost(120, 44, 20000)]);
    assert.match(cards[0].sparklines.innerHTML, /CPU <b>44%<\/b>/);
  });
}

test("sparklines deduplicate server-normalized timestamps and suppress unavailable reads", async function sparklineNormalizedTimestamps(t) {
  const {cards, render, responses, poll} = fixture(t);
  const device = {
    id: "peer", name: "Peer", status: "online",
    helper: live(20, 1000, "gen-a"),
    sparklines: {ts: [1000], cpu_percent: [20]},
  };
  responses.push({peer: live(20, 1000, "gen-a")});
  await render([device]);
  await poll({peer: live(20, 1000, "gen-a")});
  assert.deepEqual(device.sparklines.ts, [1000]);
  await poll({peer: live(42, 1005, "gen-a")});
  assert.deepEqual(device.sparklines.ts, [1000, 1005]);
  assert.match(cards[0].sparklines.innerHTML, /CPU <b>42%<\/b>/);
  await poll({peer: {state: "live", timestamp: 1010, series: "gen-a", fresh_ms: 20000,
    cpu_pct: null, gpu_pct: null, ram: null, disk: null}});
  assert.equal(cards[0].sparklines.innerHTML, "");
});
