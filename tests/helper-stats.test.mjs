import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {setImmediate} from "node:timers/promises";
import {runInNewContext} from "node:vm";
import {helperStats, pauseHelpers, readFleetResponse, startStatsRequest, watchHelpers} from "../nodehq/static/helper-stats.js";
import {fetchStats} from "../nodehq/static/stats-request.js";
import {showDeviceQR} from "../nodehq/static/qr.js";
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
function fixture(t, {legacy = false, view = "live"} = {}) {
  globalThis.window = new EventTarget();
  globalThis.document = new EventTarget();
  document.createElement = element;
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
    if (result instanceof Response) return result;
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
      const hardware = element();
      const values = {innerHTML: helper ? helperStats(helper) : ""};
      const sparklines = {innerHTML: ""};
      cards.push({
        dataset: {deviceId: id},
        hasHelper: Boolean(helper),
        note, values, messages, sparklines, hardware,
        closest: () => ({dataset: {deviceId: id}}),
        getClientRects: () => [{}],
        querySelectorAll: () => [],
        querySelector(selector) {
          if (selector === ".hardware-health") return hardware;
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
function dashboard(t, hash = "") {
  const {cards, responses, timers, grid, paint} = fixture(t);
  const elements = new Map([["fleet-grid", grid]]);
  document.querySelector = selector => selector === ".qr-sheet[open]" ? null : {};
  grid.contains = () => false;
  document.querySelectorAll = () => [];
  document.getElementById = id => {
    if (["wol-device-btn", "other-nodes-toggle"].includes(id)) return elements.get(id) ?? null;
    if (!elements.has(id)) elements.set(id, {
      parentElement: {}, replaceChildren() {}, setAttribute() {}, classList: {add() {}, remove() {}},
      querySelectorAll: () => [], contains: () => false, focus() { document.activeElement = this; },
      showModal() { this.open = true; },
      close() { this.open = false; },
    });
    return elements.get(id);
  };
  const source = readFileSync(new URL("../nodehq/static/app.js", import.meta.url), "utf8")
    .replace(/^import .*$/gm, "").replace(/\ninit\(\);\s*$/, "");
  const requests = [];
  const location = {hash};
  const controls = runInNewContext(source + `
    state.demo = false;
    fetchLocalAI = () => {};
    ({fetchFleet, switchTab, state, openDeviceMenu, openDeviceQR, cmdState, fleetDevices});`, {
    createPoll: () => ({refresh() {}, invalidate() {}}), initJobControls: () => ({refresh() {}}),
    watchHost() {}, showUpdates() {}, showUpdateBadges() {}, freshLatencyMs: () => null, nextLatencyExpiryMs: () => null,
    stampLatencyAge() {}, syncDeviceClock() {}, deviceTimesHTML: () => "",
    document, window, helperStats, pauseHelpers, readFleetResponse, startStatsRequest, setTimeout, clearTimeout, AbortController,
    showDeviceQR, matchMedia: () => ({matches: false}),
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
  return {...controls, requests, grid, timers, elements, cards, responses, retry, location};
}

for (const change of ["replacement", "removal"]) {
  test("a late inventory cannot reverse a confirmed " + change, async function pairingRace(t) {
    const {fetchFleet, requests, cards, timers, responses} = dashboard(t);
    const old = live(13, 100, "app:1");
    const current = live(82, 80, "app:2");
    const paired = change === "replacement";
    const initial = fetchFleet();
    responses.push({peer: old});
    requests.shift().resolve(Response.json({mode: "live", devices: [{id: "peer", helper: old}]}));
    await initial;
    await setImmediate();
    const refresh = fetchFleet();
    const timer = [...timers].find(item => item.ms === 5000);
    timers.delete(timer);
    responses.push(paired ? {peer: current} : {});
    const poll = timer.fn();
    await setImmediate();
    assert.doesNotMatch(cards[0].values.innerHTML, /13%/);
    if (paired) assert.match(cards[0].values.innerHTML, /82%/);
    const fleet = helper => Response.json({mode: "live", devices: [{id: "peer", helper}]});
    requests.shift().resolve(fleet(paired ? undefined : old));
    await setImmediate();
    assert.equal(requests.length, 1, "reconcile the contradictory snapshot exactly once");
    if (paired) {
      assert.match(cards[0].values.innerHTML, /82%/);
      responses.push({peer: live(87, 81, current.series)});
    }
    requests.shift().resolve(fleet(paired ? current : undefined));
    await Promise.all([refresh, poll]);
    await setImmediate();
    if (paired) {
      assert.match(cards[0].values.innerHTML, /87%/);
      assert.equal([...timers].filter(item => item.ms === 5000).length, 1);
    } else {
      assert.equal(cards.length, 0);
      assert.equal(timers.size, 0);
    }
  });
}

test("a poll can discover the first pairing on a plain card", async function firstPairing(t) {
  const {fetchFleet, requests, cards, responses, timers} = dashboard(t);
  const host = {id: "host", helper: live(17, 100, "app:1")};
  const peer = {id: "peer", helper: live(82, 101, "app:2")};
  const fleet = device => Response.json({mode: "live", devices: [host, device]});
  const initial = fetchFleet();
  responses.push({host: host.helper});
  requests.shift().resolve(fleet({id: "peer"}));
  await initial;
  await setImmediate();
  assert.equal(cards.length, 1);
  const refresh = fetchFleet();
  const timer = [...timers].find(item => item.ms === 5000);
  timers.delete(timer);
  responses.push({host: host.helper, peer: peer.helper});
  const poll = timer.fn();
  await setImmediate();
  requests.shift().resolve(fleet({id: "peer"}));
  await setImmediate();
  assert.equal(requests.length, 1);
  responses.push({host: host.helper, peer: peer.helper});
  requests.shift().resolve(fleet(peer));
  await Promise.all([refresh, poll]);
  await setImmediate();
  assert.match(cards[1].values.innerHTML, /82%/);
  assert.equal(requests.length, 0);
});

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

test("a config outage retains a missing LAN card until confirmed removal", async function pendingLan(t) {
  const {fetchFleet, requests, grid, cards, responses, retry, timers} = dashboard(t);
  const box = {id: "box", name: "LAN box", helper: live(45, 100), wol_eligible: true};
  async function respond(request, devices, helpers_pending) {
    requests.shift().resolve(Response.json({mode: "live", tailnet: "local-tailnet", devices, helpers_pending}));
    await request;
    await setImmediate();
  }
  responses.push({box: live(69, 101)});
  await respond(fetchFleet(), [box], false);
  await respond(fetchFleet(), [], true);
  for (const delay of [5000, 10000]) {
    assert.match(grid.innerHTML, /LAN box/);
    assert.match(grid.innerHTML, /data-retained="true"/);
    assert.doesNotMatch(grid.innerHTML, /<button/);
    assert.equal(cards[0].note.textContent, "Helper offline");
    assert.match(cards[0].values.innerHTML, /69%/);
    await respond(retry(delay), [], delay === 5000);
  }
  assert.doesNotMatch(grid.innerHTML, /LAN box/);
  assert.equal(timers.size, 0);
});

for (const change of ["removed", "replaced"]) {
  test("a poll clears a " + change + " retained helper", async function retainedChange(t) {
    const {fetchFleet, requests, cards, responses, timers} = dashboard(t);
    const active = {id: "box", helper: live(19, 100, "app:1")};
    const peer = {id: "peer", helper: live(71, 101, "app:2")};
    const initial = fetchFleet();
    responses.push({box: active.helper, peer: peer.helper});
    requests.shift().resolve(Response.json({mode: "live", devices: [active, peer]}));
    await initial;
    await setImmediate();
    const outage = fetchFleet();
    const fallback = retained_helpers => Response.json({mode: "live", tailnet: "unavailable",
      devices: [active], discovery_pending: true, retained_helpers});
    const updated = change === "removed" ? {} : {peer: live(98, 102, "app:3")};
    responses.push({box: live(27, 102, "app:1"), ...updated});
    requests.shift().resolve(fallback({peer: peer.helper}));
    await outage;
    await setImmediate();
    assert.match(cards[0].values.innerHTML, /27%/);
    assert.doesNotMatch(cards[1].values.innerHTML, /71%|98%/);
    assert.equal(cards[1].note.textContent, "Helper offline");
    assert.equal(requests.length, 1);
    assert.ok(![...timers].some(timer => timer.ms === 5000));
    if (change === "removed") {
      // A config timeout must not retain an already unpaired device.
      requests.shift().resolve(Response.json({mode: "live", devices: [{id: "box"}], helpers_pending: true}));
    } else {
      responses.push({box: active.helper, ...updated});
      requests.shift().resolve(fallback(updated));
    }
    await setImmediate();
    assert.equal(cards.length, change === "removed" ? 1 : 2);
    assert.equal(requests.length, 0);
    if (change === "replaced") {
      assert.doesNotMatch(cards[1].values.innerHTML, /71%/);
      assert.equal(cards[1].note.textContent, "Helper offline");
    }
  });
}

test("Options focus falls back to the retained device", async function retainedFocus(t) {
  const {fetchFleet, requests, grid} = dashboard(t);
  let card, options;
  const query = grid.querySelectorAll.bind(grid);
  grid.contains = element => element === options || element === card;
  grid.querySelectorAll = selector => selector === "[data-device-id]" ? [card] : query(selector);
  Object.defineProperty(grid, "innerHTML", {set(html) {
    document.activeElement = null;
    card = {
      dataset: {deviceId: "peer"}, addEventListener() {},
      querySelector: selector => selector === "[data-menu-device]" ? options : null,
      focus() { document.activeElement = this; },
    };
    options = html.includes("data-menu-device") ? {
      dataset: {menuDevice: "peer"}, closest: () => card,
      matches: selector => selector === "[data-menu-device]",
      focus() { document.activeElement = this; },
    } : null;
  }});
  const helper = live(12, 1);
  const initial = fetchFleet();
  requests.shift().resolve(Response.json({mode: "live", devices: [{id: "peer", helper}]}));
  await initial;
  options.focus();
  const outage = fetchFleet();
  requests.shift().resolve(Response.json({mode: "live", tailnet: "unavailable", devices: [],
    discovery_pending: true, retained_helpers: {peer: helper}}));
  await outage;
  assert.equal(options, null);
  assert.equal(document.activeElement, card);
  assert.equal(card.tabIndex, -1);
});

test("recovery respects navigation until the next device link", async function leaveConnections(t) {
  const {fetchFleet, requests, switchTab, state, retry, location} = dashboard(t, "#device=peer");
  const services = {};
  const card = {dataset: {deviceId: "peer"}, closest: () => null, classList: {add() {}},
    hasAttribute: () => true, scrollIntoView() {}, focus() { document.activeElement = this; }};
  document.querySelectorAll = selector => selector === "[data-device-id]" ? [card] : [];
  const initial = fetchFleet();
  requests.shift().resolve(Response.json({mode: "live", tailnet: "unavailable", devices: [], discovery_pending: true}));
  await initial;
  switchTab("services");
  document.activeElement = services;
  const recovery = retry(5000);
  const restored = {mode: "live", devices: [{id: "peer", hostname: "box"}]};
  requests.shift().resolve(Response.json(restored));
  await recovery;
  assert.equal(state.activeTab, "services");
  assert.equal(document.activeElement, services);
  assert.equal(requests.length, 0);
  location.hash = "#device=box";
  window.dispatchEvent(new Event("hashchange"));
  assert.equal(state.activeTab, "connections");
  assert.equal(document.activeElement, card);
  requests.shift().resolve(Response.json(restored));
  await setImmediate();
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
  requests.shift().resolve(Response.json({mode: "live", devices: [], helpers_pending: true}));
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
  requests.shift().resolve(Response.json({mode: "demo", devices: [], helpers_pending: true}));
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
  const pending = {helpers_pending: true, helpers_pending: true};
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

for (const failure of ["timeout", "network", "http", "invalid"]) {
  test("ordinary refresh preserves the last poll and recovers after " + failure, async function ordinaryRefresh(t) {
    const {fetchFleet, requests, grid, cards, responses, timers, retry} = dashboard(t);
    const fleet = () => Response.json({mode: "live", devices: [
      {id: "peer", name: "Build station", helper: live(31, 1)}, {id: "host", name: "Host"},
    ]});
    const initial = fetchFleet();
    responses.push({peer: live(41, 2)});
    requests.shift().resolve(fleet());
    await initial;
    await setImmediate();
    const refresh = fetchFleet();
    const request = requests.shift();
    const poll = [...timers].find(item => item.ms === 5000);
    timers.delete(poll);
    responses.push({peer: live(61, 3)});
    await poll.fn();
    if (failure === "timeout") [...timers].find(item => item.ms === 12000).fn();
    if (failure === "network") request.reject(new TypeError());
    if (failure === "http") request.resolve(Response.json({}, {status: 503}));
    if (failure === "invalid") request.resolve(Response.json({mode: "live"}));
    await refresh;
    assert.match(grid.innerHTML, /Host/);
    assert.match(cards[0].values.innerHTML, /61%/);
    assert.equal(cards[0].note.textContent, "Helper offline");
    const recovery = retry(5000);
    responses.push({peer: live(82, 4)});
    requests.shift().resolve(fleet());
    await recovery;
    await setImmediate();
    assert.match(cards[0].values.innerHTML, /82%/);
    assert.equal(cards[0].note.textContent, "");
    assert.equal([...timers].filter(item => item.ms === 5000).length, 1);
  });
}

for (const status of [401, 403, 503]) {
  test("authorization failure clears the fleet and cancels recovery " + status, async function deniedRefresh(t) {
    const {fetchFleet, requests, grid, timers, cards} = dashboard(t);
    const initial = fetchFleet();
    requests.shift().resolve(Response.json({mode: "live", devices: [{id: "peer", helper: live(15, 1)}]}));
    await initial;
    const refresh = fetchFleet();
    requests.shift().resolve(Response.json(status === 503 ? {detail: "No authentication credentials configured"} : {}, {status}));
    await refresh;
    assert.doesNotMatch(grid.innerHTML, /data-device-id/);
    assert.equal(cards.length, 0);
    assert.equal(timers.size, 0);
  });
}

test("a denied poll cancels a pending inventory and clears its menu", async function deniedPoll(t) {
  const {fetchFleet, requests, timers, cards, responses, cmdState, openDeviceMenu} = dashboard(t);
  const fleet = {mode: "live", devices: [{id: "peer", name: "Build", helper: live(15, 1)}]};
  responses.push({peer: live(21, 2)});
  const initial = fetchFleet();
  requests.shift().resolve(Response.json(fleet));
  await initial;
  await setImmediate();
  openDeviceMenu("peer");
  const pending = fetchFleet();
  const inventory = requests.shift();
  const poll = [...timers].find(item => item.ms === 5000);
  timers.delete(poll);
  responses.push(Response.json({}, {status: 403}));
  await poll.fn();
  inventory.resolve(Response.json(fleet));
  await pending;
  assert.equal(cards.length, 0);
  assert.equal(document.getElementById("cmd-modal").open, false);
  assert.equal(timers.size, 0);
});

test("a LAN fallback has one card with current actions and the original helper", async function linkedLan(t) {
  const {fetchFleet, requests, grid, cards, retry, responses} = dashboard(t);
  const peer = {id: "peer", lan_id: "box", name: "Build", status_label: "Direct",
    ip: "192.0.2.1", helper: live(51, 1, "app:1")};
  const lan = {id: "box", name: "Build LAN", lan_device: true, status: "not_joined",
    status_label: "Not joined", wol_eligible: true};
  async function show(request, data) {
    requests.shift().resolve(Response.json({mode: "live", ...data}));
    await request;
    await setImmediate();
    assert.equal(grid.innerHTML.match(/data-device-id=/g)?.length, 1);
  }
  responses.push({peer: peer.helper});
  await show(fetchFleet(), {devices: [peer]});
  const fallback = {tailnet: "unavailable", discovery_pending: true, devices: [lan],
    retained_helpers: {peer: {...peer.helper, state: "offline"}}};
  for (const delay of [0, 5000]) {
    await show(delay ? retry(delay) : fetchFleet(), fallback);
    assert.match(grid.innerHTML, /data-wol="box"/);
    assert.doesNotMatch(grid.innerHTML, /Direct|Copy SSH/);
    assert.match(cards[0].values.innerHTML, /51%/);
    assert.equal(cards[0].note.textContent, "Helper offline");
  }
  const rotated = {state: "offline", series: "app:2"};
  await show(retry(10000), {...fallback, retained_helpers: {peer: rotated}});
  assert.doesNotMatch(cards[0].values.innerHTML, /51%/);
  responses.push({peer: live(81, 2, "app:2")});
  await show(retry(20000), {devices: [{...peer, helper: rotated}]});
  assert.match(cards[0].values.innerHTML, /81%/);
});

test("open Options follow the inventory and close on retention", async function currentMenu(t) {
  const {fetchFleet, requests, cmdState, openDeviceMenu, elements} = dashboard(t);
  const peer = {id: "peer", name: "Build", status_label: "Direct", ip: "192.0.2.1",
    wol_eligible: true, helper: live(51, 1)};
  async function show(fleet) {
    const request = fetchFleet();
    requests.shift().resolve(Response.json({mode: "live", ...fleet}));
    await request;
  }
  await show({devices: [peer]});
  openDeviceMenu("peer");
  const header = elements.get("cmd-device-sub");
  const list = elements.get("cmd-list");
  assert.match(header.innerHTML, /Direct/);
  assert.match(list.innerHTML, /Copy SSH/);
  await show({devices: [{...peer, status_label: "Offline", ip: "", wol_eligible: false}]});
  assert.match(header.innerHTML, /Offline/);
  assert.doesNotMatch(list.innerHTML, /Wake|Copy SSH/);
  await show({devices: [], tailnet: "unavailable", retained_helpers: {peer: peer.helper}});
  assert.equal(document.getElementById("cmd-modal").open, false);
  assert.equal(cmdState.filtered.length, 0);
});

// Model focusability in a collapsed group and replacement of the actual DOM nodes.
function focusGrid(grid, elements) {
  let card;
  const query = grid.querySelectorAll.bind(grid);
  grid.contains = el => !!card && (el === card || el === card.qr);
  grid.querySelectorAll = selector => selector === "[data-device-id]" ? [card] : query(selector);
  Object.defineProperty(grid, "innerHTML", {set(html) {
    if (grid.contains(document.activeElement)) document.activeElement = null;
    const group = html.includes('class="other-grid"') ?
      {hidden: html.includes('class="other-grid" hidden'), closest: () => null} : null;
    if (group) elements.set("other-nodes-toggle", {addEventListener() {}, setAttribute() {}});
    function focus() { if (!group?.hidden) document.activeElement = this; }
    card = {
      dataset: {deviceId: "peer"}, addEventListener() {}, focus, matches: () => false,
      closest: selector => selector === ".other-grid" ? group : card,
      querySelector: selector => selector === ".hw-qr" ? card.qr : null,
      classList: {contains: () => false},
    };
    if (html.includes("hw-qr")) card.qr = {
      dataset: {}, closest: selector => selector === ".hw-qr" ? card.qr : card,
      focus, matches: selector => selector === ".hw-qr",
    };
  }});
  return () => card;
}

test("Primary Linux stays visible through uncertain config and regrouping", async function visibleTier(t) {
  const {fetchFleet, requests, grid, elements, retry, fleetDevices} = dashboard(t);
  const card = focusGrid(grid, elements);
  async function show(request, tier, helpers_pending = false) {
    requests.shift().resolve(Response.json({mode: "live", helpers_pending, devices: [{id: "peer", os: "Linux", tier}]}));
    await request;
  }
  await show(fetchFleet(), "primary");
  card().qr.focus();
  await show(fetchFleet(), "other", true);
  assert.equal(document.activeElement, card().qr);
  assert.equal(fleetDevices()[0].tier, "primary");
  await show(retry(5000), "other");
  assert.equal(document.activeElement, card().qr);
  assert.equal(fleetDevices()[0].tier, "other");
});

for (const retained of [false, true]) {
  test("closing QR after redraw focuses the current " + (retained ? "card" : "button"), async function qrReturn(t) {
    const {fetchFleet, requests, grid, elements, openDeviceQR} = dashboard(t);
    const card = focusGrid(grid, elements);
    const peer = {id: "peer", name: "Build", helper: live(31, 1)};
    const initial = fetchFleet();
    requests.shift().resolve(Response.json({mode: "live", devices: [peer]}));
    await initial;
    globalThis.location = {origin: "https://example.test"};
    t.after(() => { delete globalThis.location; });
    const dialog = Object.assign(new EventTarget(), {
      setAttribute() {}, remove() {}, showModal() { document.activeElement = this; },
      querySelector: () => ({setAttribute() {}, append() {}, addEventListener() {}}),
    });
    document.createElement = tag => tag === "dialog" ? dialog : {};
    document.body = {append() {}};
    const old = card().qr;
    old.focus();
    openDeviceQR({target: old, stopPropagation() {}});
    const refresh = fetchFleet();
    requests.shift().resolve(Response.json({mode: "live", devices: retained ? [] : [peer],
      retained_helpers: retained ? {peer: peer.helper} : undefined}));
    await refresh;
    assert.equal(document.activeElement, dialog);
    assert.notEqual(card().qr, old);
    document.activeElement = document.body;
    dialog.dispatchEvent(new Event("close"));
    assert.equal(document.activeElement, retained ? card() : card().qr);
  });
}

test("refresh keeps the selected Options action when Wake appears", async function menuSelection(t) {
  const {fetchFleet, requests, cmdState, openDeviceMenu} = dashboard(t);
  const peer = {id: "peer", name: "Build", status_label: "Direct", ip: "192.0.2.1",
    wol_eligible: false, helper: live(51, 1)};
  async function show(fleet) {
    const request = fetchFleet();
    requests.shift().resolve(Response.json({mode: "live", ...fleet}));
    await request;
  }
  await show({devices: [peer]});
  openDeviceMenu("peer");
  assert.equal(cmdState.selectedIdx, 0);
  assert.equal(cmdState.filtered[0].title, "View on Tailnet Constellation");
  await show({devices: [{...peer, wol_eligible: true}]});
  assert.equal(document.getElementById("cmd-modal").open, true);
  assert.match(cmdState.filtered[0].title, /Wake/);
  assert.equal(cmdState.filtered[cmdState.selectedIdx].title, "View on Tailnet Constellation");
  await show({devices: [{...peer, wol_eligible: true, name: "Build"}]});
  const chosen = cmdState.filtered[cmdState.selectedIdx];
  assert.ok(!chosen || !/Wake/.test(chosen.title));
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
  [...timers].find(timer => timer.ms === 3000).fn();
  await assert.rejects(stalled, {name: "AbortError"});
  assert.ok(signal.aborted);
  await assert.rejects(requestHardware(async () => ({ok: false}), startStatsRequest()));
  const start = startStatsRequest();
  start.wall -= 80000;
  await assert.rejects(requestHardware(async () => ({ok: true, json: () => healthy(1)}), start));
});
