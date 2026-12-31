import { refreshHelperBadge } from "./updates-panel.js";
import { showHistory } from "./history-charts.js";
import { fetchStats } from "./stats-request.js";
import { renderSparklines } from "./card-sparklines.js";
import { remainingMs, startStatsRequest } from "./stats-request.js";
import { showHealth } from "./hardware-health.js";

// Live cards update in place so a poll never replaces focused actions or open menus.
const notes = {pending: "Checking helper…", stale: "Stale", offline: "Helper offline", simulated: "Simulated"};

function reading(label, value, capacity = false) {
  const kind = capacity ? "capacity" : "percent";
  if (value == null) {
    return `<div class="${kind}"><span>${label}</span><strong>—<span class="sr-only"> unavailable</span></strong></div>`;
  }
  const percent = capacity ? 100 * value.used / value.total : value;
  let text = Math.round(percent) + "%";
  if (capacity) {
    const unit = value.total >= 1024 ** 4 ? 4 : value.total >= 1024 ** 3 ? 3 : 2;
    const size = bytes => Number((bytes / 1024 ** unit).toFixed(unit === 4 ? 2 : 1));
    text = `${size(value.used)} / ${size(value.total)} ${["MiB", "GiB", "TiB"][unit - 2]}`;
  }
  return `<div class="${kind}">
    <span aria-hidden="true">${label}</span><strong aria-hidden="true">${text}</strong>
    <meter min="0" max="100" value="${percent}" aria-label="${label} usage" aria-valuetext="${text.replace(" / ", " of ")} used"></meter>
  </div>`;
}

function rows(sample = {}) {
  return reading("CPU", sample.cpu_pct) + reading("GPU", sample.gpu_pct)
    + reading("RAM", sample.ram, true) + reading("Disk", sample.disk, true);
}

export function helperStats(sample) {
  return `<div class="helper-stats" role="group" aria-label="Device stats">
    <div class="helper-values">${rows(sample)}</div>
    <div class="hardware-health"></div>
    <div class="helper-note" aria-hidden="true">${notes[sample.state] || ""}</div>
    <span class="sr-only" role="status" aria-atomic="true">${notes[sample.state] || ""}</span>
  </div>`;
}

// Inventory and sample polling share the same access boundary. A 401 or
// 403 is conclusive even if the error body never arrives.
export async function readFleetResponse(response, signal, onDenied) {
  if (response.ok) return response.json();
  const missingAccess = response.status === 503 &&
    (await response.json().catch(() => null))?.detail === "No authentication credentials configured";
  if (!signal.aborted && (missingAccess || response.status === 401 || response.status === 403)) {
    onDenied?.(response.status);
  }
}

// Host counters don't depend on a paired peer or a configured Local AI service.
const HOST_FRESH_MS = 30000;
function watchHost(hostCard, signal, showHostStatus) {
  const {element: card, device} = hostCard;
  let timer;
  signal.addEventListener("abort", () => clearTimeout(timer), {once: true});
  async function poll() {
    if (!document.hidden && card.getClientRects().length) {
      const started = startStatsRequest();
      let point;
      try {
        point = (await fetchStats("/api/telemetry/host", signal)).data;
      } catch { /* Clear unavailable readings below. */ }
      if (signal.aborted) return;
      if (point) {
        renderSparklines(card, device, false, point);
        if (device.sparklines?.ts?.length) {
          rememberHost(device, started, HOST_FRESH_MS);
        } else {
          const previous = hostObservations.get(device.id);
          if (previous) previous.mono = 0;
        }
        showHostStatus(hostCard);
      } else {
        const previous = hostObservations.get(device.id);
        if (previous) previous.mono = 0;
        clearTimeout(hostCard.expiry);
        renderSparklines(card, device, false, null);
      }
      for (const row of card.querySelectorAll("[data-counter]")) {
        const key = row.dataset.counter;
        const value = point?.[key + "_percent"];
        const text = key === "disk" ? Math.round(100 - value) + "% free" : Math.round(value) + "%";
        row.querySelector("strong").textContent = Number.isFinite(value) ? text : "—";
        const bar = row.querySelector("i");
        if (bar) bar.style.width = (value ?? 0) + "%";
      }
    }
    if (!signal.aborted) timer = setTimeout(poll, 10000);
  }
  poll();
}

// Polling restarts on every grid render. The open sheet belongs to the device.
let activeHistory;
function bindHistory(grid, devices, mode, signal) {
  for (const card of grid.querySelectorAll(".hw-live[data-device-id]")) {
    const device = devices.get(card.dataset.deviceId);
    if (!device) continue;
    const button = card.querySelector("[data-history]");
    button?.addEventListener("click", () => {
      const controller = new AbortController();
      activeHistory = {device, mode, controller};
      showHistory(device, mode === "demo", controller.signal);
      document.getElementById("history-sheet").addEventListener("close", () => {
        if (activeHistory?.controller !== controller) return;
        activeHistory = undefined;
        // A retry can replace the button the native dialog would focus.
        if (signal.aborted && !controller.signal.aborted) {
          const currentCard = [...grid.querySelectorAll(".hw-live[data-device-id]")]
            .find(item => item.dataset.deviceId === device.id);
          currentCard?.querySelector("[data-history]")?.focus();
        }
      }, {once: true});
    }, {signal});
  }
}
// Grid stretch normally equalizes cards within each row. Measure those rows
// with their original metrics so only paired cards grow to fit the new panel.
function preserveLiveRows(grid, signal) {
  const plain = [...grid.querySelectorAll(".hw-live")].filter(card => !card.querySelector(".helper-stats"));
  if (!plain.length) return;
  function measure() {
    grid.classList.add("measure-live");
    for (const card of plain) card.style.removeProperty("height");
    const heights = plain.map(card => card.getBoundingClientRect().height);
    grid.classList.remove("measure-live");
    plain.forEach((card, i) => {
      if (heights[i]) card.style.height = heights[i] + "px";
    });
  }
  // Observe intrinsic content, not the heights we set. This also handles
  // images loading, wrapping buttons and expanding Other Tailnet Nodes.
  const resize = new ResizeObserver(measure);
  for (const child of grid.querySelectorAll(".hw-live > :not(.hw-metrics)")) resize.observe(child);
  signal.addEventListener("abort", () => resize.disconnect(), {once: true});
  measure();
}

export { startStatsRequest };

// Both endpoints carry the same cached observations. Compare timestamps only
// within one pairing, and count time in transit against both local clocks.
const observations = new Map();
function remember(device, started) {
  const {id, helper} = device;
  if (observations.get(id)?.identity !== device.history_identity) observations.delete(id);
  const previous = observations.get(id);
  if (!helper || helper.state === "simulated") {
    observations.delete(id);
    return;
  }
  if (previous?.helper === helper) return; // Local redraw.
  const sameSeries = previous && previous.helper.series === helper.series;
  // The server assigns generations when it observes a replacement. Neither
  // the browser's request order nor the two devices' clocks can order them.
  const [epoch, generation = 0] = (helper.series || "").split(":");
  const retired = previous?.retired ?? new Set();
  if (retired.has(epoch) || (previous?.epoch === epoch && Number(generation) < previous.generation)) {
    device.helper = previous.helper;
    return;
  }
  if (previous?.epoch && previous.epoch !== epoch) retired.add(previous.epoch);
  const repeat = sameSeries && previous.helper.timestamp === helper.timestamp;
  // A pending response may have been captured before the first successful poll.
  const newer = sameSeries && helper.timestamp > (previous.helper.timestamp ?? 0);
  const older = sameSeries && (helper.timestamp ?? 0) < previous.helper.timestamp;
  if (older || (sameSeries && !newer && previous.order > started.order)) {
    device.helper = previous.helper;
    if (!repeat) return;
  }
  const ms = helper.state === "live" ? helper.fresh_ms ?? 0 : Infinity;
  observations.set(id, {
    identity: device.history_identity, helper: device.helper, epoch, generation: Number(generation), retired,
    order: sameSeries ? Math.max(started.order, previous.order) : started.order,
    mono: Math.min(started.mono + ms, repeat ? previous.mono : Infinity),
    wall: Math.min(started.wall + ms, repeat ? previous.wall : Infinity),
  });
}

const hostObservations = new Map();
function rememberHost(device, started, freshMs = device.sparklines_fresh_ms) {
  const {id, sparklines} = device;
  if (hostObservations.get(id)?.identity !== device.history_identity) hostObservations.delete(id);
  const previous = hostObservations.get(id);
  if (!device.is_self || device.helper || device.history_available === false) {
    hostObservations.delete(id);
    return;
  }
  if (!sparklines?.ts?.length) return;
  const ts = sparklines.ts.at(-1);
  if (previous?.sparklines === sparklines && previous.ts === ts) return; // Local redraw.
  const repeat = previous && previous.ts === ts;
  const older = previous && ts < previous.ts;
  if (older) {
    device.sparklines = previous.sparklines;
    return;
  }
  const ms = Number.isFinite(freshMs) ? freshMs : 0;
  hostObservations.set(id, {
    identity: device.history_identity, sparklines: device.sparklines, ts,
    order: Math.max(started.order, previous?.order ?? 0),
    mono: Math.min(started.mono + ms, repeat ? previous.mono : Infinity),
    wall: Math.min(started.wall + ms, repeat ? previous.wall : Infinity),
  });
}

let activePoll;
export function pauseHelpers(fleet) {
  fleet.helpers_pending = true;
  for (const device of fleet.devices) {
    if (device.helper) device.helper.state = "offline";
  }
  activePoll?.abort();
}

export function watchHelpers(grid, fleet, reloadFleet, started = startStatsRequest(), onDenied, { pollHost = true } = {}) {
  activePoll?.abort();
  const devices = new Map((fleet.devices || []).map(d => [d.id, d]));
  if (activeHistory) {
    const {device, mode, controller} = activeHistory;
    const current = devices.get(device.id);
    if (grid.dataset.view !== "live" || mode !== fleet.mode || !current || current.history_available === false ||
        current.history_identity !== device.history_identity || current.is_self !== device.is_self ||
        (!current.is_self && (!current.helper || current.helper.series !== device.helper?.series))) {
      controller.abort();
    }
  }
  const retryAttachment = fleet.mode === "live" && fleet.helpers_unavailable;
  const restored = new Set();
  if (!retryAttachment) {
    for (const id of observations.keys()) if (!devices.has(id)) observations.delete(id);
    for (const id of hostObservations.keys()) if (!devices.has(id)) hostObservations.delete(id);
    for (const device of devices.values()) {
      const incoming = device.helper;
      remember(device, started);
      if (fleet.mode === "live") refreshHelperBadge(device, started, incoming);
      if (device.helper && (fleet.helpers_pending || device.retained)) device.helper.state = "offline";
      if (device.helper !== incoming) {
        restored.add(device.id);
        if (device.helper?.series !== incoming?.series) delete device.sparklines;
      }
      if (fleet.mode === "live" && device.is_self && !device.helper) {
        rememberHost(device, started);
      } else {
        hostObservations.delete(device.id);
      }
    }
  }
  if (grid.dataset.view === "compact") return;
  activePoll = new AbortController();
  const {signal} = activePoll;
  bindHistory(grid, devices, fleet.mode, signal);
  const demo = fleet.mode === "demo";
  const cards = [];
  const hostCards = [];
  for (const card of grid.querySelectorAll(".hw-card")) {
    const device = devices.get(card.dataset?.deviceId ?? card.closest("[data-device-id]")?.dataset.deviceId);
    if (!device) continue;
    if (device.helper && !demo) {
      const block = card.querySelector(".helper-stats");
      if (block && restored.has(device.id)) block.querySelector(".helper-values").innerHTML = rows(device.helper);
      cards.push({element: card, block, device});
    } else if (pollHost && !demo && device.is_self && !device.helper) {
      hostCards.push({element: card, device});
    } else {
      if (demo && device.helper) {
        const panel = card.querySelector(".hardware-health");
        if (panel) showHealth(panel, device.helper);
      }
      renderSparklines(card, device, demo);
    }
  }
  function showHostStatus(hostCard) {
    clearTimeout(hostCard.expiry);
    const {element, device} = hostCard;
    if (device.sparklines?.ts?.length) {
      const deadline = hostObservations.get(device.id);
      const ms = deadline ? Math.min(deadline.mono - performance.now(), deadline.wall - Date.now()) : 0;
      if (ms > 0) {
        hostCard.expiry = setTimeout(() => showHostStatus(hostCard), Math.ceil(ms));
      } else {
        if (deadline) deadline.mono = 0; // A clock correction cannot revive this sample.
        delete device.sparklines;
      }
    }
    renderSparklines(element, device, false);
  }
  if (hostCards.length) {
    const refreshHostStatus = () => hostCards.forEach(showHostStatus);
    signal.addEventListener("abort", () => {
      for (const hostCard of hostCards) clearTimeout(hostCard.expiry);
    }, {once: true});
    document.addEventListener("visibilitychange", refreshHostStatus, {signal});
    window.addEventListener("pageshow", refreshHostStatus, {signal});
    refreshHostStatus();
    for (const hostCard of hostCards) watchHost(hostCard, signal, showHostStatus);
  }
  // The dashboard owns the single capped retry timer for incomplete fleets.
  if (retryAttachment) return;
  if (grid.dataset.view === "live" && grid.querySelector(".helper-stats")) preserveLiveRows(grid, signal);
  if (fleet.mode !== "live" || !cards.length) return;

  // Expire the label independently of network activity, including a hidden tab.
  function showStatus(card) {
    clearTimeout(card.expiry);
    const {block, device} = card;
    if (device.helper?.state === "live") {
      const deadline = observations.get(device.id);
      const ms = remainingMs(deadline);
      if (ms > 0) {
        card.expiry = setTimeout(() => showStatus(card), Math.ceil(ms));
      } else {
        deadline.mono = 0; // A clock correction cannot revive this sample.
        device.helper.state = "stale";
      }
    }
    const state = device.helper?.state ?? "offline";
    if (state !== "live") renderSparklines(card.element, device, false);
    if (block) showHealth(block.querySelector(".hardware-health"), device.helper ?? {});
    if (state === card.state) return;
    card.state = state;
    if (!block) return;
    block.querySelector(".helper-note").textContent = notes[state] || "";
    const message = state === "live" ? "Helper live" : notes[state];
    const status = block.querySelector('[role="status"]');
    status.textContent = `${device.name || device.hostname || device.id}. ${message}`;
  }

  let timer;
  let request;
  signal.addEventListener("abort", () => {
    clearTimeout(timer);
    for (const card of cards) {
      clearTimeout(card.expiry);
      if (fleet.helpers_pending) showStatus(card);
    }
    request?.abort();
  }, {once: true});

  async function update() {
    const changes = new Map();
    try {
      if (document.hidden || !grid.getClientRects().length) return;
      request = new AbortController();
      const started = startStatsRequest();
      const deadline = setTimeout(() => request.abort(), 9000);
      let samples;
      try {
        const cancelled = new Promise(resolve => {
          request.signal.addEventListener("abort", () => resolve(null), {once: true});
        });
        const pollSignal = request.signal;
        const response = fetch("/api/fleet/helpers", {signal: pollSignal})
          .then(res => readFleetResponse(res, pollSignal, onDenied));
        samples = await Promise.race([response, cancelled]);
      } catch {
        // Keep the last reading and mark it offline until a poll succeeds.
      } finally {
        clearTimeout(deadline);
      }
      if (signal.aborted) return;
      for (const card of cards) {
        const {block, device} = card;
        const previous = device.helper.series;
        if (samples && !Object.prototype.hasOwnProperty.call(samples, device.id)) {
          observations.delete(device.id);
          delete device.helper;
          changes.set(device.id, null);
        } else {
          const sample = samples?.[device.id];
          // A retained card can lose its pairing, but cannot show new metrics
          // until inventory confirms the device again.
          if (device.retained && (!sample || sample.series === previous)) continue;
          device.helper = device.retained ? {state: "offline", series: sample.series}
            : sample ?? {...device.helper, state: "offline"};
          refreshHelperBadge(device, started, device.helper);
          remember(device, started);
          if (device.helper.series !== previous) changes.set(device.id, device.helper.series);
        }
        if (block) block.querySelector(".helper-values").innerHTML = rows(device.helper);
        showStatus(card);
        if (device.helper?.state === "live") renderSparklines(card.element, device, false, device.helper);
      }
      // A previously unpaired device has no metric block to update in place.
      for (const [id, sample] of Object.entries(samples || {})) {
        if (devices.has(id) && !devices.get(id).helper) changes.set(id, sample.series);
      }
      if (changes.size && reloadFleet) await reloadFleet(changes);
    } finally {
      if (!signal.aborted && !(changes.size && reloadFleet)) timer = setTimeout(update, 5000);
    }
  }
  const refreshStatus = () => cards.forEach(showStatus);
  document.addEventListener("visibilitychange", refreshStatus, {signal});
  window.addEventListener("pageshow", refreshStatus, {signal});
  refreshStatus();
  for (const card of cards) {
    if (card.device.helper.state === "live") {
      renderSparklines(card.element, card.device, false);
      if (restored.has(card.device.id)) renderSparklines(card.element, card.device, false, card.device.helper);
    }
  }
  if (!fleet.helpers_pending && cards.some(({device}) => !device.retained)) update();
}
