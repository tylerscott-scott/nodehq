import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {setImmediate} from "node:timers/promises";
import {runInNewContext} from "node:vm";
import {helperStats, startStatsRequest, watchHelpers} from "../nodehq/static/helper-stats.js";

const live = (cpu_pct, timestamp, series = "first") =>
  ({state: "live", cpu_pct, timestamp, series, fresh_ms: 20000});

// Exercise the real polling and expiry callbacks without a browser or network.
function fixture(t, {legacy = false} = {}) {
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
  const grid = {
    dataset: {},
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

  function paint(devices) {
    cards.length = 0;
    for (const {id, helper} of devices) {
      if (!helper) continue;
      const messages = [];
      const status = {
        get textContent() { return messages.at(-1) || ""; },
        set textContent(value) { messages.push(value); },
      };
      const note = {textContent: ""};
      const values = {innerHTML: helperStats(helper)};
      cards.push({
        note, values, messages,
        closest: () => ({dataset: {deviceId: id}}),
        querySelector(selector) {
          if (selector === ".helper-stats") return this;
          if (selector === ".helper-note") return note;
          if (selector === ".helper-values") return values;
          if (selector === '[role="status"]') return status;
          throw new Error(selector);
        },
      });
    }
  }
  async function render(devices, started) {
    paint(devices);
    watchHelpers(grid, {mode: "live", devices}, undefined, started);
    await setImmediate();
  }
  async function poll(result) {
    responses.push(result);
    const timer = [...timers].find(timer => timer.ms === 5000);
    timers.delete(timer);
    await timer.fn();
  }
  return {cards, render, responses, poll, timers, grid, paint};
}

// Run the dashboard request and rendering code without starting unrelated tabs.
function dashboard(t, hash = "") {
  const {cards, responses, timers, grid, paint} = fixture(t);
  const elements = new Map([["fleet-grid", grid]]);
  document.querySelectorAll = () => [];
  document.getElementById = id => {
    if (["wol-device-btn", "other-nodes-toggle"].includes(id)) return elements.get(id) ?? null;
    if (!elements.has(id)) elements.set(id, {parentElement: {}, setAttribute() {}});
    return elements.get(id);
  };
  const source = readFileSync(new URL("../nodehq/static/app.js", import.meta.url), "utf8")
    .replace(/^import .*$/gm, "").replace(/\ninit\(\);\s*$/, "");
  const requests = [];
  const location = {hash};
  const fetchFleet = runInNewContext(source + "\nstate.demo = false; fetchFleet;", {
    document, window, helperStats, startStatsRequest, setTimeout, clearTimeout, AbortController,
    watchHelpers(grid, fleet, ...args) {
      paint(fleet.devices);
      watchHelpers(grid, fleet, ...args);
    },
    localStorage: {getItem: () => "live"}, location, liveDeviceSlug: d => d.id,
    fetch: (_, options) => new Promise((resolve, reject) => requests.push({resolve, reject, signal: options?.signal})),
  });
  function retry(expected) {
    assert.equal(timers.size, 1);
    const [timer] = timers;
    assert.equal(timer.ms, expected);
    timers.delete(timer);
    return timer.fn();
  }
  return {fetchFleet, requests, grid, timers, elements, cards, responses, retry, location};
}

test("a missing helper waits for its slow inventory reload", async function slowRemoval(t) {
  const {fetchFleet, requests, timers, cards, responses} = dashboard(t);
  responses.push({other: {state: "pending", series: "app:2"}});
  const initial = fetchFleet();
  requests.shift().resolve(Response.json({mode: "live", devices: [
    {id: "peer", helper: {state: "pending"}}, {id: "other", helper: live(78, 100, "app:1")},
  ]}));
  await initial;
  await setImmediate();
  assert.equal(requests.length, 1);
  assert.ok(![...timers].some(timer => timer.ms === 5000), "poll must wait for the fleet body");
  assert.doesNotMatch(cards[1].values.innerHTML, /78%/, "a replacement later in the same poll must still apply");
  requests.shift().resolve(Response.json({mode: "live", devices: [{id: "peer"}]}));
  await setImmediate();
  assert.equal(cards.length, 0);
  assert.equal(timers.size, 0);
});

for (const outcome of ["success", "failure", "old inventory", "old retained card"]) {
  test("a missing helper joins a refresh with " + outcome, async function joinRecovery(t) {
    const {fetchFleet, requests, cards, timers, responses, retry} = dashboard(t);
    responses.push({peer: live(12, 1)});
    const initial = fetchFleet();
    requests.shift().resolve(Response.json({mode: "live", devices: [{id: "peer", helper: live(12, 1)}]}));
    await initial;
    await setImmediate();
    const refresh = fetchFleet();
    responses.push({});
    const timer = [...timers].find(item => item.ms === 5000);
    timers.delete(timer);
    const polling = timer.fn();
    await setImmediate();
    assert.equal(requests.length, 1);
    if (outcome === "failure") {
      requests.shift().reject(new TypeError("Connection failed"));
      await Promise.all([refresh, polling]);
      assert.equal(cards.length, 1);
      assert.doesNotMatch(cards[0].values.innerHTML, /12%/);
      const next = retry(5000);
      requests.shift().resolve(Response.json({mode: "live", devices: [{id: "peer"}]}));
      await next;
    } else {
      if (outcome !== "success") {
        const old = live(12, 1);
        const fleet = outcome === "old inventory" ? {devices: [{id: "peer", helper: old}]} :
          {devices: [], tailnet: "unavailable", retained_helpers: {peer: old}, discovery_pending: true};
        requests.shift().resolve(Response.json({mode: "live", ...fleet}));
        await setImmediate();
        assert.doesNotMatch(cards[0].values.innerHTML, /12%/);
        assert.equal(requests.length, 1, "only a conflicting snapshot needs another request");
      }
      requests.shift().resolve(Response.json({mode: "live", devices: [{id: "peer"}]}));
      await Promise.all([refresh, polling]);
    }
    assert.equal(cards.length, 0);
    assert.equal(timers.size, 0);
  });
}

for (const stall of ["headers", "body"]) {
  test("fleet retry recovers from stalled " + stall, async function stalledRetry(t) {
    const {fetchFleet, requests, timers, retry, grid} = dashboard(t);
    const initial = fetchFleet();
    requests.shift().resolve(Response.json({mode: "live", devices: [], helpers_pending: true}));
    await initial;
    const recovery = retry(5000);
    const slow = requests.shift();
    let release = slow.resolve;
    if (stall === "body") {
      slow.resolve({ok: true, json: () => new Promise(resolve => { release = resolve; })});
      await setImmediate();
    }
    const [deadline] = timers;
    assert.ok(deadline && deadline.ms > 5000 && deadline.ms <= 15000);
    timers.delete(deadline);
    deadline.fn();
    assert.ok(slow.signal.aborted);
    await setImmediate();
    assert.equal(timers.size, 1);
    await recovery;
    const next = retry(10000);
    requests.shift().resolve(Response.json({mode: "live", devices: [{id: "new", name: "Recovered"}]}));
    await next;
    const late = {mode: "live", devices: []};
    release(stall === "body" ? late : Response.json(late));
    await setImmediate();
    assert.match(grid.innerHTML, /Recovered/);
    assert.equal(timers.size, 0);
  });
}

test("a slow outage can confirm a newer pairing after a poll", async function replacementOrder(t) {
  const {fetchFleet, requests, cards, responses, timers, retry} = dashboard(t);
  const initial = fetchFleet();
  responses.push({peer: live(12, 101, "app:9")});
  requests.shift().resolve(Response.json({mode: "live", devices: [{id: "peer", helper: live(12, 101, "app:9")}]}));
  await initial;
  await setImmediate();
  const outage = fetchFleet();
  const timer = [...timers].find(item => item.ms === 5000);
  timers.delete(timer);
  responses.push({peer: live(65, 102, "app:9")});
  await timer.fn();
  assert.match(cards[0].values.innerHTML, /65%/);
  function offline(series, sample = {}) {
    requests.shift().resolve(Response.json({mode: "live", tailnet: "unavailable", devices: [],
      discovery_pending: true, retained_helpers: {peer: {...sample, state: "offline", series}}}));
  }
  offline("app:10");
  await outage;
  assert.doesNotMatch(cards[0].values.innerHTML, /65%/);
  const delayed = retry(5000);
  offline("app:8", live(97, 103));
  await delayed;
  assert.doesNotMatch(cards[0].values.innerHTML, /97%/);
});

for (const failure of ["config timeout", "discovery loss"]) {
  test("deep-linked Other stays open and focused through " + failure, async function retryDeepLink(t) {
    const {fetchFleet, requests, grid, elements, retry, location} = dashboard(t);
    let card, group, expanded;
    const query = grid.querySelectorAll.bind(grid);
    grid.contains = element => element === card;
    grid.querySelectorAll = document.querySelectorAll = selector => selector === "[data-device-id]" ? [card] : query(selector);
    grid.querySelector = selector => selector === ".other-grid" ? group : null;
    Object.defineProperty(grid, "innerHTML", {set(html) {
      document.activeElement = null;
      group = html.includes('class="other-grid"') ?
        {hidden: html.includes('class="other-grid" hidden'), closest: () => null} : null;
      expanded = html.includes('aria-expanded="true"');
      elements.set("other-nodes-toggle", {
        addEventListener() {}, getAttribute: () => String(expanded),
        setAttribute(key, value) { if (key === "aria-expanded") expanded = value === "true"; },
      });
      card = {
        dataset: {deviceId: "peer"}, addEventListener() {}, matches: () => false,
        closest: selector => selector === ".other-grid" ? group : card,
        classList: {add(name) { this.name = name; }, contains(name) { return this.name === name; }},
        hasAttribute: () => true, scrollIntoView() {},
        focus() { if (!group?.hidden) document.activeElement = this; },
      };
    }});
    const helper = live(12, 1);
    const devices = [{id: "peer", tier: "other", helper}];
    async function respond(request, fleet) {
      requests.shift().resolve(Response.json({mode: "live", ...fleet}));
      await request;
      assert.equal(group?.hidden, false);
      assert.equal(expanded, true);
      assert.equal(document.activeElement, card);
      assert.ok(card.classList.contains("device-deeplink"));
    }
    const initial = fetchFleet();
    requests.shift().resolve(Response.json({mode: "live", devices}));
    await initial;
    assert.equal(group.hidden, true);
    location.hash = "#device=peer";
    const outage = {devices: [], tailnet: "unavailable", discovery_pending: true, retained_helpers: {peer: helper}};
    await respond(fetchFleet(), failure === "discovery loss" ? outage : {devices, helpers_pending: true});
    await respond(retry(5000), {devices});
  });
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

test("initial discovery retries only for configured helpers", async function initialDiscovery(t) {
  const {fetchFleet, requests, timers, cards, retry, responses} = dashboard(t);
  async function outage(request, discovery_pending) {
    requests.shift().resolve(Response.json({mode: "live", tailnet: "unavailable", devices: [], discovery_pending}));
    await request;
  }
  await outage(fetchFleet(), false);
  assert.equal(timers.size, 0);
  await outage(fetchFleet(), true);
  for (const delay of [5000, 10000, 20000, 30000]) await outage(retry(delay), true);
  const recovered = retry(30000);
  responses.push({peer: live(81, 101)});
  requests.shift().resolve(Response.json({mode: "live", devices: [{id: "peer", helper: {state: "pending"}}]}));
  await recovered;
  await setImmediate();
  assert.match(cards[0].values.innerHTML, /81%/);
  assert.ok([...timers].every(timer => timer.ms <= 20000));
});

test("a paired fleet keeps read-only values during discovery loss", async function retryDiscovery(t) {
  const {fetchFleet, requests, timers, cards, grid, retry} = dashboard(t);
  const peer = {id: "peer", name: "Peer", wol_eligible: true, status_label: "Direct", helper: live(65, 101)};
  const offline = {...peer.helper, state: "offline"};
  const outage = {tailnet: "unavailable", devices: [], discovery_pending: true, retained_helpers: {peer: offline}};
  async function respond(request, fleet) {
    requests.shift().resolve(Response.json({mode: "live", ...fleet}));
    await request;
    await setImmediate();
  }
  await respond(fetchFleet(), {devices: [peer]});
  await respond(fetchFleet(), outage);
  assert.match(grid.innerHTML, /Peer/);
  assert.doesNotMatch(grid.innerHTML, /<button|Direct/);
  assert.equal(cards[0].note.textContent, "Helper offline");
  assert.match(cards[0].values.innerHTML, /65%/);
  await respond(retry(5000), {tailnet: "unavailable", devices: [], helpers_pending: true});
  assert.match(cards[0].values.innerHTML, /65%/);
  await respond(retry(10000), {devices: [{...peer, helper: offline}]});
  assert.equal(cards[0].note.textContent, "Helper offline");
  assert.match(cards[0].values.innerHTML, /65%/);
  assert.match(grid.innerHTML, /data-wol/);
  await respond(fetchFleet(), {...outage, retained_helpers: {peer: {state: "offline", series: "replacement"}}});
  assert.doesNotMatch(cards[0].values.innerHTML, /65%/);
  await respond(retry(5000), {...outage, discovery_pending: false, retained_helpers: {}});
  assert.equal(cards.length, 0);
  assert.equal(timers.size, 0);
});

test("automatic fleet retries restore the same device action", async function retryFocus(t) {
  const {fetchFleet, requests, grid, retry} = dashboard(t);
  let buttons;
  const query = grid.querySelectorAll.bind(grid);
  grid.contains = element => !!buttons?.includes(element);
  grid.querySelectorAll = selector => selector === "[data-device-id]" ? buttons.map(b => b.card) : query(selector);
  Object.defineProperty(grid, "innerHTML", {set() {
    if (grid.contains(document.activeElement)) document.activeElement = null;
    buttons = ["other", "peer"].map(deviceId => {
      const button = {
        dataset: {jump: "files"},
        closest: () => button.card,
        matches: selector => selector === '[data-jump="files"]',
        focus() { document.activeElement = this; },
      };
      button.card = {
        dataset: {deviceId}, addEventListener() {},
        querySelector: selector => button.matches(selector) ? button : null,
      };
      return button;
    });
  }});
  async function respond(request, helpers_pending) {
    requests.shift().resolve(Response.json({mode: "live", devices: [{id: "other"}, {id: "peer"}], helpers_pending}));
    await request;
  }
  await respond(fetchFleet(), true);
  buttons[1].focus();
  await respond(retry(5000), true);
  assert.equal(document.activeElement, buttons[1]);
  await respond(retry(10000), false);
  assert.equal(document.activeElement, buttons[1]);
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

test("a later-started fleet cannot resurrect a replaced pairing", async function retiredSeries(t) {
  const {cards, render, responses} = fixture(t);
  const peer = helper => ({id: "peer", helper});
  const old = live(11, 105);
  const replacement = live(81, 101, "replacement");
  responses.push({peer: replacement});
  const polling = render([peer(old)]);
  const started = startStatsRequest();
  const delayed = peer({...old});
  await polling;
  assert.match(cards[0].values.innerHTML, /81%/);
  await render([delayed], started);
  assert.equal(delayed.helper.series, "replacement");
  assert.match(cards[0].values.innerHTML, /81%/);
  await render([peer(live(7, 98, "third"))]);
  await render([peer({...old})]);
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

test("Live cards poll without relational selectors or Object.hasOwn", async function legacySelector(t) {
  const {cards, render, responses} = fixture(t, {legacy: true});
  responses.push({peer: live(41, 100)});
  const hasOwn = Object.hasOwn;
  try {
    Object.hasOwn = undefined;
    await render([{id: "peer", name: "Peer", helper: {state: "pending"}}]);
  } finally {
    Object.hasOwn = hasOwn;
  }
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
