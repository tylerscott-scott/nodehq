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

// Start the countdown even when the user first opens Library or Compact.
// Re-rendering the same fleet must never renew a cached reading.
const expires = new WeakMap();
function rememberHost(hw, started) {
  if (!hw || hw.pending || hw.unavailable || expires.has(hw)) return;
  const remaining = numeric(hw.fresh_ms) ? Math.min(hw.fresh_ms, 30000) : 0;
  expires.set(hw, started + remaining);
}

let stopHost;
export function watchHost(panel, fleet, liveView, started = performance.now()) {
  stopHost?.();
  if (fleet.mode === "live") rememberHost(fleet.hardware, started);
  panel.hidden = !liveView || !fleet.hardware;
  if (panel.hidden) return;
  const target = panel.querySelector(".hardware-health");
  const heading = panel.querySelector("h2");
  heading.textContent = fleet.mode === "demo" ? "Host hardware (simulated)" : "Host hardware";
  if (fleet.mode !== "live") {
    showHealth(target, fleet.hardware, true);
    return;
  }

  let timer, expiry, request, stopped = false;
  function invalidate() {
    clearTimeout(expiry);
    fleet.hardware = {unavailable: true};
    showHealth(target, fleet.hardware, true);
  }
  function display() {
    clearTimeout(expiry);
    const hw = fleet.hardware;
    if (!hw.pending && !hw.unavailable) {
      const remaining = expires.get(hw) - performance.now();
      if (!(remaining > 0)) return invalidate();
      expiry = setTimeout(invalidate, Math.ceil(remaining));
    }
    showHealth(target, hw, true);
  }
  stopHost = () => {
    stopped = true;
    clearTimeout(timer);
    clearTimeout(expiry);
    document.removeEventListener("visibilitychange", display);
    request?.abort();
  };
  async function refresh() {
    if (stopped) return;
    if (!document.hidden && panel.getClientRects().length) {
      request = new AbortController();
      const start = performance.now();
      const deadline = setTimeout(() => {
        if (stopped) return;
        request.abort();
        invalidate();
      }, 3000);
      try {
        const response = await fetch("/api/telemetry/host", {signal: request.signal});
        if (!response.ok) throw new Error();
        const hw = await response.json();
        if (!stopped && !request.signal.aborted) {
          rememberHost(hw, start);
          fleet.hardware = hw;
          display();
        }
      } catch {
        if (!stopped) invalidate();
      } finally {
        clearTimeout(deadline);
      }
    }
    if (!stopped) timer = setTimeout(refresh, 5000);
  }
  document.addEventListener("visibilitychange", display);
  display();
  refresh();
}
