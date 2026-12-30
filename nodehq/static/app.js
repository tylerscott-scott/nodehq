import { initClipboard } from "./clipboard.js";
import { liveDeviceSlug, showDeviceQR } from "./qr.js";
import { initTransfers } from "./transfers.js";
import { Sha256 } from "./sha256.js";
import { helperStats, pauseHelpers, readFleetResponse, startStatsRequest, watchHelpers } from "./helper-stats.js";

const state = {
  activeTab: "connections",
  serverDemo: false,
  readOnly: false,
  demo: null,
  themes: ["theme-glacier", "theme-slate", "theme-dusk"],
  themeIdx: 0,
  ws: null,
  activeSession: "local-ai",
  armedMods: new Set(),
  currentPath: "",
  selectedFile: null,
  screenAuto: true,
  lastTopology: null,
  selectedNodeId: null,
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
const globalErrors = new Set();
const latestRequests = new Map();
let tabVisit = 0;

function setRequestError(path, message, global = false) {
  if (global) globalErrors.add(path);
  else globalErrors.delete(path);
  if (message) requestErrors.set(path, message);
  else requestErrors.delete(path);
  const first = requestErrors.get("/api/meta") || requestErrors.get(globalErrors.values().next().value) ||
    requestErrors.get("/api/fleet") || requestErrors.values().next().value;
  qs("connection-message").textContent = first || "";
  qs("connection-error").hidden = !first;
  syncDemoUI();
}

async function apiFetch(url, options) {
  const path = url.split("?")[0];
  const core = path === "/api/meta" || path === "/api/fleet";
  // Actions report ordinary failures at their controls. A panel load may
  // raise a banner only during this visit. Access errors always survive navigation.
  const background = (path === "/api/services" && !["connections", "services"].includes(state.activeTab)) ||
    (path === "/api/local-ai" && !["connections", "local-ai"].includes(state.activeTab));
  const local = background || !!options?.method || path.startsWith("/api/clipboard") ||
    path === "/api/files/preview" || path === "/api/screen/snapshot";
  const visit = tabVisit;
  const token = Symbol();
  latestRequests.set(path, token);
  const current = () => latestRequests.get(path) === token && (core || visit === tabVisit);
  try {
    const res = await fetch(url, options);
    if ((path === "/api/screen/snapshot" || path === "/api/screen/input") &&
        res.status === 403 && res.headers.get("X-Screen-Status") === "disabled") {
      if (current()) {
        setScreenEnabled(false);
        setRequestError(path, "");
      }
    } else if (path === "/api/local-ai/speedtest" && res.status === 503) {
      // The throughput test reports an unavailable model server inline.
      if (current() && !globalErrors.has(path)) setRequestError(path, "");
    } else if (!res.ok && (path === "/api/meta" || res.status === 401 || res.status === 403 || res.status >= 500)) {
      const body = await res.clone().json().catch(() => ({}));
      // Access failures survive navigation, but not a newer request for the same endpoint.
      if (latestRequests.get(path) !== token) return res;
      const auth = res.status === 401 || res.status === 403;
      const setup = res.status === 503 && body.detail === "No authentication credentials configured";
      if (!auth && !setup && (local || !current() || globalErrors.has(path))) return res;
      const hint = setup ? "Run nodehq init on the host to configure access, or start the preview with NODEHQ_DEMO=1 NODEHQ_ALLOW_NO_AUTH=1 python -m nodehq."
        : auth ? "Open the Serve URL with an allowed Tailscale account and check access settings."
        : "Check the NodeHQ service and its configuration, then reload.";
      setRequestError(path, (auth ? "Access denied" : "Request failed") + " (" + res.status + "). " +
        (body.detail ? body.detail + ". " : "") + hint, auth || setup);
    } else if (res.ok && current()) {
      setRequestError(path, "");
    }
    return res;
  } catch (error) {
    if (!local && current() && !globalErrors.has(path)) {
      setRequestError(path, "Connection failed. Check that NodeHQ is running and your device is connected, then reload.");
    }
    throw error;
  } finally {
    if (latestRequests.get(path) === token) latestRequests.delete(path);
  }
}

function fmtBytes(b) {
  if (b < 1024) return b + " B";
  if (b < 1024 * 1024) return (b / 1024).toFixed(1) + " KB";
  return (b / (1024 * 1024)).toFixed(1) + " MB";
}

function apiUrl(path) {
  const sep = path.includes("?") ? "&" : "?";
  return path + sep + "demo=" + (state.demo ? "1" : "0");
}

function updateClocks() {
  const s = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  if (qs("top-clock")) qs("top-clock").textContent = s;
}

function syncDemoUI() {
  const btn = qs("demo-toggle");
  const disconnected = state.demo === null || requestErrors.has("/api/fleet") ||
    [...requestErrors.values()].some(message => message.startsWith("Access denied"));
  const active = lastFleet?.tailnet && lastFleet.tailnet !== "unavailable" &&
    lastFleet.devices?.some(device => device.is_self && device.status === "online");
  const dot = disconnected ? "dot-gray" : state.demo ? "dot-amber" : active ? "dot-green" : "dot-gray";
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
      line: "#0066D6",
      fill: "#007AFF",
      dotStroke: "#ffffff",
      grid: "rgba(11,27,51,0.12)",
      axis: "#334155",
      waiting: "#334155",
      baseline: "#0369A1",
      baselineText: "#075985",
      direct: "#0066D6",
      relay: "#0284C7",
      labelBg: "rgba(255,255,255,0.92)",
      labelText: "#0B1B33",
      unlinked: "rgba(11,27,51,0.35)",
      nodeFill: "rgba(255,255,255,0.88)",
      nodeText: "#0B1B33",
      nodeSub: "#334155",
      online: "#10B981",
      idle: "#a65a00",
      offline: "#64748B",
    };
  }
  return {
    line: "#6ee7b7",
    fill: "#6ee7b7",
    dotStroke: "#1b1428",
    grid: "rgba(255,255,255,0.12)",
    axis: "rgba(255,255,255,0.55)",
    waiting: "rgba(255,255,255,0.6)",
    baseline: "#8bd1ff",
    baselineText: "#c5e4ff",
    direct: "#6ee7b7",
    relay: "#8bd1ff",
    labelBg: "rgba(16,12,28,0.82)",
    labelText: "#fff",
    unlinked: "rgba(255,255,255,0.25)",
    nodeFill: "rgba(255,255,255,0.14)",
    nodeText: "#fff",
    nodeSub: "rgba(255,255,255,0.65)",
    online: "#4ade80",
    idle: "#fbbf24",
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
    renderMintSpark(qs("side-spark-gen"), state.lastLocalAI.history || []);
    const perf = state.lastLocalAI.performance || {};
    renderHistoryChart(state.lastLocalAI.history || [], perf.baseline_tps);
  }
  if (state.activeTab === "constellation" && state.lastTopology) renderTopology(state.lastTopology);
}

let syncClipboardVisibility;
let syncTransfersMode;

function switchTab(tabName) {
  if (tabName === "local-ai" && state.localAIHidden) tabName = "connections";
  // Leaving cancels an unresolved link. A subsequent hashchange requests a new one.
  if (state.activeTab === "connections" && tabName !== "connections") handledDeviceHash = location.hash;
  if (tabName !== state.activeTab) {
    if (state.activeTab === "terminal") rememberTranscript();
    document.querySelector(".deck-body").scrollTop = 0;
    tabVisit++;
    clearFeedback();
    for (const path of requestErrors.keys()) {
      if (!globalErrors.has(path) && path !== "/api/meta" && path !== "/api/fleet") setRequestError(path, "");
    }
  }
  state.activeTab = tabName;
  document.querySelectorAll("[data-tab]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.dataset.panel === tabName);
  });

  if (tabName === "connections") { fetchFleet(); fetchLocalAI(); fetchServices(); }
  if (tabName === "local-ai") fetchLocalAI();
  if (tabName === "constellation") {
    // SVG text has no measurable bounds while the panel is hidden.
    if (state.lastTopology) renderTopology(state.lastTopology);
    fetchTopology();
  }
  if (tabName === "terminal") {
    syncTerminalMode();
    ensureTerminalWS();
    if (!isDemoTerminalDisabled()) restoreTranscript();
  }
  if (tabName === "files") fetchFiles(state.currentPath);
  syncClipboardVisibility?.();
  syncTransfersMode?.();
  if (tabName === "screen") fetchScreen();
  if (tabName === "services") fetchServices();
}

/* ---------- CONNECTIONS HOME (Apple Liquid Glass Squircle Cards) ---------- */
function dotClassFor(status) {
  if (status === "online") return "dot-green";
  if (status === "idle" || status === "degraded" || status === "stalled") return "dot-amber";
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

function actionButtons(d) {
  const id = escapeHtml(d.id);
  const tabs = deviceTabs(d);
  let html = '<div class="hw-acts">';
  if (tabs.includes("terminal")) html += '<button type="button" class="hw-act" data-jump="terminal">Host Terminal</button>';
  else if (canCopySSH(d)) html += '<button type="button" class="hw-act" data-copy-ssh="' + id + '">Copy SSH</button>';
  if (tabs.includes("files")) html += '<button type="button" class="hw-act" data-jump="files">Host Files</button>';
  if (d.wol_eligible && !state.readOnly) html += '<button type="button" class="hw-act" data-wol="' + escapeHtml(d.wol_id || d.id) + '">Wake</button>';
  html += '<button type="button" class="hw-act" data-menu-device="' + id + '">Options</button>';
  return html + "</div>";
}

function libraryCard(d, starred) {
  const dotCls = dotClassFor(d.status);
  const statusTxt = d.status_label || d.status || "Offline";
  const wakeBtn = d.wol_eligible && !state.readOnly
    ? '<button type="button" class="hw-wake-link" data-wol="' + escapeHtml(d.wol_id || d.id) + '">Wake</button>'
    : "";
  return (
    '<article class="glass-card hw-card" data-device-id="' + escapeHtml(d.id) + '">' +
    '<div class="hw-card-top">' +
    '<span class="hw-status-pill"><span class="status-dot ' + dotCls + '"></span><span>' + escapeHtml(statusTxt) + "</span></span>" +
    '<span class="hw-top-actions">' + qrButton(d) + starButton(d, starred) +
    '<button type="button" class="hw-dots-btn" data-menu-device="' + escapeHtml(d.id) + '" aria-label="Device options">•••</button></span>' +
    "</div>" +
    '<div class="hw-visual-wrap">' +
    '<img class="hw-img" src="' + escapeHtml(safeUrl(d.image, "/static/devices/mini-pc.png")) + '" alt="' + escapeHtml(d.name) + '" loading="eager" />' +
    "</div>" +
    '<div class="hw-card-bottom">' +
    '<h2 class="hw-name">' + escapeHtml(d.name) + "</h2>" +
    '<div class="hw-spec">' + escapeHtml(d.role || d.os) + "</div>" +
    '<div class="hw-footer"><span>' + escapeHtml(d.footer || d.ip) + "</span>" + wakeBtn + "</div>" +
    "</div>" +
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
  const dotCls = dotClassFor(d.status);
  const ping = '<div><span>Ping</span><strong>' + escapeHtml(m.ping) + "</strong></div>";
  const network =
    (d.net_rx_mbps != null || d.net_tx_mbps != null
      ? '<div><span>Network (Mb/s)</span><strong>↓ ' + escapeHtml(String(m.down)) + " / ↑ " + escapeHtml(String(m.up)) + "</strong></div>" : "");
  const baseline =
    '<div><span>CPU</span><strong>' + escapeHtml(m.cpu) + '</strong><i style="width:' + Math.min(100, m.cpuN) + '%"></i></div>' +
    '<div><span>RAM</span><strong>' + escapeHtml(m.ram) + '</strong><i style="width:' + Math.min(100, m.ramN) + '%"></i></div>' +
    '<div><span>Storage</span><strong>' + escapeHtml(m.disk) + "</strong></div>" + network + ping;
  return (
    '<article class="glass-card hw-card hw-live" data-device-id="' + escapeHtml(d.id) + '"' +
    (retainedOnly(d) ? ' data-retained="true"' : "") + '>' +
    '<div class="hw-card-top">' +
    '<span class="hw-status-pill"><span class="status-dot ' + dotCls + '"></span><span>' + escapeHtml(d.status_label || d.status) + "</span></span>" +
    (retainedOnly(d) ? "" : '<span class="hw-top-actions">' + qrButton(d) + starButton(d, starred) + "</span>") +
    "</div>" +
    '<div class="hw-live-head">' +
    '<img class="hw-img hw-img-sm" src="' + escapeHtml(safeUrl(d.image, "/static/devices/mini-pc.png")) + '" alt="" />' +
    '<div><h2 class="hw-name">' + escapeHtml(d.name) + "</h2>" +
    '<div class="hw-spec">' + escapeHtml(d.role || d.os) + "</div></div>" +
    "</div>" +
    (d.helper
      ? '<div class="hw-metrics helper-baseline" aria-hidden="true">' + baseline + '</div>' +
        '<div class="hw-metrics helper-panel">' + helperStats(d.helper) + network + (d.latency_ms == null ? "" : ping) + '</div>'
      : '<div class="hw-metrics">' + baseline + '</div>') +
    (retainedOnly(d) ? "" : actionButtons(d)) +
    "</article>"
  );
}

function compactRow(d, starred) {
  const m = metricBits(d);
  const dotCls = dotClassFor(d.status);
  return (
    '<article class="glass-card hw-row" data-device-id="' + escapeHtml(d.id) + '">' +
    '<span class="status-dot ' + dotCls + '"></span>' +
    '<strong class="hw-name">' + escapeHtml(d.name) + "</strong>" +
    '<span class="hw-spec">' + escapeHtml(d.role || d.os) + "</span>" +
    '<span class="hw-row-metric mono">' + escapeHtml(m.ping) + "</span>" +
    '<span class="hw-top-actions">' + qrButton(d) + starButton(d, starred) + "</span>" +
    actionButtons(d) +
    "</article>"
  );
}


function deviceHashSlugs(device) {
  const host = String(device.hostname || "").trim().replace(/\.$/, "").split(".")[0];
  return new Set([liveDeviceSlug(device), host, device.id, device.name].map((value) =>
    String(value || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")
  ).filter(Boolean));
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
  const device = (lastFleet.devices || []).find((item) => deviceHashSlugs(item).has(slug));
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
  if (device) showDeviceQR(device, state, () => focusFleetDevice(id, ".hw-qr"));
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
    : "Access denied (" + status + "). Check your Tailscale account and access settings.", true);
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

function renderMintSpark(svgEl, points, width = 180, height = 28) {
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
    '<defs><linearGradient id="mintGrad" x1="0" y1="0" x2="0" y2="1">' +
    '<stop offset="0%" stop-color="' + chartPalette().fill + '" stop-opacity="0.30"/><stop offset="100%" stop-color="' + chartPalette().fill + '" stop-opacity="0.01"/>' +
    "</linearGradient></defs>" + grid + baseLine +
    '<polygon points="' + areaCoords + '" fill="url(#mintGrad)"/>' +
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
  // The short tab caption stays legible even with a custom server name.
  document.querySelector('.mob-nav-btn[data-tab="local-ai"]').setAttribute("aria-label",
    label === "Local AI" ? label : "Local AI, " + label);
  if (hide && state.activeTab === "local-ai") switchTab("connections");
}

function renderLocalAI(data) {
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
    renderMintSpark(qs("side-spark-gen"), data.history || []);
  }

  populateModelSelects(data.models, data.reachable === false ? "" : model.name);

  // Full Local AI View
  qs("local-ai-source-badge").textContent = isDemo ? "DEMO" : "LIVE";
  qs("local-ai-source-badge").className = "glass-badge " + (isDemo ? "badge-amber" : "badge-mint");
  qs("local-ai-status-badge").classList.toggle("badge-mint", Boolean(data.reachable));
  qs("local-ai-status-badge").textContent = data.reachable ? "Healthy" : "Unreachable";
  qs("local-ai-model-name").textContent = model.name || "No active model";
  qs("local-ai-model-sub").textContent = [model.accelerator, model.quant].filter(Boolean).join(" · ") || "—";
  qs("side-local-ai-block").querySelector(".status-dot").className = "status-dot " + (data.reachable ? "dot-green" : "dot-gray");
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
        '</strong><span class="glass-badge ' + (s.state === "generating" ? "badge-mint" : "") + '">' + escapeHtml(s.state) + "</span></div>" +
        '<div class="side-k">' + escapeHtml(s.task) + " · " + formatMetric(s.gen_tps, 1, " tok/s") + "</div>" +
        '<div class="thin-bar"><div class="thin-bar-fill" style="width:' + pct.toFixed(1) + '%"></div></div></div>'
      );
    })
    .join("");

  const hw = data.hardware || {};
  qs("hw-host-label").textContent = hw.host || "Host telemetry";
  qs("hw-source-badge").textContent = hw.source === "demo" ? "DEMO" : "LIVE (NO SUDO)";
  const memText =
    hw.unified_mem_used_gb != null && hw.unified_mem_total_gb != null
      ? Number(hw.unified_mem_used_gb).toFixed(1) + " / " + Number(hw.unified_mem_total_gb).toFixed(1) + " GB"
      : "Unavailable";
  const gpuRow =
    hw.gpu_load_pct != null && hw.source === "demo"
      ? '<div class="list-row"><div class="card-head-row"><span>GPU Load (Demo)</span><strong class="mono">' + Number(hw.gpu_load_pct).toFixed(1) + '%</strong></div><div class="thin-bar"><div class="thin-bar-fill" style="width:' + Math.min(100, hw.gpu_load_pct).toFixed(1) + '%"></div></div></div>'
      : '<div class="list-row"><div class="card-head-row"><span>GPU / ANE</span><span class="glass-badge">Honest Limit</span></div><span class="side-k">' + escapeHtml(hw.gpu_status || "Requires sudo powermetrics") + "</span></div>";

  qs("hw-metrics").innerHTML =
    '<div class="list-row"><div class="card-head-row"><span>Unified Memory</span><strong class="mono">' + escapeHtml(memText) + '</strong></div><div class="thin-bar"><div class="thin-bar-fill" style="width:' + Number(hw.unified_mem_pct || 0).toFixed(1) + '%"></div></div><span class="side-k">Pressure: ' + escapeHtml(hw.memory_pressure_level || "—") + "</span></div>" +
    gpuRow;
}

async function fetchLocalAI({ refresh = false } = {}) {
  if (state.localAIHidden || (state.fetchingLocalAI && !refresh)) return;
  // A completed action supersedes any poll that started before it.
  const request = apiFetch(apiUrl("/api/local-ai"));
  state.fetchingLocalAI = request;
  try {
    const res = await request;
    if (res.ok) {
      const data = await res.json();
      if (state.fetchingLocalAI === request) renderLocalAI(data);
    }
  } catch (e) { console.error(e); }
  finally {
    if (state.fetchingLocalAI === request) state.fetchingLocalAI = null;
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

let modelSwitchId = 0;
async function handleModelSwitch(modelId) {
  if (state.readOnly) return;
  if (!state.demo && state.lastLocalAI?.models?.switch_supported !== true) return;
  const feedback = beginFeedback();
  const request = ++modelSwitchId;
  try {
    const res = await apiFetch(apiUrl("/api/local-ai/switch"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_id: modelId }),
    });
    if (res.ok) {
      const data = await res.json().catch(() => ({}));
      if (request !== modelSwitchId) return;
      feedback.show(data?.message || "Model switched");
      if (qs("side-model-label") && data?.active_model?.label) qs("side-model-label").textContent = data.active_model.label;
      fetchLocalAI({ refresh: true });
      return;
    }
    const err = await res.json().catch(() => ({}));
    feedback.show("Model switch failed: " + (err.detail || ("HTTP " + res.status)));
    if (request === modelSwitchId) revertModelSelects();
  } catch (e) {
    console.error(e);
    feedback.show("Model switch failed. Check the connection and try again.");
    if (request === modelSwitchId) revertModelSelects();
  }
}

async function runSpeedTest() {
  if (state.readOnly || qs("run-speedtest-btn").disabled) return;
  const feedback = beginFeedback();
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
      feedback.show(msg);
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
    feedback.show(summary);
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
    feedback.show(msg);
    if (qs("speedtest-badge")) qs("speedtest-badge").textContent = "Failed";
    if (qs("speedtest-headline")) qs("speedtest-headline").textContent = "Throughput test failed";
    if (qs("speedtest-meta")) qs("speedtest-meta").textContent = msg;
    if (qs("speedtest-bars")) qs("speedtest-bars").replaceChildren();
    if (qs("side-speed-result")) { qs("side-speed-result").textContent = msg; qs("side-speed-result").classList.remove("hidden"); }
  } finally {
    if (!feedback.current()) qs("side-speed-result")?.classList.add("hidden");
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
function layoutConstellation(nodes, stacked = false) {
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

  if (stacked) {
    // Two columns beside a shared trunk give extremely wide labels their own row.
    height = Math.max(228, 114 + Math.ceil(n / 2) * 114);
    if (hub) out.push(Object.assign({}, hub, { x: cx, y: 40, r: 32, hub: true }));
    others.forEach((node, i) => {
      out.push(Object.assign({}, node, {
        x: Math.round(cx + (i % 2 ? 1 : -1) * (width / 4)),
        y: 155 + 114 * Math.floor(i / 2),
        r: 25,
        hub: false,
      }));
    });
    CONST_W = width;
    CONST_H = height;
    out.forEach((p) => {
      p.labelAbove = false;
      p.labelX = p.x;
    });
    return out;
  }

  if (CONST_MOBILE) {
    if (n === 2) {
      height = 460;
      cy = 292;
      if (hub) out.push(Object.assign({}, hub, { x: cx, y: cy, r: hubR, hub: true }));
      others.forEach((d, i) => {
        out.push(Object.assign({}, d, {
          x: i ? 80 : width - 72,
          y: i ? 124 : 112,
          r: peerR,
          hub: false,
        }));
      });
    } else if (n === 5) {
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

function renderTopology(data, forceRows = false, previousFocus = null) {
  state.lastTopology = data;
  if (state.activeTab && state.activeTab !== "constellation") return;
  const svg = qs("constellation-svg");
  // Phones get a tall, narrow coordinate space so labels render at readable size.
  CONST_MOBILE = window.innerWidth <= 640;
  const stacked = Boolean(forceRows);
  const focusedId = previousFocus || (
    typeof document !== "undefined" && typeof svg.contains === "function" && svg.contains(document.activeElement)
      ? document.activeElement.dataset?.nodeId
      : null
  );
  const placed = layoutConstellation(data.nodes || [], stacked);
  if (svg.dataset) svg.dataset.layout = stacked ? "paired" : "radial";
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
    if (stacked && a.hub) {
      linesSvg += '<path d="M' + a.x + ' ' + (a.y + a.r + 40) + ' V' + b.y + ' H' + b.x +
        '" fill="none" stroke="' + stroke + '" stroke-opacity="0.55" stroke-width="2" ' +
        (isDirect ? "" : 'stroke-dasharray="6 4"') + "/>";
      continue;
    }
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
    if (stacked) {
      linesSvg += '<path d="M' + hub.x + ' ' + (hub.y + hub.r + 40) + ' V' + alien.y + ' H' + alien.x +
        '" fill="none" stroke="' + pal.unlinked + '" stroke-dasharray="4 6" stroke-width="1.5"/>';
    } else {
      const dx = alien.x - hub.x, dy = alien.y - hub.y, len = Math.hypot(dx, dy) || 1;
      linesSvg += '<line x1="' + (hub.x + (dx / len) * (hub.r + 2)).toFixed(1) + '" y1="' + (hub.y + (dy / len) * (hub.r + 2)).toFixed(1) +
        '" x2="' + (alien.x - (dx / len) * (alien.r + 2)).toFixed(1) + '" y2="' + (alien.y - (dy / len) * (alien.r + 2)).toFixed(1) +
        '" stroke="' + pal.unlinked + '" stroke-dasharray="4 6" stroke-width="1.5"/>';
    }
  }

  // Keep a 44px target around the hardware independently of the text bounds.
  const tapRadius = typeof svg.getScreenCTM === "function" ? 22.5 / (svg.getScreenCTM()?.a || 1) : 22.5;
  let clipDefs = "";
  const labelMeta = [];
  const buildNodesSvg = (clamps) => {
    let out = "";
    placed.forEach((n, i) => {
      const dotColor = n.status === "online" ? pal.online : ["idle", "degraded", "stalled"].includes(n.status) ? pal.idle : pal.offline;
      const r = n.r;
      const clipId = "const-clip-" + i;
      const inner = (r - 3) * 1.5; // square that fits inside the clipped circle with padding
      const wide = /mini-pc/.test(constImageFor(n)); // wide hardware fills the circle instead of shrinking to a sliver
      const box = wide ? (r - 2.5) * 2 : inner;
      if (!clamps) {
        clipDefs += '<clipPath id="' + clipId + '"><circle cx="' + n.x + '" cy="' + n.y + '" r="' + (r - 2.5) + '"/></clipPath>';
      }
      const titleY = n.labelAbove ? n.y - r - 22 : n.y + r + 17;
      const subY = n.labelAbove ? n.y - r - 8 : n.y + r + 32;
      const lx = n.labelX != null ? n.labelX : n.x;
      if (!clamps) {
        labelMeta.push(
          { nodeId: n.id, nodeIdx: i, est: constEstimateTextBox(lx, titleY, n.label, 13, 700) },
          { nodeId: n.id, nodeIdx: i, est: constEstimateTextBox(lx, subY, n.sub, 10.5, 400) }
        );
      }
      const titleClamp = clamps?.[i * 2] ? ' textLength="' + clamps[i * 2] + '" lengthAdjust="spacingAndGlyphs"' : "";
      const subClamp = clamps?.[i * 2 + 1] ? ' textLength="' + clamps[i * 2 + 1] + '" lengthAdjust="spacingAndGlyphs"' : "";
      out +=
        '<g class="const-node" role="button" tabindex="0" aria-label="' + escapeHtml([n.label, n.sub].filter(Boolean).join(" ")) +
        '" data-node-id="' + escapeHtml(n.id) + '">' +
        '<circle class="const-node-disc" cx="' + n.x + '" cy="' + n.y + '" r="' + r + '" fill="#ffffff" stroke="' + dotColor + '" stroke-width="2.5"/>' +
        '<image class="const-node-img" href="' + escapeHtml(constImageFor(n)) + '" x="' + (n.x - box / 2).toFixed(1) + '" y="' + (n.y - box / 2).toFixed(1) +
        '" width="' + box.toFixed(1) + '" height="' + box.toFixed(1) + '" preserveAspectRatio="' + (wide ? "xMidYMid slice" : "xMidYMid meet") + '" clip-path="url(#' + clipId + ')"/>' +
        '<circle class="const-node-dot" cx="' + (n.x + r * 0.7).toFixed(1) + '" cy="' + (n.y - r * 0.7).toFixed(1) + '" r="5" fill="' + dotColor + '" stroke="#ffffff" stroke-width="1.5"/>' +
        '<circle class="const-hit" cx="' + n.x + '" cy="' + n.y + '" r="' + Math.max(r, tapRadius).toFixed(1) + '" fill="transparent"/>' +
        '<text class="const-node-title" x="' + lx + '" y="' + titleY + '" text-anchor="middle" fill="' + pal.nodeText + '" font-size="13" font-weight="700"' + titleClamp + ">" + escapeHtml(n.label) + "</text> " +
        '<text class="const-node-sub" x="' + lx + '" y="' + subY + '" text-anchor="middle" fill="' + pal.nodeSub + '" font-size="10.5"' + subClamp + ">" + escapeHtml(n.sub) + "</text>" +
        "</g>";
    });
    return out;
  };
  const nodesSvg = buildNodesSvg(null);

  // Render nodes plus hidden pill probe texts so getBBox() can measure both labels and pills when visible.
  let probeSvg = "";
  const pillTexts = links.map((l) => constPillText(l));
  pillTexts.forEach((text, i) => {
    probeSvg += '<text class="const-pill-probe" data-idx="' + i + '" x="-9999" y="-9999" font-size="10.5" font-weight="600" font-family="-apple-system, BlinkMacSystemFont, ui-sans-serif, system-ui, sans-serif">' + escapeHtml(text) + "</text>";
  });
  svg.innerHTML = "<defs>" + clipDefs + "</defs>" + linesSvg + nodesSvg + probeSvg;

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
  const measuredLabels = [];
  const clamps = [];
  let crowded = false;
  labelMeta.forEach((meta, i) => {
    let measured = null;
    try {
      const el = textEls[i];
      if (el && typeof el.getBBox === "function") measured = el.getBBox();
    } catch {}
    const node = placed[meta.nodeIdx];
    const maxWidth = stacked && !node.hub ? CONST_W / 2 - 14 : CONST_W - 12;
    let clampedBox = measured;
    if (measured && measured.width > maxWidth) {
      if (!stacked) {
        crowded = true;
      } else {
        clamps[i] = maxWidth;
        const cxLabel = node.labelX != null ? node.labelX : node.x;
        clampedBox = { x: cxLabel - maxWidth / 2, y: measured.y, width: maxWidth, height: measured.height };
      }
    }
    const box = stacked && clampedBox && clampedBox.width > 0
      ? { x: clampedBox.x, y: clampedBox.y, w: clampedBox.width, h: clampedBox.height }
      : constMergeBoxes(meta.est, clampedBox);
    if (clampedBox && clampedBox.width > 0 && clampedBox.height > 0) {
      measuredLabels.push({
        nodeId: meta.nodeId,
        rect: { x: clampedBox.x, y: clampedBox.y, w: clampedBox.width, h: clampedBox.height },
      });
    }
    if (box.w > 0 && box.h > 0) addNodeObstacle(meta.nodeId, { kind: "rect", x: box.x, y: box.y, w: box.w, h: box.h });
  });

  // Switch to paired rows if live measured captions genuinely collide or overflow.
  if (!stacked && !crowded && measuredLabels.length) {
    for (let i = 0; i < measuredLabels.length && !crowded; i++) {
      const a = measuredLabels[i];
      if (a.rect.x < 1 || a.rect.x + a.rect.w > CONST_W - 1 || a.rect.y < 1 || a.rect.y + a.rect.h > CONST_H - 1) {
        crowded = true;
        break;
      }
      for (let j = i + 1; j < measuredLabels.length; j++) {
        const b = measuredLabels[j];
        if (a.nodeId !== b.nodeId && constRectsOverlap(a.rect, b.rect, 2)) {
          crowded = true;
          break;
        }
      }
      for (const n of placed) {
        if (n.id !== a.nodeId && constCircleHitsRect({ x: n.x, y: n.y, r: n.r }, a.rect, 1)) {
          crowded = true;
          break;
        }
      }
    }
  }
  if (crowded && !stacked) return renderTopology(data, true, focusedId);

  const cutoutsSvg = obstacles
    .filter((o) => o.kind === "rect")
    .map((o) => '<rect x="' + (o.x - 3).toFixed(1) + '" y="' + (o.y - 3).toFixed(1) + '" width="' + (o.w + 6).toFixed(1) + '" height="' + (o.h + 6).toFixed(1) + '" fill="black"/>')
    .join("");
  const maskSvg = '<mask id="const-clearance" maskUnits="userSpaceOnUse" x="0" y="0" width="' + CONST_W + '" height="' + CONST_H + '">' +
    '<rect width="100%" height="100%" fill="white"/>' + cutoutsSvg + "</mask>";
  const finalDefs = "<defs>" + clipDefs + maskSvg + "</defs>";
  const finalNodesSvg = clamps.some(Boolean) ? buildNodesSvg(clamps) : nodesSvg;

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

  // The links list below always carries full latency details when paired fallback is active.
  (stacked ? [] : links).forEach((link, linkIdx) => {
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
      (displaced ? '<line mask="url(#const-clearance)" x1="' + anchorX.toFixed(1) + '" y1="' + anchorY.toFixed(1) + '" x2="' + best.cxp.toFixed(1) + '" y2="' + best.cyp.toFixed(1) + '" stroke="' + stroke + '" stroke-opacity="0.35" stroke-width="1"/>' : "") +
      '<circle mask="url(#const-clearance)" class="const-pulse" cx="' + anchorX.toFixed(1) + '" cy="' + anchorY.toFixed(1) + '" r="4" fill="' + stroke + '"/>' +
      '<rect class="const-pill-bg" x="' + best.rc.x.toFixed(1) + '" y="' + best.rc.y.toFixed(1) + '" width="' + w + '" height="' + h + '" rx="10" fill="' + pal.labelBg + '" stroke="' + stroke + '" stroke-opacity="0.55"/>' +
      '<text class="const-pill-text" x="' + best.cxp.toFixed(1) + '" y="' + (best.cyp + 3.6).toFixed(1) + '" text-anchor="middle" fill="' + pal.labelText + '" font-size="10.5" font-weight="600" font-family="-apple-system, BlinkMacSystemFont, ui-sans-serif, system-ui, sans-serif">' + escapeHtml(text) + "</text>" +
      "</g>";
  });
  // Pills above lines, below node discs so a node always wins visually.
  svg.innerHTML = finalDefs + '<g class="const-connectors" mask="url(#const-clearance)">' + linesSvg + "</g>" + pillsSvg + finalNodesSvg;

  svg.querySelectorAll(".const-node").forEach((g) => {
    const select = () => {
      if (typeof clearFeedback === "function") clearFeedback();
      else if (typeof clearWolToast === "function") clearWolToast();
      state.selectedNodeId = g.dataset.nodeId;
      if (typeof renderNodeSelection === "function") renderNodeSelection();
    };
    g.addEventListener("click", select);
    g.addEventListener("keydown", event => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      select();
    });
    if (g.dataset.nodeId === focusedId && typeof g.focus === "function") g.focus({ preventScroll: true });
  });
  if (typeof renderNodeSelection === "function") renderNodeSelection();

  qs("constellation-links-list").innerHTML = (data.links || [])
    .map((l) => {
      const vals = l.sparkline || [];
      const min = Math.min(...vals, 0), max = Math.max(...vals, 1), span = Math.max(1, max - min);
      const pts = vals.map((v, i) => ((i / Math.max(1, vals.length - 1)) * 94 + 3).toFixed(1) + "," + (20 - ((v - min) / span) * 16).toFixed(1)).join(" ");
      const target = nodeMap.get(l.to);
      return (
        '<div class="list-row" data-link-to="' + escapeHtml(l.to) + '"><div class="card-head-row">' +
        '<span><strong>' + escapeHtml(target ? target.label : l.to) + '</strong> <span class="glass-badge ' + (l.transport === "DIRECT" ? "badge-mint" : "badge-amber") + '">' + escapeHtml(l.transport === "DERP" ? "Relay" + (l.relay ? " " + l.relay : "") : l.transport) + "</span></span>" +
        '<span class="mono">' + escapeHtml(pingText(l)) + "</span></div>" +
        '<svg width="100" height="22" viewBox="0 0 100 22"><polyline fill="none" stroke="' + chartPalette().line + '" stroke-width="1.8" points="' + pts + '"/></svg></div>'
      );
    })
    .join("");
}

let topologyRequest = 0;
async function fetchTopology() {
  const request = ++topologyRequest;
  try {
    const res = await apiFetch(apiUrl("/api/fleet/topology"));
    if (!res.ok) return;
    const data = await res.json();
    if (request === topologyRequest) renderTopology(data);
  } catch (e) { console.error(e); }
}

async function triggerWoL(deviceId = "windows-pc") {
  if (state.readOnly) {
    showDeckToast("Read-only demo");
    return;
  }
  const feedback = beginFeedback();
  try {
    const res = await apiFetch(apiUrl("/api/fleet/wol"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ device_id: deviceId }),
    });
    const d = await res.json().catch(() => ({}));
    const msg = res.ok ? (d.message || "Wake packet sent") : (d.detail || "WoL failed");
    feedback.show(msg, state.activeTab === "constellation" ? "wol-toast" : "deck-toast");
  } catch {
    feedback.show("Wake-on-LAN failed. Check the connection and try again.");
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
    qs("blender-status-badge").textContent = (b.status || "—").toUpperCase();
    qs("blender-status-badge").classList.toggle("badge-mint", b.status === "rendering");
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
          '</h2><span class="glass-badge ' + (["running", "rendering", "healthy"].includes(s.status) ? "badge-mint" : "") + '">' + escapeHtml(s.status) + "</span></div>" +
          '<p class="side-k mono">' + escapeHtml(s.metric) + '</p><div class="chip-row">' + btns + "</div></article>"
        );
      })
      .join("");
    syncServiceButtons();
    qs("services-grid").querySelectorAll(".svc-act-btn").forEach((btn) => {
      const key = serviceActionKey(btn);
      btn.addEventListener("click", async () => {
        if (btn.disabled || pendingServiceActions.has(key)) return;
        pendingServiceActions.add(key);
        btn.disabled = true;
        const feedback = beginFeedback();
        try {
          const r = await apiFetch(apiUrl("/api/services/" + encodeURIComponent(btn.dataset.svc) + "/action"), {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: btn.dataset.act }),
          });
          const resJson = await r.json().catch(() => ({}));
          const msg = r.ok ? (resJson.message || "Action complete") : (resJson.detail || ("Action failed (HTTP " + r.status + ")"));
          feedback.show(msg, "service-toast");
          fetchServices();
        } catch {
          feedback.show("Service action failed. Check the connection and try again.", "service-toast");
        } finally {
          pendingServiceActions.delete(key);
          syncServiceButtons();
        }
      });
    });
  }
}

async function fetchServices() {
  try {
    const res = await apiFetch(apiUrl("/api/services"));
    if (res.ok) renderServices(await res.json());
  } catch (e) { console.error(e); }
}

/* ---------- TERMINAL WEBSOCKET + FLOATING MODIFIER BAR ---------- */
function renderSessions(sessions) {
  qs("term-session-list").innerHTML = (sessions || [])
    .map((s) => '<button type="button" class="session-btn ' + (s.name === state.activeSession ? "active" : "") + '" data-session="' + escapeHtml(s.name) + '"><span>' + escapeHtml(s.name) + "</span><span>" + escapeHtml(s.windows) + "w</span></button>")
    .join("");
  qs("term-session-list").querySelectorAll(".session-btn").forEach((b) => {
    b.addEventListener("click", () => {
      updateTerminalKeys(false);
      sendTerminal({ type: "attach", session: b.dataset.session });
    });
  });
}

// Preserve intent separately from geometry. Hidden panels report zero sizes,
// and after line wrapping the old bottom cannot be inferred from scrollHeight.
let followingOutput = true;
let readingOffset = 0;
let restoredOffset = 0;
function rememberTranscript() {
  const out = qs("term-output");
  // Chromium can deliver the previous scroll event after wrapping has
  // changed, before ResizeObserver has restored the new scroll range.
  if (!out.clientHeight || out.scrollTop === restoredOffset) return;
  readingOffset = restoredOffset = out.scrollTop;
  followingOutput = readingOffset + out.clientHeight >= out.scrollHeight - 1;
}

function restoreTranscript() {
  const out = qs("term-output");
  if (!out.clientHeight) return;
  out.scrollTop = followingOutput ? out.scrollHeight : readingOffset;
  restoredOffset = out.scrollTop;
}

function appendTermLines(lines) {
  rememberTranscript();
  const out = qs("term-output");
  for (const line of lines) {
    const div = document.createElement("div");
    div.textContent = line;
    out.appendChild(div);
  }
  restoreTranscript();
}

function renderTmuxPane(lines) {
  rememberTranscript();
  const out = qs("term-output");
  out.textContent = lines.join("\n");
  restoreTranscript();
}

function updateTerminalKeys(attached) {
  qs("term-mod-bar").querySelector('[data-mod="Ctrl"]').hidden = state.liveTmux;
  for (const btn of qs("term-mod-bar").querySelectorAll("[data-tmux-key]")) {
    btn.hidden = !state.liveTmux && !btn.dataset.special;
    btn.disabled = state.liveTmux && !attached;
  }
}

async function sendTmuxKey(key) {
  if (!state.liveTmux || state.ws?.readyState !== WebSocket.OPEN) return;
  const session = state.activeSession;
  const socket = state.ws;
  const feedback = beginFeedback();
  try {
    const res = await apiFetch(apiUrl("/api/terminal/key"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session: state.activeSession, key }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Key delivery failed");
    if (session === state.activeSession && (feedback.current() || socket === state.ws)) appendTermLines(["Sent " + key]);
  } catch (error) {
    if (session === state.activeSession && (feedback.current() || socket === state.ws)) appendTermLines([error.message]);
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
  ensureTerminalWS();
  if (!state.ws) return;
  const data = JSON.stringify(message);
  if (state.ws.readyState === WebSocket.OPEN) state.ws.send(data);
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
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(proto + "//" + window.location.host + "/ws/terminal?session=" + encodeURIComponent(state.activeSession) + "&demo=" + (state.demo ? "1" : "0"));
  state.ws = ws;
  pendingTerminal = [];
  ws.addEventListener("open", () => {
    if (state.ws !== ws) return;
    qs("term-ws-badge").textContent = "Connected";
    qs("term-ws-badge").classList.add("badge-mint");
    for (const data of pendingTerminal) ws.send(data);
    pendingTerminal = [];
  });
  ws.addEventListener("close", (event) => {
    if (state.ws !== ws) return;
    qs("term-ws-badge").textContent = "Disconnected";
    qs("term-ws-badge").classList.remove("badge-mint");
    updateTerminalKeys(false);
    qs("term-active-label").textContent = event.reason || "Session disconnected";
    if (pendingTerminal.length) appendTermLines(["Connection closed before queued input could be sent."]);
    pendingTerminal = [];
    state.ws = null;
  });
  ws.addEventListener("message", (evt) => {
    if (state.ws !== ws) return;
    const msg = JSON.parse(evt.data);
    if (msg.type === "attached") {
      followingOutput = true;
      state.activeSession = msg.session;
      state.liveTmux = !state.demo && msg.mode === "tmux";
      updateTerminalKeys(true);
      const label = qs("term-active-label");
      label.textContent = msg.host + " · " + msg.session;
      qs("term-cwd").textContent = msg.cwd || "—";
      qs("term-mode-badge").textContent = (msg.mode || "sandbox").toUpperCase();
      if (state.liveTmux) renderTmuxPane(msg.lines || []);
      else {
        qs("term-output").replaceChildren();
        appendTermLines(msg.lines || []);
      }
      renderSessions(msg.sessions || []);
    } else if (msg.type === "snapshot") {
      renderTmuxPane(msg.lines || []);
    } else if (msg.type === "output") {
      appendTermLines(["$ " + msg.command, ...(msg.lines || [])]);
    } else if (msg.type === "error") {
      appendTermLines([msg.detail || "Terminal error"]);
    } else if (msg.type === "clear") {
      followingOutput = true;
      qs("term-output").replaceChildren();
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

let fileListRequest = 0;
async function fetchFiles(relPath = "") {
  if (state.activeTab !== "files") return;
  const request = ++fileListRequest;
  const res = await apiFetch(apiUrl("/api/files/list?path=" + encodeURIComponent(relPath)));
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    if (request !== fileListRequest) return;
    qs("files-list") && (qs("files-list").innerHTML = '<span class="side-k">' + escapeHtml(err.detail || ("Could not list this folder (HTTP " + res.status + ")")) + '</span>');
    return;
  }
  const data = await res.json();
  if (request !== fileListRequest) return;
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

let previewRequest = 0;
async function fetchPreview(relPath) {
  state.selectedFile = relPath;
  const feedback = beginFeedback();
  const request = ++previewRequest;
  const visit = tabVisit;
  const current = () => request === previewRequest && visit === tabVisit && state.selectedFile === relPath;
  let d;
  try {
    const res = await apiFetch(apiUrl("/api/files/preview?path=" + encodeURIComponent(relPath)));
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      if (!current()) return;
      const message = err.detail || ("HTTP " + res.status);
      feedback.show(message);
      return previewUnavailable(message);
    }
    d = await res.json();
  } catch {
    if (!current()) return;
    feedback.show("Preview unavailable. Check the connection and try again.");
    return previewUnavailable("Check the connection and try again.");
  }
  if (!current()) return;
  qs("preview-title").textContent = d.name;
  qs("preview-meta").textContent = d.path + " · " + fmtBytes(d.size);
  const dl = qs("preview-download");
  dl.href = apiUrl("/api/files/download?path=" + encodeURIComponent(relPath));
  dl.classList.remove("hidden");
  qs("preview-content").textContent = d.is_binary ? "[Binary file — click Download]" : d.content;
}

/* ---------- SCREEN VIEW & TOUCH TRACKPAD ---------- */
function discardScreenFrame() {
  const img = qs("screen-snapshot-img");
  if (img.dataset.blobUrl) URL.revokeObjectURL(img.dataset.blobUrl);
  delete img.dataset.blobUrl;
  img.removeAttribute("src");
  img.classList.add("hidden");
}

function showScreenStatus(title, message) {
  discardScreenFrame();
  const card = qs("screen-unavailable");
  card.querySelector("strong").textContent = title;
  card.querySelector("span").textContent = message;
  card.classList.remove("hidden");
}

function setScreenEnabled(enabled) {
  state.screenEnabled = enabled;
  if (enabled) {
    showScreenStatus("Loading screen…", "");
  } else {
    if (screenRefreshTimer !== null) {
      clearTimeout(screenRefreshTimer);
      screenRefreshTimer = null;
    }
    screenRefreshPending = false;
    screenRateRetries = 0;
    showScreenStatus("Live screen control is disabled",
      "Set NODEHQ_ENABLE_SCREEN_CONTROL=1 on the host and restart NodeHQ to enable snapshots and pointer input.");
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
  if (!state.screenEnabled || state.activeTab !== "screen") return;
  screenRefreshPending = true;
  if (screenRefreshTimer !== null) return;
  const minGap = state.demo ? 0 : SCREEN_CAPTURE_INTERVAL_MS;
  const remaining = minGap - (performance.now() - lastScreenRequest);
  screenRefreshTimer = setTimeout(() => {
    screenRefreshTimer = null;
    // An in-flight request schedules the pending refresh again when it finishes.
    if (state.fetchingScreen) return;
    screenRefreshPending = false;
    if (state.screenEnabled && state.activeTab === "screen") refreshScreenFrame();
  }, Math.max(0, remaining));
}

async function refreshScreenFrame() {
  if (!state.screenEnabled || state.activeTab !== "screen") return;
  const minGap = state.demo ? 0 : SCREEN_CAPTURE_INTERVAL_MS;
  if (state.fetchingScreen || performance.now() - lastScreenRequest < minGap) {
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
  const setStatus = (title, message) => {
    if (img.dataset?.blobUrl) URL.revokeObjectURL(img.dataset.blobUrl);
    if (img.dataset) delete img.dataset.blobUrl;
    img.removeAttribute("src");
    img.classList.add("hidden");
    if (card) {
      if (typeof card.querySelector === "function") {
        const strong = card.querySelector("strong");
        const span = card.querySelector("span");
        if (strong) strong.textContent = title;
        if (span) span.textContent = message;
      }
      card.classList.remove("hidden");
    }
  };
  let pendingUrl;
  try {
    const res = await apiFetch("/api/screen/snapshot?demo=" + (state.demo ? "1" : "0") + "&t=" + Date.now());
    lastScreenRequest = performance.now();
    if (!state.screenEnabled) return;
    if (res.status === 429) {
      const hasFrame = !img.classList.contains("hidden") && Boolean(img.getAttribute("src")) &&
        (typeof Image !== "function" || (img.complete && img.naturalWidth > 0 && img.currentSrc === img.dataset.blobUrl));
      if (hasFrame) {
        // Another viewer captured a frame. Keep this one and retry once.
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
      } else {
        setStatus("Screen capture busy", "Try Refresh again in a moment.");
      }
      return;
    }
    screenRateRetries = 0;
    const type = res.headers.get("content-type") || "";
    if (!res.ok) {
      setStatus("Screen capture failed", "Check the connection and press Refresh.");
      return;
    }
    if (!type.startsWith("image/")) {
      setStatus("Live Screen Sharing not connected yet",
        "Grant macOS Screen Recording permission to NodeHQ on this Mac, then press Refresh.");
      return;
    }
    pendingUrl = URL.createObjectURL(await res.blob());
    if (typeof Image === "function") {
      const frame = new Image();
      frame.src = pendingUrl;
      await frame.decode();
    }
    if (!state.screenEnabled) return;
    if (img.dataset?.blobUrl) URL.revokeObjectURL(img.dataset.blobUrl);
    if (img.dataset) img.dataset.blobUrl = pendingUrl;
    img.src = pendingUrl;
    pendingUrl = null;
    img.classList.remove("hidden");
    if (card) card.classList.add("hidden");
  } catch {
    if (state.screenEnabled) setStatus("Screen capture failed", "Check the connection and press Refresh.");
  } finally {
    if (pendingUrl) URL.revokeObjectURL(pendingUrl);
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
  const action = beginFeedback();
  try {
    const response = await apiFetch(apiUrl("/api/screen/input"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!state.screenEnabled) return;
    const result = await response.json();
    if (!action.current() || !state.screenEnabled) return;
    if (!response.ok || result.applied !== true) {
      feedback.textContent = result.detail || result.message || result.error || "Pointer input was not applied.";
      action.show(feedback.textContent);
      return;
    }
    feedback.textContent = result.message || payload.type;
    scheduleTrackpadScreenRefresh();
  } catch (error) {
    if (!action.current()) return;
    feedback.textContent = "Pointer input failed. " + error.message;
    action.show(feedback.textContent);
  }
}

/* ---------- ⌘K COMMAND PALETTE & MOBILE BOTTOM ACTION SHEET ---------- */
const cmdState = { selectedIdx: 0, filtered: [], deviceId: null };

function fleetDevices() {
  return (lastFleet && lastFleet.devices) || [];
}

function findFleetDevice(id) {
  return fleetDevices().find((d) => d.id === id) || null;
}

// One notification slot. Starting an action, navigating or opening a
// sheet retires both the visible result and any in-flight result it replaced.
let feedbackId = 0;
let feedbackTimer;
function clearFeedback() {
  feedbackId++;
  clearTimeout(feedbackTimer);
  for (const toast of document.querySelectorAll(".deck-toast")) toast.classList.add("hidden");
  qs("wol-toast").textContent = "";
  qs("service-toast").textContent = "";
  qs("deck-toast").replaceChildren(qs("service-toast"));
}

function beginFeedback() {
  clearFeedback();
  const id = feedbackId;
  const current = () => id === feedbackId;
  return {
    current,
    show(message, target = "deck-toast") {
      if (!current()) return;
      const text = qs(target);
      if (target === "deck-toast") text.prepend(message);
      else text.textContent = message;
      const toast = text.closest(".deck-toast");
      toast.classList.remove("hidden");
      clearTimeout(feedbackTimer);
      feedbackTimer = setTimeout(() => toast.classList.add("hidden"), target === "wol-toast" ? 5000 : 2600);
    },
  };
}

function showDeckToast(message) {
  beginFeedback().show(message);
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
  const feedback = beginFeedback();
  try {
    await navigator.clipboard.writeText(command);
    feedback.show("Copied " + command);
  } catch {
    feedback.show("Clipboard unavailable. Command: " + command);
  }
}

async function copyDeviceAddress(d) {
  const addr = deviceAddress(d);
  if (!addr) { showDeckToast("No address available for " + d.name); return; }
  const feedback = beginFeedback();
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(addr);
    else {
      const ta = document.createElement("textarea");
      ta.value = addr; ta.setAttribute("readonly", "");
      ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      document.execCommand("copy"); ta.remove();
    }
    feedback.show("Copied " + d.name + " address: " + addr);
  } catch (e) {
    feedback.show(d.name + " address: " + addr);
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

function renderNodeSelection() {
  const id = state.selectedNodeId;
  const nodes = state.lastTopology?.nodes || [];
  const node = nodes.find(n => n.id === id);
  if (!node && state.lastTopology) state.selectedNodeId = null;
  const title = node?.label || "Select a node";
  const description = node?.sub || "";
  const status = node?.status === "not_joined" ? statusLabel(node.status) : node?.status_label || statusLabel(node?.status);
  const detail = node ? description + " · Status: " + status : "Select a node to inspect its route and actions.";
  // A background poll should not keep announcing the same selection.
  if (qs("focus-node-title").textContent !== title) qs("focus-node-title").textContent = title;
  if (qs("focus-node-sub").textContent !== detail) qs("focus-node-sub").textContent = detail;
  qs("constellation-svg").querySelectorAll(".const-node").forEach(group => {
    const selected = group.dataset.nodeId === node?.id;
    group.classList.toggle("const-node-focus", selected);
    group.setAttribute("aria-pressed", String(selected));
  });
}

function focusConstellationNode(deviceId) {
  // A cached map may predate this device. Resolve the intent against the
  // next topology, unless the user makes another selection first.
  state.lastTopology = null;
  state.selectedNodeId = deviceId;
  switchTab("constellation");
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
  const blob = [id, d.name, d.os, d.role, d.hostname].map((x) => String(x || "").toLowerCase()).join(" ");
  if (d.is_self) return "host";
  if (/iphone|ipad|ios|ipados|android|mobile/.test(blob)) return "mobile";
  if (id === "gaming-pc" || d.status === "not_joined") return "lan";
  return "compute";
}

function deviceTabs(d) {
  const kind = deviceKind(d);
  if (kind === "host") return state.localAIHidden ? ["terminal", "screen", "services"] : ["local-ai", "terminal", "screen", "services"];
  return kind === "lan" ? [] : ["files"];
}

function getDeviceActions(d) {
  const items = [];
  if (d.wol_eligible && !state.readOnly) {
    items.push({
      title: "Wake " + d.name + " (Wake-on-LAN)",
      sub: "Send allowlisted magic packet to " + d.name,
      category: "WoL",
      run: () => { switchTab("constellation"); triggerWoL(d.wol_id || d.id); },
    });
  }
  items.push({
    title: "View on Tailnet Constellation",
    sub: "Open the map and focus " + d.name,
    category: "Map",
    run: () => focusConstellationNode(d.id),
  });
  if (canCopySSH(d) && !matchMedia("(max-width: 640px)").matches) items.push({ title: "Copy SSH", sub: "Copy a command for this peer", category: "Copy", run: () => copySSH(d) });
  deviceTabs(d).forEach((tab) => {
    const info = DEVICE_TAB_INFO[tab];
    if (info) items.push({ title: info.title, sub: info.sub, category: "Open", run: () => switchTab(tab) });
  });
  const addr = deviceAddress(d);
  items.push({
    title: "Copy Address",
    sub: addr ? "Copy " + addr + " to the clipboard" : "No address available",
    category: "Copy",
    run: () => copyDeviceAddress(d),
  });
  const starred = readStars().includes(d.id);
  items.push({
    title: (starred ? "Unstar " : "Star ") + d.name,
    sub: starred ? "Remove from starred devices" : "Pin to the top of Connections",
    category: "Star",
    run: () => { const now = toggleStar(d.id); showDeckToast((now ? "Starred " : "Unstarred ") + d.name); },
  });
  return items;
}

function setDeviceMenuHeader(d) {
  const head = qs("cmd-device-head");
  const title = qs("cmd-dialog-title");
  if (!head) return;
  if (!d) {
    head.classList.add("hidden");
    for (const id of ["cmd-device-name", "cmd-device-sub", "cmd-device-meta"]) qs(id).textContent = "";
    qs("cmd-sheet").classList.remove("device-scoped");
    if (title) title.textContent = "NodeHQ Quick Actions";
    qs("cmd-filter-input").placeholder = "Search quick actions";
    return;
  }
  const status = d.status_label || d.status || "";
  const sub = [d.role || d.os, status].filter(Boolean).join(" · ");
  qs("cmd-device-name").textContent = d.name;
  qs("cmd-device-sub").innerHTML = '<span class="status-dot ' + dotClassFor(d.status) + '"></span><span>' + escapeHtml(sub) + "</span>";
  const addr = deviceAddress(d);
  const conn = d.status === "not_joined" ? "Not on Tailscale" : (d.status_label || d.status || "");
  qs("cmd-device-meta").textContent = (addr ? "Address " + addr : "No Tailscale address") + (conn && conn !== status ? " · " + conn : "");
  head.classList.remove("hidden");
  qs("cmd-sheet").classList.add("device-scoped");
  if (title) title.textContent = d.name + " options";
  qs("cmd-filter-input").placeholder = "Search device actions";
}

function openDeviceMenu(deviceId) {
  const d = findFleetDevice(deviceId);
  if (d && retainedOnly(d)) return;
  if (!d) { openCmdPalette(); return; }
  cmdState.deviceId = d.id;
  showCmdPalette(d);
}

function showCmdPalette(device) {
  clearFeedback();
  setDeviceMenuHeader(device);
  cmdState.selectedIdx = 0;
  const input = qs("cmd-filter-input");
  input.value = "";
  renderCmdList();
  // Avoid opening the software keyboard when a touch user opens a sheet.
  const touch = matchMedia("(pointer: coarse)").matches;
  input.autofocus = !touch;
  qs("cmd-close-btn").autofocus = touch;
  const modal = qs("cmd-modal");
  if (!modal.open) modal.showModal();
  // Replacing an open device list can remove the focused button.
  (touch ? qs("cmd-close-btn") : input).focus();
  qs("cmd-list").scrollTop = 0;
}

function refreshOpenMenu() {
  if (!qs("cmd-modal").open) return;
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
  selectCmd(index);
  if (focused) {
    const touch = matchMedia("(pointer: coarse)").matches;
    (touch ? qs("cmd-close-btn") : qs("cmd-filter-input")).focus();
  }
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

function renderCmdList() {
  const q = (qs("cmd-filter-input").value || "").trim().toLowerCase();
  const scoped = cmdState.deviceId ? findFleetDevice(cmdState.deviceId) : null;
  const all = scoped ? getDeviceActions(scoped) : getQuickActions();
  cmdState.filtered = q ? all.filter((a) => (a.title + " " + a.sub + " " + a.category).toLowerCase().includes(q)) : all;
  if (cmdState.selectedIdx >= cmdState.filtered.length) cmdState.selectedIdx = Math.max(0, cmdState.filtered.length - 1);
  qs("cmd-list").scrollTop = 0;
  qs("cmd-list").innerHTML = cmdState.filtered
    .map((a, idx) => '<button type="button" class="cmd-item" data-cmd-idx="' + idx + '"><div class="cmd-item-main"><span class="cmd-item-title">' + escapeHtml(a.title) + '</span><span class="cmd-item-sub">' + escapeHtml(a.sub) + '</span></div><span class="cmd-item-cat mono">' + escapeHtml(a.category) + "</span></button>")
    .join("") || '<p class="cmd-empty" role="status">No matching actions</p>';
  qs("cmd-list").querySelectorAll(".cmd-item").forEach((button, idx) => {
    button.addEventListener("focus", () => selectCmd(idx));
    button.addEventListener("click", event => {
      // Native Space clicks arrive on keyup, potentially after another scroll.
      if (!event.detail && !commandVisible(button)) selectCmd(idx);
      else executeCmd(idx);
    });
  });
  selectCmd(cmdState.selectedIdx);
}

function selectCmd(idx) {
  const buttons = qs("cmd-list").querySelectorAll(".cmd-item");
  const selected = buttons[idx];
  cmdState.selectedIdx = idx;
  buttons.forEach(button => button.classList.toggle("selected", button === selected));
  qs("cmd-selection").textContent = selected
    ? cmdState.filtered[idx].title + ", " + (idx + 1) + " of " + buttons.length : "";
  selected?.scrollIntoView({ block: "nearest" });
}

function openCmdPalette() {
  cmdState.deviceId = null;
  showCmdPalette(null);
}

function closeCmdPalette() {
  const modal = qs("cmd-modal");
  if (modal.open) modal.close();
  cmdState.filtered = [];
  cmdState.deviceId = null;
  qs("cmd-list").innerHTML = "";
  setDeviceMenuHeader(null);
}

function handleCmdKey(e) {
  if (e.isComposing) return;
  const input = qs("cmd-filter-input");
  const buttons = qs("cmd-list").querySelectorAll(".cmd-item");
  if (e.key === "Tab") {
    // Wrap at both edges, including when filtering leaves no actions.
    const last = buttons[buttons.length - 1] || qs("cmd-close-btn");
    if ((e.shiftKey && e.target === input) || (!e.shiftKey && e.target === last)) {
      e.preventDefault();
      (e.shiftKey ? last : input).focus();
    }
  } else if ((e.key === "Enter" && e.target === input) ||
      (["Enter", " "].includes(e.key) && e.target.matches(".cmd-item"))) {
    const idx = cmdState.selectedIdx;
    const selected = buttons[idx];
    if (e.repeat || !selected || (e.target !== input && e.target !== selected)) {
      e.preventDefault();
      return;
    }
    if (!commandVisible(selected)) {
      e.preventDefault();
      selectCmd(idx); // Reveal a manually scrolled-away action before accepting it.
    } else if (e.target === input) {
      e.preventDefault();
      // Wake must be deliberately activated on its own button.
      if (cmdState.filtered[idx].category === "WoL") selected.focus();
      else executeCmd(idx);
    }
  } else if (buttons.length && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
    e.preventDefault();
    const delta = e.key === "ArrowDown" ? 1 : -1;
    const idx = (cmdState.selectedIdx + delta + buttons.length) % buttons.length;
    if (e.target === input) selectCmd(idx);
    else buttons[idx].focus();
  }
}

function commandVisible(button) {
  const row = button.getBoundingClientRect();
  const list = qs("cmd-list").getBoundingClientRect();
  if (typeof button.checkVisibility === "function") {
    if (!button.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false;
  } else {
    // Older WebKit has no checkVisibility. Never accept an invisible command.
    for (let el = button; el; el = el.parentElement) {
      const style = getComputedStyle(el);
      if (style.visibility !== "visible" || style.opacity === "0" || style.contentVisibility === "hidden") return false;
    }
  }
  return row.width > 0 && row.height > 0 && row.top >= Math.max(list.top, 0) - 1 &&
    row.bottom <= Math.min(list.bottom, innerHeight) + 1;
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
    state.demo = state.serverDemo || new URLSearchParams(location.search).get("demo") === "1";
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
    if (!state.demo && !state.liveTmux) state.activeSession = "host";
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
  updateClocks();
  setInterval(updateClocks, 15000);

  document.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  qs("fleet-grid").addEventListener("click", openDeviceQR);
  qs("demo-toggle").addEventListener("click", () => setDemoMode(!state.demo));
  qs("switch-to-demo-btn").addEventListener("click", () => setDemoMode(true));

  qs("theme-cycle-btn").addEventListener("click", cycleTheme);
  qs("mob-theme-btn").addEventListener("click", cycleTheme);
  qs("quick-upload-btn").addEventListener("click", () => switchTab("files"));
  qs("side-open-local-ai").addEventListener("click", () => switchTab("local-ai"));
  qs("side-refresh-btn").addEventListener("click", () => { fetchFleet(); fetchLocalAI(); fetchServices(); });
  document.querySelectorAll(".view-switch-btn").forEach((btn) => {
    btn.addEventListener("click", () => setView(btn.dataset.view));
  });
  if (qs("refresh-btn")) qs("refresh-btn").addEventListener("click", () => {
    const btn = qs("refresh-btn");
    btn.classList.remove("spin");
    void btn.offsetWidth;
    btn.classList.add("spin");
    fetchFleet(); fetchLocalAI(); fetchServices();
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
  qs("cmd-modal").addEventListener("keydown", handleCmdKey);
  qs("cmd-modal").addEventListener("cancel", () => {
    cmdState.filtered = [];
    cmdState.deviceId = null;
    qs("cmd-list").innerHTML = "";
    setDeviceMenuHeader(null);
  });
  let constResizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(constResizeTimer);
    constResizeTimer = setTimeout(() => {
      if (state.activeTab === "constellation" && state.lastTopology) renderTopology(state.lastTopology);
    }, 120);
  });
  qs("cmd-close-btn").addEventListener("click", closeCmdPalette);
  qs("cmd-modal").addEventListener("click", (e) => { if (e.target === qs("cmd-modal")) closeCmdPalette(); });
  qs("cmd-filter-input").addEventListener("focus", () => selectCmd(cmdState.selectedIdx));
  qs("cmd-filter-input").addEventListener("input", () => { cmdState.selectedIdx = 0; renderCmdList(); });
  document.addEventListener("keydown", (e) => {
    if (qs("clipboard-editor")?.open) return;
    if (document.querySelector(".qr-sheet[open]")) return;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      qs("cmd-modal").open && !cmdState.deviceId ? closeCmdPalette() : openCmdPalette();
      return;
    }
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
  qs("new-session-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const inp = qs("new-session-name");
    if (isDemoTerminalDisabled()) {
      showDeckToast("Read-only demo");
      return;
    }
    sendTerminal({ type: "create", name: inp.value.trim() });
    inp.value = "";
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
    const feedback = beginFeedback();
    try { await handleNodeHQUpload(); }
    catch (error) {
      qs("upload-status-badge").textContent = "Failed";
      qs("upload-feedback").textContent = error.message || "Upload interrupted";
    } finally {
      button.disabled = false;
      feedback.show(qs("upload-feedback").textContent);
    }
  });
  syncClipboardVisibility = initClipboard({ state, apiFetch, apiUrl, showDeckToast, beginFeedback });
  syncTransfersMode = initTransfers({ state, apiUrl, onDelivered: () => fetchFiles(state.currentPath) });
  syncTransfersMode();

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
  const deck = document.querySelector(".deck-body");
  const output = qs("term-output");
  output.addEventListener("scroll", rememberTranscript);
  const regions = [deck, qs("term-cwd"), output, qs("term-active-label"), qs("connection-message")];
  const updateTabStops = () => {
    for (const region of regions) {
      if (getComputedStyle(region).overflowY === "auto" && region.scrollHeight > region.clientHeight) {
        region.tabIndex = 0;
      } else region.removeAttribute("tabindex");
    }
  };
  const sizes = new ResizeObserver(() => {
    rememberTranscript();
    restoreTranscript();
    updateTabStops();
  });
  sizes.observe(deck.querySelector("main"));
  regions.forEach(region => sizes.observe(region));
  // Appending a line can create overflow without resizing the transcript.
  new MutationObserver(updateTabStops).observe(output, { childList: true });
  document.body.classList.add("dashboard-ready");
  switchTab("connections");
  if (history.state?.tab && qs("panel-" + history.state.tab)) switchTab(history.state.tab);
  setInterval(() => {
    if (!state.localAIHidden && (state.activeTab === "connections" || state.activeTab === "local-ai")) fetchLocalAI();
    if (state.activeTab === "constellation") fetchTopology();
  }, 2500);
}

window.addEventListener("hashchange", () => { handledDeviceHash = null; focusDeviceFromHash(); });
init();
