import { remainingMs, requestHardware, startStatsRequest } from "./stats-request.js";

// Native meters and plain text nodes keep probe data out of HTML and CSS.
function element(tag, text, className) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text != null) el.textContent = text;
  return el;
}

const numeric = Number.isFinite;
const title = value => value[0].toUpperCase() + value.slice(1);
const fraction = (used, total, unit) => Number(used.toFixed(2)) + " / " + Number(total.toFixed(2)) + " " + unit;

export function showHealth(target, hw, host = false) {
  target.replaceChildren();
  if (hw.pending || hw.unavailable) {
    target.textContent = hw.pending ? "Checking host hardware…" : "Host readings unavailable";
    return;
  }
  if (!host && !hw.smart_status) return; // Original helper.
  const list = element("dl", null, "health-list");
  function row(label, text, percent, style) {
    const group = element("div");
    const value = element("dd", text, style);
    group.append(element("dt", label), value);
    if (numeric(percent) && percent >= 0 && percent <= 100) {
      const meter = element("meter");
      meter.max = 100;
      meter.value = percent;
      meter.setAttribute("aria-label", label);
      meter.setAttribute("aria-valuetext", text);
      const bar = element("dd", null, "health-bar");
      bar.append(meter);
      group.append(bar);
    }
    list.append(group);
  }
  const status = hw.smart_status || "unknown";
  const alert = status === "warning" || status === "failing";
  if (alert) {
    const warning = element("div", null, "health-warning");
    warning.append(element("b", "Disk health • " + title(status)),
      element("div", hw.smart_warnings.join(", ")));
    target.append(warning);
  }
  if (hw.chip) row("Chip", hw.chip);
  if (host) {
    for (const [label, load] of [["CPU", hw.cpu_load_pct], ["GPU", hw.gpu_load_pct]]) {
      row(label, numeric(load) ? Math.round(load) + "%" : "Unavailable", load);
    }
    if (numeric(hw.unified_mem_used_gb) && numeric(hw.unified_mem_total_gb)) {
      row(hw.gpu_memory_type === "unified" ? "Unified memory" : "RAM",
        fraction(hw.unified_mem_used_gb, hw.unified_mem_total_gb, "GB"), hw.unified_mem_pct);
    }
  }
  if (hw.memory_pressure_level) {
    const level = hw.memory_pressure_level;
    row("Memory pressure", level === "warn" ? "Warning" : title(level), null,
      level === "normal" ? "health-pill" : "health-pill attention");
  }
  if (numeric(hw.swap_used_gb) && numeric(hw.swap_total_gb)) {
    row("Swap", hw.swap_total_gb ? fraction(hw.swap_used_gb, hw.swap_total_gb, "GB") : "None",
      hw.swap_total_gb ? hw.swap_percent : null);
  }
  if (hw.thermal_state) row("Thermal state", title(hw.thermal_state));
  for (const [label, temp] of [["CPU", hw.cpu_temp_c], ["System", hw.system_temp_c], ["GPU", hw.gpu_temp_c]]) {
    if (numeric(temp)) row(label + " temp", Number(temp.toFixed(1)) + " °C");
  }
  if (numeric(hw.vram_used_mb) && numeric(hw.vram_total_mb) && hw.vram_total_mb > 0) {
    row("VRAM", fraction(hw.vram_used_mb, hw.vram_total_mb, "MB"), 100 * hw.vram_used_mb / hw.vram_total_mb);
  } else if (hw.gpu_memory_type === "unified" && !host) {
    row("GPU memory", "Unified");
  }
  if (!alert) row("Disk health", title(status), null, "health-status");
  target.append(list);
}

// Keep the observation across view changes. Each panel has its own failure
// state so an unrelated success cannot hide a failed or stalled refresh.
export function createHostDisplay(target) {
  let current, timer, lastOrder = 0;
  const unavailable = {unavailable: true};
  let sample = unavailable;

  function display() {
    clearTimeout(timer);
    if (current && sample === current.hw) {
      const ms = remainingMs(current);
      if (ms > 0) {
        timer = setTimeout(display, Math.ceil(ms));
      } else {
        current.mono = -Infinity; // Clock corrections cannot revive the sample.
        sample = unavailable;
      }
    }
    showHealth(target, sample, true);
  }
  document.addEventListener("visibilitychange", display);
  window.addEventListener("pageshow", display);

  return (hw, started, simulated = false) => {
    if (simulated) {
      current = null;
      sample = hw || unavailable;
    } else if (started) {
      const generation = hw?.generation;
      const numbered = Number.isSafeInteger(generation);
      if (current && numbered && generation < current.generation) return display();
      const newer = numbered && (!current || generation > current.generation);
      const late = started.order < lastOrder;
      if (late && !newer) {
        if (numbered && numeric(hw.fresh_ms)) {
          current.mono = Math.min(current.mono, started.mono + hw.fresh_ms);
          current.wall = Math.min(current.wall, started.wall + hw.fresh_ms);
        }
        return display();
      }
      lastOrder = Math.max(lastOrder, started.order);
      if (hw?.pending || hw?.unavailable || !numbered || !numeric(hw.fresh_ms)) {
        sample = hw?.pending ? hw : unavailable;
        if (newer) current = {generation, mono: -Infinity, wall: -Infinity};
      } else {
        const ms = Math.min(hw.fresh_ms, 30000);
        // A cached repeat from either endpoint may shorten the deadline only.
        current = {
          generation, hw,
          mono: Math.min(started.mono + ms, newer ? Infinity : current.mono),
          wall: Math.min(started.wall + ms, newer ? Infinity : current.wall),
        };
        sample = hw;
      }
    }
    display();
  };
}

let stopHost, liveDisplay;
export function watchHost(panel, fleet, liveView, started) {
  stopHost?.();
  panel.hidden = !liveView || !fleet.hardware;
  if (!fleet.hardware) return;
  liveDisplay ??= createHostDisplay(panel.querySelector(".hardware-health"));
  const demo = fleet.mode === "demo";
  panel.querySelector("h2").textContent = demo ? "Host hardware (simulated)" : "Host hardware";
  // Redrawing the existing fleet must not restart its freshness window.
  liveDisplay(fleet.hardware, started, demo);
  if (panel.hidden || fleet.mode !== "live") return;

  let timer, request, stopped = false;
  stopHost = () => {
    stopped = true;
    clearTimeout(timer);
    request?.abort();
  };
  async function refresh() {
    if (!document.hidden && panel.getClientRects().length) {
      request = new AbortController();
      const start = startStatsRequest();
      try {
        const hw = await requestHardware(signal => fetch("/api/telemetry/host", {signal}), start, request);
        if (!stopped) liveDisplay(hw, start);
      } catch {
        if (!stopped) liveDisplay(null, start);
      }
    }
    if (!stopped) timer = setTimeout(refresh, 5000);
  }
  refresh();
}
