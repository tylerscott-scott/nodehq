const durations = {"15m": 900, "1h": 3600, "6h": 21600};
const labels = {cpu: "CPU", memory: "Memory", disk: "Disk", gpu: "GPU"};
const clock = new Intl.DateTimeFormat([], {hour: "2-digit", minute: "2-digit"});
const precise = new Intl.DateTimeFormat([], {hour: "2-digit", minute: "2-digit", second: "2-digit"});
const percent = new Intl.NumberFormat([], {maximumFractionDigits: 2});

function paths(samples, maxGap) {
  let line = "", area = "", start;
  for (let i = 0; i < samples.length; i++) {
    const {x, y, ts} = samples[i];
    const first = !i || ts - samples[i - 1].ts > maxGap;
    const last = i === samples.length - 1 || samples[i + 1].ts - ts > maxGap;
    if (first) start = x;
    const vertex = (first ? "M" : "L") + x + " " + y;
    // Round caps turn a single measurement into a dot, without inventing a trend.
    line += vertex + (first && last ? "h0" : "");
    area += vertex + (last ? "V100H" + start + "Z" : "");
  }
  return {line, area};
}

function chart(key, points, summary, end, seconds, demo) {
  const samples = [];
  for (const point of points) {
    const value = point[key + "_percent"];
    if (!Number.isFinite(value) || !Number.isFinite(point.ts)) continue;
    const x = 360 * (1 - (end - point.ts) / seconds);
    samples.push({ts: point.ts, value, x: Number(x.toFixed(3)), y: 100 - value});
  }
  const section = document.createElement("section");
  section.className = "history-metric";
  section.dataset.metric = key;
  const title = document.createElement("h3");
  title.textContent = labels[key];
  section.append(title);
  if (!samples.length) {
    section.append("No readings");
    return section;
  }

  const {line, area} = paths(samples, demo ? 60 : 30);
  const last = samples.length - 1;
  const latest = document.createElement("span");
  latest.className = "history-latest";
  latest.textContent = clock.format(samples[last].ts * 1000) + " · " + samples[last].value + "%";
  title.append(latest);
  const plot = document.createElement("div");
  plot.className = "history-plot";
  plot.tabIndex = 0;
  plot.setAttribute("role", "slider");
  plot.setAttribute("aria-label", labels[key] + " usage over time");
  plot.setAttribute("aria-valuemin", "0");
  plot.setAttribute("aria-valuemax", String(last));
  plot.innerHTML = `
    <svg viewBox="0 0 360 100" preserveAspectRatio="none" aria-hidden="true">
      <defs>
        <linearGradient id="usage-${key}" x2="0" y2="1">
          <stop stop-color="currentColor" stop-opacity=".24"/>
          <stop offset="1" stop-color="currentColor" stop-opacity=".025"/>
        </linearGradient>
      </defs>
      <path class="history-guide" d="M0 0H360M0 50H360M0 100H360" vector-effect="non-scaling-stroke"/>
      <path fill="url(#usage-${key})" d="${area}"/>
      <path fill="none" stroke="currentColor" stroke-width="2.25" stroke-linejoin="round"
            stroke-linecap="round" vector-effect="non-scaling-stroke" d="${line}"/>
    </svg>
    <span class="history-marker" hidden></span>
    <span class="history-tip" role="tooltip" hidden></span>`;
  const marker = plot.querySelector(".history-marker");
  const tip = plot.querySelector(".history-tip");
  let index = last;
  function select(i, visible = true) {
    index = Math.max(0, Math.min(last, i));
    const sample = samples[index];
    const text = precise.format(sample.ts * 1000) + " · " + sample.value + "%";
    tip.textContent = text;
    plot.setAttribute("aria-valuenow", String(index));
    plot.setAttribute("aria-valuetext", text);
    plot.style.setProperty("--at", sample.x / 3.6 + "%");
    marker.style.top = sample.y + "%";
    latest.hidden = visible;
    tip.hidden = marker.hidden = !visible;
  }
  function locate(event) {
    const rect = plot.getBoundingClientRect();
    const x = (event.clientX - rect.left) * 360 / rect.width;
    let lo = 0, hi = last;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (samples[mid].x < x) lo = mid + 1;
      else hi = mid;
    }
    select(lo && x - samples[lo - 1].x < samples[lo].x - x ? lo - 1 : lo);
  }
  select(last, false);
  plot.addEventListener("focus", () => select(index));
  plot.addEventListener("blur", () => select(last, false));
  plot.addEventListener("pointerdown", event => {
    plot.focus({preventScroll: true});
    locate(event);
  });
  plot.addEventListener("pointermove", locate);
  plot.addEventListener("pointercancel", () => plot.blur());
  plot.addEventListener("pointerleave", event => {
    if (event.pointerType !== "touch" && !plot.matches(":focus-visible")) {
      plot.blur();
      select(last, false);
    }
  });
  plot.addEventListener("keydown", event => {
    const keys = {ArrowLeft: index - 1, ArrowDown: index - 1, ArrowRight: index + 1,
      ArrowUp: index + 1, Home: 0, End: last};
    if (!Object.hasOwn(keys, event.key)) return;
    event.preventDefault();
    select(keys[event.key]);
  });

  const stats = document.createElement("div");
  stats.className = "history-summary";
  for (const name of ["min", "avg", "max"]) {
    const stat = document.createElement("span");
    const value = document.createElement("strong");
    value.textContent = percent.format(summary[name]) + "%";
    stat.append(name[0].toUpperCase() + name.slice(1) + " ", value);
    stats.append(stat);
  }
  section.append(plot, stats);
  return section;
}

export function showHistory(device, demo, signal) {
  const sheet = document.getElementById("history-sheet");
  const plots = document.getElementById("history-plots");
  const range = document.getElementById("history-range");
  const status = document.getElementById("history-status");
  const buttons = sheet.querySelectorAll("[data-window]");
  const session = new AbortController();
  let period = "1h", request, timer;

  async function refresh() {
    if (!sheet.open || signal.aborted) return;
    clearTimeout(timer);
    request?.abort();
    const current = new AbortController();
    request = current;
    const path = "/api/fleet/" + encodeURIComponent(device.id) + "/history";
    try {
      const response = await fetch(path + "?window=" + period + "&demo=" + Number(demo), {
        signal: AbortSignal.any([current.signal, AbortSignal.timeout(9000)]),
      });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (current.signal.aborted || !sheet.open) return;
      if (data.device_id !== device.id || data.window !== period || !Array.isArray(data.points)) throw new Error();
      const end = Number(response.headers.get("X-History-End")) || data.points.at(-1)?.ts || Date.now() / 1000;
      const seconds = durations[period];
      // Keep an active touch selection or keyboard cursor stable during live updates.
      if (data.points.length && plots.querySelector(".history-tip:not([hidden])")) return;
      const keys = Object.keys(labels).filter(key => key !== "gpu" || data.summary.gpu);
      const charts = data.points.length
        ? keys.map(key => chart(key, data.points, data.summary[key], end, seconds, demo)) : [];
      plots.replaceChildren(...charts);
      status.textContent = charts.length ? "" : "No readings in this window yet.";
      range.textContent = clock.format((end - seconds) * 1000) + " – " + clock.format(end * 1000);
    } catch {
      if (current.signal.aborted || !sheet.open) return;
      plots.replaceChildren();
      range.textContent = "";
      status.textContent = "History unavailable. Select a time window to try again.";
    } finally {
      if (!demo && sheet.open && !current.signal.aborted) {
        timer = setTimeout(() => { if (!document.hidden) refresh(); }, 10000);
      }
    }
  }

  function choose(value) {
    period = value;
    for (const button of buttons) button.setAttribute("aria-pressed", String(button.dataset.window === period));
    plots.replaceChildren();
    range.textContent = "";
    status.textContent = "Loading history…";
    refresh();
  }

  const options = {signal: session.signal};
  for (const button of buttons) button.addEventListener("click", () => choose(button.dataset.window), options);
  document.getElementById("history-device").textContent = device.name + (demo ? " (simulated)" : "");
  const close = () => sheet.close();
  signal.addEventListener("abort", close, {once: true});
  sheet.addEventListener("close", () => {
    signal.removeEventListener("abort", close);
    session.abort();
    clearTimeout(timer);
    request?.abort();
    plots.replaceChildren();
  }, {once: true});
  document.addEventListener("visibilitychange", () => {
    if (!demo && !document.hidden) refresh();
  }, options);
  sheet.showModal();
  sheet.scrollTop = 0;
  choose("1h");
}
