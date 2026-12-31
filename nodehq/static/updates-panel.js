import { observe, remainingMs, startStatsRequest } from "./stats-observation.js";

// Use text nodes throughout. A helper can report numbers, never markup.
function element(tag, text, className) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function badge(card, device, count) {
  const name = card?.querySelector(".hw-name");
  if (!name) return;
  device.update_count = count;
  const existing = name.querySelector(".update-count");
  if (!Number.isSafeInteger(count) || count < 1) {
    existing?.remove();
    return;
  }
  const label = count + (count === 1 ? " update" : " updates");
  if (existing?.textContent === label) return;
  const next = element("span", label, "update-count");
  if (existing) existing.replaceWith(next);
  else name.append(next);
}

// A detail response can arrive after a poll, view change or full fleet reload.
// Only a unique device in the current fleet may own a badge or its timer.
let targets = new Map();
export function showUpdateBadges(grid, devices) {
  const byId = new Map();
  for (const device of devices) byId.set(device.id, byId.has(device.id) ? null : device);
  const next = new Map();
  for (const card of grid.querySelectorAll("[data-device-id]")) {
    const device = byId.get(card.dataset.deviceId);
    if (!device) {
      card.querySelector(".update-count")?.remove();
      continue;
    }
    // Rebind the timer and its accepted count to the new card. The incoming
    // helper still has to pass the same ordering check as a poll or detail.
    const paired = device.helper && !device.is_self && device.helper.state !== "simulated";
    const previous = targets.get(device.id);
    const target = previous && (paired || previous.device === device) ? previous : {};
    let count = device.update_count;
    if (paired && target.observation) {
      count = target.timer != null ? target.device.update_count : fleetCount(device);
    }
    target.device = device;
    target.card = card;
    next.set(device.id, target);
    badge(card, device, count);
  }
  for (const [id, target] of targets) {
    if (next.get(id) !== target) clearTimeout(target.timer);
  }
  targets = next;
  checkBadges();
  document.addEventListener("visibilitychange", checkBadges);
  window.addEventListener("pageshow", checkBadges);
}

function fleetCount(device) {
  return Number(device.tailscale?.update_available === true);
}

function expireBadge(target) {
  clearTimeout(target.timer);
  target.timer = null;
  target.observation.mono = 0; // A clock correction cannot revive this sample.
  badge(target.card, target.device, fleetCount(target.device));
}

function checkBadges() {
  for (const target of targets.values()) {
    if (target.timer != null && remainingMs(target.observation) <= 0) expireBadge(target);
  }
}

function applyBadge(target, sample, count, started) {
  const live = sample.state === "live";
  if (live && (!Number.isFinite(sample.timestamp) || !Number.isFinite(sample.fresh_ms ?? 0))) return false;
  const observation = observe(target.observation, sample, started);
  if (observation === target.observation) return false;
  target.observation = observation;
  clearTimeout(target.timer);
  target.timer = null;
  if (observation.helper.state === "live") {
    const remaining = remainingMs(observation);
    if (remaining <= 0) {
      expireBadge(target);
      return false;
    }
    target.timer = setTimeout(() => expireBadge(target), Math.ceil(remaining));
  }
  if (observation.helper === sample) badge(target.card, target.device, count);
  return true;
}

export function refreshHelperBadge(device, started, sample = device.helper) {
  const target = targets.get(device.id);
  if (target?.device !== device || !sample || device.is_self || sample.state === "simulated") return;
  if (target.sample === sample) return; // Local redraw.
  target.sample = device.helper;
  let count = fleetCount(device);
  if (sample.state === "live") {
    const info = sample.updates;
    const client = info?.tailscale;
    const fallback = device.tailscale;
    const matches = !client?.version || client.version === fallback?.version;
    const advice = client?.update_available ?? (matches && fallback?.update_available);
    count = (info?.os.pending_updates ?? 0) + Number(advice === true);
  }
  applyBadge(target, sample, count, started);
}

function relative(seconds) {
  if (seconds < 60) return "Less than a minute ago";
  const [unit, scale] = seconds >= 86400 ? ["day", 86400] : seconds >= 3600 ? ["hour", 3600] : ["minute", 60];
  return new Intl.RelativeTimeFormat("en").format(-Math.floor(seconds / scale), unit);
}

function readings(info) {
  const list = element("dl");
  function row(label, value, pill) {
    const group = element("div");
    const detail = element("dd");
    detail.append(value || "Unavailable");
    if (pill) detail.append(element("span", pill, "update-pill"));
    group.append(element("dt", label), detail);
    list.append(group);
    return detail;
  }

  const {os, tailscale, containers} = info;
  const count = os.pending_updates;
  row("Operating system", [os.name, os.version].filter(Boolean).join(" "),
      count == null ? "" : count === 0 ? "None pending" : count + " pending");
  row("Tailscale", tailscale.version, tailscale.update_available ? "Update available" : "");
  if (containers) {
    const detail = row("Containers", containers.running + " running");
    const days = containers.oldest_image_age_days;
    if (days != null) {
      const age = days === 0 ? "under a day" : days + (days === 1 ? " day" : " days");
      detail.append(element("small", "Oldest image is " + age + " old"));
    }
  }
  let reboot;
  if (info.boot_time && info.uptime_seconds != null) {
    reboot = element("time", relative(info.uptime_seconds));
    reboot.dateTime = info.boot_time;
    reboot.title = new Date(info.boot_time).toLocaleString();
  }
  row("Last reboot", reboot, info.reboot_required ? "Reboot needed" : "");
  return list;
}

let current;
export async function showUpdates(device, apiUrl, commandVisible) {
  current?.abort();
  current = null;
  const panel = document.getElementById("updates-panel");
  const body = document.getElementById("updates-body");
  panel.hidden = !device;
  body.replaceChildren();
  if (!device) return;

  function renderDetail(content) {
    // Late readings can shrink the list after keyboard navigation. Leave
    // manually scrolled-away actions hidden until the next deliberate selection.
    const row = document.activeElement?.matches("#cmd-filter-input, .cmd-item")
      ? document.querySelector("#cmd-list .selected") : null;
    const keepVisible = row && commandVisible(row);
    if (content) body.replaceChildren(content);
    else body.textContent = "Update information unavailable.";
    if (keepVisible) row.scrollIntoView({block: "nearest"});
  }

  const started = startStatsRequest();
  const target = targets.get(device.id);
  const initial = target?.observation;
  const request = new AbortController();
  current = request;
  body.textContent = "Checking updates…";
  const deadline = setTimeout(() => request.abort(), 10000);
  try {
    const url = apiUrl("/api/fleet/" + encodeURIComponent(device.id) + "/updates");
    const response = await fetch(url, {signal: request.signal});
    if (!response.ok) throw new Error();
    const info = await response.json();
    if (info.device_id !== device.id) throw new Error();
    if (request.signal.aborted) return;
    if (!target || targets.get(device.id) !== target) throw new Error();
    const sample = info.helper ?? {state: "unpaired"};
    // Only a poll started after this request can supersede its pairing or state.
    // A matching live sample can still provide details and shorten expiry.
    const latest = target.observation;
    if (latest !== initial && latest.order > started.order && (latest.helper.series !== sample.series
        || latest.helper.state !== "live" || sample.state !== "live")) throw new Error();
    if (!applyBadge(target, sample, info.update_count, started)) throw new Error();
    renderDetail(readings(info));
  } catch {
    if (current === request) renderDetail();
  } finally {
    clearTimeout(deadline);
  }
}
