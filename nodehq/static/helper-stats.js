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

function rows(sample) {
  return reading("CPU", sample.cpu_pct) + reading("GPU", sample.gpu_pct)
    + reading("RAM", sample.ram, true) + reading("Disk", sample.disk, true);
}

export function helperStats(sample) {
  return `<div class="helper-stats" role="group" aria-label="Device stats">
    <div class="helper-values">${rows(sample)}</div>
    <div class="helper-note" role="status">${notes[sample.state] || ""}</div>
  </div>`;
}

async function fetchSamples(signal) {
  const response = await fetch("/api/fleet/helpers", {signal});
  if (response.ok) return response.json();
}

// Grid stretch normally equalizes cards within each row. Measure those rows
// with their original metrics so only paired cards grow to fit the new panel.
function preserveLiveRows(grid, signal) {
  const plain = [...grid.querySelectorAll(".hw-live:not(:has(.helper-stats))")];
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

// Count time in flight, including body parsing. A cached sample can arrive
// as a new object on either endpoint, but it cannot gain more time.
const expires = new Map();
function rememberExpiry({id, helper}, started) {
  if (helper?.state !== "live") return;
  const previous = expires.get(id);
  const {timestamp, fresh_ms = 0} = helper;
  let until = started + fresh_ms;
  if (previous && previous.timestamp === timestamp) until = Math.min(until, previous.until);
  expires.set(id, {timestamp, until});
}

let activePoll;
export function watchHelpers(grid, fleet, reloadFleet, started = performance.now()) {
  activePoll?.abort();
  const devices = new Map((fleet.devices || []).map(d => [d.id, d]));
  for (const id of expires.keys()) if (!devices.has(id)) expires.delete(id);
  for (const device of devices.values()) rememberExpiry(device, started);
  if (!grid.querySelector(".helper-stats")) return;
  activePoll = new AbortController();
  const {signal} = activePoll;
  preserveLiveRows(grid, signal);
  if (fleet.mode !== "live") return;

  const cards = [...grid.querySelectorAll(".helper-stats")].map(block => ({
    block, device: devices.get(block.closest("[data-device-id]").dataset.deviceId),
  }));

  // Expire the label independently of network activity, including a hidden tab.
  function showStatus(card) {
    clearTimeout(card.expiry);
    const note = card.block.querySelector(".helper-note");
    const {state} = card.device.helper;
    const text = notes[state] || "";
    if (note.textContent !== text) note.textContent = text;
    if (state === "live") {
      const ms = expires.get(card.device.id).until - performance.now();
      if (ms > 0) {
        card.expiry = setTimeout(() => showStatus(card), Math.ceil(ms));
      } else {
        card.device.helper.state = "stale";
        note.textContent = notes.stale;
      }
    }
  }

  let timer;
  let request;
  signal.addEventListener("abort", () => {
    clearTimeout(timer);
    for (const card of cards) clearTimeout(card.expiry);
    request?.abort();
  }, {once: true});

  async function update() {
    try {
      if (document.hidden || !grid.getClientRects().length) return;
      request = new AbortController();
      const started = performance.now();
      const deadline = setTimeout(() => request.abort(), 9000);
      let samples;
      try {
        const cancelled = new Promise(resolve => {
          request.signal.addEventListener("abort", () => resolve(null), {once: true});
        });
        samples = await Promise.race([fetchSamples(request.signal), cancelled]);
      } catch {
        // Keep the last reading and mark it offline until a poll succeeds.
      } finally {
        clearTimeout(deadline);
      }
      if (signal.aborted) return;
      for (const card of cards) {
        const {block, device} = card;
        if (samples && !Object.hasOwn(samples, device.id)) return reloadFleet();
        device.helper = samples?.[device.id] ?? {...device.helper, state: "offline"};
        rememberExpiry(device, started);
        block.querySelector(".helper-values").innerHTML = rows(device.helper);
        showStatus(card);
      }
    } finally {
      if (!signal.aborted) timer = setTimeout(update, 5000);
    }
  }
  cards.forEach(showStatus);
  update();
}
