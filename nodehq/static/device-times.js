// Anchor only on receipt of a new snapshot. Changing views or opening a
// device must not reset the elapsed time or depend on the user's wall clock.
let serverTimeAtOrigin;

export function syncDeviceClock(updatedAt) {
  serverTimeAtOrigin = updatedAt * 1000 - performance.now();
}

function serverNow() {
  return serverTimeAtOrigin + performance.now();
}

function lastSeenLabel(stamp) {
  const minutes = Math.floor((serverNow() - stamp) / 60000);
  if (minutes < 1) return "Last seen just now";
  if (minutes < 60) return `Last seen ${minutes}m ago`;
  if (minutes < 1440) return `Last seen ${Math.floor(minutes / 60)}h ago`;
  return `Last seen ${Math.floor(minutes / 1440)}d ago`;
}

export function refreshDeviceTimes() {
  for (const time of document.querySelectorAll("time.device-last-seen, time.device-key-warning")) {
    const stamp = Date.parse(time.dateTime);
    const label = time.classList.contains("device-last-seen")
      ? lastSeenLabel(stamp)
      : expiryLabel(stamp, Boolean(time.closest("#cmd-device-times")));
    if (label !== time.textContent) time.textContent = label;
  }
}

function timeLabel(className, stamp, label, detail) {
  const time = document.createElement("time");
  const date = new Date(stamp);
  time.className = className;
  time.dateTime = date.toISOString();
  time.title = date.toLocaleString();
  time.textContent = label;
  if (!detail) return time.outerHTML;
  const absolute = document.createElement("span");
  absolute.className = "device-time-absolute";
  absolute.textContent = time.title;
  return time.outerHTML + absolute.outerHTML;
}

function expiredLabel(detail) {
  return detail ? "Key expired — re-authenticate on device" : "Key expired";
}

function expiryLabel(stamp, detail) {
  const days = (stamp - serverNow()) / 86400000;
  if (days <= 0) return expiredLabel(detail);
  if (days < 1 / 24) return "Key expires in under an hour";
  const count = Math.ceil(days < 1 ? days * 24 : days);
  const unit = days < 1 ? "hour" : "day";
  return `Key expires in ${count} ${unit}${count === 1 ? "" : "s"}`;
}

export function deviceTimesHTML(device, detail = false) {
  let html = "";
  if (device.status === "offline") {
    const seen = Date.parse(device.last_seen);
    if (Number.isFinite(seen)) {
      html += timeLabel("device-last-seen", seen, lastSeenLabel(seen), detail);
    } else if (!detail) {
      // The detail header and wide cards already include the offline status.
      html += '<span class="device-offline">Offline</span>';
    }
  }
  const expiry = Date.parse(device.key_expiry);
  if (device.key_expired && (!Number.isFinite(expiry) || expiry > serverNow())) {
    // No reliable timestamp. A plain label cannot revert to a countdown on tick.
    html += `<span class="device-key-warning">${expiredLabel(detail)}</span>`;
  } else if (Number.isFinite(expiry)) {
    if (device.key_expiry_warning || device.key_expired) {
      html += timeLabel("device-key-warning", expiry, expiryLabel(expiry, detail), detail);
    } else if (detail) {
      html += timeLabel("device-key-schedule", expiry, "Key expires", detail);
    }
  }
  return html;
}
