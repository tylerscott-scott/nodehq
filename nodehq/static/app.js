import { initClipboard } from "./clipboard.js";
import { deviceTimesHTML, refreshDeviceTimes, syncDeviceClock } from "./device-times.js";
import { initActivity } from "./alerts-timeline.js";
import { liveDeviceSlug, showDeviceQR } from "./qr.js";
import { initSettingsSheet } from "./settings-sheet.js";
import { initTransfers } from "./transfers.js";
import { Sha256 } from "./sha256.js";
import { helperStats, pauseHelpers, readFleetResponse, startStatsRequest, watchHelpers } from "./helper-stats.js";
import { showUpdateBadges, showUpdates } from "./updates-panel.js";
import { requestHardware } from "./stats-request.js";
import { createHostDisplay, watchHost } from "./hardware-health.js";
import { createPoll, initJobControls, liveIdentity, paintJobRows, paintProgress, sameSession } from "./job-controls.js";

const state = {
  activeTab: "connections",
  serverDemo: false,
  readOnly: false,
  demo: null,
  themes: ["theme-glacier", "theme-slate", "theme-dusk"],
  themeIdx: 0,
  ws: null,
  activeSession: null,
  requestedSession: null,
  armedMods: new Set(),
  currentPath: "",
  selectedFile: null,
  screenAuto: true,
  lastTopology: null,
};

function qs(id) { return document.getElementById(id); }

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function safeUrl(value, fallback = "") {
  if (typeof value !== "string") return fallback;
  const raw = value.trim();
  if (!raw || /[\\\u0000-\u001f\u007f]/.test(raw) || raw.startsWith("//")) return fallback;
  if (/^[a-z][a-z0-9+.-]*:/i.test(raw) && !/^https?:\/\//i.test(raw)) return fallback;
  try {
    const url = new URL(raw, document.baseURI);
    return ["http:", "https:"].includes(url.protocol) ? url.href : fallback;
  } catch {
    return fallback;
  }
}

const requestErrors = new Map();

function setRequestError(path, message) {
  if (message) requestErrors.set(path, message);
  else requestErrors.delete(path);
  const first = requestErrors.get("/api/meta") || requestErrors.get("/api/fleet") || requestErrors.values().next().value;
  qs("connection-message").textContent = first || "";
  qs("connection-error").hidden = !first;
  syncDemoUI();
}

async function apiFetch(url, options) {
  const path = url.split("?")[0];
  const report = message => setRequestError(path, message);
  const stopping = path.startsWith("/api/terminal/sessions/") && path.endsWith("/stop");
  try {
    const res = await fetch(url, options);
    if (options?.signal?.aborted) throw new DOMException("Aborted", "AbortError");
    if ((path === "/api/screen/snapshot" || path === "/api/screen/input") &&
        res.status === 403 && res.headers.get("X-Screen-Status") === "disabled") {
      setScreenEnabled(false);
      report("");
    } else if ((path === "/api/local-ai/speedtest" || stopping) && res.status === 503) {
      // The throughput test reports an unavailable model server inline.
      report("");
    } else if (!res.ok && (path === "/api/meta" || res.status === 401 || res.status === 403 || res.status >= 500)) {
      const body = await res.clone().json().catch(() => ({}));
      if (options?.signal?.aborted) throw new DOMException("Aborted", "AbortError");
      const auth = res.status === 401 || res.status === 403;
      const setup = res.status === 503 && body.detail === "No authentication credentials configured";
      const hint = setup ? "Run nodehq init on the host to configure access, or start the preview with NODEHQ_DEMO=1 NODEHQ_ALLOW_NO_AUTH=1 python -m nodehq."
        : auth ? "Open the Serve URL with an allowed Tailscale account and check access settings."
        : "Check the NodeHQ service and its configuration, then reload.";
      report((auth ? "Access denied" : "Request failed") + " (" + res.status + "). " +
        (body.detail ? body.detail + ". " : "") + hint);
    } else if (res.ok) {
      report("");
    }
    return res;
  } catch (error) {
    if (options?.signal?.aborted || stopping) throw error;
    report("Connection failed. Check that NodeHQ is running and your device is connected, then reload.");
    throw error;
  }
}

function fmtBytes(b) {
  if (b < 1024) return b + " B";
  if (b < 1024 * 1024) return (b / 1024).toFixed(1) + " KB";
  return (b / (1024 * 1024)).toFixed(1) + " MB";
}

// Match the notification worker. Only explicitly false values can select live data.
function demoRequested(params) {
  return params.getAll("demo").some(value => !/^(0|false|no|off|f|n)$/i.test(value));
}

function apiUrl(path) {
  const sep = path.includes("?") ? "&" : "?";
  return path + sep + "demo=" + (state.demo ? "1" : "0");
}

function updateClocks() {
  refreshDeviceTimes();
  const s = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  if (qs("top-clock")) qs("top-clock").textContent = s;
}

function syncDemoUI() {
  const btn = qs("demo-toggle");
  const disconnected = state.demo === null || requestErrors.has("/api/fleet") ||
    [...requestErrors.values()].some(message => message.startsWith("Access denied"));
  const active = lastFleet?.tailnet && lastFleet.tailnet !== "unavailable" &&
    lastFleet.devices?.some(device => device.is_self && device.status === "online");
  const dot = disconnected ? "dot-gray" : state.demo ? "dot-info" : active ? "dot-online" : "dot-gray";
  const label = disconnected ? "Disconnected" : state.readOnly ? "Read-only demo" : state.demo ? "Demo" : "Live";
  const detail = disconnected ? "Disconnected" : state.readOnly ? "Public read-only sample fleet" : state.demo ? "Simulated tailnet" :
    active ? "Tailscale active" : "Tailscale unavailable";
  btn.disabled = state.demo === null || state.serverDemo;
  btn.title = btn.disabled ? detail : detail + " · Switch Demo / Live";
  btn.setAttribute("aria-pressed", String(state.demo === true));
  qs("mode-label").textContent = label;
  qs("mode-dot").className = qs("tailnet-dot").className = "status-dot " + dot;
  qs("tailnet-dot").parentElement.title = detail;
}


function chartPalette() {
  if (document.body.classList.contains("theme-glacier")) {
    return {
      line: "var(--chart-line)",
      fill: "var(--chart-fill)",
      dotStroke: "#ffffff",
      grid: "rgba(11,27,51,0.12)",
      axis: "#334155",
      waiting: "#334155",
      baseline: "#0369A1",
      baselineText: "#075985",
      direct: "#0066D6",
      relay: "#0369A1",
      labelBg: "rgba(255,255,255,0.92)",
      labelText: "#0B1B33",
      unlinked: "rgba(11,27,51,0.35)",
      nodeFill: "rgba(255,255,255,0.88)",
      nodeText: "#0B1B33",
      nodeSub: "#334155",
      online: "#0057C2",
      idle: "#0284C7",
      offline: "#64748B",
    };
  }
  return {
    line: "#91dfff",
    fill: "#91dfff",
    dotStroke: "#14263b",
    grid: "rgba(255,255,255,0.12)",
    axis: "rgba(255,255,255,0.55)",
    waiting: "rgba(255,255,255,0.6)",
    baseline: "#c4d5eb",
    baselineText: "#e3f3ff",
    direct: "#91dfff",
    relay: "#c4d5eb",
    labelBg: "rgba(8,22,40,0.82)",
    labelText: "#fff",
    unlinked: "rgba(255,255,255,0.25)",
    nodeFill: "rgba(255,255,255,0.14)",
    nodeText: "#fff",
    nodeSub: "rgba(255,255,255,0.65)",
    online: "#91dfff",
    idle: "#c4d5eb",
    offline: "#9ca3af",
  };
}

let chartResizeTimer = null;
window.addEventListener("resize", () => {
  clearTimeout(chartResizeTimer);
  chartResizeTimer = setTimeout(() => {
    if (state.lastLocalAI) {
      const perf = state.lastLocalAI.performance || {};
      renderHistoryChart(state.lastLocalAI.history || [], perf.baseline_tps);
    }
  }, 120);
});

function cycleTheme() {
  document.body.classList.remove(state.themes[state.themeIdx]);
  state.themeIdx = (state.themeIdx + 1) % state.themes.length;
  document.body.classList.add(state.themes[state.themeIdx]);
  if (state.lastLocalAI) {
    renderSparkline(qs("side-spark-gen"), state.lastLocalAI.history || []);
    const perf = state.lastLocalAI.performance || {};
    renderHistoryChart(state.lastLocalAI.history || [], perf.baseline_tps);
  }
  if (state.lastTopology) renderTopology(state.lastTopology);
}

let syncClipboardVisibility;
let syncTransfersMode;

function switchTab(tabName) {
  if (tabName === "local-ai" && state.localAIHidden) tabName = "connections";
  // Leaving cancels an unresolved link. A subsequent hashchange requests a new one.
  if (state.activeTab === "connections" && tabName !== "connections") handledDeviceHash = location.hash;
  if (tabName !== "connections" && qs("history-sheet").open) qs("history-sheet").close();
  if (tabName !== state.activeTab) document.querySelector(".deck-body").scrollTop = 0;
  state.activeTab = tabName;
  document.querySelectorAll("[data-tab]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.dataset.panel === tabName);
  });

  if (tabName === "connections") { fetchFleet(); fetchLocalAI(); fetchServices(); }
  if (tabName === "local-ai") fetchLocalAI();
  if (tabName === "terminal" || tabName === "connections") jobControls.refresh();
  if (tabName === "constellation") {
    if (state.lastTopology) renderTopology(state.lastTopology);
    fetchTopology();
  }
  if (tabName === "terminal") {
    syncTerminalMode();
    ensureTerminalWS();
  }
  if (tabName === "files") fetchFiles(state.currentPath);
  syncClipboardVisibility?.();
  syncTransfersMode?.();
  if (tabName === "screen") fetchScreen();
  if (tabName === "services") fetchServices();
}

/* ---------- CONNECTIONS HOME (Apple Liquid Glass Squircle Cards) ---------- */
function dotClassFor(status) {
  if (status === "online") return "dot-online";
  if (status === "idle" || status === "degraded") return "dot-info";
  return "dot-gray";
}

function statusLabel(status) {
  if (status === "not_joined") return "Not on Tailscale";
  return (status || "Unknown").replaceAll("_", " ").replace(/^./, char => char.toUpperCase());
}

let lastFleet = null;

function readStars() {
  try { return JSON.parse(localStorage.getItem("nodehq-stars") || "[]"); } catch { return []; }
}
function writeStars(ids) {
  localStorage.setItem("nodehq-stars", JSON.stringify(ids));
}
function currentView() {
  const saved = localStorage.getItem("nodehq-view");
  return saved === "live" || saved === "compact" ? saved : "library";
}
function setView(view) {
  localStorage.setItem("nodehq-view", view);
  if (lastFleet) renderFleet(lastFleet);
}

function metricBits(d) {
  const cpu = d.cpu_pct != null ? Math.round(d.cpu_pct) + "%" : "—";
  const ram = d.ram_used_gb != null && d.ram_total_gb ? Math.round((d.ram_used_gb / d.ram_total_gb) * 100) + "%" : "—";
  const disk = d.disk_percent != null ? Math.max(0, Math.round(100 - d.disk_percent)) + "% free" : "—";
  const ping = d.latency_ms != null ? d.latency_ms + " ms" : "—";
  const down = d.net_rx_mbps ?? "—";
  const up = d.net_tx_mbps ?? "—";
  return { cpu, ram, disk, ping, down, up, cpuN: Number(d.cpu_pct) || 0, ramN: d.ram_used_gb && d.ram_total_gb ? (d.ram_used_gb / d.ram_total_gb) * 100 : 0 };
}

function qrButton(d) {
  return `<button type="button" class="hw-qr" aria-haspopup="dialog" aria-label="Show QR code for ${escapeHtml(d.name)}">
    <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round">
      <path d="M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h3v3h-3zM21 13v4m-7 4h3m3-2v2h2"/>
      <path d="M6 6.5h1m10 0h1m-12 11h1" stroke-linecap="round"/>
    </svg></button>`;
}

function starButton(d, starred) {
  return '<button type="button" class="hw-star' + (starred ? " on" : "") + '" data-star="' + escapeHtml(d.id) + '" aria-pressed="' + (starred ? "true" : "false") + '" aria-label="' + (starred ? "Unstar " : "Star ") + escapeHtml(d.name) + '">' + (starred ? "★" : "☆") + "</button>";
}

function actionButtons(d, live = false) {
  const id = escapeHtml(d.id);
  const tabs = deviceTabs(d);
  let html = '<div class="hw-acts">';
  if (live && d.history_available !== false && (d.is_self || d.helper)) {
    html += '<button type="button" data-history aria-haspopup="dialog" aria-label="History for ' + escapeHtml(d.name) + '">History</button>';
  }
  if (tabs.includes("terminal")) html += '<button type="button" class="hw-act" data-jump="terminal">Host Terminal</button>';
  else if (canCopySSH(d)) html += '<button type="button" class="hw-act" data-copy-ssh="' + id + '">Copy SSH</button>';
  if (tabs.includes("files")) html += '<button type="button" class="hw-act" data-jump="files">Host Files</button>';
  if (d.wol_eligible && !state.readOnly) html += '<button type="button" class="hw-act" data-wol="' + escapeHtml(d.wol_id || d.id) + '">Wake</button>';
  html += '<button type="button" class="hw-act" data-menu-device="' + id + '">Options</button>';
  return html + "</div>";
}

function cardStatus(d) {
  const status = statusLabel(d.status);
  const detail = d.status_label && d.status_label !== status && d.status !== "not_joined"
    ? '<span class="hw-status-detail"> · ' + escapeHtml(d.status_label) + '</span>' : "";
  return '<span class="hw-status-pill"><span aria-hidden="true" class="status-dot ' +
    dotClassFor(d.status) + '"></span><span>' + escapeHtml(status) + detail + "</span></span>";
}

function fleetSpec(device) {
  const group = device.group;
  const label = group && !/^(primary|secondary|other)$/i.test(group)
    ? '<span class="hw-group">' + escapeHtml(group) + '</span>' : "";
  return label + escapeHtml(device.role || device.os);
}

function libraryCard(d, starred) {
  const wakeBtn = d.wol_eligible && !state.readOnly
    ? '<button type="button" class="hw-wake-link" data-wol="' + escapeHtml(d.wol_id || d.id) + '">Wake</button>'
    : "";
  return (
    '<article class="glass-card hw-card" data-device-id="' + escapeHtml(d.id) + '">' +
    '<div class="hw-card-top">' +
    cardStatus(d) +
    '<span class="hw-top-actions">' + qrButton(d) + starButton(d, starred) +
    '<button type="button" class="hw-dots-btn" data-menu-device="' + escapeHtml(d.id) + '" aria-label="Device options">•••</button></span>' +
    "</div>" +
    '<div class="hw-visual-wrap">' +
    '<img class="hw-img" src="' + escapeHtml(safeUrl(d.image, "/static/devices/mini-pc.png")) + '" alt="' + escapeHtml(d.name) + '" loading="eager" />' +
    "</div>" +
    '<div class="hw-card-bottom">' +
    '<h2 class="hw-name">' + escapeHtml(d.name) + "</h2>" +
    '<div class="hw-spec">' + fleetSpec(d) + "</div>" +
    deviceTimesHTML(d) +
    '<div class="hw-footer"><span>' + escapeHtml(d.footer || d.ip) + "</span>" + wakeBtn + "</div>" +
    "</div>" +
    '<div class="card-sparklines"></div>' +
    "</article>"
  );
}

// A LAN placeholder still owns its current actions even when the reading
// belongs to a retained Tailscale pairing.
function retainedOnly(d) {
  return d.retained && d.status !== "not_joined";
}

function liveCard(d, starred) {
  const m = metricBits(d);
  const ping = '<div><span>Ping</span><strong>' + escapeHtml(m.ping) + "</strong></div>";
  const network =
    (d.net_rx_mbps != null || d.net_tx_mbps != null
      ? '<div><span>Network (Mb/s)</span><strong>↓ ' + escapeHtml(String(m.down)) + " / ↑ " + escapeHtml(String(m.up)) + "</strong></div>" : "");
  const baseline =
    '<div data-counter="cpu"><span>CPU</span><strong>' + escapeHtml(m.cpu) + '</strong><i style="width:' + Math.min(100, m.cpuN) + '%"></i></div>' +
    '<div data-counter="memory"><span>RAM</span><strong>' + escapeHtml(m.ram) + '</strong><i style="width:' + Math.min(100, m.ramN) + '%"></i></div>' +
    '<div data-counter="disk"><span>Storage</span><strong>' + escapeHtml(m.disk) + "</strong></div>" + network + ping;
  return (
    '<article class="glass-card hw-card hw-live" data-device-id="' + escapeHtml(d.id) + '"' +
    (retainedOnly(d) ? ' data-retained="true"' : "") + '>' +
    '<div class="hw-card-top">' +
    cardStatus(d) +
    (retainedOnly(d) ? "" : '<span class="hw-top-actions">' + qrButton(d) + starButton(d, starred) + "</span>") +
    "</div>" +
    '<div class="hw-live-head">' +
    '<img class="hw-img hw-img-sm" src="' + escapeHtml(safeUrl(d.image, "/static/devices/mini-pc.png")) + '" alt="" />' +
    '<div><h2 class="hw-name">' + escapeHtml(d.name) + "</h2>" +
    '<div class="hw-spec">' + fleetSpec(d) + "</div></div>" +
    "</div>" +
    deviceTimesHTML(d) +
    (d.helper
      ? '<div class="hw-metrics helper-baseline" aria-hidden="true">' + baseline + '</div>' +
        '<div class="hw-metrics helper-panel">' + helperStats(d.helper) + network + (d.latency_ms == null ? "" : ping) + '</div>'
      : '<div class="hw-metrics">' + baseline + '</div>') +
    '<div class="card-sparklines"></div>' +
    (retainedOnly(d) ? "" : actionButtons(d, true)) +
    "</article>"
  );
}

function compactRow(d, starred) {
  const m = metricBits(d);
  const dotCls = dotClassFor(d.status);
  return (
    '<article class="glass-card hw-row" data-device-id="' + escapeHtml(d.id) + '">' +
    '<span class="status-dot ' + dotCls + '" role="img" aria-label="' + escapeHtml(statusLabel(d.status)) + '"></span>' +
    '<strong class="hw-name">' + escapeHtml(d.name) + "</strong>" +
    '<span class="hw-spec">' + fleetSpec(d) + deviceTimesHTML(d) + "</span>" +
    '<span class="hw-row-metric mono">' + escapeHtml(m.ping) + "</span>" +
    '<span class="hw-top-actions">' + qrButton(d) + starButton(d, starred) + "</span>" +
    actionButtons(d) +
    "</article>"
  );
}


function slugifyFragment(value) {
  return String(value || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
}

function deviceHashSlugs(device, devices = []) {
  const host = String(device.hostname || "").trim().replace(/\.$/, "").split(".")[0];
  return new Set([liveDeviceSlug(device, devices), host, device.id, device.name].map(slugifyFragment).filter(Boolean));
}

function resolveDeviceForHash(devices, slug) {
  const list = devices || [];
  const slugNorm = slugifyFragment(slug);
  const byExactId = list.find((item) => String(item.id || "").trim().toLowerCase() === slug);
  if (byExactId) return byExactId;
  if (slugNorm) {
    const bySlugId = list.find((item) => slugifyFragment(item.id) === slugNorm);
    if (bySlugId) return bySlugId;
  }
  return list.find((item) => {
    const slugs = deviceHashSlugs(item, list);
    return slugs.has(slug) || (slugNorm && slugs.has(slugNorm));
  }) || null;
}

let handledDeviceHash = null;
let otherNodesOpen;

function focusDeviceFromHash() {
  const match = /^#device=([^&]*)$/.exec(location.hash);
  if (!match || !lastFleet) return;
  let slug = "";
  try { slug = decodeURIComponent(match[1]).toLowerCase(); } catch { return; }
  if (!slug) return;
  if (location.hash === handledDeviceHash) return;
  const device = resolveDeviceForHash(lastFleet.devices, slug);
  if (!device) return;
  if (state.activeTab !== "connections") switchTab("connections");
  const card = [...document.querySelectorAll("[data-device-id]")].find((el) => el.dataset.deviceId === String(device.id));
  if (!card) return;
  revealCard(card);
  document.querySelectorAll(".device-deeplink").forEach((el) => el.classList.remove("device-deeplink"));
  card.classList.add("device-deeplink");
  if (!card.hasAttribute("tabindex")) card.setAttribute("tabindex", "-1");
  card.scrollIntoView({ block: "center", behavior: "smooth" });
  card.focus({ preventScroll: true });
  handledDeviceHash = location.hash;
}

function revealCard(card) {
  const group = card.closest?.(".other-grid");
  if (!group?.hidden) return;
  otherNodesOpen = true; // Temporary expansion leaves the saved preference alone.
  group.hidden = false;
  qs("other-nodes-toggle")?.setAttribute("aria-expanded", "true");
  group.closest(".other-nodes")?.classList.add("open");
}

function focusFleetDevice(id, action, linked = false) {
  if (state.activeTab !== "connections") return;
  const card = [...qs("fleet-grid").querySelectorAll("[data-device-id]")].find(el => el.dataset.deviceId === id);
  if (!card) return qs("refresh-btn").focus();
  revealCard(card);
  const target = action && card.querySelector(action);
  if (target) {
    target.focus();
    if (document.activeElement === target) return;
  }
  if (linked) card.classList.add("device-deeplink");
  card.tabIndex = -1;
  card.focus();
}

function openDeviceQR(event) {
  const trigger = event.target.closest(".hw-qr");
  if (!trigger) return;
  event.stopPropagation();
  const id = trigger.closest("[data-device-id]").dataset.deviceId;
  const device = findFleetDevice(id);
  if (device) showDeviceQR(device, state, () => focusFleetDevice(id, ".hw-qr"), fleetDevices());
}

function fleetFocus(grid) {
  const active = document.activeElement;
  if (!active || !grid.contains(active)) return;
  if (active.id === "other-nodes-toggle") return () => qs("other-nodes-toggle")?.focus({preventScroll: true});
  const id = active.closest("[data-device-id]")?.dataset.deviceId;
  if (!id) return;
  const action = [".hw-qr", "[data-star]", "[data-menu-device]", "[data-copy-ssh]", "[data-wol]",
    '[data-jump="terminal"]', '[data-jump="files"]'].find(selector => active.matches(selector));
  if (!action && !active.dataset.deviceId) return;
  const linked = active.dataset.deviceId && active.classList.contains("device-deeplink");
  return () => focusFleetDevice(id, action, linked);
}

function renderFleet(data, started) {
  lastFleet = data;
  syncDemoUI();
  const grid = qs("fleet-grid");
  const selfDev = (data.devices || []).find((d) => d.is_self);
  const wolBtn = qs("wol-device-btn");
  if (wolBtn) {
    const wakeable = state.readOnly ? [] : (data.devices || []).filter((d) => d.wol_eligible);
    const win = wakeable.find((d) => (d.wol_id || d.id) === "windows-pc") || wakeable[0];
    if (win) {
      wolBtn.classList.remove("hidden");
      wolBtn.textContent = "Wake " + win.name + " (WoL)";
      wolBtn.dataset.wolId = win.wol_id || win.id;
    } else {
      wolBtn.classList.add("hidden");
      delete wolBtn.dataset.wolId;
      wolBtn.textContent = "Wake device (WoL)";
    }
  }
  qs("side-tailnet-meta").textContent = selfDev ? selfDev.ip + " · " + selfDev.status : "No host data";
  const view = currentView();
  grid.dataset.view = view;
  document.querySelectorAll(".view-switch-btn").forEach((btn) => {
    const on = btn.dataset.view === view;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });

  const stars = readStars();
  const devices = (data.devices || []).filter(d => !retainedOnly(d) || (view === "live" && d.helper));
  const starred = (d) => stars.includes(d.id);
  const primary = devices.filter((d) => d.tier !== "other" || starred(d));
  const other = devices.filter((d) => d.tier === "other" && !starred(d));
  primary.sort((a, b) => Number(starred(b)) - Number(starred(a)));

  const paint = (d) => {
    if (view === "live") return liveCard(d, starred(d));
    if (view === "compact") return compactRow(d, starred(d));
    return libraryCard(d, starred(d));
  };

  let html = primary.map(paint).join("");
  if (other.length) {
    const open = otherNodesOpen ?? (localStorage.getItem("nodehq-other-open") === "1");
    html += '<section class="other-nodes' + (open ? " open" : "") + '" id="other-nodes">' +
      '<button type="button" class="other-toggle glass-pill" id="other-nodes-toggle" aria-expanded="' + (open ? "true" : "false") + '">Other Tailnet Nodes <span>' + other.length + "</span></button>" +
      '<div class="other-grid"' + (open ? "" : " hidden") + ">" + other.map(paint).join("") + "</div></section>";
  }
  if (!state.demo && (data.notice || !devices.length)) {
    html = '<p class="glass-card empty-state">' + escapeHtml(data.notice || "No devices found. Check Tailscale on this host.") + "</p>" + html;
  }
  const restoreFocus = fleetFocus(grid);
  grid.innerHTML = html;
  showUpdateBadges(grid, devices);
  watchHost(qs("live-hardware"), data, view === "live", started);
  watchHelpers(grid, data, recoverFleet, started, denyFleetAccess);
  restoreFocus?.();
  refreshOpenMenu();
  grid.querySelectorAll("[data-copy-ssh]").forEach((btn) => {
    btn.addEventListener("click", () => copySSH(findFleetDevice(btn.dataset.copySsh)));
  });
  focusDeviceFromHash();

  grid.querySelectorAll("[data-device-id]").forEach((card) => {
    if (card.dataset.retained) return;
    card.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      openDeviceMenu(card.dataset.deviceId);
    });
  });
  grid.querySelectorAll("[data-menu-device]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openDeviceMenu(btn.dataset.menuDevice);
    });
  });
  grid.querySelectorAll("[data-wol]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      triggerWoL(btn.dataset.wol);
    });
  });
  grid.querySelectorAll("[data-jump]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      switchTab(btn.dataset.jump);
    });
  });
  grid.querySelectorAll("[data-star]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleStar(btn.dataset.star);
    });
  });
  const toggle = qs("other-nodes-toggle");
  if (toggle) {
    toggle.addEventListener("click", () => {
      otherNodesOpen = toggle.getAttribute("aria-expanded") !== "true";
      localStorage.setItem("nodehq-other-open", otherNodesOpen ? "1" : "0");
      renderFleet(lastFleet);
    });
  }
  if (cmdState.open) {
    const device = findFleetDevice(cmdState.deviceId);
    if (cmdState.deviceId && !device) return closeCmdPalette();
    if (device) setDeviceMenuHeader(device);
    renderCmdList({ preserveSelection: true });
  }
}

function pollLiveFleet() {
  if (!fleetRequest && state.demo === false && !state.readOnly && !document.hidden &&
      state.activeTab === "connections" && !document.querySelector(".qr-sheet[open]")) fetchFleet();
}

let fleetRequest;
let fleetRetry;
let retryDelay = 0;
function retryFleet() {
  retryDelay = retryDelay ? Math.min(30000, retryDelay * 2) : 5000;
  fleetRetry = setTimeout(() => document.hidden ? retryFleet() : recoverFleet(), retryDelay);
}

function recoverFleet(changes) {
  if (!fleetRequest) return fetchFleet();
  if (changes) fleetRequest.changes = changes;
  return fleetRequest.promise;
}

function conflictsWithPoll(fleet, changes) {
  if (!changes || fleet.helpers_pending) return false;
  const pairings = new Map(Object.entries(fleet.retained_helpers || {}));
  for (const device of fleet.devices) {
    if (device.helper) pairings.set(device.id, device.helper);
  }
  for (const [id, series] of changes) {
    if (series === null ? pairings.has(id) : pairings.get(id)?.series !== series) return true;
  }
  return false;
}

function fetchFleet() {
  clearTimeout(fleetRetry);
  fleetRequest?.controller.abort();
  const request = {controller: new AbortController()};
  fleetRequest = request;
  request.promise = loadFleet(request).finally(() => {
    if (fleetRequest === request) fleetRequest = null;
  });
  return request.promise;
}

async function loadFleet(request) {
  const started = startStatsRequest();
  const {signal} = request.controller;
  const deadline = setTimeout(() => request.controller.abort(), 12000);
  // Bound body consumption too, even if the reader ignores cancellation.
  const cancelled = new Promise((_, reject) => {
    signal.addEventListener("abort", () => reject(signal.reason), {once: true});
  });
  let fleet;
  try {
    const response = fetch(apiUrl("/api/fleet"), {signal}).then(res => readFleetResponse(res, signal, denyFleetAccess));
    fleet = await Promise.race([response, cancelled]);
  } catch {
    // Network errors, timeouts and invalid JSON all use the same retry path.
  } finally {
    clearTimeout(deadline);
  }
  if (request !== fleetRequest) return;
  if (["live", "demo"].includes(fleet?.mode) && Array.isArray(fleet.devices) && fleet.devices.every(d => d?.id)) {
    // Only an overlapping inventory can predate a change confirmed by the poll.
    if (fleet.mode === "live" && conflictsWithPoll(fleet, request.changes)) return fetchFleet();
    if (fleet.mode === "live" && lastFleet?.mode === "live") retainOfflineCards(fleet, lastFleet);
    if (fleet.helpers_pending || fleet.discovery_pending) retryFleet();
    else retryDelay = 0;
    setRequestError("/api/fleet", "");
    syncDeviceClock(fleet.updated_at);
    renderFleet(fleet, started);
    return;
  }
  setRequestError("/api/fleet", "Fleet data unavailable. Retrying…");
  // A poll may have succeeded while this request was stalled. Keep those
  // exact readings and the current DOM, and let one inventory retry resume polling.
  if (lastFleet?.mode === "live") {
    pauseHelpers(lastFleet);
  } else if (!lastFleet) {
    renderFleet({devices: [], notice: "Fleet data unavailable."});
  }
  qs("side-tailnet-meta").textContent = "Disconnected";
  retryFleet();
}

function denyFleetAccess(status) {
  clearTimeout(fleetRetry);
  retryDelay = 0;
  fleetRequest?.controller.abort();
  fleetRequest = null;
  setRequestError("/api/fleet", status === 503 ? "Access unavailable (503). Run nodehq init on the host to configure access."
    : "Access denied (" + status + "). Check your Tailscale account and access settings.");
  document.querySelector(".qr-sheet[open]")?.close();
  renderFleet({devices: [], notice: "Fleet data unavailable."});
  qs("side-tailnet-meta").textContent = "Disconnected";
}

function retainOfflineCards(fleet, previous) {
  if (!fleet.helpers_pending && !fleet.retained_helpers) return;
  const devices = new Map(fleet.devices.map(d => [d.id, d]));
  const retained = new Map(Object.entries(fleet.retained_helpers || {}));
  for (const {id, lan_id, name, role, image, tier, helper} of previous.devices) {
    const current = devices.get(id);
    if (current) {
      if (fleet.helpers_pending) {
        current.tier = tier;
        current.lan_id ??= lan_id;
        if (helper) current.helper = {...helper, state: "offline"};
      }
      continue;
    }
    // Only a confirmed pairing can survive discovery loss. A failed config
    // read is inconclusive, so use the last known observation in that case.
    const sample = fleet.helpers_pending ? helper : retained.get(id);
    if (!helper || !sample) continue;
    const offline = {...sample, state: "offline"};
    const lan = devices.get(lan_id);
    if (lan?.status === "not_joined") {
      // Keep the stable ID for polls, focus and stars. Everything actionable
      // (including the wake target) comes from the new LAN inventory.
      if (!lan.helper) {
        if (lan.wol_eligible) lan.wol_id ||= lan.id;
        Object.assign(lan, {id, lan_id, retained: true, helper: offline});
      }
    } else {
      fleet.devices.push({id, lan_id, name, role, image, tier, retained: true,
        status: "offline", status_label: "Offline", helper: offline});
    }
  }
}

/* ---------- LOCAL AI DASHBOARD + RIGHT PANEL SPARKLINE + MODEL SWITCHER + THROUGHPUT TEST ---------- */
function formatMetric(value, decimals = 1, unit = "") {
  return Number.isFinite(value) ? value.toFixed(decimals) + unit : "—";
}

function renderSparkline(svgEl, points, width = 180, height = 28) {
  if (!svgEl) return;
  const vals = points.map(p => p.gen_tps ?? p).filter(Number.isFinite);
  if (vals.length < 2) { svgEl.replaceChildren(); return; }
  const min = Math.min(...vals) - 1;
  const max = Math.max(...vals) + 1;
  const span = Math.max(1, max - min);
  const coords = vals.map((v, i) => {
    const x = (i / (vals.length - 1)) * (width - 6) + 3;
    const y = height - 4 - ((v - min) / span) * (height - 8);
    return x.toFixed(1) + "," + y.toFixed(1);
  });
  svgEl.innerHTML =
    '<polyline fill="none" stroke="' + chartPalette().line + '" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" points="' +
    coords.join(" ") + '" />';
}

function renderHistoryChart(history, baselineTps) {
  const svg = qs("local-ai-chart");
  // Match the viewBox to the real pixel size so text is never stretched.
  const cw = Math.round(svg.clientWidth || 0), ch = Math.round(svg.clientHeight || 0);
  if (cw > 40 && ch > 40) svg.setAttribute("viewBox", "0 0 " + cw + " " + ch);
  const pts = (history || []).filter((p) => typeof p.gen_tps === "number");
  if (pts.length < 2) {
    for (const id of ["chart-min", "chart-avg", "chart-max"]) qs(id).textContent = "—";
    const vb = (svg.getAttribute("viewBox") || "0 0 800 200").split(" ").map(Number);
    svg.innerHTML = '<text x="' + (vb[2] / 2) + '" y="' + (vb[3] / 2 + 2) + '" text-anchor="middle" fill="' + chartPalette().waiting + '" font-size="13">Waiting for samples...</text>';
    return;
  }
  const vals = pts.map((p) => p.gen_tps);
  const minV = Math.min(...vals), maxV = Math.max(...vals);
  const avgV = vals.reduce((a, b) => a + b, 0) / vals.length;
  qs("chart-min").textContent = minV.toFixed(1) + " t/s";
  qs("chart-avg").textContent = avgV.toFixed(1) + " t/s";
  qs("chart-max").textContent = maxV.toFixed(1) + " t/s";

  const yMin = Math.max(0, Math.floor(Math.min(minV, baselineTps ?? minV) - 6));
  const yMax = Math.ceil(Math.max(maxV, baselineTps ?? maxV) + 5);
  const ySpan = Math.max(1, yMax - yMin);
  const vbNow = (svg.getAttribute("viewBox") || "0 0 800 200").split(" ").map(Number);
  const W = vbNow[2] || 800, H = vbNow[3] || 200, padL = 42, padR = 14, padT = 14, padB = 22;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const toX = (i) => padL + (i / (pts.length - 1)) * plotW;
  const toY = (v) => padT + plotH - ((v - yMin) / ySpan) * plotH;

  let grid = "";
  for (let i = 0; i <= 4; i++) {
    const v = yMin + (ySpan * i) / 4;
    const y = toY(v).toFixed(1);
    grid += '<line x1="' + padL + '" y1="' + y + '" x2="' + (W - padR) + '" y2="' + y + '" stroke="' + chartPalette().grid + '" stroke-width="1"/>' +
      '<text x="' + (padL - 8) + '" y="' + (Number(y) + 4) + '" text-anchor="end" fill="' + chartPalette().axis + '" font-size="11" font-family="ui-monospace, monospace">' + v.toFixed(0) + "</text>";
  }
  let baseLine = "";
  if (Number.isFinite(baselineTps)) {
    const baseY = toY(baselineTps).toFixed(1);
    baseLine = '<line x1="' + padL + '" y1="' + baseY + '" x2="' + (W - padR) + '" y2="' + baseY + '" stroke="' + chartPalette().baseline + '" stroke-dasharray="5 5" stroke-opacity="0.75" stroke-width="1.2"/>' +
      '<text x="' + (W - padR - 4) + '" y="' + (Number(baseY) - 6) + '" text-anchor="end" fill="' + chartPalette().baselineText + '" font-size="11" font-family="ui-monospace, monospace">Baseline ' + baselineTps.toFixed(1) + " tok/s</text>";
  }

  const lineCoords = pts.map((p, i) => toX(i).toFixed(1) + "," + toY(p.gen_tps).toFixed(1));
  const areaCoords = toX(0).toFixed(1) + "," + (padT + plotH).toFixed(1) + " " + lineCoords.join(" ") + " " + toX(pts.length - 1).toFixed(1) + "," + (padT + plotH).toFixed(1);
  const lastX = toX(pts.length - 1).toFixed(1), lastY = toY(pts[pts.length - 1].gen_tps).toFixed(1);

  svg.innerHTML =
    '<defs><linearGradient id="historyGradient" x1="0" y1="0" x2="0" y2="1">' +
    '<stop offset="0%" stop-color="' + chartPalette().fill + '" stop-opacity="0.30"/><stop offset="100%" stop-color="' + chartPalette().fill + '" stop-opacity="0.01"/>' +
    "</linearGradient></defs>" + grid + baseLine +
    '<polygon points="' + areaCoords + '" fill="url(#historyGradient)"/>' +
    '<polyline fill="none" stroke="' + chartPalette().line + '" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" points="' + lineCoords.join(" ") + '"/>' +
    '<circle cx="' + lastX + '" cy="' + lastY + '" r="4.5" fill="' + chartPalette().line + '" stroke="' + chartPalette().dotStroke + '" stroke-width="2"/>';
}

function populateModelSelects(modelsBlock, activeModelName) {
  let models = modelsBlock?.models || [];
  let activeId = modelsBlock?.active_model_id;
  const singleActive = !models.length && typeof activeModelName === "string" && activeModelName.trim()
    && !["Not connected", "Not configured", "No model loaded", "Unknown model", "llama-server model"].includes(activeModelName.trim());
  if (singleActive) {
    models = [{ id: "active", label: activeModelName.trim() }];
    activeId = "active";
  }
  const opts = models
    .map((m) => '<option value="' + escapeHtml(m.id) + '"' + (m.id === activeId ? " selected" : "") + ">" + escapeHtml(m.label) + "</option>")
    .join("");
  for (const id of ["side-model-select", "local-ai-model-select"]) {
    const el = qs(id);
    if (el && el.innerHTML !== opts) el.innerHTML = opts;
    if (el) {
      el.value = activeId || "";
      el.disabled = state.readOnly || !opts || !(state.demo || modelsBlock?.switch_supported === true);
      if (opts && modelsBlock?.switch_supported !== true && !state.demo) {
        el.title = modelsBlock?.note || "Single active model on llama.cpp server";
      } else {
        el.removeAttribute("title");
      }
    }
  }
}

function applyLocalAIVisibility(data) {
  // Hide the optional Local AI panel in Live mode when LOCAL_LLM_URL is not configured.
  const hide = !state.demo && data && data.configured === false;
  state.localAIHidden = hide;
  document.querySelector('[data-cmd="llama-status"]').hidden = hide;
  const label = (data && data.label) || "Local AI";
  document.querySelectorAll('[data-tab="local-ai"]').forEach((el) => { el.hidden = hide; });
  ["job-local-ai", "side-local-ai-block", "side-local-ai-savings", "side-open-local-ai", "side-local-ai-controls"].forEach((id) => { const el = qs(id); if (el) el.hidden = hide; });
  document.querySelectorAll(".job-k").forEach((el) => { if (el.closest("#job-local-ai")) el.textContent = label; });
  document.querySelectorAll('.mob-nav-btn[data-tab="local-ai"] span').forEach((el) => { el.textContent = label; });
  if (hide && state.activeTab === "local-ai") switchTab("connections");
}

function renderLocalAI(data) {
  paintProgress(qs("job-local-ai").querySelector(".job-progress"), data);
  state.lastLocalAI = data;
  applyLocalAIVisibility(data);
  const isDemo = data.mode === "demo";
  if (qs("side-model-label")) qs("side-model-label").textContent = data.label || "Local AI";
  const perf = data.performance || {};
  const tok = data.token_usage_24h || {};
  const model = data.model || {};

  // Right-hand Home Sidebar summary
  if (qs("side-gen-tps")) {
    qs("side-gen-tps").textContent = formatMetric(perf.gen_tps, 1, " tok/s");
    if (qs("job-local-ai-text")) qs("job-local-ai-text").textContent = formatMetric(perf.gen_tps, 1, " tok/s");
    qs("side-draft-pct").textContent = perf.draft_accept_pct != null ? Number(perf.draft_accept_pct).toFixed(1) + "%" : "N/A";
    if (Number.isFinite(perf.prompt_tps)) {
      qs("side-prompt-tps").textContent = formatMetric(perf.prompt_tps, 0, " t/s prefill");
    } else if (Number.isFinite(perf.peak_tps)) {
      qs("side-prompt-tps").textContent = "Peak " + perf.peak_tps.toFixed(1) + " tok/s";
    } else if (data.reachable && model.name && !["Not connected", "Not configured"].includes(model.name)) {
      qs("side-prompt-tps").textContent = model.name;
    } else {
      qs("side-prompt-tps").textContent = "—";
    }
    const filled = new Set(perf.metrics_filled || []);
    const measurementTitle = key => {
      if (!Number.isFinite(perf[key])) return "";
      const source = perf.metrics_sources ? perf.metrics_sources[key] : perf.metrics_source;
      if (source === "aggregate") return "From server totals";
      if (!filled.has(key) && key !== "peak_tps") return "";
      if (source === "speedtest") return "From the latest throughput test";
      return source === "last_run" ? "From the last generation" : "From an earlier reading";
    };
    const prefill = Number.isFinite(perf.prompt_tps);
    const sources = qs("side-reading-sources");
    let hasSources = false;
    for (const [id, key, label] of [
      ["gen-tps", "gen_tps", "Speed"],
      ["draft-pct", "draft_accept_pct", "Draft acceptance"],
      ["prompt-tps", prefill ? "prompt_tps" : "peak_tps", prefill ? "Prefill" : "Peak"],
    ]) {
      const title = measurementTitle(key);
      // The full view also needs the source when the sidebar is hidden.
      const detail = qs("kpi-" + id + "-source");
      detail.textContent = key === "peak_tps" ? "" : title;
      detail.hidden = !detail.textContent;
      qs("side-" + id).title = title;
      qs("side-" + id + "-source").textContent = title ? label + " " + title.toLowerCase() : "";
      if (title) hasSources = true;
    }
    sources.hidden = !hasSources;
    qs("side-local-ai-mode").textContent = isDemo ? "Demo" : "Live";
    qs("side-saved-usd").textContent = tok.cloud_saved_usd_24h == null ? "—" : "$" + formatMetric(tok.cloud_saved_usd_24h, 2);
    qs("side-tokens-24h").textContent = tok.total_tokens_24h?.toLocaleString() ?? "—";
    qs("side-savings-badge").textContent = isDemo ? "DEMO" : "LIVE";
    renderSparkline(qs("side-spark-gen"), data.history || []);
  }

  populateModelSelects(data.models, data.reachable === false ? "" : model.name);

  // Full Local AI View
  qs("local-ai-source-badge").textContent = isDemo ? "DEMO" : "LIVE";
  qs("local-ai-source-badge").className = "glass-badge " + (isDemo ? "badge-info" : "badge-mint");
  qs("local-ai-status-badge").classList.toggle("badge-mint", Boolean(data.reachable));
  qs("local-ai-status-badge").textContent = data.reachable ? "Healthy" : "Unreachable";
  qs("local-ai-model-name").textContent = model.name || "No active model";
  qs("local-ai-model-sub").textContent = [model.accelerator, model.quant].filter(Boolean).join(" · ") || "—";
  qs("side-local-ai-block").querySelector(".status-dot").className = "status-dot " + (data.reachable ? "dot-online" : "dot-gray");
  qs("local-ai-offline-banner").classList.toggle("hidden", data.reachable || isDemo);

  qs("kpi-gen-tps").textContent = formatMetric(perf.gen_tps);
  qs("kpi-speedup").textContent = Number.isFinite(perf.baseline_tps) && Number.isFinite(perf.speedup_x)
    ? perf.speedup_x.toFixed(2) + "× vs " + perf.baseline_tps.toFixed(1) + " tok/s baseline" : "";
  qs("kpi-draft-pct").textContent = Number.isFinite(perf.draft_accept_pct) ? formatMetric(perf.draft_accept_pct, 1, "%") : "N/A";
  qs("kpi-draft-counts").textContent =
    perf.draft_accepted != null && perf.draft_total != null
      ? perf.draft_accepted.toLocaleString() + " / " + perf.draft_total.toLocaleString() + " draft tokens"
      : "—";
  qs("kpi-prompt-tps").textContent = formatMetric(perf.prompt_tps);
  qs("kpi-ttft").textContent = Number.isFinite(perf.ttft_ms) ? "TTFT " + formatMetric(perf.ttft_ms, 0, " ms") : "";

  qs("kpi-ctx-pct").textContent = formatMetric(model.ctx_pct);
  qs("kpi-ctx-bar").style.width = Math.min(100, model.ctx_pct ?? 0) + "%";
  qs("kpi-ctx-tokens").textContent = (model.ctx_used?.toLocaleString() ?? "—") + " / " +
    (model.ctx_total?.toLocaleString() ?? "—") + " tokens";

  // 24h Savings card
  qs("savings-mode-badge").textContent = tok.mode === "demo" || isDemo ? "DEMO" : "LIVE";
  qs("savings-usd").textContent = tok.cloud_saved_usd_24h == null ? "—" : "$" + formatMetric(tok.cloud_saved_usd_24h, 2);
  qs("savings-total-tokens").textContent = tok.total_tokens_24h?.toLocaleString() ?? "—";
  qs("savings-prompt-tokens").textContent = tok.prompt_tokens_24h?.toLocaleString() ?? "—";
  qs("savings-gen-tokens").textContent = tok.gen_tokens_24h?.toLocaleString() ?? "—";
  qs("savings-rate-pill").textContent =
    tok.input_usd_per_1m != null && tok.output_usd_per_1m != null
      ? "Assumed $" + formatMetric(tok.input_usd_per_1m, 2) + " in / $" + formatMetric(tok.output_usd_per_1m, 2) + " out per 1M" : "";

  renderHistoryChart(data.history || [], perf.baseline_tps);

  qs("slots-summary").textContent = (data.slots?.active ?? "—") + " active · " + (data.slots?.queued ?? "—") + " queued";
  qs("slot-list").innerHTML = (data.slots?.items || [])
    .map((s) => {
      const pct = s.n_ctx > 0 ? Math.min(100, (s.tokens_used / s.n_ctx) * 100) : 0;
      return (
        '<div class="list-row"><div class="card-head-row"><strong class="mono">Slot ' + escapeHtml(s.id) +
        '</strong><span class="glass-badge ' + (s.state === "generating" ? "badge-active" : "") + '">' + escapeHtml(s.state) + "</span></div>" +
        '<div class="side-k">' + escapeHtml(s.task) + " · " + formatMetric(s.gen_tps, 1, " tok/s") + "</div>" +
        '<div class="thin-bar"><div class="thin-bar-fill" style="width:' + pct.toFixed(1) + '%"></div></div></div>'
      );
    })
    .join("");
  paintJobRows(qs("slot-list"), data.slots?.items || []);
}

function dashboardPoll(path, render) {
  return createPoll(async signal => {
    const res = await apiFetch(apiUrl(path), { signal });
    if (res.ok) return res.json();
  }, render);
}

function renderHostLabel(hw) {
  qs("hw-host-label").textContent = hw.host || "Host telemetry";
  qs("hw-source-badge").textContent = hw.source === "demo" || state.demo ? "Demo" : "Live";
}

let localHardware;
async function fetchLocalAI({ refresh = false } = {}) {
  if (state.localAIHidden || (state.fetchingLocalAI && !refresh)) return;
  const current = state.fetchingLocalAI = {};
  localHardware ??= createHostDisplay(qs("hw-metrics"), renderHostLabel);
  const started = startStatsRequest();
  try {
    const data = await requestHardware(signal => apiFetch(apiUrl("/api/local-ai"), {signal}), started);
    if (state.fetchingLocalAI !== current) return;
    if (localHardware(data.hardware, started, data.mode === "demo")) renderLocalAI(data);
  } catch {
    if (state.fetchingLocalAI !== current) return;
    localHardware(null, started, state.demo);
    renderLocalAI({
      mode: state.demo ? "demo" : "live",
      label: state.lastLocalAI?.label || qs("side-model-label").textContent,
      reachable: false,
    });
  } finally {
    if (state.fetchingLocalAI === current) state.fetchingLocalAI = false;
  }
}

function revertModelSelects() {
  const active = state.lastLocalAI?.models?.active_model_id;
  if (!active) return;
  for (const id of ["side-model-select", "local-ai-model-select"]) {
    const el = qs(id);
    if (el) el.value = active;
  }
}

async function handleModelSwitch(modelId) {
  if (state.readOnly) return;
  if (!state.demo && state.lastLocalAI?.models?.switch_supported !== true) return;
  try {
    const res = await apiFetch(apiUrl("/api/local-ai/switch"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_id: modelId }),
    });
    if (res.ok) {
      const data = await res.json().catch(() => ({}));
      if (qs("side-model-label") && data?.active_model?.label) qs("side-model-label").textContent = data.active_model.label;
      fetchLocalAI({ refresh: true });
      return;
    }
    const err = await res.json().catch(() => ({}));
    showDeckToast("Model switch failed: " + (err.detail || ("HTTP " + res.status)));
    revertModelSelects();
  } catch (e) {
    console.error(e);
    showDeckToast("Model switch failed. Check the connection and try again.");
    revertModelSelects();
  }
}

async function runSpeedTest() {
  if (state.readOnly) return;
  const btns = [qs("run-speedtest-btn"), qs("side-speedtest-btn")].filter(Boolean);
  btns.forEach((b) => {
    b.disabled = true;
    b.dataset.origText = b.dataset.origText || b.textContent;
    b.textContent = "Running…";
  });
  if (qs("speedtest-badge")) qs("speedtest-badge").textContent = "Running";
  if (qs("speedtest-bars")) qs("speedtest-bars").replaceChildren();
  if (qs("speedtest-headline")) qs("speedtest-headline").textContent = "Running throughput test…";
  if (qs("speedtest-meta")) qs("speedtest-meta").textContent = "Measuring generation speed, prefill & speculative draft acceptance…";
  if (qs("side-speed-result")) {
    qs("side-speed-result").textContent = "Running throughput test…";
    qs("side-speed-result").classList.remove("hidden");
  }
  try {
    const res = await apiFetch(apiUrl("/api/local-ai/speedtest"), { method: "POST" });
    const d = await res.json().catch(() => ({}));
    if (!res.ok || !d.ok) {
      const msg = "Speed test failed: " + (d.detail || ("HTTP " + res.status));
      if (qs("speedtest-badge")) qs("speedtest-badge").textContent = "Failed";
      if (qs("speedtest-headline")) qs("speedtest-headline").textContent = "Throughput test failed";
      if (qs("speedtest-meta")) qs("speedtest-meta").textContent = msg;
      if (qs("speedtest-bars")) qs("speedtest-bars").replaceChildren();
      if (qs("side-speed-result")) { qs("side-speed-result").textContent = msg; qs("side-speed-result").classList.remove("hidden"); }
      return;
    }
    const draft = Number.isFinite(d.draft_accept_pct) ? " · Draft " + formatMetric(d.draft_accept_pct, 1, "%") : "";
    const summary = "Avg " + formatMetric(d.avg_tps, 1, " tok/s") + " · Peak " + formatMetric(d.peak_tps, 1, " tok/s") + draft;
    if (qs("side-speed-result")) {
      qs("side-speed-result").textContent = summary;
      qs("side-speed-result").classList.remove("hidden");
    }
    if (qs("speedtest-headline")) {
      qs("speedtest-headline").textContent = summary;
      qs("speedtest-badge").textContent = "Complete";
      qs("speedtest-meta").textContent = (d.model || "—") + " · " + (d.tokens_generated ?? "—") + " tokens · Prefill " + formatMetric(d.prompt_tps, 1, " tok/s") + (Number.isFinite(d.ttft_ms) ? " · TTFT " + formatMetric(d.ttft_ms, 0, " ms") : "");
      const samples = (d.samples || []).filter(s => Number.isFinite(s.tps));
      const maxT = Math.max(...samples.map(s => s.tps), 1);
      qs("speedtest-bars").innerHTML = samples
        .map((s) => '<div class="speed-bar-col" style="height:' + Math.max(15, (s.tps / maxT) * 100).toFixed(0) + '%" title="Sec ' + escapeHtml(s.sec) + ": " + escapeHtml(s.tps) + ' tok/s"></div>')
        .join("");
    }
    fetchLocalAI({ refresh: true });
  } catch (e) {
    const msg = "Speed test failed: " + (e?.message || "request error");
    if (qs("speedtest-badge")) qs("speedtest-badge").textContent = "Failed";
    if (qs("speedtest-headline")) qs("speedtest-headline").textContent = "Throughput test failed";
    if (qs("speedtest-meta")) qs("speedtest-meta").textContent = msg;
    if (qs("speedtest-bars")) qs("speedtest-bars").replaceChildren();
    if (qs("side-speed-result")) { qs("side-speed-result").textContent = msg; qs("side-speed-result").classList.remove("hidden"); }
  } finally {
    btns.forEach((b) => {
      b.disabled = false;
      if (b.dataset.origText) b.textContent = b.dataset.origText;
    });
  }
}

/* ---------- ANIMATED SVG TAILNET CONSTELLATION MAP ---------- */
let CONST_W = 920, CONST_H = 540;
let CONST_MOBILE = false;

function constImageFor(n) {
  const url = safeUrl(n.image);
  if (url) return url;
  const blob = [n.id, n.label, n.sub].map((v) => String(v || "").toLowerCase()).join(" ");
  if (/gaming/.test(blob)) return "/static/devices/gaming-pc.png";
  if (/shared/.test(blob)) return "/static/devices/shared-device.svg";
  if (/ipad/.test(blob)) return "/static/devices/ipad.png";
  if (/iphone|ios/.test(blob)) return "/static/devices/iphone.png";
  if (/windows/.test(blob)) return "/static/devices/windows-pc.png";
  if (/mac|studio/.test(blob)) return "/static/devices/mac-studio.png";
  return "/static/devices/mini-pc.png";
}

function pingText(link) {
  if (link.latency_ms != null) return link.latency_ms + " ms";
  if (link.ping_status === "failed") return "Ping failed";
  if (link.ping_status === "stale") return "Ping expired";
  return "No ping yet";
}

function constPillText(link) {
  const ms = link.latency_ms != null ? Math.round(Number(link.latency_ms)) + "ms" : "";
  if (link.transport === "DIRECT") return ms ? "Direct · " + ms : "Direct";
  if (link.transport === "DERP") return "Relay · " + (ms || pingText(link));
  return ms ? "Link · " + ms : "Idle";
}

/* Lay the hub in the middle and arrange any number of peers without label overlap. */
function layoutConstellation(nodes) {
  const hub = nodes.find((n) => n.is_hub) || nodes[0];
  const others = nodes.filter((n) => n !== hub);
  const n = others.length;
  const out = [];

  let width = CONST_MOBILE ? 360 : 920;
  let height = CONST_MOBILE ? 600 : 540;
  let cx = width / 2;
  let cy = CONST_MOBILE ? 288 : 262;
  const hubR = CONST_MOBILE ? 30 : n > 8 ? 34 : 36;
  const peerR = CONST_MOBILE ? (n >= 7 ? 22 : 24) : n > 12 ? 22 : n > 8 ? 24 : 27;

  if (CONST_MOBILE) {
    if (n === 5) {
      height = 610;
      cy = 286;
      const slots = [[76, -168], [112, 92], [0, 216], [-112, 92], [-76, -168]];
      if (hub) out.push(Object.assign({}, hub, { x: cx, y: cy, r: hubR, hub: true }));
      others.forEach((d, i) => {
        out.push(Object.assign({}, d, {
          x: Math.round(cx + slots[i][0]),
          y: Math.round(cy + slots[i][1]),
          r: peerR,
          hub: false,
        }));
      });
    } else if (n === 6) {
      height = 640;
      cy = 310;
      const slots = [[-88, -196], [88, -196], [-114, -46], [114, -46], [-88, 198], [88, 198]];
      if (hub) out.push(Object.assign({}, hub, { x: cx, y: cy, r: hubR, hub: true }));
      others.forEach((d, i) => {
        out.push(Object.assign({}, d, {
          x: Math.round(cx + slots[i][0]),
          y: Math.round(cy + slots[i][1]),
          r: peerR,
          hub: false,
        }));
      });
    } else if (n >= 7) {
      const topCount = Math.ceil(n / 2);
      const botCount = n - topCount;
      const topRows = Math.ceil(topCount / 2);
      const botRows = Math.ceil(botCount / 2);
      const rowGap = 114;
      const hubTopClear = 116;
      const hubBotClear = 152;
      const padY = 78;
      cy = Math.round(padY + Math.max(0, topRows - 1) * rowGap + hubTopClear);
      height = Math.round(cy + hubBotClear + Math.max(0, botRows - 1) * rowGap + padY);
      const leftX = 76;
      const rightX = width - 76;
      if (hub) out.push(Object.assign({}, hub, { x: cx, y: cy, r: hubR, hub: true }));
      // Place top half in paired rows moving upward from the hub.
      let idx = 0;
      for (let r = 0; r < topRows; r++) {
        const y = Math.round(cy - hubTopClear - r * rowGap);
        const remaining = topCount - idx;
        if (remaining === 1) {
          out.push(Object.assign({}, others[idx++], { x: cx, y, r: peerR, hub: false }));
        } else {
          out.push(Object.assign({}, others[idx++], { x: leftX, y, r: peerR, hub: false }));
          out.push(Object.assign({}, others[idx++], { x: rightX, y, r: peerR, hub: false }));
        }
      }
      // Place bottom half in paired rows moving downward below the hub label.
      for (let r = 0; r < botRows; r++) {
        const y = Math.round(cy + hubBotClear + r * rowGap);
        const remaining = n - idx;
        if (remaining === 1) {
          out.push(Object.assign({}, others[idx++], { x: cx, y, r: peerR, hub: false }));
        } else {
          out.push(Object.assign({}, others[idx++], { x: leftX, y, r: peerR, hub: false }));
          out.push(Object.assign({}, others[idx++], { x: rightX, y, r: peerR, hub: false }));
        }
      }
    } else {
      height = 580;
      cy = 285;
      const rx = 112;
      const ry = 186;
      if (hub) out.push(Object.assign({}, hub, { x: cx, y: cy, r: hubR, hub: true }));
      const count = Math.max(1, n);
      others.forEach((d, i) => {
        const ang = -Math.PI / 2 + (2 * Math.PI * i) / count + (count > 1 ? Math.PI / count : 0);
        out.push(Object.assign({}, d, {
          x: Math.round(cx + rx * Math.cos(ang)),
          y: Math.round(cy + ry * Math.sin(ang)),
          r: peerR,
          hub: false,
        }));
      });
    }
  } else {
    if (n > 8) {
      height = Math.min(1100, 540 + (n - 8) * 56);
      cy = Math.round(height / 2);
    }
    if (hub) out.push(Object.assign({}, hub, { x: cx, y: cy, r: hubR, hub: true }));
    const count = Math.max(1, n);
    const rxBase = n > 8 ? 355 : 345;
    const ryBase = n > 8 ? Math.round((height - 176) / 2) : 172;
    others.forEach((d, i) => {
      const ang = -Math.PI / 2 + (2 * Math.PI * i) / count + (count > 1 ? Math.PI / count : 0);
      const ringScale = n > 8 ? (i % 2 === 0 ? 1.04 : 0.72) : 1;
      const px = Math.round(Math.max(82, Math.min(width - 82, cx + rxBase * ringScale * Math.cos(ang))));
      const py = Math.round(Math.max(82, Math.min(height - 82, cy + ryBase * ringScale * Math.sin(ang))));
      out.push(Object.assign({}, d, { x: px, y: py, r: peerR, hub: false }));
    });
  }

  CONST_W = width;
  CONST_H = height;

  // Labels for upper-band peers sit above the circle so links toward the hub stay clear.
  out.forEach((p) => {
    p.labelAbove = !p.hub && p.y < cy - 30;
    const titleHalf = (String(p.label || "").length * 13 * 0.6) / 2 + 6;
    const subHalf = (String(p.sub || "").length * 10.5 * 0.56) / 2 + 6;
    const half = Math.max(titleHalf, subHalf);
    p.labelX = Math.round(Math.max(half + 6, Math.min(CONST_W - half - 6, p.x)));
  });
  return out;
}

function constRectsOverlap(a, b, pad) {
  return !(a.x + a.w + pad <= b.x || b.x + b.w + pad <= a.x || a.y + a.h + pad <= b.y || b.y + b.h + pad <= a.y);
}
function constCircleHitsRect(c, rc, pad) {
  const nx = Math.max(rc.x, Math.min(c.x, rc.x + rc.w));
  const ny = Math.max(rc.y, Math.min(c.y, rc.y + rc.h));
  const dx = c.x - nx, dy = c.y - ny;
  const rr = c.r + pad;
  return dx * dx + dy * dy < rr * rr;
}
function constEstimateTextBox(x, y, text, fontSize, fontWeight) {
  const str = String(text || "");
  if (!str) return { x, y: y - fontSize, w: 0, h: 0 };
  const factor = fontWeight >= 700 ? 0.62 : fontWeight >= 600 ? 0.58 : 0.56;
  const w = Math.max(20, str.length * fontSize * factor + 6);
  const h = fontSize * 1.2;
  return { x: x - w / 2, y: y - fontSize * 0.9, w, h };
}
function constMergeBoxes(est, measured) {
  if (!measured || measured.width <= 0 || measured.height <= 0) return est;
  if (est.w <= 0 || est.h <= 0) return { x: measured.x, y: measured.y, w: measured.width, h: measured.height };
  const x1 = Math.min(est.x, measured.x);
  const y1 = Math.min(est.y, measured.y);
  const x2 = Math.max(est.x + est.w, measured.x + measured.width);
  const y2 = Math.max(est.y + est.h, measured.y + measured.height);
  return { x: x1, y: y1, w: x2 - x1, h: y2 - y1 };
}
function constRectDist(a, b) {
  const dx = Math.max(0, b.x - (a.x + a.w), a.x - (b.x + b.w));
  const dy = Math.max(0, b.y - (a.y + a.h), a.y - (b.y + b.h));
  return Math.hypot(dx, dy);
}
function constCircleRectDist(c, rc) {
  const nx = Math.max(rc.x, Math.min(c.x, rc.x + rc.w));
  const ny = Math.max(rc.y, Math.min(c.y, rc.y + rc.h));
  return Math.hypot(c.x - nx, c.y - ny) - c.r;
}
function constMinClearance(rc, obstacles, placedPills) {
  let minD = Math.min(rc.x, rc.y, CONST_W - (rc.x + rc.w), CONST_H - (rc.y + rc.h));
  for (const o of obstacles) {
    const d = o.kind === "circle" ? constCircleRectDist(o, rc) : constRectDist(o, rc);
    if (d < minD) minD = d;
  }
  for (const p of placedPills) {
    const d = constRectDist(p, rc);
    if (d < minD) minD = d;
  }
  return minD;
}
function constLinkClearSpan(a, b, endObstacles, margin) {
  const dx = b.x - a.x, dy = b.y - a.y;
  let bestStart = -1, bestEnd = -1, runStart = -1;
  for (let step = 4; step <= 96; step++) {
    const t = step / 100;
    const px = a.x + dx * t, py = a.y + dy * t;
    const pt = { x: px - 1, y: py - 1, w: 2, h: 2 };
    let blocked = false;
    for (const o of endObstacles) {
      if (o.kind === "circle" ? constCircleHitsRect(o, pt, margin) : constRectsOverlap(o, pt, margin)) {
        blocked = true;
        break;
      }
    }
    if (!blocked) {
      if (runStart < 0) runStart = t;
      if (t - runStart > bestEnd - bestStart) {
        bestStart = runStart;
        bestEnd = t;
      }
    } else {
      runStart = -1;
    }
  }
  if (bestStart >= 0 && bestEnd >= bestStart) {
    return { tMin: bestStart, tMax: bestEnd, tCenter: (bestStart + bestEnd) / 2 };
  }
  // Fallback bias away from the hub's downward label when the link points downward.
  const tCenter = dy > 20 && !a.labelAbove ? 0.64 : 0.52;
  return { tMin: Math.max(0.2, tCenter - 0.12), tMax: Math.min(0.8, tCenter + 0.12), tCenter };
}

function renderTopology(data) {
  state.lastTopology = data;
  const svg = qs("constellation-svg");
  // Phones get a tall, narrow coordinate space so labels render at readable size.
  CONST_MOBILE = window.innerWidth <= 640;
  const placed = layoutConstellation(data.nodes || []);
  svg.setAttribute("viewBox", "0 0 " + CONST_W + " " + CONST_H);
  const empty = qs("constellation-empty");
  empty.hidden = placed.length > 0;
  empty.textContent = placed.length ? "" : data.notice || "No nodes to map. Check Tailscale on the NodeHQ host.";
  svg.classList.toggle("hidden", !placed.length);
  qs("constellation-focus-card").hidden = !placed.length;
  const nodeMap = new Map(placed.map((n) => [n.id, n]));
  const pal = chartPalette();

  let linesSvg = "";
  const links = (data.links || []).filter((l) => nodeMap.has(l.from) && nodeMap.has(l.to));
  for (const link of links) {
    const a = nodeMap.get(link.from), b = nodeMap.get(link.to);
    const isDirect = link.transport === "DIRECT";
    const stroke = isDirect ? pal.direct : pal.relay;
    // stop the line at each circle edge
    const dx = b.x - a.x, dy = b.y - a.y, len = Math.hypot(dx, dy) || 1;
    const ux = dx / len, uy = dy / len;
    linesSvg +=
      '<line x1="' + (a.x + ux * (a.r + 2)).toFixed(1) + '" y1="' + (a.y + uy * (a.r + 2)).toFixed(1) +
      '" x2="' + (b.x - ux * (b.r + 2)).toFixed(1) + '" y2="' + (b.y - uy * (b.r + 2)).toFixed(1) +
      '" stroke="' + stroke + '" stroke-opacity="0.55" stroke-width="2" ' + (isDirect ? "" : 'stroke-dasharray="6 4"') + "/>";
  }
  const hub = placed.find((p) => p.hub), alien = nodeMap.get("gaming-pc");
  const alienLinked = alien && links.some((l) => l.to === alien.id || l.from === alien.id);
  if (hub && alien && alien !== hub && !alienLinked) {
    const dx = alien.x - hub.x, dy = alien.y - hub.y, len = Math.hypot(dx, dy) || 1;
    linesSvg += '<line x1="' + (hub.x + (dx / len) * (hub.r + 2)).toFixed(1) + '" y1="' + (hub.y + (dy / len) * (hub.r + 2)).toFixed(1) +
      '" x2="' + (alien.x - (dx / len) * (alien.r + 2)).toFixed(1) + '" y2="' + (alien.y - (dy / len) * (alien.r + 2)).toFixed(1) +
      '" stroke="' + pal.unlinked + '" stroke-dasharray="4 6" stroke-width="1.5"/>';
  }

  let defs = "<defs>";
  let nodesSvg = "";
  const labelMeta = [];
  placed.forEach((n, i) => {
    const dotColor = n.status === "online" ? pal.online : n.status === "idle" ? pal.idle : pal.offline;
    const r = n.r;
    const clipId = "const-clip-" + i;
    const inner = (r - 3) * 1.5; // square that fits inside the clipped circle with padding
    const wide = /mini-pc/.test(constImageFor(n)); // wide hardware fills the circle instead of shrinking to a sliver
    const box = wide ? (r - 2.5) * 2 : inner;
    defs += '<clipPath id="' + clipId + '"><circle cx="' + n.x + '" cy="' + n.y + '" r="' + (r - 2.5) + '"/></clipPath>';
    const titleY = n.labelAbove ? n.y - r - 22 : n.y + r + 17;
    const subY = n.labelAbove ? n.y - r - 8 : n.y + r + 32;
    const lx = n.labelX != null ? n.labelX : n.x;
    labelMeta.push(
      { nodeId: n.id, est: constEstimateTextBox(lx, titleY, n.label, 13, 700) },
      { nodeId: n.id, est: constEstimateTextBox(lx, subY, n.sub, 10.5, 400) }
    );
    nodesSvg +=
      '<g class="const-node" data-node-id="' + escapeHtml(n.id) + '">' +
      '<circle class="const-node-disc" cx="' + n.x + '" cy="' + n.y + '" r="' + r + '" fill="#ffffff" stroke="' + dotColor + '" stroke-width="2.5"/>' +
      '<image class="const-node-img" href="' + escapeHtml(constImageFor(n)) + '" x="' + (n.x - box / 2).toFixed(1) + '" y="' + (n.y - box / 2).toFixed(1) +
      '" width="' + box.toFixed(1) + '" height="' + box.toFixed(1) + '" preserveAspectRatio="' + (wide ? "xMidYMid slice" : "xMidYMid meet") + '" clip-path="url(#' + clipId + ')"/>' +
      '<circle class="const-node-dot" cx="' + (n.x + r * 0.7).toFixed(1) + '" cy="' + (n.y - r * 0.7).toFixed(1) + '" r="5" fill="' + dotColor + '" stroke="#ffffff" stroke-width="1.5"/>' +
      '<text class="const-node-title" x="' + lx + '" y="' + titleY + '" text-anchor="middle" fill="' + pal.nodeText + '" font-size="13" font-weight="700">' + escapeHtml(n.label) + "</text>" +
      '<text class="const-node-sub" x="' + lx + '" y="' + subY + '" text-anchor="middle" fill="' + pal.nodeSub + '" font-size="10.5">' + escapeHtml(n.sub) + "</text>" +
      "</g>";
  });
  defs += "</defs>";

  // Render nodes plus hidden pill probe texts so getBBox() can measure both labels and pills when visible.
  let probeSvg = "";
  const pillTexts = links.map((l) => constPillText(l));
  pillTexts.forEach((text, i) => {
    probeSvg += '<text class="const-pill-probe" data-idx="' + i + '" x="-9999" y="-9999" font-size="10.5" font-weight="600" font-family="-apple-system, BlinkMacSystemFont, ui-sans-serif, system-ui, sans-serif">' + escapeHtml(text) + "</text>";
  });
  svg.innerHTML = defs + linesSvg + nodesSvg + probeSvg;

  // Measure every circle and label (combining analytical fallback + live getBBox so hidden renders stay accurate).
  const obstacles = [];
  const nodeObstacles = new Map();
  const addNodeObstacle = (nodeId, obs) => {
    obstacles.push(obs);
    if (!nodeObstacles.has(nodeId)) nodeObstacles.set(nodeId, []);
    nodeObstacles.get(nodeId).push(obs);
  };
  placed.forEach((n) => addNodeObstacle(n.id, { kind: "circle", x: n.x, y: n.y, r: n.r + 6 }));
  const textEls = svg.querySelectorAll(".const-node-title, .const-node-sub");
  labelMeta.forEach((meta, i) => {
    let measured = null;
    try {
      const el = textEls[i];
      if (el && typeof el.getBBox === "function") measured = el.getBBox();
    } catch {}
    const box = constMergeBoxes(meta.est, measured);
    if (box.w > 0 && box.h > 0) addNodeObstacle(meta.nodeId, { kind: "rect", x: box.x, y: box.y, w: box.w, h: box.h });
  });
  const measuredPillWidths = [];
  const probeEls = svg.querySelectorAll(".const-pill-probe");
  for (let i = 0; i < pillTexts.length; i++) {
    let mw = 0;
    try {
      const el = probeEls[i];
      if (el && typeof el.getBBox === "function") mw = el.getBBox().width || 0;
    } catch {}
    measuredPillWidths.push(mw);
  }

  const placedPills = [];
  let pillsSvg = "";
  const makeHits = (circlePad, labelPad, pillPad) => (rc) => {
    if (rc.x < 6 || rc.y < 6 || rc.x + rc.w > CONST_W - 6 || rc.y + rc.h > CONST_H - 6) return true;
    for (const o of obstacles) {
      if (o.kind === "circle" ? constCircleHitsRect(o, rc, circlePad) : constRectsOverlap(o, rc, labelPad)) return true;
    }
    return placedPills.some((p) => constRectsOverlap(p, rc, pillPad));
  };

  const tShifts = [0, 0.04, -0.04, 0.08, -0.08, 0.12, -0.12, 0.16, -0.16, 0.22, -0.22, 0.28, -0.28];
  const perpOffs = [0, 14, -14, 22, -22, 30, -30, 40, -40, 52, -52, 66, -66, 82, -82];

  links.forEach((link, linkIdx) => {
    const a = nodeMap.get(link.from), b = nodeMap.get(link.to);
    const isDirect = link.transport === "DIRECT";
    const stroke = isDirect ? pal.direct : pal.relay;
    const text = pillTexts[linkIdx];
    const w = Math.max(60, Math.ceil(Math.max(measuredPillWidths[linkIdx] || 0, text.length * 6.5) + 22));
    const h = 20;
    const dx = b.x - a.x, dy = b.y - a.y, len = Math.hypot(dx, dy) || 1;
    const px = -dy / len, py = dx / len;
    const endObs = [...(nodeObstacles.get(a.id) || []), ...(nodeObstacles.get(b.id) || [])];
    const span = constLinkClearSpan(a, b, endObs, h / 2 + 8);
    const tCenter = span.tCenter;

    const searchOnLink = (hits) => {
      let best = null;
      for (const dt of tShifts) {
        const t = Math.max(0.16, Math.min(0.84, tCenter + dt));
        for (const off of perpOffs) {
          const cxp = a.x + dx * t + px * off;
          const cyp = a.y + dy * t + py * off;
          const rc = { x: cxp - w / 2, y: cyp - h / 2, w, h };
          if (hits(rc)) continue;
          const clear = Math.min(24, constMinClearance(rc, obstacles, placedPills));
          const score = Math.abs(t - tCenter) * 140 + Math.abs(off) * 1.15 - clear * 0.4;
          if (!best || score < best.score) best = { rc, cxp, cyp, score, t, off };
        }
      }
      return best;
    };

    const searchSpiral = (hits) => {
      const originX = a.x + dx * tCenter;
      const originY = a.y + dy * tCenter;
      for (let rad = 12; rad <= 220; rad += 12) {
        let best = null;
        for (let k = 0; k < 16; k++) {
          const ang = (Math.PI * 2 * k) / 16;
          const cxp = originX + Math.cos(ang) * rad;
          const cyp = originY + Math.sin(ang) * rad;
          const rc = { x: cxp - w / 2, y: cyp - h / 2, w, h };
          if (hits(rc)) continue;
          const clear = Math.min(24, constMinClearance(rc, obstacles, placedPills));
          const score = rad - clear * 0.4;
          if (!best || score < best.score) best = { rc, cxp, cyp, score, t: tCenter, off: rad };
        }
        if (best) return best;
      }
      return null;
    };

    const strictHits = makeHits(4, 10, 8);
    const mediumHits = makeHits(3, 6, 5);
    const tightHits = makeHits(2, 4, 3);
    let best =
      searchOnLink(strictHits) ||
      searchOnLink(mediumHits) ||
      searchSpiral(mediumHits) ||
      searchSpiral(tightHits);
    if (!best) {
      // Grid scan across the canvas so dense graphs still avoid every obstacle.
      for (let y = 12; y + h <= CONST_H - 12 && !best; y += 14) {
        for (let x = 10; x + w <= CONST_W - 10 && !best; x += 16) {
          const rc = { x, y, w, h };
          if (!tightHits(rc)) best = { rc, cxp: x + w / 2, cyp: y + h / 2, t: tCenter, off: 99 };
        }
      }
    }
    if (!best) {
      const mx = a.x + dx * tCenter, my = a.y + dy * tCenter;
      best = { rc: { x: mx - w / 2, y: my - h / 2, w, h }, cxp: mx, cyp: my, t: tCenter, off: 0 };
    }
    placedPills.push(best.rc);
    const anchorT = Math.max(span.tMin, Math.min(span.tMax, best.t));
    const anchorX = a.x + dx * anchorT, anchorY = a.y + dy * anchorT;
    const displaced = Math.hypot(best.cxp - anchorX, best.cyp - anchorY) > 16;
    pillsSvg +=
      '<g class="const-pill" data-link-to="' + escapeHtml(link.to) + '">' +
      (displaced ? '<line x1="' + anchorX.toFixed(1) + '" y1="' + anchorY.toFixed(1) + '" x2="' + best.cxp.toFixed(1) + '" y2="' + best.cyp.toFixed(1) + '" stroke="' + stroke + '" stroke-opacity="0.35" stroke-width="1"/>' : "") +
      '<circle class="const-pulse" cx="' + anchorX.toFixed(1) + '" cy="' + anchorY.toFixed(1) + '" r="4" fill="' + stroke + '"/>' +
      '<rect class="const-pill-bg" x="' + best.rc.x.toFixed(1) + '" y="' + best.rc.y.toFixed(1) + '" width="' + w + '" height="' + h + '" rx="10" fill="' + pal.labelBg + '" stroke="' + stroke + '" stroke-opacity="0.55"/>' +
      '<text class="const-pill-text" x="' + best.cxp.toFixed(1) + '" y="' + (best.cyp + 3.6).toFixed(1) + '" text-anchor="middle" fill="' + pal.labelText + '" font-size="10.5" font-weight="600" font-family="-apple-system, BlinkMacSystemFont, ui-sans-serif, system-ui, sans-serif">' + escapeHtml(text) + "</text>" +
      "</g>";
  });
  // Pills above lines, below node discs so a node always wins visually.
  svg.innerHTML = defs + linesSvg + pillsSvg + nodesSvg;

  svg.querySelectorAll(".const-node").forEach((g) => {
    g.addEventListener("click", () => {
      clearWolToast();
      const n = nodeMap.get(g.dataset.nodeId);
      if (n) {
        qs("focus-node-title").textContent = n.label;
        qs("focus-node-sub").textContent = n.sub + " · Status: " + statusLabel(n.status);
      }
    });
  });

  qs("constellation-links-list").innerHTML = (data.links || [])
    .map((l) => {
      const vals = l.sparkline || [];
      const min = Math.min(...vals, 0), max = Math.max(...vals, 1), span = Math.max(1, max - min);
      const pts = vals.map((v, i) => ((i / Math.max(1, vals.length - 1)) * 94 + 3).toFixed(1) + "," + (20 - ((v - min) / span) * 16).toFixed(1)).join(" ");
      const target = nodeMap.get(l.to);
      return (
        '<div class="list-row"><div class="card-head-row">' +
        '<span><strong>' + escapeHtml(target ? target.label : l.to) + '</strong> <span class="glass-badge ' + (l.transport === "DIRECT" ? "badge-mint" : "badge-info") + '">' + escapeHtml(l.transport === "DERP" ? "Relay" + (l.relay ? " " + l.relay : "") : l.transport) + "</span></span>" +
        '<span class="mono">' + escapeHtml(pingText(l)) + "</span></div>" +
        '<svg width="100" height="22" viewBox="0 0 100 22"><polyline fill="none" stroke="' + chartPalette().line + '" stroke-width="1.8" points="' + pts + '"/></svg></div>'
      );
    })
    .join("");
}

const { refresh: fetchTopology } = dashboardPoll("/api/fleet/topology", renderTopology);

let wolToastTimer = null;
function clearWolToast() {
  const toast = qs("wol-toast");
  if (toast) { toast.classList.add("hidden"); toast.textContent = ""; }
}

async function triggerWoL(deviceId = "windows-pc") {
  if (state.readOnly) {
    showDeckToast("Read-only demo");
    return;
  }
  try {
    const res = await apiFetch(apiUrl("/api/fleet/wol"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ device_id: deviceId }),
    });
    const d = await res.json().catch(() => ({}));
    const msg = res.ok ? (d.message || "Wake packet sent") : (d.detail || "WoL failed");
    const toast = qs("wol-toast");
    if (toast) {
      toast.textContent = msg;
      toast.classList.remove("hidden");
      clearTimeout(wolToastTimer);
      wolToastTimer = setTimeout(() => toast.classList.add("hidden"), 5000);
    }
    if (state.activeTab !== "constellation") showDeckToast(msg);
  } catch (e) {
    console.error(e);
    showDeckToast("Wake-on-LAN failed. Check the connection and try again.");
  }
}

/* ---------- SERVICES & BLENDER RENDER MONITOR ---------- */
// Refreshes replace every button while an action can still be in flight.
const pendingServiceActions = new Set();

function serviceActionKey(btn) {
  return JSON.stringify([btn.dataset.svc, btn.dataset.act]);
}

function syncServiceButtons() {
  qs("services-grid").querySelectorAll(".svc-act-btn").forEach((btn) => {
    btn.disabled = pendingServiceActions.has(serviceActionKey(btn));
  });
}

function renderServices(data) {
  const b = data.blender || {};
  paintProgress(qs("job-blender").querySelector(".job-progress"), b);
  const frames = b.frames_total > 0 ? (b.frames_done ?? "—") + "/" + b.frames_total : "";
  const progress = frames ? frames + " frames · ETA " + (b.eta_human || "—") : "No render configured";
  if (qs("side-blender-title")) {
    qs("side-blender-title").textContent = frames ? "Blender · " + b.project : "Blender";
    qs("side-blender-sub").textContent = progress;
    if (qs("job-blender-text")) qs("job-blender-text").textContent = progress;
    qs("side-blender-bar").style.width = Math.min(100, Number(b.percent || 0)) + "%";
  }
  if (qs("blender-project-title")) {
    qs("blender-project-title").textContent = b.project || "Blender Render";
    const badge = qs("blender-status-badge");
    if (b.progress_state) paintProgress(badge, b);
    else {
      badge.removeAttribute("title");
      delete badge.dataset.state;
      badge.className = "glass-badge";
      badge.textContent = (b.status || "—").toUpperCase();
    }
    qs("blender-frames").textContent = frames || "—";
    qs("blender-pct").textContent = frames ? Number(b.percent || 0).toFixed(1) + "%" : "—";
    qs("blender-eta").textContent = b.eta_human || "—";
    qs("blender-progress-bar").style.width = Math.min(100, Number(b.percent || 0)) + "%";
  }
  if (qs("services-grid")) {
    qs("services-grid").innerHTML = (data.services || [])
      .map((s) => {
        const btns = (s.actions || [])
          .filter((action) => !state.readOnly && (action !== "restart" || state.demo || s.switch_supported === true))
          .map((a) => '<button type="button" class="pill-btn svc-act-btn" data-svc="' + escapeHtml(s.id) + '" data-act="' + escapeHtml(a) + '">' + escapeHtml(a) + "</button>")
          .join("");
        return (
          '<article class="glass-card"><div class="card-head-row"><h2 class="card-h2">' + escapeHtml(s.name) +
          '</h2><span class="glass-badge ' + (["running", "rendering", "healthy"].includes(s.status) ? "badge-active" : "") + '">' + escapeHtml(s.status) + "</span></div>" +
          '<p class="side-k mono">' + escapeHtml(s.metric) + '</p><div class="chip-row">' + btns + "</div></article>"
        );
      })
      .join("");
    syncServiceButtons();
    paintJobRows(qs("services-grid"), data.services || []);
    qs("services-grid").querySelectorAll(".svc-act-btn").forEach((btn) => {
      const key = serviceActionKey(btn);
      btn.addEventListener("click", async () => {
        if (btn.disabled || pendingServiceActions.has(key)) return;
        pendingServiceActions.add(key);
        btn.disabled = true;
        try {
          const r = await apiFetch(apiUrl("/api/services/" + encodeURIComponent(btn.dataset.svc) + "/action"), {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: btn.dataset.act }),
          });
          const resJson = await r.json().catch(() => ({}));
          const msg = r.ok ? (resJson.message || "Action complete") : (resJson.detail || ("Action failed (HTTP " + r.status + ")"));
          const t = qs("service-toast");
          if (t) {
            t.textContent = msg;
            t.classList.remove("hidden");
          }
          if (!r.ok) showDeckToast(msg);
          servicesPoll.invalidate();
          fetchServices();
        } catch (e) {
          console.error(e);
          showDeckToast("Service action failed. Check the connection and try again.");
        } finally {
          pendingServiceActions.delete(key);
          syncServiceButtons();
        }
      });
    });
  }
}

const servicesPoll = dashboardPoll("/api/services", renderServices);
const fetchServices = servicesPoll.refresh;

/* ---------- TERMINAL WEBSOCKET + FLOATING MODIFIER BAR ---------- */
let selectionRevision = 0;
const jobControls = initJobControls({
  state, apiFetch, apiUrl, showDeckToast,
  attach: selectSession, detach: detachSession,
});

function detachSession() {
  closeTerminal();
  state.requestedSession = state.activeSession = null;
  jobControls.clearSelection();
  updateTerminalKeys(false);
  qs("term-input").disabled = true;
  qs("term-input").value = "";
  qs("term-output").replaceChildren();
  qs("term-cwd").textContent = "—";
  qs("term-active-label").textContent = "Select or create a session.";
  qs("term-ws-badge").textContent = "Disconnected";
  qs("term-ws-badge").classList.remove("badge-active");
}

function selectSession(session) {
  ++selectionRevision;
  if (sameSession(session, state.activeSession) && state.ws?.readyState === WebSocket.OPEN) return;
  detachSession();
  state.requestedSession = session;
  qs("term-active-label").textContent = "Connecting…";
  ensureTerminalWS();
}

function appendTermLines(lines) {
  const out = qs("term-output");
  for (const line of lines) {
    const div = document.createElement("div");
    div.textContent = line;
    out.appendChild(div);
  }
  out.scrollTop = out.scrollHeight;
}

function renderTmuxPane(lines) {
  const out = qs("term-output");
  out.textContent = lines.join("\n");
  out.scrollTop = out.scrollHeight;
}

function updateTerminalKeys(attached) {
  for (const btn of document.querySelectorAll("#term-input-form button, .chip-btn")) {
    btn.disabled = state.readOnly || (state.liveTmux && !attached);
  }
  qs("term-mod-bar").querySelector('[data-mod="Ctrl"]').hidden = state.liveTmux;
  for (const btn of qs("term-mod-bar").querySelectorAll("[data-tmux-key]")) {
    btn.hidden = !state.liveTmux && !btn.dataset.special;
    btn.disabled = state.liveTmux && !attached;
  }
}

async function sendTmuxKey(key) {
  const session = state.activeSession;
  if (!state.liveTmux || !session || state.ws?.readyState !== WebSocket.OPEN) return;
  try {
    const res = await apiFetch(apiUrl("/api/terminal/key"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session: session.name, session_id: session.session_id,
        generation: session.generation, pane_id: session.pane_id, key }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Key delivery failed");
    if (session === state.activeSession) appendTermLines(["Sent " + key]);
  } catch (error) {
    if (session === state.activeSession) appendTermLines([error.message]);
  }
}

const termHistory = { items: [], idx: 0 };

// Demo mode never opens a terminal WebSocket or shows a fake shell.
function isDemoTerminalDisabled() {
  return state.demo === null || Boolean(state.demo || state.serverDemo || state.readOnly);
}

function syncTerminalMode() {
  const disabled = isDemoTerminalDisabled();
  const notice = qs("term-demo-notice");
  const layout = qs("term-live-layout");
  const badges = qs("term-live-badges");
  const sub = qs("term-hero-sub");
  if (notice) notice.hidden = !disabled;
  if (layout) layout.hidden = disabled;
  if (badges) badges.hidden = disabled;
  if (sub) {
    sub.textContent = disabled
      ? "Host shell access is disabled in the read-only demo."
      : "Run commands on the NodeHQ host.";
  }
  if (disabled && state.ws) closeTerminal();
}

let pendingTerminal = [];

function sendTerminal(message) {
  if (isDemoTerminalDisabled()) return;
  if (state.switchingMode) return;
  if (!state.activeSession && (state.liveTmux || !state.requestedSession)) {
    showDeckToast("Select or create a session first.");
    return;
  }
  ensureTerminalWS();
  if (!state.ws) return;
  const data = JSON.stringify(message);
  if (state.activeSession && state.ws.readyState === WebSocket.OPEN) state.ws.send(data);
  else pendingTerminal.push(data);
}

function closeTerminal() {
  pendingTerminal = [];
  const ws = state.ws;
  state.ws = null;
  if (!ws || ws.readyState === WebSocket.CLOSED) return Promise.resolve();
  return new Promise(resolve => {
    const timer = setTimeout(resolve, 400);
    ws.addEventListener("close", () => { clearTimeout(timer); resolve(); }, { once: true });
    ws.close(1000, "Leaving terminal");
  });
}

function ensureTerminalWS() {
  if (isDemoTerminalDisabled()) {
    syncTerminalMode();
    return;
  }
  if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) return;
  const requested = state.requestedSession;
  if (!requested || state.ws || state.switchingMode) return;
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const params = new URLSearchParams({ session: requested.name, demo: state.demo ? "1" : "0" });
  const listRevision = jobControls.nextRevision();
  if (state.liveTmux) {
    params.set("session_id", requested.session_id);
    params.set("generation", requested.generation);
  }
  const ws = new WebSocket(proto + "//" + window.location.host + "/ws/terminal?" + params);
  state.ws = ws;
  ws.addEventListener("close", (event) => {
    if (state.ws !== ws) return;
    const queued = pendingTerminal.length;
    detachSession();
    if (!state.liveTmux) state.requestedSession = requested;
    qs("term-active-label").textContent = event.reason || "Session disconnected";
    if (queued) appendTermLines(["Connection closed before queued input could be sent."]);
    jobControls.refresh();
  });
  ws.addEventListener("message", (evt) => {
    if (state.ws !== ws) return;
    const msg = JSON.parse(evt.data);
    if (msg.type === "attached") {
      const session = { name: msg.session, mode: msg.mode, session_id: msg.session_id ?? undefined,
        generation: msg.generation ?? undefined, pane_id: msg.pane_id };
      if (!sameSession(session, requested) ||
          (state.liveTmux && (!liveIdentity(session) || !/^%[0-9]+$/.test(session.pane_id)))) {
        detachSession();
        jobControls.refresh();
        return;
      }
      state.activeSession = session;
      qs("term-ws-badge").textContent = "Connected";
      qs("term-ws-badge").classList.add("badge-active");
      qs("term-input").disabled = state.readOnly;
      state.liveTmux = !state.demo && msg.mode === "tmux";
      updateTerminalKeys(true);
      qs("term-active-label").textContent = msg.host + " · " + msg.session;
      qs("term-cwd").textContent = msg.cwd || "—";
      qs("term-mode-badge").textContent = (msg.mode || "sandbox").toUpperCase();
      if (state.liveTmux) renderTmuxPane(msg.lines || []);
      else {
        qs("term-output").replaceChildren();
        appendTermLines(msg.lines || []);
      }
      jobControls.acknowledge(msg.sessions, listRevision);
      if (state.ws !== ws) return;
      for (const data of pendingTerminal) ws.send(data);
      pendingTerminal = [];
    } else if (msg.type === "snapshot") {
      if (!state.activeSession || msg.session !== state.activeSession.name ||
          msg.pane_id !== state.activeSession.pane_id) {
        detachSession();
        jobControls.refresh();
        return;
      }
      renderTmuxPane(msg.lines || []);
    } else if (msg.type === "output") {
      appendTermLines(["$ " + msg.command, ...(msg.lines || [])]);
    } else if (msg.type === "error") {
      appendTermLines([msg.detail || "Terminal error"]);
    } else if (msg.type === "clear") {
      qs("term-output").innerHTML = "";
    }
  });
}

/* ---------- FILES + NODEHQ CHUNKED UPLOAD + CLIPBOARD ---------- */
async function sha256Hex(bytes) {
  const digest = await window.crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

async function handleNodeHQUpload() {
  if (state.readOnly) {
    qs("upload-feedback").textContent = "Read-only demo";
    return;
  }
  const input = qs("nodehq-file-input");
  const file = input.files && input.files[0];
  if (!file) { qs("upload-feedback").textContent = "Pick a file first."; return; }
  const status = qs("upload-status-badge");
  qs("upload-progress-bar").style.width = "0%";
  if (!(window.crypto && window.crypto.subtle)) {
    status.textContent = "Unavailable";
    qs("upload-feedback").textContent = "Checksummed uploads require HTTPS via tailscale serve or localhost.";
    return;
  }
  const hash = new Sha256();
  qs("upload-status-badge").textContent = "Uploading...";
  const initRes = await apiFetch(apiUrl("/api/files/upload/init"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename: file.name, total_size: file.size, chunk_size: 262144 }),
  });
  const initJson = await initRes.json().catch(() => ({}));
  if (!initRes.ok) { status.textContent = "Failed"; qs("upload-feedback").textContent = initJson.detail || "Upload init failed"; return; }

  const chunkSize = initJson.chunk_size || 262144;
  const totalChunks = Math.ceil(file.size / chunkSize);
  for (let i = 0; i < totalChunks; i++) {
    const slice = new Uint8Array(await file.slice(i * chunkSize, (i + 1) * chunkSize).arrayBuffer());
    hash.update(slice);
    const chHash = await sha256Hex(slice);
    const chRes = await apiFetch(apiUrl("/api/files/upload/chunk?upload_id=" + encodeURIComponent(initJson.upload_id) + "&index=" + i + "&sha256=" + chHash), {
      method: "POST",
      body: slice,
    });
    if (!chRes.ok) { status.textContent = "Failed"; qs("upload-feedback").textContent = "Chunk " + i + " failed"; return; }
    qs("upload-progress-bar").style.width = Math.round(((i + 1) / totalChunks) * 100) + "%";
  }

  const doneRes = await apiFetch(apiUrl("/api/files/upload/complete"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ upload_id: initJson.upload_id, sha256: hash.finishHex() }),
  });
  const doneJson = await doneRes.json().catch(() => ({}));
  if (doneRes.ok) {
    qs("upload-progress-bar").style.width = "100%";
    qs("upload-status-badge").textContent = "Verified SHA-256";
    qs("upload-feedback").textContent = "Uploaded " + doneJson.filename + " (" + fmtBytes(doneJson.size) + ")";
    fetchFiles(state.currentPath);
  } else {
    status.textContent = "Failed";
    qs("upload-feedback").textContent = doneJson.detail || "Completion failed";
  }
}

async function fetchFiles(relPath = "") {
  const res = await apiFetch(apiUrl("/api/files/list?path=" + encodeURIComponent(relPath)));
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    qs("files-list") && (qs("files-list").innerHTML = '<span class="side-k">' + escapeHtml(err.detail || ("Could not list this folder (HTTP " + res.status + ")")) + '</span>');
    return;
  }
  const data = await res.json();
  state.currentPath = data.path;
  qs("files-breadcrumbs").innerHTML = (data.breadcrumbs || [])
    .map((b, i) => (i > 0 ? '<span class="side-k">/</span>' : "") + '<button type="button" class="crumb-btn" data-path="' + escapeHtml(b.path) + '">' + escapeHtml(b.label) + "</button>")
    .join("");
  qs("files-breadcrumbs").querySelectorAll(".crumb-btn").forEach((b) => b.addEventListener("click", () => fetchFiles(b.dataset.path)));

  const entries = data.entries || [];
  qs("files-count").textContent = entries.length + (entries.length === 1 ? " item" : " items");
  qs("files-list").innerHTML = entries
    .map((e) => '<button type="button" class="file-row ' + (state.selectedFile === e.path ? "active" : "") + '" data-path="' + escapeHtml(e.path) + '" data-dir="' + (e.is_dir ? "1" : "0") + '"><span>' + (e.is_dir ? "[dir] " : "") + escapeHtml(e.name) + '</span><span class="side-k">' + (e.is_dir ? "dir" : fmtBytes(e.size)) + "</span></button>")
    .join("");
  qs("files-list").querySelectorAll(".file-row").forEach((b) => {
    b.addEventListener("click", () => (b.dataset.dir === "1" ? fetchFiles(b.dataset.path) : fetchPreview(b.dataset.path)));
  });
}

function previewUnavailable(detail) {
  qs("preview-title").textContent = "Preview unavailable";
  qs("preview-meta").textContent = detail;
  qs("preview-content").textContent = "This file could not be previewed.";
  const dl = qs("preview-download");
  dl.classList.add("hidden");
  dl.removeAttribute("href");
}

async function fetchPreview(relPath) {
  state.selectedFile = relPath;
  let d;
  try {
    const res = await apiFetch(apiUrl("/api/files/preview?path=" + encodeURIComponent(relPath)));
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      return previewUnavailable(err.detail || ("HTTP " + res.status));
    }
    d = await res.json();
  } catch {
    return previewUnavailable("Check the connection and try again.");
  }
  qs("preview-title").textContent = d.name;
  qs("preview-meta").textContent = d.path + " · " + fmtBytes(d.size);
  const dl = qs("preview-download");
  dl.href = apiUrl("/api/files/download?path=" + encodeURIComponent(relPath));
  dl.classList.remove("hidden");
  qs("preview-content").textContent = d.is_binary ? "[Binary file — click Download]" : d.content;
}

/* ---------- SCREEN VIEW & TOUCH TRACKPAD ---------- */
function setScreenEnabled(enabled) {
  state.screenEnabled = enabled;
  const card = qs("screen-unavailable");
  card.querySelector("strong").textContent = enabled ? "Live Screen Sharing not connected yet" : "Live screen control is disabled";
  card.querySelector("span").textContent = enabled
    ? "Grant macOS Screen Recording permission to NodeHQ on this Mac, then press Refresh."
    : "Set NODEHQ_ENABLE_SCREEN_CONTROL=1 on the host and restart NodeHQ to enable snapshots and pointer input.";
  if (!enabled) {
    const img = qs("screen-snapshot-img");
    if (img.dataset.blobUrl) URL.revokeObjectURL(img.dataset.blobUrl);
    delete img.dataset.blobUrl;
    img.removeAttribute("src");
    img.classList.add("hidden");
    card.classList.remove("hidden");
  }
  qs("trackpad-feedback").textContent = enabled ? "Ready" : "Disabled";
  qs("trackpad-surface").setAttribute("aria-disabled", String(!enabled));
  qs("screen-auto-btn").textContent = enabled && state.screenAuto ? "Auto: ON" : "Auto: OFF";
  qs("screen-auto-btn").setAttribute("aria-pressed", String(enabled && state.screenAuto));
  for (const id of ["screen-refresh-btn", "mob-screen-refresh-btn", "screen-auto-btn", "tp-left-btn", "tp-right-btn", "tp-scroll-up", "tp-scroll-down"]) {
    qs(id).disabled = !enabled;
  }
}

// The live server allows one capture per second. Coalesce rapid refreshes
// and keep the last frame while waiting for the next permitted capture.
const SCREEN_CAPTURE_INTERVAL_MS = 1200;
let lastScreenRequest = -Infinity;
let screenRefreshTimer = null;

let screenRefreshPending = false;
let screenRateRetries = 0;

function deferScreenRefresh() {
  if (!state.screenEnabled) return;
  screenRefreshPending = true;
  if (screenRefreshTimer !== null) return;
  const remaining = SCREEN_CAPTURE_INTERVAL_MS - (performance.now() - lastScreenRequest);
  screenRefreshTimer = setTimeout(() => {
    screenRefreshTimer = null;
    // An in-flight request schedules the pending refresh again when it finishes.
    if (state.fetchingScreen) return;
    screenRefreshPending = false;
    if (state.screenEnabled && state.activeTab === "screen") refreshScreenFrame();
  }, Math.max(0, remaining));
}

async function refreshScreenFrame() {
  if (!state.screenEnabled) return;
  if (state.fetchingScreen || performance.now() - lastScreenRequest < SCREEN_CAPTURE_INTERVAL_MS) {
    deferScreenRefresh();
    return;
  }
  if (screenRefreshTimer !== null) {
    clearTimeout(screenRefreshTimer);
    screenRefreshTimer = null;
  }
  screenRefreshPending = false;
  state.fetchingScreen = true;
  lastScreenRequest = performance.now();
  const img = qs("screen-snapshot-img");
  const card = qs("screen-unavailable");
  try {
    const res = await apiFetch("/api/screen/snapshot?demo=" + (state.demo ? "1" : "0") + "&t=" + Date.now());
    if (res.status === 429) {
      // Another viewer captured a frame. Keep this one and retry once.
      lastScreenRequest = performance.now();
      if (screenRateRetries < 1) {
        screenRateRetries += 1;
        screenRefreshPending = true;
      } else {
        screenRefreshPending = false;
      }
      if (screenRefreshTimer !== null) {
        clearTimeout(screenRefreshTimer);
        screenRefreshTimer = null;
      }
      return;
    }
    screenRateRetries = 0;
    const type = res.headers.get("content-type") || "";
    if (!res.ok || !type.startsWith("image/")) {
      img.removeAttribute("src");
      img.classList.add("hidden");
      if (card) card.classList.remove("hidden");
      return;
    }
    const blob = await res.blob();
    if (!state.screenEnabled) return;
    if (img.dataset.blobUrl) URL.revokeObjectURL(img.dataset.blobUrl);
    const url = URL.createObjectURL(blob);
    img.dataset.blobUrl = url;
    img.src = url;
    img.classList.remove("hidden");
    if (card) card.classList.add("hidden");
  } catch (e) {
    img.classList.add("hidden");
    if (card) card.classList.remove("hidden");
  } finally {
    state.fetchingScreen = false;
    if (screenRefreshPending) deferScreenRefresh();
  }
}

async function fetchScreen() {
  const res = await apiFetch(apiUrl("/api/screen/info"));
  if (!res.ok) return;
  const d = await res.json();
  if (typeof d.snapshot_enabled === "boolean" && d.snapshot_enabled !== state.screenEnabled) {
    setScreenEnabled(d.snapshot_enabled);
  }
  qs("screen-host").textContent = d.host || "Host Display";
  qs("screen-transport").textContent = d.transport || "—";
  const vnc = qs("screen-vnc-link");
  if (vnc) {
    const url = safeUrl(d.vnc_url);
    if (url) { vnc.href = url; vnc.textContent = d.vnc_label || "Open VNC"; vnc.classList.remove("hidden"); }
    else { vnc.classList.add("hidden"); vnc.setAttribute("href", "#"); }
  }
  refreshScreenFrame();
}

let trackpadRefreshTimer = null;
function scheduleTrackpadScreenRefresh() {
  clearTimeout(trackpadRefreshTimer);
  trackpadRefreshTimer = setTimeout(() => { refreshScreenFrame(); }, 150);
}

async function sendTrackpadEvent(payload) {
  if (state.readOnly) {
    const feedback = qs("trackpad-feedback");
    if (feedback) feedback.textContent = "Read-only demo";
    return;
  }
  if (!state.screenEnabled) return;
  const feedback = qs("trackpad-feedback");
  try {
    const response = await apiFetch(apiUrl("/api/screen/input"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!state.screenEnabled) return;
    const result = await response.json();
    if (!response.ok || result.applied !== true) {
      feedback.textContent = result.detail || result.message || result.error || "Pointer input was not applied.";
      return;
    }
    feedback.textContent = result.message || payload.type;
    scheduleTrackpadScreenRefresh();
  } catch (error) {
    feedback.textContent = "Pointer input failed. " + error.message;
  }
}

/* ---------- ⌘K COMMAND PALETTE & MOBILE BOTTOM ACTION SHEET ---------- */
const cmdState = { open: false, selectedIdx: 0, filtered: [], deviceId: null };

function fleetDevices() {
  return (lastFleet && lastFleet.devices) || [];
}

function findFleetDevice(id) {
  return fleetDevices().find((d) => d.id === id) || null;
}

let deckToastTimer = null;
function showDeckToast(msg) {
  const toast = qs("deck-toast");
  if (!toast) return;
  toast.textContent = msg;
  toast.classList.remove("hidden");
  clearTimeout(deckToastTimer);
  deckToastTimer = setTimeout(() => toast.classList.add("hidden"), 2600);
}

function deviceAddress(d) {
  for (const v of [d.tailscale_ip, d.ip, d.lan_ip]) {
    const s = String(v ?? "").trim();
    if (s && s !== "—" && s !== "-") return s;
  }
  return "";
}

function canCopySSH(d) {
  return d && deviceKind(d) === "compute" && /^(?:[0-9.]+|[0-9a-f:]+)$/i.test(d.tailscale_ip || d.ip || "");
}

async function copySSH(d) {
  if (!canCopySSH(d) || matchMedia("(max-width: 640px)").matches) return;
  // Only copy a single host argument, even when a device has a custom name.
  const host = [d.hostname, deviceAddress(d)].find((value) =>
    typeof value === "string" && /^[a-z0-9:][a-z0-9.:-]*$/i.test(value) &&
    !["unknown", "localhost", "127.0.0.1", "::1"].includes(value.toLowerCase()));
  if (!host) { showDeckToast("No SSH address available for " + d.name); return; }
  const command = "ssh " + host;
  try {
    await navigator.clipboard.writeText(command);
    showDeckToast("Copied " + command);
  } catch {
    showDeckToast("Clipboard unavailable. Command: " + command);
  }
}

async function copyDeviceAddress(d) {
  const addr = deviceAddress(d);
  if (!addr) { showDeckToast("No address available for " + d.name); return; }
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(addr);
    else {
      const ta = document.createElement("textarea");
      ta.value = addr; ta.setAttribute("readonly", "");
      ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      document.execCommand("copy"); ta.remove();
    }
    showDeckToast("Copied " + d.name + " address: " + addr);
  } catch (e) {
    showDeckToast(d.name + " address: " + addr);
  }
}

function toggleStar(id) {
  const next = readStars();
  const idx = next.indexOf(id);
  if (idx >= 0) next.splice(idx, 1); else next.push(id);
  writeStars(next);
  if (lastFleet) renderFleet(lastFleet);
  return idx < 0;
}

function findTopologyNode(topo, deviceId, dev) {
  const nodes = topo?.nodes || [];
  const exact = nodes.find((x) => x.id === deviceId);
  if (exact) return exact;
  if (!dev) return null;
  if (fleetDevices().filter((x) => x.name === dev.name).length !== 1) return null;
  const labelMatches = nodes.filter((x) => x.label === dev.name);
  return labelMatches.length === 1 ? labelMatches[0] : null;
}

function focusConstellationNode(deviceId) {
  switchTab("constellation");
  const apply = () => {
    const topo = state.lastTopology;
    const dev = findFleetDevice(deviceId);
    const n = findTopologyNode(topo, deviceId, dev);
    if (n) {
      qs("focus-node-title").textContent = n.label;
      qs("focus-node-sub").textContent = n.sub + " · Status: " + statusLabel(n.status);
    } else if (dev) {
      qs("focus-node-title").textContent = dev.name;
      const label = dev.status === "not_joined" ? statusLabel(dev.status) : dev.status_label || statusLabel(dev.status);
      qs("focus-node-sub").textContent = (dev.role || dev.os || "") + " · Status: " + label;
    }
    document.querySelectorAll("#constellation-svg .const-node").forEach((g) => {
      g.classList.toggle("const-node-focus", Boolean(n) && g.dataset.nodeId === n.id);
    });
    return Boolean(n) || Boolean(qs("focus-node-title"));
  };
  apply();
  setTimeout(apply, 400);
  setTimeout(apply, 1200);
}

const DEVICE_TAB_INFO = {
  "local-ai": { title: "Live Local AI", sub: "Generation speed and estimated 24h savings" },
  terminal: { title: "Host Terminal", sub: "Open a session on the NodeHQ host" },
  files: { title: "Host Files & Clipboard", sub: "Open the NodeHQ host’s share" },
  screen: { title: "Screen & Trackpad", sub: "Live display & touch pointer bridge" },
  services: { title: "Services", sub: "Local service health and controls" },
};

function deviceKind(d) {
  const id = String(d.id || "").toLowerCase();
  const blob = [id, d.os, d.role, d.hostname].map((x) => String(x || "").toLowerCase()).join(" ");
  if (d.is_self) return "host";
  if (/iphone|ipad|ipados|android|mobile|\bios\b/.test(blob)) return "mobile";
  if (id === "gaming-pc" || d.status === "not_joined") return "lan";
  return "compute";
}

function deviceTabs(d) {
  const kind = deviceKind(d);
  if (kind === "host") return state.localAIHidden ? ["terminal", "screen", "services"] : ["local-ai", "terminal", "screen", "services"];
  return kind === "lan" ? [] : ["files"];
}

function wakeAction(d) {
  const target = d.wol_id || d.id;
  return {
    id: "wake:" + target,
    title: "Wake " + d.name + " (Wake-on-LAN)",
    sub: "Send allowlisted magic packet to " + d.name,
    category: "WoL",
    run: () => { switchTab("constellation"); triggerWoL(target); },
  };
}

function getDeviceActions(d) {
  const items = [];
  if (d.wol_eligible && !state.readOnly) items.push(wakeAction(d));
  items.push({
    id: "map",
    title: "View on Tailnet Constellation",
    sub: "Open the map and focus " + d.name,
    category: "Map",
    run: () => focusConstellationNode(d.id),
  });
  if (canCopySSH(d) && !matchMedia("(max-width: 640px)").matches) items.push({ id: "copy-ssh", title: "Copy SSH", sub: "Copy a command for this peer", category: "Copy", run: () => copySSH(d) });
  deviceTabs(d).forEach((tab) => {
    const info = DEVICE_TAB_INFO[tab];
    if (info) items.push({ id: "open:" + tab, title: info.title, sub: info.sub, category: "Open", run: () => switchTab(tab) });
  });
  const addr = deviceAddress(d);
  items.push({
    id: "copy-address",
    title: "Copy Address",
    sub: addr ? "Copy " + addr + " to the clipboard" : "No address available",
    category: "Copy",
    run: () => copyDeviceAddress(d),
  });
  const starred = readStars().includes(d.id);
  items.push({
    id: starred ? "unstar" : "star",
    title: (starred ? "Unstar " : "Star ") + d.name,
    sub: starred ? "Remove from starred devices" : "Pin to the top of Connections",
    category: "Star",
    run: () => { const now = toggleStar(d.id); showDeckToast((now ? "Starred " : "Unstarred ") + d.name); },
  });
  return items;
}

function setDeviceMenuHeader(d) {
  showUpdates(d, apiUrl);
  const head = qs("cmd-device-head");
  const title = qs("cmd-dialog-title");
  if (!head) return;
  if (!d) {
    head.classList.add("hidden");
    for (const id of ["cmd-device-name", "cmd-device-sub", "cmd-device-meta"]) qs(id).textContent = "";
    qs("cmd-sheet").classList.remove("device-scoped");
    if (title) title.textContent = "NodeHQ Quick Actions";
    qs("cmd-filter-input").placeholder = "Search devices, views, or actions...";
    return;
  }
  const status = d.status_label || d.status || "";
  const sub = [d.role || d.os, status].filter(Boolean).join(" · ");
  qs("cmd-device-name").textContent = d.name;
  qs("cmd-device-times").innerHTML = deviceTimesHTML(d, true);
  qs("cmd-device-sub").innerHTML = '<span class="status-dot ' + dotClassFor(d.status) + '"></span><span>' + escapeHtml(sub) + "</span>";
  const addr = deviceAddress(d);
  const conn = d.status === "not_joined" ? "Not on Tailscale" : (d.status_label || d.status || "");
  qs("cmd-device-meta").textContent = (addr ? "Address " + addr : "No Tailscale address") + (conn && conn !== status ? " · " + conn : "");
  head.classList.remove("hidden");
  qs("cmd-sheet").classList.add("device-scoped");
  if (title) title.textContent = d.name + " options";
  qs("cmd-filter-input").placeholder = "Search " + d.name + " actions...";
}

function openDeviceMenu(deviceId) {
  const d = findFleetDevice(deviceId);
  if (d && retainedOnly(d)) return;
  if (!d) { openCmdPalette(); return; }
  cmdState.deviceId = d.id;
  cmdState.open = true;
  cmdState.selectedIdx = 0;
  qs("cmd-filter-input").value = "";
  setDeviceMenuHeader(d);
  renderCmdList();
  qs("cmd-modal").classList.remove("hidden");
  focusCmdInput();
}

function refreshOpenMenu() {
  if (!cmdState.open) return;
  const id = cmdState.deviceId;
  if (id) {
    const device = findFleetDevice(id);
    if (!device || retainedOnly(device)) {
      closeCmdPalette();
      focusFleetDevice(id, "[data-menu-device]");
      return;
    }
    setDeviceMenuHeader(device);
  }
  const focused = qs("cmd-list").contains(document.activeElement);
  const previous = cmdState.filtered[cmdState.selectedIdx];
  renderCmdList();
  // Keep the same action selected. If it disappeared, select nothing so
  // Enter cannot run a different action, such as Wake.
  const index = previous ? cmdState.filtered.findIndex(a => a.title === previous.title && a.category === previous.category) : -1;
  cmdState.selectedIdx = index;
  qs("cmd-list").querySelectorAll(".cmd-item").forEach((b) => b.classList.toggle("selected", Number(b.dataset.cmdIdx) === index));
  if (focused) qs("cmd-filter-input").focus();
}

function focusCmdInput() {
  // On touch screens, focusing pops the keyboard and can zoom/shift the sheet.
  if (window.matchMedia && window.matchMedia("(pointer: coarse)").matches) return;
  qs("cmd-filter-input").focus();
}

function getQuickActions() {
  const actions = [
    { title: "Jump to Screen & Trackpad", sub: "Live display & touch pointer bridge", category: "View", run: () => switchTab("screen") },
    ...(state.readOnly ? [] : [{ title: "Run Local AI Throughput Test", sub: "Benchmark active model tok/s & draft accept", category: "Local AI", run: () => { switchTab("local-ai"); runSpeedTest(); } }]),
    { title: "Jump to Connections Home", sub: "Fleet overview & quick controls", category: "View", run: () => switchTab("connections") },
    { title: "Jump to Live Local AI Dashboard", sub: "Generation speed and estimated 24h savings", category: "View", run: () => switchTab("local-ai") },
    { title: "Jump to Tailnet Constellation Map", sub: "Direct vs DERP links & ping sparklines", category: "View", run: () => switchTab("constellation") },
    ...fleetDevices().filter((d) => d.wol_eligible && !state.readOnly).map((d) => ({
      title: "Wake " + d.name + " (Wake-on-LAN)",
      sub: "Send allowlisted magic packet to " + d.name,
      category: "WoL",
      run: () => { switchTab("constellation"); triggerWoL(d.wol_id || d.id); },
    })),
    { title: "Jump to Files & Clipboard", sub: "SHA-256 chunked upload & clipboard sync", category: "Files", run: () => switchTab("files") },
    { title: "Jump to Terminal & tmux", sub: isDemoTerminalDisabled() ? "Turned off in the read-only demo" : "WebSocket session with touch modifier bar", category: "View", run: () => switchTab("terminal") },
    { title: "Jump to Services", sub: "Local service health and controls", category: "View", run: () => switchTab("services") },
    { title: "Switch Theme", sub: "Cycle Glacier, Slate and Dusk", category: "View", run: cycleTheme },
    { title: "Refresh", sub: "Reload the Connections overview", category: "View", run: () => switchTab("connections") },
    ...state.serverDemo ? [] : [{ title: state.demo ? "Switch to Live Mode" : "Switch to Demo Mode", sub: "Toggle simulated Demo vs live host", category: "Mode", run: () => setDemoMode(!state.demo) }],
  ];
  return state.localAIHidden ? actions.filter((a) => !/Local AI/.test(a.title)) : actions;
}

function renderCmdList({ preserveSelection = false } = {}) {
  const selectedId = cmdState.filtered[cmdState.selectedIdx]?.id;
  const q = (qs("cmd-filter-input").value || "").trim().toLowerCase();
  const scoped = cmdState.deviceId ? findFleetDevice(cmdState.deviceId) : null;
  const all = scoped ? getDeviceActions(scoped) : getQuickActions();
  cmdState.filtered = q ? all.filter((a) => (a.title + " " + a.sub + " " + a.category).toLowerCase().includes(q)) : all;
  // A removed action leaves no selection. Enter must stay inert until the user selects again.
  if (preserveSelection) cmdState.selectedIdx = cmdState.filtered.findIndex(a => a.id === selectedId);
  const html = cmdState.filtered
    .map((a, idx) => '<button type="button" class="cmd-item ' + (idx === cmdState.selectedIdx ? "selected" : "") + '" data-cmd-idx="' + idx + '"><div class="cmd-item-main"><span class="cmd-item-title">' + escapeHtml(a.title) + '</span><span class="cmd-item-sub">' + escapeHtml(a.sub) + '</span></div><span class="cmd-item-cat mono">' + escapeHtml(a.category) + "</span></button>")
    .join("") || '<p class="cmd-empty" role="status">No matching actions</p>';
  if (qs("cmd-list").innerHTML === html) return;
  qs("cmd-list").innerHTML = html;
  qs("cmd-list").querySelectorAll(".cmd-item").forEach((b) => b.addEventListener("click", () => executeCmd(Number(b.dataset.cmdIdx))));
}

function openCmdPalette() {
  cmdState.deviceId = null;
  setDeviceMenuHeader(null);
  cmdState.open = true;
  cmdState.selectedIdx = 0;
  qs("cmd-filter-input").value = "";
  renderCmdList();
  qs("cmd-modal").classList.remove("hidden");
  focusCmdInput();
}

function closeCmdPalette() {
  showUpdates(null);
  cmdState.open = false;
  cmdState.filtered = [];
  cmdState.deviceId = null;
  qs("cmd-list").innerHTML = "";
  setDeviceMenuHeader(null);
  qs("cmd-modal").classList.add("hidden");
}

function executeCmd(idx) {
  const item = cmdState.filtered[idx];
  if (!item) return;
  closeCmdPalette();
  item.run();
}

async function setDemoMode(demo) {
  if (state.serverDemo || demo === state.demo) return;
  if (state.switchingMode) return;
  state.switchingMode = true;
  await closeTerminal();
  const url = new URL(location.href);
  url.searchParams.set("demo", demo ? "1" : "0");
  history.replaceState({ tab: state.activeTab }, "", url);
  location.reload();
}

async function init() {
  qs("connection-retry").addEventListener("click", () => location.reload());
  try {
    const meta = await apiFetch("/api/meta");
    if (!meta.ok) throw new Error("Metadata unavailable");
    const config = await meta.json();
    if (typeof config.demo_mode !== "boolean") throw new Error("Invalid mode");
    state.serverDemo = config.demo_mode;
    state.readOnly = config.read_only === true;
    state.demo = state.serverDemo || demoRequested(new URLSearchParams(location.search));
    document.body.classList.toggle("read-only-demo", state.readOnly);
    if (state.readOnly) {
      ["quick-upload-btn", "nodehq-upload-btn", "clipboard-push-btn", "clipboard-pull-btn", "run-speedtest-btn", "side-speedtest-btn", "wol-device-btn"].forEach((id) => {
        const el = qs(id);
        if (el) {
          el.disabled = true;
          el.title = "Unavailable in the read-only demo";
        }
      });
      ["nodehq-file-input", "clipboard-input", "term-input", "new-session-name", "side-model-select", "local-ai-model-select"].forEach((id) => {
        const el = qs(id);
        if (el) el.disabled = true;
      });
    }
    setScreenEnabled(state.demo || config.screen_control_enabled === true);
    state.liveTmux = !state.demo && config.terminal_mode === "tmux";
    if (state.liveTmux) detachSession();
    else state.requestedSession = { name: state.demo ? "local-ai" : "host" };
    document.querySelectorAll("[data-blender]").forEach(el => {
      el.hidden = !(state.demo || config.blender_configured);
    });
    applyLocalAIVisibility({ configured: config.local_ai_configured === true, label: config.local_llm_label });
    updateTerminalKeys(false);
    syncTerminalMode();
  } catch {
    if (!requestErrors.has("/api/meta")) setRequestError("/api/meta", "Invalid server metadata. Check the NodeHQ service and reload.");
    qs("side-tailnet-meta").textContent = "Disconnected";
    qs("mode-label").textContent = "Disconnected";
    return;
  }
  syncDemoUI();
  initActivity({ apiUrl, demo: state.demo, fleetDevices });
  updateClocks();
  setInterval(updateClocks, 15000);
  setInterval(pollLiveFleet, 30000);
  document.addEventListener("visibilitychange", pollLiveFleet);

  document.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  qs("fleet-grid").addEventListener("click", openDeviceQR);
  qs("demo-toggle").addEventListener("click", () => setDemoMode(!state.demo));
  qs("switch-to-demo-btn").addEventListener("click", () => setDemoMode(true));

  qs("theme-cycle-btn").addEventListener("click", cycleTheme);
  qs("mob-theme-btn").addEventListener("click", cycleTheme);
  qs("quick-upload-btn").addEventListener("click", () => switchTab("files"));
  qs("side-open-local-ai").addEventListener("click", () => switchTab("local-ai"));
  qs("side-refresh-btn").addEventListener("click", () => { fetchFleet(); fetchLocalAI(); fetchServices(); jobControls.refresh(); });
  document.querySelectorAll(".view-switch-btn").forEach((btn) => {
    btn.addEventListener("click", () => setView(btn.dataset.view));
  });
  if (qs("refresh-btn")) qs("refresh-btn").addEventListener("click", () => {
    const btn = qs("refresh-btn");
    btn.classList.remove("spin");
    void btn.offsetWidth;
    btn.classList.add("spin");
    fetchFleet(); fetchLocalAI(); fetchServices(); jobControls.refresh();
  });
  document.querySelectorAll("#jobs-strip [data-jump]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.jump));
  });

  qs("side-blender-card").addEventListener("click", () => switchTab("services"));
  qs("side-constellation-card").addEventListener("click", () => switchTab("constellation"));

  qs("side-model-select").addEventListener("change", (e) => handleModelSwitch(e.target.value));
  qs("local-ai-model-select").addEventListener("change", (e) => handleModelSwitch(e.target.value));
  qs("side-speedtest-btn").addEventListener("click", runSpeedTest);
  qs("run-speedtest-btn").addEventListener("click", runSpeedTest);
  qs("wol-device-btn").addEventListener("click", () => { const id = qs("wol-device-btn").dataset.wolId; if (id) triggerWoL(id); });

  // Command palette / Mobile Action Sheet bindings
  qs("cmd-open-btn").addEventListener("click", openCmdPalette);
  const mobBottomSearch = qs("mob-bottom-search-btn");
  if (mobBottomSearch) mobBottomSearch.addEventListener("click", openCmdPalette);
  const mobScreenRefresh = qs("mob-screen-refresh-btn");
  if (mobScreenRefresh) mobScreenRefresh.addEventListener("click", refreshScreenFrame);
  const mobScreenKeys = qs("mob-screen-keyboard-btn");
  if (mobScreenKeys) mobScreenKeys.addEventListener("click", () => {
    switchTab("terminal");
    if (!isDemoTerminalDisabled()) {
      const t = qs("term-input");
      if (t) t.focus();
    }
  });
  closeCmdPalette();
  window.addEventListener("pageshow", () => { if (!cmdState.open) closeCmdPalette(); });
  let constResizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(constResizeTimer);
    constResizeTimer = setTimeout(() => {
      if (state.activeTab === "constellation" && state.lastTopology) renderTopology(state.lastTopology);
    }, 120);
  });
  qs("cmd-close-btn").addEventListener("click", closeCmdPalette);
  qs("cmd-modal").addEventListener("click", (e) => { if (e.target === qs("cmd-modal")) closeCmdPalette(); });
  qs("cmd-filter-input").addEventListener("input", () => { cmdState.selectedIdx = 0; renderCmdList(); });
  document.addEventListener("keydown", (e) => {
    if (qs("settings-dialog")?.open || qs("history-sheet").open) return;
    if (qs("stop-sheet").open) return;
    if (qs("clipboard-editor")?.open || qs("activity-sheet").open) return;
    if (document.querySelector(".qr-sheet[open]")) return;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      cmdState.open && !cmdState.deviceId ? closeCmdPalette() : openCmdPalette();
      return;
    }
    if (!cmdState.open) return;
    if (e.key === "Escape") { e.preventDefault(); closeCmdPalette(); }
    else if (e.key === "ArrowDown" && cmdState.filtered.length) { e.preventDefault(); cmdState.selectedIdx = (cmdState.selectedIdx + 1) % cmdState.filtered.length; renderCmdList(); }
    else if (e.key === "ArrowUp" && cmdState.filtered.length) { e.preventDefault(); cmdState.selectedIdx = (Math.max(0, cmdState.selectedIdx) - 1 + cmdState.filtered.length) % cmdState.filtered.length; renderCmdList(); }
    else if (e.key === "Enter") { e.preventDefault(); executeCmd(cmdState.selectedIdx); }
  });

  // Terminal & Modifier Bar
  qs("term-input-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const inp = qs("term-input"), cmd = inp.value.trim();
    if (!cmd) return;
    if (termHistory.items[termHistory.items.length - 1] !== cmd) termHistory.items.push(cmd);
    termHistory.idx = termHistory.items.length;
    if (isDemoTerminalDisabled()) {
      showDeckToast("Read-only demo");
      return;
    }
    const outgoing = !state.liveTmux && state.armedMods.has("Ctrl") && cmd.toLowerCase() === "l" ? "clear" : cmd;
    sendTerminal({ type: "input", data: outgoing });
    state.armedMods.clear();
    document.querySelectorAll(".mod-btn[data-mod]").forEach((b) => b.setAttribute("aria-pressed", "false"));
    inp.value = "";
  });
  qs("new-session-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const inp = qs("new-session-name");
    if (isDemoTerminalDisabled()) {
      showDeckToast("Read-only demo");
      return;
    }
    const button = e.currentTarget.querySelector("button");
    if (button.disabled) return;
    button.disabled = true;
    const revision = ++selectionRevision;
    const listRevision = jobControls.nextRevision();
    const name = inp.value;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 10000);
    try {
      const res = await apiFetch(apiUrl("/api/terminal/sessions"), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim() }), signal: controller.signal,
      });
      if (!res.ok) throw new Error();
      const data = await res.json();
      controller.signal.throwIfAborted();
      if (!data.session?.name || (state.liveTmux && !liveIdentity(data.session))) throw new Error();
      if (state.switchingMode) return;
      if (revision !== selectionRevision) {
        jobControls.reconcile();
        return;
      }
      if (inp.value === name) inp.value = "";
      const listed = jobControls.applyCreation(data.sessions, listRevision);
      if (!listed || !data.sessions.some(s => sameSession(s, data.session))) {
        if (state.liveTmux) detachSession();
        showDeckToast("Session created. Refreshing the list…");
        jobControls.reconcile();
        return;
      }
      selectSession(data.session);
    } catch {
      if (!state.switchingMode) {
        if (revision === selectionRevision) showDeckToast("Couldn’t confirm creation. Check the session list.");
        jobControls.reconcile();
      }
    } finally {
      clearTimeout(timer);
      button.disabled = false;
    }
  });
  document.querySelectorAll(".chip-btn").forEach((b) => {
    b.addEventListener("click", () => {
      if (isDemoTerminalDisabled()) {
        showDeckToast("Read-only demo");
        return;
      }
      sendTerminal({ type: "input", data: b.dataset.cmd });
    });
  });
  document.querySelectorAll(".mod-btn[data-mod]").forEach((b) => {
    b.addEventListener("click", () => {
      if (state.liveTmux) return;
      const m = b.dataset.mod;
      if (state.armedMods.has(m)) state.armedMods.delete(m); else state.armedMods.add(m);
      b.setAttribute("aria-pressed", state.armedMods.has(m) ? "true" : "false");
    });
  });
  document.querySelectorAll(".mod-btn[data-tmux-key]").forEach((b) => {
    b.addEventListener("click", () => {
      const inp = qs("term-input");
      if (state.liveTmux) { sendTmuxKey(b.dataset.tmuxKey); return; }
      const sp = b.dataset.special;
      if (sp === "Esc") { inp.value = ""; termHistory.idx = termHistory.items.length; }
      else if (sp === "Tab") {
        const cmds = [...document.querySelectorAll(".chip-btn[data-cmd]:not([hidden])")].map(btn => btn.dataset.cmd);
        cmds.push("clear");
        const cur = inp.value.trim().toLowerCase();
        const hit = cur ? cmds.find((c) => c.startsWith(cur) && c !== cur) : null;
        if (hit) inp.value = hit;
      } else if (sp === "Up" || sp === "Down") {
        if (termHistory.items.length) {
          termHistory.idx = Math.max(0, Math.min(termHistory.items.length, termHistory.idx + (sp === "Up" ? -1 : 1)));
          inp.value = termHistory.idx < termHistory.items.length ? termHistory.items[termHistory.idx] : "";
        }
      }
      inp.focus();
    });
  });

  // Files & Clipboard
  qs("nodehq-upload-btn").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try { await handleNodeHQUpload(); }
    catch (error) {
      qs("upload-status-badge").textContent = "Failed";
      qs("upload-feedback").textContent = error.message || "Upload interrupted";
    } finally { button.disabled = false; }
  });
  syncClipboardVisibility = initClipboard({ state, apiFetch, apiUrl, showDeckToast });
  syncTransfersMode = initTransfers({ state, apiUrl, onDelivered: () => fetchFiles(state.currentPath) });
  syncTransfersMode();
  initSettingsSheet({
    state,
    apiFetch,
    apiUrl,
    showDeckToast,
    onSaved: async () => {
      await fetchFleet();
      if (state.activeTab === "constellation") await fetchTopology();
    },
  });

  // Screen & Touch Trackpad
  qs("screen-refresh-btn").addEventListener("click", refreshScreenFrame);
  qs("screen-auto-btn").addEventListener("click", () => {
    state.screenAuto = !state.screenAuto;
    qs("screen-auto-btn").textContent = state.screenAuto ? "Auto: ON" : "Auto: OFF";
    qs("screen-auto-btn").setAttribute("aria-pressed", state.screenAuto ? "true" : "false");
  });
  const tp = qs("trackpad-surface");
  let lastPt = null;
  tp.addEventListener("pointerdown", (e) => { lastPt = { x: e.clientX, y: e.clientY }; });
  tp.addEventListener("pointercancel", () => { lastPt = null; });
  tp.addEventListener("pointerleave", () => { lastPt = null; });
  tp.addEventListener("pointerup", (e) => {
    if (!lastPt) return;
    const dx = Math.round(e.clientX - lastPt.x), dy = Math.round(e.clientY - lastPt.y);
    lastPt = null;
    if (Math.abs(dx) < 5 && Math.abs(dy) < 5) sendTrackpadEvent({ type: "click" });
    else sendTrackpadEvent({ type: "move", dx, dy });
  });
  qs("tp-left-btn").addEventListener("click", () => sendTrackpadEvent({ type: "click" }));
  qs("tp-right-btn").addEventListener("click", () => sendTrackpadEvent({ type: "right_click" }));
  qs("tp-scroll-up").addEventListener("click", () => sendTrackpadEvent({ type: "scroll", dx: 0, dy: -120 }));
  qs("tp-scroll-down").addEventListener("click", () => sendTrackpadEvent({ type: "scroll", dx: 0, dy: 120 }));

  setInterval(() => {
    if (state.screenEnabled && state.screenAuto && state.activeTab === "screen") refreshScreenFrame();
  }, 3000);
  document.body.classList.add("dashboard-ready");
  switchTab("connections");
  if (history.state?.tab && qs("panel-" + history.state.tab)) switchTab(history.state.tab);
  setInterval(() => {
    if (document.hidden) return;
    if (["connections", "terminal"].includes(state.activeTab)) jobControls.refresh();
    if (["connections", "services"].includes(state.activeTab) && !qs("job-blender").hidden &&
        !qs("services-grid").contains(document.activeElement)) fetchServices();
  }, 15000);
  setInterval(() => {
    if (!state.localAIHidden && (state.activeTab === "connections" || state.activeTab === "local-ai")) fetchLocalAI();
    if (state.activeTab === "constellation") fetchTopology();
  }, 2500);
}

window.addEventListener("hashchange", () => { handledDeviceHash = null; focusDeviceFromHash(); });
init();
