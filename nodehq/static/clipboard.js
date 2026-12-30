const byId = id => document.getElementById(id);
const api = "/api/clipboard";

function element(tag, className, text = "") {
  const el = document.createElement(tag);
  el.className = className;
  el.textContent = text;
  return el;
}

function deviceLabel() {
  const ua = navigator.userAgent;
  if (/iPhone/.test(ua)) return "iPhone";
  if (/Windows/.test(ua)) return "Windows PC";
  if (/Macintosh/.test(ua)) return navigator.maxTouchPoints > 1 ? "iPad" : "Mac";
  return "Browser";
}

export function initClipboard({ state, apiFetch, apiUrl, showDeckToast: toast, beginFeedback }) {
  const history = byId("clipboard-history");
  const input = byId("clipboard-input");
  const sensitive = byId("clipboard-sensitive");
  const snippet = byId("clipboard-snippet");
  const ttl = byId("clipboard-ttl");
  const editor = byId("clipboard-editor");
  const draft = editor.querySelector("textarea");
  const error = editor.querySelector('[role="alert"]');
  const visible = () => state.activeTab === "files" && !document.hidden;
  let clips = [];
  let revealed = null;
  let requestId = 0;
  let loading = false;
  let clockOffset = 0;
  let poll, countdown;
  let editorSession = 0;
  let inputRevision = 0;
  let fillRequest = 0;
  input.addEventListener("input", () => { ++inputRevision; });
  const beginFill = () => {
    const request = ++fillRequest;
    const revision = inputRevision;
    const initial = input.value;
    return () => request === fillRequest && revision === inputRevision && input.value === initial;
  };

  function render(items) {
    // Leave selection, focus and horizontal scroll intact on unchanged polls.
    if (history.childElementCount && clips.length === items.length && items.every((c, i) =>
      c.id === clips[i].id && c.updated_at === clips[i].updated_at && c.body === clips[i].body)) return;
    clips = items;
    const active = document.activeElement;
    const focusId = active.closest(".clip-card")?.id;
    const scroll = history.querySelector(".clip-shelf")?.scrollLeft || 0;
    history.replaceChildren();
    const latest = clips[0];
    const recent = clips.slice(1).filter(c => !c.pinned);
    const pins = clips.filter(c => c.pinned);
    if (!clips.length) {
      history.append(element("p", "clip-empty", state.readOnly ? "Read-only demo" : "No clips yet. Copy something."));
    }
    if (latest && !latest.pinned) history.append(card(latest, true));
    if (pins.length) {
      const shelf = element("div", "clip-shelf");
      shelf.append(...pins.map(c => card(c, c === latest)));
      history.append(element("h3", "", "Pinned"), shelf);
      shelf.scrollLeft = scroll;
    }
    if (recent.length) {
      history.append(element("h3", "", "Recent"), ...recent.map(c => card(c, false)));
    }
    if (editor.open && !pins.some(c => c.id === editor.dataset.id)) {
      editor.close();
      toast("This clip is no longer pinned.");
    }
    if (focusId) {
      const target = byId(focusId)?.querySelector('[data-action="' + active.dataset.action + '"]');
      (target || input).focus({ preventScroll: true });
    }
  }

  function card(clip, latest) {
    const row = element("div", latest ? "clip-card clip-latest" : "clip-card");
    row.id = "clip-" + clip.id;
    const meta = element("div", "clip-meta");
    const kind = { text: "Text", url: "URL", snippet: "Snippet" }[clip.kind];
    const phone = /iphone|ipad|phone/i.test(clip.source_device);
    meta.append(element("span", phone ? "device-phone" : "device-screen"),
      element("span", "clip-source", clip.source_device), element("strong", "", kind));
    if (latest && clip.pinned) meta.append(element("span", "", "Latest"));
    if (clip.ttl_expires_at) meta.append(element("span", "clip-timer"));
    const masked = clip.sensitive && clip.body == null;
    const preview = element("div", "clip-preview", masked ? "Sensitive ••••••••" : clip.body);
    const actions = element("div", "clip-actions");
    function action(key, label, handler, disabled = false) {
      const button = element("button", "clip-" + key, label);
      button.type = "button";
      button.dataset.action = key;
      button.setAttribute("aria-label", label + " " + kind + " from " + clip.source_device);
      button.disabled = disabled;
      if (disabled && state.demo) button.title = "Read-only demo";
      button.addEventListener("click", () => {
        if (clip.ttl_expires_at && clip.ttl_expires_at <= Date.now() / 1000 + clockOffset) {
          tick();
          return toast("Clip expired.");
        }
        handler(button);
      });
      actions.append(button);
    }
    if (clip.sensitive) action("reveal", masked ? "Reveal" : "Hide", () => {
      hideRevealed();
      if (masked) fetchClipboard(clip.id);
    });
    action("copy", "Copy", async () => {
      const feedback = beginFeedback();
      try {
        if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(clip.body);
        else {
          const ta = document.createElement("textarea");
          ta.value = clip.body; ta.setAttribute("readonly", "");
          ta.style.position = "fixed"; ta.style.opacity = "0";
          document.body.appendChild(ta); ta.select();
          const copied = document.execCommand("copy");
          ta.remove();
          if (!copied) throw new Error();
        }
        feedback.show("Copied");
      } catch { feedback.show("Couldn’t copy. Check clipboard access."); }
    }, masked);
    if (clip.pinned) action("edit", "Edit", () => {
      editorSession++;
      editor.dataset.id = clip.id;
      draft.value = clip.body;
      editor.showModal();
      draft.focus();
    }, state.demo || masked);
    action("pin", clip.pinned ? "Unpin" : "Pin", button => {
      if (!clip.pinned && clip.ttl_expires_at && !confirm("Pin this clip and remove its expiry?")) return;
      mutate(button, "POST", "/" + clip.id + (clip.pinned ? "/unpin" : "/pin"));
    }, state.demo);
    action("delete", "Delete", button => mutate(button, "DELETE", "/" + clip.id), state.demo);
    row.append(meta, preview, actions);
    return row;
  }

  function setUnavailable(failed) {
    const existing = history.querySelector(".clip-status");
    if (!failed) { existing?.remove(); return; }
    if (existing) return;
    const status = element("p", "clip-status", "Clipboard unavailable");
    status.setAttribute("role", "status");
    history.prepend(status);
  }

  function tick() {
    const now = Date.now() / 1000 + clockOffset;
    const remaining = clips.filter(c => !c.ttl_expires_at || c.ttl_expires_at > now);
    if (remaining.length !== clips.length) {
      if (!remaining.some(c => c.id === revealed)) revealed = null;
      render(remaining);
    }
    for (const clip of clips) {
      if (!clip.ttl_expires_at) continue;
      const timer = byId("clip-" + clip.id).querySelector(".clip-timer");
      const seconds = Math.ceil(clip.ttl_expires_at - now);
      timer.textContent = Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
      timer.style.setProperty("--remaining", (clip.ttl_expires_at - now) / (clip.ttl_expires_at - clip.created_at));
    }
  }

  function hideRevealed() {
    ++requestId;
    loading = false;
    if (!revealed) return;
    revealed = null;
    render(clips.map(c => c.sensitive ? { ...c, body: null, text: null, preview: "" } : c));
    tick();
  }

  async function fetchClipboard(reveal = revealed, pull = false) {
    if (!visible()) return;
    const feedback = pull || reveal !== revealed ? beginFeedback() : null;
    const canFill = pull ? beginFill() : null;
    const id = ++requestId;
    loading = true;
    try {
      const res = await apiFetch(apiUrl(api + (reveal ? "?reveal=" + encodeURIComponent(reveal) : "")));
      if (!res.ok) throw new Error();
      const data = await res.json();
      if (id !== requestId || !visible()) {
        // Keep an explicit pull even when navigation replaced this list request.
        // Do not render the outdated list or reveal clipboard contents.
        if (pull && data.latest && !data.latest.sensitive && canFill()) input.value = data.latest.text;
        return;
      }
      clockOffset = data.server_time - Date.now() / 1000;
      revealed = data.history.some(c => c.id === reveal) ? reveal : null;
      render(data.history);
      setUnavailable(false);
      tick();
      if (pull) {
        if (!data.latest) return feedback.show("No clipboard items yet");
        if (data.latest.sensitive) return feedback.show("Use Reveal and Copy for sensitive clips.");
        if (canFill()) {
          input.value = data.latest.text;
          if (feedback.current() && visible()) input.focus();
        }
      }
    } catch {
      if (id === requestId) {
        hideRevealed();
        setUnavailable(true);
        feedback?.show("Couldn’t load the clipboard.");
      }
    } finally {
      if (id === requestId) loading = false;
    }
  }

  async function mutate(button, method, suffix, payload) {
    if (state.readOnly || (suffix && state.demo)) return toast("Read-only demo");
    const feedback = beginFeedback();
    // Sending supersedes earlier fills. A later pull or paste owns the input
    // even when this response arrives before the new text does.
    const canClear = suffix ? null : beginFill();
    const editedId = method === "PUT" ? editor.dataset.id : null;
    const startedEditor = editorSession;
    const sameEditor = () => editor.open && editor.dataset.id === editedId && editorSession === startedEditor;
    button.disabled = true;
    try {
      const res = await apiFetch(apiUrl(api + suffix), {
        method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.detail || "Couldn’t update the clipboard.");
      }
      // Retire only the old notification; a completed write still updates the data.
      if (canClear?.()) input.value = "";
      if (method === "PUT" && sameEditor() && draft.value === payload.body) editor.close();
      hideRevealed();
      await fetchClipboard();
      feedback.show(!suffix ? "Clip sent" : method === "DELETE" ? "Clip deleted" : "Clip updated");
    } catch (err) {
      if (!feedback.current()) {
        if (method === "PUT" && sameEditor()) error.textContent = err.message;
        return;
      }
      if (method === "PUT" ? sameEditor() : editor.open) error.textContent = err.message;
      else if (!suffix && err instanceof TypeError) feedback.show("Couldn’t send the clip. Check the connection and try again.");
      else feedback.show(err.message);
    } finally { button.disabled = false; }
  }

  function pushClipboard() {
    if (!input.value.trim()) return toast("Enter text to send.");
    mutate(byId("clipboard-push-btn"), "POST", "", {
      body: input.value, source_device: deviceLabel(), sensitive: sensitive.checked,
      kind: snippet.checked ? "snippet" : undefined, ttl_seconds: Number(ttl.value) || undefined,
    });
  }

  byId("clipboard-push-btn").addEventListener("click", pushClipboard);
  byId("clipboard-pull-btn").addEventListener("click", () => fetchClipboard(null, true));
  byId("clipboard-paste").addEventListener("click", async () => {
    const feedback = beginFeedback();
    const canFill = beginFill();
    try {
      const value = await navigator.clipboard.readText();
      if (!canFill()) return;
      input.value = value;
      if (feedback.current() && visible()) input.focus();
    } catch { feedback.show("Paste into the text box to share a clip."); }
  });
  sensitive.addEventListener("change", () => {
    if (sensitive.checked && !ttl.value) ttl.value = "300";
    ttl.options[0].disabled = sensitive.checked;
  });
  byId("clip-cancel").addEventListener("click", () => editor.close());
  editor.addEventListener("close", () => {
    if (editor.open) return;
    editorSession++;
    draft.value = ""; error.textContent = "";
  });
  byId("clip-save").addEventListener("click", event => {
    if (!draft.value.trim()) { error.textContent = "Enter text to save."; return; }
    mutate(event.currentTarget, "PUT", "/" + editor.dataset.id, { body: draft.value });
  });
  if (state.demo || state.readOnly) {
    for (const el of [sensitive, snippet, ttl, byId("clipboard-paste"), byId("clip-save")]) {
      el.disabled = true;
      el.title = "Read-only demo";
    }
  }

  function syncVisibility() {
    clearInterval(poll);
    clearInterval(countdown);
    if (!visible()) {
      hideRevealed();
      if (editor.open && clips.some(c => c.sensitive && c.id === editor.dataset.id)) editor.close();
      return;
    }
    tick();
    fetchClipboard();
    poll = setInterval(() => { if (!loading) fetchClipboard(); }, 2000);
    countdown = setInterval(tick, 1000);
  }
  document.addEventListener("visibilitychange", syncVisibility);
  return syncVisibility;
}
