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

let activePoll;
export function watchHelpers(grid, fleet, reloadFleet) {
  activePoll?.abort();
  if (fleet.mode !== "live" || !grid.querySelector(".helper-stats")) return;
  const controller = new AbortController();
  activePoll = controller;
  const {signal} = controller;
  const devices = new Map(fleet.devices.map(d => [d.id, d]));

  const cards = [...grid.querySelectorAll(".helper-stats")].map(block => ({
    block, device: devices.get(block.closest("[data-device-id]").dataset.deviceId),
  }));

  // Expire the label independently of network activity, including a hidden tab.
  function showStatus(card) {
    clearTimeout(card.expiry);
    const note = card.block.querySelector(".helper-note");
    const {state, timestamp} = card.device.helper;
    const text = notes[state] || "";
    if (note.textContent !== text) note.textContent = text;
    if (state === "live") {
      const age = Math.max(0, Date.now() - timestamp * 1000);
      card.expiry = setTimeout(() => {
        card.device.helper.state = "stale";
        note.textContent = notes.stale;
      }, Math.max(0, 30000 - age));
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
