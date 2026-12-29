const byId = name => document.getElementById("activity-" + name);
const preference = "nodehq.browserAlerts";
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

function optedIn() {
  try { return localStorage.getItem(preference) === "on"; }
  catch { return false; }
}

export function initActivity({ apiUrl, demo, fleetDevices }) {
  const open = byId("open");
  const sheet = byId("sheet");
  const toggle = byId("notify");
  const test = byId("test");
  const result = byId("result");
  const kind = byId("kind");
  const device = byId("device");
  const list = byId("list");
  const supported = window.isSecureContext && "Notification" in window;
  let previous = null;
  let events = [];
  let unread = new Set();
  let revision = 0;
  let rendering = "";
  let sending = false;

  async function request(path, method = "GET") {
    const response = await fetch(apiUrl(path), { method, cache: "no-store" });
    if (!response.ok) throw new Error("Request failed");
    return response.json();
  }

  function updateToggle() {
    const denied = supported && Notification.permission === "denied";
    toggle.disabled = demo || !supported || denied;
    toggle.checked = !toggle.disabled && Notification.permission === "granted" && optedIn();
    byId("hint").textContent = demo ? "Read-only demo. Alerts stay in this preview."
      : !supported ? "Notifications require a supported browser and a secure connection."
      : denied ? "Allow notifications in your browser settings to turn this on."
      : "Show new alerts while NodeHQ is open on this device.";
  }

  toggle.addEventListener("change", async () => {
    toggle.disabled = true;
    try {
      const enabled = toggle.checked && await Notification.requestPermission() === "granted";
      localStorage.setItem(preference, enabled ? "on" : "off");
    } catch {
      result.textContent = "Couldn’t save your notification preference.";
    } finally {
      updateToggle();
    }
  });

  async function notify(alert) {
    const options = { body: alert.message, tag: alert.id };
    try {
      // Mobile browsers can require persistent notifications from a service worker.
      if ("serviceWorker" in navigator) {
        const registration = await navigator.serviceWorker.register("/static/alert-worker.js");
        if (!registration.active) {
          const worker = registration.installing || registration.waiting;
          await new Promise((resolve, reject) => {
            if (!worker) return reject();
            worker.addEventListener("statechange", () => {
              if (worker.state === "activated") resolve();
              if (worker.state === "redundant") reject();
            });
          });
        }
        if (toggle.checked && optedIn()) await registration.showNotification("NodeHQ", options);
      } else {
        new Notification("NodeHQ", options);
      }
    } catch {
      result.textContent = "Browser notification failed. Your alert is in the timeline.";
    }
  }

  function deviceName(id) {
    if (id === "host") return "This host";
    return fleetDevices().find(item => item.id === id)?.name || id;
  }

  function render() {
    const filtered = events.filter(event =>
      (!device.value || device.value === event.device_id) &&
      (!kind.value || (kind.value === "unread" ? unread.has(event.id) : kind.value === event.kind)));
    const key = filtered.map(e => e.id + unread.has(e.id) + deviceName(e.device_id)).join();
    byId("empty").textContent = filtered.length ? "" : "No activity matches this view.";
    if (key === rendering) return;
    rendering = key;
    const focused = document.activeElement?.dataset.ack;
    const rows = filtered.map(event => {
      const row = document.createElement("li");
      const text = document.createElement("div");
      const time = document.createElement("time");
      const date = new Date(event.time * 1000);
      time.dateTime = date.toISOString();
      time.textContent = dateFormat.format(date);
      const detail = document.createElement("small");
      detail.append(deviceName(event.device_id), time);
      text.append(event.message, detail);
      row.append(text);
      if (unread.has(event.id)) {
        row.className = "activity-unread";
        if (!demo) {
          const button = document.createElement("button");
          button.type = "button";
          button.textContent = "Acknowledge";
          button.dataset.ack = event.id;
          button.setAttribute("aria-label", "Acknowledge " + event.message + " for " + deviceName(event.device_id));
          row.append(button);
        }
      }
      return row;
    });
    list.replaceChildren(...rows);
    if (focused) (list.querySelector('[data-ack="' + focused + '"]') || kind).focus({ preventScroll: true });
  }

  async function refresh() {
    const current = ++revision;
    try {
      const data = await request("/api/alerts");
      if (current !== revision) return;
      unread = new Set(data.alerts.filter(a => !a.acked).map(a => a.id));
      byId("badge").hidden = !unread.size;
      byId("badge").textContent = unread.size;
      open.setAttribute("aria-label", "Activity & Alerts, " + unread.size + " unacknowledged");
      const status = configured => configured ? "configured" : "off";
      byId("channels").textContent = "ntfy " + status(data.config.ntfy) + "  ·  Webhook " + status(data.config.webhook);
      test.disabled = demo || data.mode === "demo" || sending;
      if (!demo && data.mode === "live" && previous && toggle.checked && optedIn()) {
        for (const alert of data.alerts) {
          if (!alert.acked && !previous.has(alert.id)) void notify(alert);
        }
      }
      previous = new Set(data.alerts.map(a => a.id));
      if (!sheet.open) return;
      const timeline = await request("/api/timeline?limit=500");
      if (current !== revision) return;
      events = timeline.events;
      const devices = new Set(events.map(event => event.device_id));
      if (device.value) devices.add(device.value);
      const selected = device.value;
      const options = Array.from(devices).sort().map(id => new Option(deviceName(id), id));
      device.replaceChildren(new Option("All devices", ""), ...options);
      device.value = selected;
      byId("error").textContent = "";
      render();
    } catch {
      if (current !== revision) return;
      byId("empty").textContent = "";
      byId("error").textContent = "Couldn’t refresh activity. Retrying shortly.";
      open.setAttribute("aria-label", "Activity & Alerts, refresh failed");
    }
  }

  test.addEventListener("click", async () => {
    if (demo || sending) return;
    sending = test.disabled = true;
    result.textContent = "Sending…";
    try {
      const { delivery } = await request("/api/alerts/test", "POST");
      const failed = Object.keys(delivery).filter(channel => !delivery[channel]);
      result.textContent = failed.length ? "Delivery failed for " + failed.join(" and ") + "."
        : Object.keys(delivery).length ? "Test alert sent." : "Test alert added to the local feed.";
    } catch {
      result.textContent = "Couldn’t send a test alert.";
    } finally {
      sending = false;
      await refresh();
    }
  });

  list.addEventListener("click", async event => {
    const button = event.target.closest("[data-ack]");
    if (demo || !button || button.disabled) return;
    button.disabled = true;
    try {
      await request("/api/alerts/" + encodeURIComponent(button.dataset.ack) + "/ack", "POST");
      result.textContent = "Alert acknowledged.";
      await refresh();
      if (sheet.open) (list.querySelector("[data-ack]") || kind).focus({ preventScroll: true });
    } catch {
      button.disabled = false;
      byId("error").textContent = "Couldn’t acknowledge this alert. Try again.";
    }
  });

  kind.addEventListener("change", render);
  device.addEventListener("change", render);
  open.disabled = false;
  open.addEventListener("click", () => {
    updateToggle();
    sheet.showModal();
    refresh();
  });
  byId("close").addEventListener("click", () => sheet.close());
  sheet.addEventListener("close", () => open.focus());
  window.addEventListener("storage", updateToggle);
  updateToggle();
  refresh();
  setInterval(refresh, 15000);
}
