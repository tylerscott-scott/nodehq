const byId = (id) => document.getElementById(id);

function elapsed(seconds) {
  if (seconds < 60) return seconds + "s";
  if (seconds < 3600) return Math.floor(seconds / 60) + "m";
  return Math.floor(seconds / 3600) + "h " + Math.floor(seconds % 3600 / 60) + "m";
}

export function paintProgress(pill, job) {
  const status = job?.progress_state;
  pill.hidden = !["working", "stalled"].includes(status);
  if (pill.hidden) {
    pill.removeAttribute("title");
    delete pill.dataset.state;
    return;
  }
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

// Repeated timer ticks share a request. Only a newer authoritative update
// (e.g. a mutation or socket acknowledgement) can supersede it.
export function createPoll(load, render, timeout = 20000) {
  let current = null;
  function invalidate() {
    current?.controller.abort();
    current = null;
  }
  function refresh() {
    if (current) return current.promise;
    const request = { controller: new AbortController() };
    current = request;
    const timer = setTimeout(() => {
      if (current === request) invalidate();
    }, timeout);
    request.promise = (async () => {
      try {
        const data = await load(request.controller.signal);
        if (current === request && data != null) render(data);
      } catch (error) {
        // apiFetch reports connectivity failures. Retain the last good sample.
        if (!request.controller.signal.aborted) console.error(error);
      } finally {
        clearTimeout(timer);
        if (current === request) current = null;
      }
    })();
    return request.promise;
  }
  return { refresh, invalidate };
}

export function sameSession(a, b) {
  return !!a && !!b && a.name === b.name && a.session_id === b.session_id &&
    a.generation === b.generation;
}

export function liveIdentity(session) {
  return session?.mode === "tmux" && /^\$[0-9]+$/.test(session.session_id) &&
    /^[0-9]+-[0-9]+-[0-9]+$/.test(session.generation);
}

export function initJobControls({ state, apiFetch, apiUrl, showDeckToast, attach, detach }) {
  const list = byId("term-session-list");
  const sheet = byId("stop-sheet");
  const cancel = byId("stop-cancel");
  const confirm = byId("stop-confirm");
  const rows = new Map();
  let featured = null;
  let target = null;
  let stopping = false;

  function canStop(session) {
    return state.liveTmux && !state.demo && !state.readOnly && liveIdentity(session) && session.can_stop;
  }

  function makeRow(name) {
    const row = byId("term-session-row").content.firstElementChild.cloneNode(true);
    const open = row.querySelector(".session-btn");
    const stop = row.querySelector(".session-stop");
    row.querySelector(".session-name").textContent = name;
    open.dataset.session = name;
    open.addEventListener("click", () => attach(row.session));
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
    const selected = state.activeSession || state.requestedSession;
    if (state.liveTmux && selected && !sessions.some(s => sameSession(s, selected))) detach();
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
      open.disabled = state.liveTmux && !liveIdentity(session);
      const active = sameSession(session, state.activeSession);
      open.classList.toggle("active", active);
      open.setAttribute("aria-pressed", String(active));
      row.querySelector(".session-windows").textContent = session.windows + "w";
      paintProgress(row.querySelector(".job-progress"), session);
      stop.disabled = !canStop(session);
      stop.title = stop.disabled ? (state.demo ? "Read-only demo" : "Requires a supported live tmux session") : "";
    }
    // Highlight a stalled session first. The full list stays in Terminal.
    featured = sessions.find(s => s.progress_state === "stalled") ||
      sessions.find(s => sameSession(s, state.activeSession)) || sessions[0];
    byId("job-coding-text").textContent = featured?.progress_state ? featured.name : "Open terminal";
    paintProgress(byId("job-coding").querySelector(".job-progress"), featured);
  }

  // Allocate revisions at request start, across GET, Create and socket attach.
  // A late acknowledgement can still select a row, never restore an old list.
  let sequence = 0;
  let applied = 0;
  const nextRevision = () => ++sequence;
  function replaceSessions(sessions, revision) {
    if (!Array.isArray(sessions) || revision < applied) return false;
    applied = revision;
    render(sessions);
    return true;
  }

  const poll = createPoll(async signal => {
    const revision = nextRevision();
    const response = await apiFetch(apiUrl("/api/terminal/sessions"), { signal });
    if (!response.ok) return;
    const { sessions } = await response.json();
    return { sessions, revision };
  }, data => replaceSessions(data.sessions, data.revision));

  function refresh() {
    if (!state.viewer && (state.liveTmux || state.demo)) return poll.refresh();
  }

  function applyCreation(sessions, revision) {
    // A GET started during Create can have a higher revision but older rows.
    poll.invalidate();
    return replaceSessions(sessions, revision);
  }

  function reconcile() {
    applied = nextRevision();
    poll.invalidate();
    return poll.refresh();
  }

  function acknowledge(sessions, revision) {
    if (replaceSessions(sessions, revision)) return;
    const row = rows.get(state.activeSession.name);
    if (sameSession(row?.session, state.activeSession)) {
      const open = row.querySelector(".session-btn");
      open.classList.add("active");
      open.setAttribute("aria-pressed", "true");
    }
  }

  function clearSelection() {
    for (const row of rows.values()) {
      const open = row.querySelector(".session-btn");
      open.classList.remove("active");
      open.setAttribute("aria-pressed", "false");
    }
  }

  byId("job-coding").addEventListener("click", () => {
    if (!featured || sameSession(featured, state.activeSession)) return;
    if (state.liveTmux && !liveIdentity(featured)) detach();
    else if (state.demo || state.liveTmux) attach(featured);
  });
  cancel.addEventListener("click", () => sheet.close());
  sheet.addEventListener("cancel", event => { if (stopping) event.preventDefault(); });
  sheet.addEventListener("close", () => { if (!sheet.open) target = null; });
  confirm.addEventListener("click", async () => {
    if (!sheet.open || stopping || !target || !canStop(target)) return;
    const selected = target;
    const { name, session_id } = selected;
    stopping = cancel.disabled = confirm.disabled = true;
    confirm.textContent = "Stopping…";
    sheet.setAttribute("aria-busy", "true");
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 10000);
    let message = "Couldn’t confirm the stop. Check the session list.";
    try {
      const path = "/api/terminal/sessions/" + encodeURIComponent(name) + "/stop";
      const url = new URL(apiUrl(path), location.origin);
      url.searchParams.set("session_id", session_id);
      url.searchParams.set("generation", selected.generation);
      const response = await apiFetch(url.pathname + url.search, { method: "POST", signal: controller.signal });
      const result = response.ok ? await response.json() : null;
      const stopped = result?.ok && result.stopped && result.session === name;
      if (stopped) {
        message = "Stopped session ‘" + name + "’.";
      } else if (response.status === 404) {
        message = "That session is no longer available.";
      } else if (response.status === 403) {
        message = "You don’t have permission to stop this session.";
      }
      if (response.status === 404 || stopped) {
        const latest = Array.from(rows.values(), row => row.session);
        replaceSessions(latest.filter(s => !sameSession(s, selected)), nextRevision());
      }
    } catch {
      // A lost response does not tell us whether tmux stopped the session.
    } finally {
      clearTimeout(timer);
      stopping = cancel.disabled = confirm.disabled = false;
      confirm.textContent = "Stop Session";
      sheet.removeAttribute("aria-busy");
      sheet.close();
      showDeckToast(message);
      // Even a failed POST may have succeeded on the server. A GET that
      // started before it cannot settle that question.
      await reconcile();
      if (state.activeTab === "terminal" && document.activeElement === document.body) {
        (list.querySelector(".session-btn") || byId("new-session-name")).focus();
      }
    }
  });
  return { nextRevision, applyCreation, acknowledge, reconcile, refresh, clearSelection };
}
