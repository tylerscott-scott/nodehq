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

let activePoll;
export function watchHelpers(grid, fleet, reloadFleet) {
  activePoll?.abort();
  if (fleet.mode !== "live" || !grid.querySelector(".helper-stats")) return;
  const controller = new AbortController();
  activePoll = controller;
  const {signal} = controller;
  const devices = new Map(fleet.devices.map(d => [d.id, d]));

  async function update() {
    if (!document.hidden && grid.getClientRects().length) {
      let samples;
      try {
        const response = await fetch("/api/fleet/helpers", {signal});
        if (response.ok) samples = await response.json();
      } catch {
        // Preserve the last reading on a dashboard connection failure.
      }
      if (signal.aborted) return;
      for (const block of grid.querySelectorAll(".helper-stats")) {
        const d = devices.get(block.closest("[data-device-id]").dataset.deviceId);
        if (samples && !Object.hasOwn(samples, d.id)) return reloadFleet();
        d.helper = samples?.[d.id] ?? {...d.helper, state: "offline"};
        block.querySelector(".helper-values").innerHTML = rows(d.helper);
        const note = block.querySelector(".helper-note");
        const text = notes[d.helper.state] || "";
        if (note.textContent !== text) note.textContent = text;
      }
    }
    if (!signal.aborted) timer = setTimeout(update, 5000);
  }
  let timer;
  signal.addEventListener("abort", () => clearTimeout(timer), {once: true});
  update();
}
