function lastSeenLabel(stamp) {
  const minutes = Math.floor((Date.now() - stamp) / 60000);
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

function timeLabel(className, stamp, label) {
  const time = document.createElement("time");
  const date = new Date(stamp);
  time.className = className;
  time.dateTime = date.toISOString();
  time.title = date.toLocaleString();
  time.textContent = label;
  return time.outerHTML;
}

function expiryLabel(stamp, detail) {
  const days = (stamp - Date.now()) / 86400000;
  if (days <= 0) return detail ? "Key expired — re-authenticate on device" : "Key expired";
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
      html += timeLabel("device-last-seen", seen, lastSeenLabel(seen));
    } else if (!detail) {
      // The detail header and wide cards already include the offline status.
      html += '<span class="device-offline">Offline</span>';
    }
  }
  if (device.key_expiry_warning) {
    const expiry = Date.parse(device.key_expiry);
    if (Number.isFinite(expiry)) {
      html += timeLabel("device-key-warning", expiry, expiryLabel(expiry, detail));
    }
  }
  return html;
}
