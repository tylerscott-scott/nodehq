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

// Live and Local AI observe one host. Only a panel's own request can clear
// its transport failure. Demo readings never enter the live sample cache.
const dashboards = new WeakMap();
const unavailable = {unavailable: true};

function hostDashboard() {
  const panels = new Set();
  const retired = new Set();
  let instance, lastSeen = 0, current, timer;

  function display() {
    clearTimeout(timer);
    if (current && !current.hw.pending && !current.hw.unavailable) {
      const ms = remainingMs(current);
      if (ms > 0) {
        timer = setTimeout(display, Math.ceil(ms));
      } else {
        // Keep the generation so a repeat cannot revive an expired sample.
        current.hw = unavailable;
      }
    }
    for (const panel of panels) {
      const sample = panel.override ?? current?.hw ?? unavailable;
      showHealth(panel.target, sample, true);
      panel.onDisplay?.(sample);
    }
  }
  document.addEventListener("visibilitychange", display);
  window.addEventListener("pageshow", display);

  function observe(hw, started) {
    const id = hw.instance_id;
    if (id !== instance) {
      // Only a newer request can confirm an unseen server. Once replaced,
      // even a higher generation from the old process must stay retired.
      if (!id || typeof id !== "string" || retired.has(id) || started.order <= lastSeen) return false;
      if (instance) retired.add(instance);
      instance = id;
      current = null;
    }
    lastSeen = Math.max(lastSeen, started.order);
    if (hw.pending || hw.generation == null) {
      current ??= {hw, generation: -1};
      return true;
    }
    const {generation} = hw;
    if (current && generation < current.generation) return true;
    const ms = !hw.unavailable && numeric(hw.fresh_ms) ? Math.min(hw.fresh_ms, 30000) : -Infinity;
    const mono = started.mono + ms, wall = started.wall + ms;
    if (current?.generation === generation) {
      // Repeats from either endpoint may shorten the deadline only.
      current.mono = Math.min(current.mono, mono);
      current.wall = Math.min(current.wall, wall);
    } else {
      current = {generation, hw, mono, wall};
    }
    return true;
  }

  return (target, onDisplay) => {
    const panel = {target, onDisplay, lastOrder: 0};
    panels.add(panel);
    return (hw, started, simulated = false) => {
      if (simulated) {
        panel.override = hw || unavailable;
      } else if (started) {
        const numbered = Number.isSafeInteger(hw?.generation);
        if ((numbered || hw?.pending || hw?.unavailable) && !observe(hw, started)) {
          display();
          return false;
        }
        if (started.order >= panel.lastOrder) {
          panel.lastOrder = started.order;
          panel.override = numbered || hw?.pending ? null : unavailable;
        }
      }
      display();
      return true;
    };
  };
}

export function createHostDisplay(target, onDisplay) {
  if (!dashboards.has(document)) dashboards.set(document, hostDashboard());
  return dashboards.get(document)(target, onDisplay);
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
        const hw = await requestHardware(signal => fetch("/api/telemetry/hardware", {signal}), start, request);
        if (!stopped) liveDisplay(hw, start);
      } catch {
        if (!stopped) liveDisplay(null, start);
      }
    }
    if (!stopped) timer = setTimeout(refresh, 5000);
  }
  refresh();
}
