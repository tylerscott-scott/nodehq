import { requestHardware, startStatsRequest } from "./stats-request.js";

const element = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
};
const numeric = Number.isFinite;
const fmt = (value, unit = "") => numeric(value)
  ? value.toLocaleString("en-US", {maximumFractionDigits: 1}) + unit : "—";
const capacity = (used, total) => numeric(used) && total > 0 ? fmt(used) + " / " + fmt(total, " GiB") : "—";

function bar(total, parts) {
  const track = element("div", "ai-track");
  track.setAttribute("aria-hidden", "true");
  for (const [key, value] of parts) {
    if (total > 0 && numeric(value)) {
      const fill = element("span", "ai-" + key);
      fill.style.width = Math.min(100, Math.max(0, value / total * 100)) + "%";
      track.append(fill);
    }
  }
  return track;
}

function row(label, value) {
  const group = element("div", "ai-row");
  group.append(element("span", "", label), element("strong", "", value));
  return group;
}

function inference(m, head) {
  const section = element("div", "ai-section");
  if (head && !numeric(m.decode) && !numeric(m.prefill) && !numeric(m.running) && !numeric(m.queued)) {
    const relay = element("div", "ai-relay");
    const description = element("div");
    description.append(element("strong", "", "Shared inference"), "Requests and rates appear on " + head.name + ".");
    relay.append(description);
    section.append(relay);
    return section;
  }
  const rates = element("dl", "ai-rates");
  for (const [title, value] of [["Decode", m.decode], ["Prefill", m.prefill]]) {
    const pair = element("div");
    const rate = element("dd", "", fmt(value));
    rate.append(element("small", "", " tok/s"));
    pair.append(element("dt", "", title), rate);
    rates.append(pair);
  }
  section.append(rates, row("Requests", fmt(m.running) + " running · " + fmt(m.queued) + " queued"));
  return section;
}

function resources(m) {
  const section = element("div", "ai-section");
  const segments = [["Model", m.model_gb], ["System", m.system_gb], ["Other", m.other_gb]];
  const split = segments.every(([, n]) => numeric(n));
  const legend = element("div", "ai-legend");
  for (const [label, amount] of segments) {
    legend.append(element("span", split ? "ai-" + label : "", label + " " + fmt(amount, " GiB")));
  }
  section.append(row(m.unified ? "Unified memory" : "Memory", capacity(m.memory_used, m.memory_total)),
    bar(m.memory_total, split ? segments : [["used", m.memory_used]]), legend);
  return section;
}

function hardware(m) {
  const section = element("div", "ai-section");
  const table = element("table", "ai-chips");
  table.setAttribute("aria-label", "Processor readings");
  const header = table.createTHead().insertRow();
  for (const label of ["Chip", "Load", "Temp", "Power"]) header.append(element("th", "", label));
  const body = table.createTBody();
  for (const key of ["gpu", "cpu"]) {
    const tr = body.insertRow();
    const load = m[key + "_load"];
    tr.append(element("th", "", key.toUpperCase()), element("td", "", fmt(load, "%")),
      element("td", "", fmt(m[key + "_temp"], " °C")), element("td", "", fmt(m[key + "_power"], " W")));
    const gauge = body.insertRow().insertCell();
    gauge.colSpan = 4;
    gauge.append(bar(100, [["used", load]]));
  }
  section.append(table, row("Storage", capacity(m.storage_used, m.storage_total)),
    bar(m.storage_total, [["used", m.storage_used]]));
  return section;
}

function card(m, machines, dotClass) {
  const article = element("article", "glass-card ai-machine");
  const title = element("header", "ai-row");
  const status = element("span", "ai-state");
  const label = {online: "Online", idle: "Idle", stalled: "Stalled", timeout: "Timed out",
    offline: "Offline", changing: "Model changing"}[m.status] || "Unknown";
  status.append(element("span", "status-dot " + dotClass(m.status)), label);
  title.append(element("h2", "", m.name), status);
  const workers = machines.filter(worker => worker.head === m.name).map(worker => worker.name);
  const pairing = m.head ? "Worker for " + m.head : workers.length ? "Head for " + workers.join(", ") : m.role;
  const identity = element("div", "ai-identity");
  identity.append(title, element("div", "ai-pair", m.backend + " · " + pairing),
    element("h3", "", m.model || "Model unavailable"), element("div", "", "Context " + fmt(m.context, " tokens")));
  article.append(identity);
  if (m.status === "offline" && !numeric(m.memory_total)) {
    article.append(element("p", "ai-section", "Waiting for the machine to reconnect."));
  } else {
    article.append(inference(m, machines.find(node => node.name === m.head)), resources(m), hardware(m));
  }
  return article;
}

export function watchAI(url, demo, dotClass, viewer) {
  const grid = document.getElementById("ai-machines");
  const summary = document.getElementById("ai-summary");
  const note = document.getElementById("ai-note");
  let current, timer;
  function show(text, cards = []) {
    if (summary.textContent !== text) summary.textContent = text;
    grid.replaceChildren(...cards);
    note.hidden = !grid.querySelector(".ai-machine");
  }
  const restricted = "Local AI fleet is not available for view-only access.";
  if (viewer) {
    show(restricted);
    return () => show("");
  }
  function pause() {
    clearTimeout(timer);
    current?.abort();
    current = null;
  }
  async function refresh() {
    pause();
    if (document.hidden) return;
    const controller = current = new AbortController();
    try {
      const result = await requestHardware(async signal => {
        const response = await fetch(url, {signal});
        if (current === controller && (response.status === 401 || response.status === 403)) {
          stop();
          show(response.status === 403 ? restricted : "Sign in again to view the Local AI fleet.");
        }
        return response;
      }, startStatsRequest(), controller);
      if (current !== controller) return;
      const machines = result.machines;
      if (result.mode !== (demo ? "demo" : "live") || !Array.isArray(machines)) throw new Error();
      if (machines.length) {
        const count = machines.length + (machines.length === 1 ? " machine" : " machines");
        show(count + (demo ? " · Simulated readings" : " · Read-only"),
          machines.map(m => card(m, machines, dotClass)));
      } else {
        const empty = element("div", "glass-card ai-empty");
        empty.append(element("h2", "", "Local AI is not configured"),
          element("p", "", "Set LOCAL_LLM_URL in NodeHQ to monitor a llama.cpp server."));
        show("No machines", [empty]);
      }
    } catch {
      if (current === controller) show("Machine stats unavailable. Retrying…");
    } finally {
      if (current === controller) timer = setTimeout(refresh, 3000);
    }
  }
  function resume() {
    show("Reading machine stats…");
    refresh();
  }
  document.addEventListener("visibilitychange", resume);
  window.addEventListener("pageshow", resume);
  resume();
  return stop;

  function stop() {
    pause();
    document.removeEventListener("visibilitychange", resume);
    window.removeEventListener("pageshow", resume);
    show("");
  }
}
