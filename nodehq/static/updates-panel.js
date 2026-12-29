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
    const previous = targets.get(device.id);
    const target = previous?.device === device ? previous : {device};
    if (previous?.timestamp != null && device.helper?.timestamp === previous.timestamp) {
      target.timestamp = previous.timestamp;
      target.until = previous.until;
    }
    target.card = card;
    next.set(device.id, target);
    badge(card, device, device.update_count);
  }
  for (const [id, target] of targets) {
    if (next.get(id) !== target) clearTimeout(target.timer);
  }
  targets = next;
}

function fleetCount(device) {
  return Number(device.tailscale?.update_available === true);
}

function timedBadge(target, sample, count, started) {
  const {device} = target;
  const {timestamp, fresh_ms = 0} = sample;
  if (!Number.isFinite(timestamp) || !Number.isFinite(fresh_ms) || timestamp < target.timestamp) return false;
  let until = started + fresh_ms;
  if (timestamp === target.timestamp) until = Math.min(until, target.until);
  // Even an expired poll establishes a lower bound for delayed responses.
  target.timestamp = timestamp;
  target.until = until;
  const remaining = until - performance.now();
  if (remaining <= 0) return false;
  clearTimeout(target.timer);
  badge(target.card, device, count);
  target.timer = setTimeout(() => badge(target.card, device, fleetCount(device)), Math.ceil(remaining));
  return true;
}

export function refreshHelperBadge(device, started) {
  const target = targets.get(device.id);
  const sample = device.helper;
  if (target?.device !== device || !sample || device.is_self || sample.state === "simulated") return;
  if (target.sample === sample) return; // The same fleet was repainted. Keep the original timer.
  target.sample = sample;
  if (sample.state === "live") {
    const info = sample.updates;
    const client = info?.tailscale;
    const fallback = device.tailscale;
    const matches = !client?.version || client.version === fallback?.version;
    const advice = client?.update_available ?? (matches && fallback?.update_available);
    const count = (info?.os.pending_updates ?? 0) + Number(advice === true);
    if (timedBadge(target, sample, count, started)) return;
    if (sample.timestamp < target.timestamp) return;
  }
  clearTimeout(target.timer);
  badge(target.card, device, fleetCount(device));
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
export async function showUpdates(device, apiUrl) {
  current?.abort();
  current = null;
  const panel = document.getElementById("updates-panel");
  const body = document.getElementById("updates-body");
  panel.hidden = !device;
  body.replaceChildren();
  if (!device) return;

  const started = performance.now();
  const initial = device.helper;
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
    const target = targets.get(device.id);
    if (target?.device !== device) throw new Error();
    if (info.helper?.timestamp < target.timestamp) throw new Error();
    if (initial !== device.helper && (device.helper?.state !== "live"
        || !(info.helper?.timestamp > device.helper.timestamp))) throw new Error();
    if (info.helper?.state === "live") {
      if (!timedBadge(target, info.helper, info.update_count, started)) throw new Error();
    } else {
      clearTimeout(target.timer);
      badge(target.card, device, info.update_count);
    }
    body.replaceChildren(readings(info));
  } catch {
    if (current === request) body.textContent = "Update information unavailable.";
  } finally {
    clearTimeout(deadline);
  }
}
