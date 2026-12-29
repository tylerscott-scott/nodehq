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

export function showUpdateBadges(grid, devices) {
  const byId = new Map(devices.map(d => [d.id, d]));
  for (const card of grid.querySelectorAll("[data-device-id]")) {
    const device = byId.get(card.dataset.deviceId);
    if (device) badge(card, device, device.update_count);
  }
}

export function refreshHelperBadge(block, device) {
  if (device.is_self || device.helper.state === "simulated") return;
  const info = device.helper.state === "live" ? device.helper.updates : null;
  const client = info?.tailscale.update_available ?? device.tailscale?.update_available;
  badge(block.closest("[data-device-id]"), device, (info?.os.pending_updates ?? 0) + Number(client === true));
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
    body.replaceChildren(readings(info));
    const card = [...document.querySelectorAll("#fleet-grid [data-device-id]")]
      .find(item => item.dataset.deviceId === device.id);
    badge(card, device, info.update_count);
  } catch {
    if (current === request) body.textContent = "Update information unavailable.";
  } finally {
    clearTimeout(deadline);
  }
}
