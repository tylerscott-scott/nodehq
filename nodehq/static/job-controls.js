const byId = (id) => document.getElementById(id);

function elapsed(seconds) {
  if (seconds < 60) return seconds + "s";
  if (seconds < 3600) return Math.floor(seconds / 60) + "m";
  return Math.floor(seconds / 3600) + "h " + Math.floor(seconds % 3600 / 60) + "m";
}

export function paintProgress(pill, job) {
  const status = job?.progress_state;
  pill.hidden = !["working", "stalled"].includes(status);
  if (pill.hidden) return;
  pill.className = "job-progress";
  const age = elapsed(job.idle_seconds);
  pill.dataset.state = status;
  pill.textContent = status === "stalled" ? "Stalled · " + age : "Still working · Active " + age + " ago";
  pill.title = "Last progress " + new Date(job.last_progress_at).toLocaleString();
}

export function paintJobRows(container, jobs) {
  container.querySelectorAll(".glass-badge").forEach((pill, i) => {
    if (jobs[i]?.progress_state) paintProgress(pill, jobs[i]);
  });
}

export function initJobControls({ state, apiFetch, apiUrl, showDeckToast, attach, detach }) {
  const list = byId("term-session-list");
  const sheet = byId("stop-sheet");
  const cancel = byId("stop-cancel");
  const confirm = byId("stop-confirm");
  const rows = new Map();
  let featured = null;
  let revision = 0;
  let target = null;
  let stopping = false;

  function canStop(session) {
    return state.liveTmux && !state.demo && !state.readOnly && session.mode === "tmux" && session.can_stop;
  }

  function makeRow(name) {
    const row = byId("term-session-row").content.firstElementChild.cloneNode(true);
    const open = row.querySelector(".session-btn");
    const stop = row.querySelector(".session-stop");
    row.querySelector(".session-name").textContent = name;
    open.dataset.session = name;
    open.addEventListener("click", () => attach(name));
    stop.setAttribute("aria-label", "Stop session " + name);
    stop.addEventListener("click", () => {
      if (stopping || !canStop(row.session)) return;
      // Keep the selected identity fixed even if a refresh changes the list.
      target = row.session;
      byId("stop-name").textContent = name;
      sheet.showModal();
    });
    rows.set(name, row);
    list.append(row);
    return row;
  }

  function render(sessions) {
    ++revision;
    const names = new Set(sessions.map(s => s.name));
    for (const [name, row] of rows) {
      if (names.has(name)) continue;
      row.remove();
      rows.delete(name);
    }
    for (const session of sessions) {
      const row = rows.get(session.name) || makeRow(session.name);
      row.session = session;
      const open = row.querySelector(".session-btn");
      const stop = row.querySelector(".session-stop");
      const active = session.name === state.activeSession;
      open.classList.toggle("active", active);
      open.setAttribute("aria-pressed", String(active));
      row.querySelector(".session-windows").textContent = session.windows + "w";
      paintProgress(row.querySelector(".job-progress"), session);
      stop.disabled = !canStop(session);
      stop.title = stop.disabled ? (state.demo ? "Read-only demo" : "Requires a supported live tmux session") : "";
    }
    // Highlight a stalled session first. The full list stays in Terminal.
    featured = sessions.find(s => s.progress_state === "stalled") ||
      sessions.find(s => s.name === state.activeSession) || sessions[0];
    byId("job-coding-text").textContent = featured?.progress_state ? featured.name : "Open terminal";
    paintProgress(byId("job-coding").querySelector(".job-progress"), featured);
  }

  async function refresh() {
    if (!state.liveTmux && !state.demo) return;
    const request = ++revision;
    try {
      const response = await apiFetch(apiUrl("/api/terminal/sessions"));
      if (!response.ok) return;
      const data = await response.json();
      if (revision === request) render(data.sessions);
    } catch {
      // apiFetch reports connectivity errors. Preserve the last known list.
    }
  }

  byId("job-coding").addEventListener("click", () => {
    if (featured && (state.demo || featured.can_stop) && featured.name !== state.activeSession) {
      attach(featured.name);
    }
  });
  cancel.addEventListener("click", () => sheet.close());
  sheet.addEventListener("cancel", event => { if (stopping) event.preventDefault(); });
  sheet.addEventListener("close", () => { if (!sheet.open) target = null; });
  confirm.addEventListener("click", async () => {
    if (!sheet.open || stopping || !target || !canStop(target)) return;
    const { name, session_id } = target;
    stopping = cancel.disabled = confirm.disabled = true;
    confirm.textContent = "Stopping…";
    sheet.setAttribute("aria-busy", "true");
    let message = "Couldn’t confirm the stop. Check the session list.";
    try {
      const path = "/api/terminal/sessions/" + encodeURIComponent(name) + "/stop";
      const url = new URL(apiUrl(path), location.origin);
      if (session_id) url.searchParams.set("session_id", session_id);
      const response = await apiFetch(url.pathname + url.search, { method: "POST" });
      const result = await response.json();
      if (response.ok && result.ok && result.stopped && result.session === name) {
        message = "Stopped session ‘" + name + "’.";
        detach(name);
        const latest = Array.from(rows.values(), row => row.session);
        render(latest.filter(s => s.name !== name || s.session_id !== session_id));
      } else if (response.status === 404) {
        message = "That session is no longer available.";
        detach(name);
      } else if (response.status === 403) {
        message = "You don’t have permission to stop this session.";
      }
    } catch {
      // A lost response does not tell us whether tmux stopped the session.
    } finally {
      stopping = cancel.disabled = confirm.disabled = false;
      confirm.textContent = "Stop Session";
      sheet.removeAttribute("aria-busy");
      sheet.close();
      showDeckToast(message);
      await refresh();
      if (state.activeTab === "terminal" && document.activeElement === document.body) {
        (list.querySelector(".session-btn") || byId("new-session-name")).focus();
      }
    }
  });
  return { render, refresh };
}
