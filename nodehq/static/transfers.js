// Resumable drag-and-drop transfers into the NodeHQ shared folder.
// Chunks are 2 MiB by default; the server's received list is the source of truth on resume.
import { Sha256 } from "./sha256.js";

const STORE_KEY = "nodehq.transfers.v1";
const MAX_ATTEMPTS = 5;
const PARALLEL = 2;

const byId = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function fmtBytes(b) {
  if (b < 1024) return b + " B";
  if (b < 1024 * 1024) return (b / 1024).toFixed(1) + " KB";
  if (b < 1024 * 1024 * 1024) return (b / (1024 * 1024)).toFixed(1) + " MB";
  return (b / (1024 * 1024 * 1024)).toFixed(2) + " GB";
}

function loadSaved() {
  try {
    const raw = JSON.parse(localStorage.getItem(STORE_KEY) || "[]");
    return Array.isArray(raw) ? raw.filter((x) => x && typeof x.id === "string") : [];
  } catch {
    return [];
  }
}

function saveSaved(items) {
  try {
    if (items.length) localStorage.setItem(STORE_KEY, JSON.stringify(items));
    else localStorage.removeItem(STORE_KEY);
  } catch {
    /* storage unavailable: resume still works while the page stays open */
  }
}

function idb() {
  return new Promise((resolve, reject) => {
    if (!("indexedDB" in window)) { reject(new Error("no idb")); return; }
    const req = indexedDB.open("nodehq-transfers", 1);
    req.onupgradeneeded = () => req.result.createObjectStore("files");
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function blobOp(mode, fn) {
  try {
    const db = await idb();
    return await new Promise((resolve, reject) => {
      const tx = db.transaction("files", mode);
      const req = fn(tx.objectStore("files"));
      tx.oncomplete = () => { db.close(); resolve(req ? req.result : undefined); };
      tx.onerror = () => { db.close(); reject(tx.error); };
    });
  } catch {
    return undefined;
  }
}

const saveBlob = (id, file) => blobOp("readwrite", (store) => store.put(file, id));
const loadBlob = (id) => blobOp("readonly", (store) => store.get(id));
const dropBlob = (id) => blobOp("readwrite", (store) => store.delete(id));

const sleep = (ms, signal) => new Promise((resolve, reject) => {
  const timer = setTimeout(resolve, ms);
  signal?.addEventListener("abort", () => { clearTimeout(timer); reject(new DOMException("Aborted", "AbortError")); }, { once: true });
});

class HttpError extends Error {
  constructor(status, body) {
    super((body && body.detail) || "HTTP " + status);
    this.status = status;
    this.body = body || {};
  }
}

export function initTransfers({ state, apiUrl, onDelivered }) {
  const card = byId("transfers-card");
  if (!card) return () => {};
  const zone = byId("transfer-dropzone");
  const input = byId("transfer-file-input");
  const pick = byId("transfer-pick-btn");
  const list = byId("transfer-list");
  const notice = byId("transfer-notice");
  const empty = byId("transfer-empty");
  const live = byId("transfer-live");
  const announced = new Map();

  function announce(text) {
    if (!live) return;
    live.textContent = "";
    // Re-setting on the next frame makes repeated identical messages announce again.
    requestAnimationFrame(() => { live.textContent = text; });
  }

  function announceStates() {
    const phrases = {
      resuming: "resumed", paused: "paused", done: "completed",
      failed: "failed", expired: "expired",
    };
    const active = ["hashing", "uploading", "resuming"];
    const seen = new Set();
    for (const it of items) {
      seen.add(it.key);
      const prev = announced.get(it.key)?.state;
      if (prev !== it.state) {
        announced.set(it.key, { state: it.state, name: it.name });
        const wasActive = prev !== undefined && active.includes(prev);
        if (active.includes(it.state) && !wasActive && it.state !== "resuming") announce(it.name + " started");
        else if (phrases[it.state] && prev !== undefined) announce(it.name + " " + phrases[it.state]);
      }
    }
    for (const [key, prev] of announced) {
      if (!seen.has(key)) {
        announced.delete(key);
        if (prev.state !== "done") announce(prev.name + " cancelled");
      }
    }
  }
  const items = [];
  let seq = 0;

  const readOnly = () => state.readOnly || state.demo === true || state.serverDemo === true;

  async function call(path, options = {}) {
    const res = await fetch(apiUrl(path), options);
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new HttpError(res.status, body);
    return body;
  }

  function persist() {
    saveSaved(items.filter((it) => it.id && !["done", "cancelled", "expired"].includes(it.state))
      .map((it) => ({ id: it.id, name: it.name, size: it.size, chunk_bytes: it.chunkBytes, paused: it.state === "paused" })));
  }

  function render() {
    empty.hidden = items.length > 0;
    announceStates();
    for (const it of items) {
      if (!it.row) {
        const row = el("li", "tx-row");
        const head = el("div", "tx-head");
        it.nameEl = el("span", "tx-name");
        it.stateEl = el("span", "tx-state");
        head.append(it.nameEl, it.stateEl);
        it.bar = el("progress", "tx-bar");
        it.bar.max = 100;
        it.meta = el("p", "tx-meta");
        const actions = el("div", "tx-actions");
        it.pauseBtn = el("button", "pill-btn tx-btn", "Pause");
        it.pauseBtn.type = "button";
        it.resumeBtn = el("button", "pill-btn pill-btn-primary tx-btn", "Resume");
        it.resumeBtn.type = "button";
        it.cancelBtn = el("button", "pill-btn tx-btn tx-cancel", "Cancel");
        it.cancelBtn.type = "button";
        it.pauseBtn.addEventListener("click", () => pause(it));
        it.resumeBtn.addEventListener("click", () => resume(it));
        it.cancelBtn.addEventListener("click", () => cancel(it));
        actions.append(it.pauseBtn, it.resumeBtn, it.cancelBtn);
        row.append(head, it.bar, it.meta, actions);
        it.row = row;
        list.append(row);
      }
      const pct = it.size ? Math.floor((it.acked / it.size) * 100) : (it.state === "done" ? 100 : 0);
      it.nameEl.textContent = it.name;
      it.bar.value = it.state === "done" ? 100 : pct;
      it.bar.setAttribute("aria-label", it.name + " upload progress");
      const labels = {
        queued: "Queued", hashing: "Preparing", uploading: "Uploading", resuming: "Resuming",
        paused: "Paused", verifying: "Verifying", done: "Delivered", failed: "Failed",
        cancelled: "Cancelled", expired: "Expired", waiting: "Needs file",
      };
      it.stateEl.textContent = labels[it.state] || it.state;
      it.stateEl.dataset.state = it.state;
      const parts = [fmtBytes(it.acked) + " of " + fmtBytes(it.size), (it.state === "done" ? 100 : pct) + "%"];
      if (it.state === "uploading" && it.speed > 0) {
        parts.push(fmtBytes(it.speed) + "/s");
        const left = Math.max(0, it.size - it.acked) / it.speed;
        if (Number.isFinite(left)) parts.push(left < 60 ? Math.ceil(left) + "s left" : Math.ceil(left / 60) + "m left");
      }
      if (it.message) parts.push(it.message);
      it.meta.textContent = parts.join(" · ");
      const active = ["queued", "hashing", "uploading", "resuming"].includes(it.state);
      it.pauseBtn.hidden = !active;
      it.resumeBtn.hidden = !(it.state === "paused" || it.state === "failed");
      it.resumeBtn.disabled = !it.file;
      it.cancelBtn.hidden = ["done", "cancelled", "expired"].includes(it.state);
      it.row.dataset.state = it.state;
    }
  }

  function chunkLen(it, index) {
    return Math.min(it.chunkBytes, it.size - index * it.chunkBytes);
  }

  function recomputeAcked(it) {
    let total = 0;
    for (const i of it.received) total += chunkLen(it, i);
    it.acked = total;
  }

  async function withRetry(it, fn) {
    let attempt = 0;
    for (;;) {
      try {
        return await fn();
      } catch (error) {
        if (error.name === "AbortError") throw error;
        const retryable = !(error instanceof HttpError) || error.status >= 500;
        attempt += 1;
        if (!retryable || attempt >= MAX_ATTEMPTS) throw error;
        it.message = "Connection lost, retrying";
        render();
        await sleep(1000 * 2 ** (attempt - 1), it.controller.signal);
      }
    }
  }

  async function run(it) {
    if (!it.file || readOnly()) return;
    it.controller = new AbortController();
    const signal = it.controller.signal;
    it.message = "";
    try {
      if (!it.id) {
        it.state = "hashing";
        render();
        const init = await withRetry(it, () => call("/api/transfers", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: it.name, size: it.size }), signal,
        }));
        it.id = init.id;
        it.chunkBytes = init.chunk_bytes;
        it.received = new Set(init.received || []);
        persist();
        await saveBlob(it.id, it.file);
      } else {
        const status = await withRetry(it, () => call("/api/transfers/" + encodeURIComponent(it.id), { signal }));
        if (status.done) { finish(it, status.path); return; }
        it.chunkBytes = status.chunk_bytes;
        it.received = new Set(status.received || []);
      }
      recomputeAcked(it);
      it.state = it.state === "resuming" ? "resuming" : "uploading";
      render();

      const total = Math.ceil(it.size / it.chunkBytes);
      const pending = [];
      for (let i = 0; i < total; i++) if (!it.received.has(i)) pending.push(i);
      let cursor = 0;
      let started = performance.now();
      let sentSince = 0;
      const worker = async () => {
        while (cursor < pending.length) {
          const index = pending[cursor++];
          const blob = it.file.slice(index * it.chunkBytes, (index + 1) * it.chunkBytes);
          const bytes = new Uint8Array(await blob.arrayBuffer());
          // Sha256 works on plain HTTP too, where crypto.subtle is unavailable.
          const chunkHasher = new Sha256();
          chunkHasher.update(bytes);
          const digest = chunkHasher.finishHex();
          await withRetry(it, () => call("/api/transfers/" + encodeURIComponent(it.id) + "/chunks/" + index + "?sha256=" + digest, {
            method: "PUT", body: bytes, signal,
            headers: { "Content-Type": "application/octet-stream" },
          }));
          it.received.add(index);
          recomputeAcked(it);
          sentSince += bytes.length;
          const elapsed = (performance.now() - started) / 1000;
          if (elapsed > 0.25) it.speed = sentSince / elapsed;
          if (it.state === "resuming") it.state = "uploading";
          it.message = "";
          render();
        }
      };
      await Promise.all(Array.from({ length: Math.min(PARALLEL, Math.max(1, pending.length)) }, worker));

      it.state = "verifying";
      render();
      const hasher = new Sha256();
      for (let off = 0; off < it.size; off += it.chunkBytes) {
        hasher.update(new Uint8Array(await it.file.slice(off, off + it.chunkBytes).arrayBuffer()));
      }
      const done = await withRetry(it, () => call("/api/transfers/" + encodeURIComponent(it.id) + "/complete", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sha256: hasher.finishHex() }), signal,
      }));
      finish(it, done.path);
    } catch (error) {
      if (it.state === "paused" || it.state === "cancelled") return;
      if (error.name === "AbortError") return;
      if (error instanceof HttpError && error.status === 404) {
        it.state = "expired";
        it.message = "Expired, drop the file again";
        it.id = null;
      } else if (error instanceof HttpError && error.status === 403) {
        it.state = "failed";
        it.message = "Read-only demo";
      } else {
        it.state = "failed";
        it.message = error instanceof HttpError ? error.message : "Connection lost";
      }
      persist();
      render();
    }
  }

  function finish(it, path) {
    it.state = "done";
    it.acked = it.size;
    it.message = path && path !== it.name ? "Saved as " + path : "SHA-256 verified";
    if (it.id) dropBlob(it.id);
    persist();
    render();
    if (onDelivered) onDelivered();
  }

  function pause(it) {
    if (!["queued", "hashing", "uploading", "resuming"].includes(it.state)) return;
    it.state = "paused";
    it.message = "";
    it.controller?.abort();
    persist();
    render();
  }

  function resume(it) {
    if (!it.file || !["paused", "failed"].includes(it.state)) return;
    it.state = "resuming";
    persist();
    render();
    run(it);
  }

  async function cancel(it) {
    const previous = it.state;
    it.state = "cancelled";
    it.controller?.abort();
    if (it.id && !readOnly()) {
      try {
        const result = await call("/api/transfers/" + encodeURIComponent(it.id), { method: "DELETE" });
        if (result.done) { finish(it, result.path); return; }
      } catch (error) {
        if (!(error instanceof HttpError && error.status === 404)) {
          // Keep the row so the error stays visible and Cancel can be retried.
          it.state = previous === "cancelled" ? "failed" : previous;
          if (["queued", "hashing", "uploading", "resuming"].includes(it.state)) it.state = "paused";
          it.message = "Could not remove the upload. Try Cancel again.";
          persist();
          render();
          announce(it.name + ": could not remove the upload");
          return;
        }
      }
    }
    if (it.id) dropBlob(it.id);
    persist();
    it.row?.remove();
    items.splice(items.indexOf(it), 1);
    render();
  }

  function addFiles(files) {
    if (readOnly()) { notice.hidden = false; return; }
    for (const file of files) {
      const it = {
        key: ++seq, file, id: null, name: file.name, size: file.size, chunkBytes: 2 * 1024 * 1024,
        received: new Set(), acked: 0, speed: 0, state: "queued", message: "",
      };
      items.push(it);
      run(it);
    }
    render();
  }

  async function restore() {
    if (readOnly()) return;
    const saved = loadSaved();
    for (const s of saved) {
      const it = {
        key: ++seq, file: null, id: s.id, name: s.name, size: s.size, chunkBytes: s.chunk_bytes || 2 * 1024 * 1024,
        received: new Set(), acked: 0, speed: 0, state: "waiting", message: "Drop " + s.name + " again to resume",
      };
      try {
        const status = await call("/api/transfers/" + encodeURIComponent(s.id));
        it.received = new Set(status.received || []);
        it.chunkBytes = status.chunk_bytes;
        recomputeAcked(it);
        const blob = await loadBlob(s.id);
        if (status.done) {
          it.state = "done"; it.acked = it.size; it.message = "SHA-256 verified";
          dropBlob(s.id);
        } else if (blob && blob.size === it.size && !s.paused) {
          it.file = blob;
          it.state = "resuming";
          it.message = "";
          run(it);
        } else {
          it.state = "paused";
          if (blob && blob.size === it.size) it.file = blob;
          else it.message = "Drop " + s.name + " again to resume";
        }
      } catch (error) {
        if (error instanceof HttpError && error.status === 404) { it.state = "expired"; it.message = "Expired, drop the file again"; dropBlob(s.id); }
        else { it.state = "failed"; it.message = "Could not check this transfer"; }
      }
      items.push(it);
    }
    persist();
    render();
  }

  function attachWaiting(files) {
    const rest = [];
    for (const file of files) {
      const it = items.find((x) => !x.file && x.name === file.name && x.size === file.size && ["paused", "failed", "waiting"].includes(x.state));
      if (it) {
        it.file = file;
        it.state = "resuming";
        it.message = "";
        run(it);
      } else rest.push(file);
    }
    return rest;
  }

  function handleFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    if (readOnly()) { notice.hidden = false; return; }
    addFiles(attachWaiting(files));
  }

  pick.addEventListener("click", () => { if (!readOnly()) input.click(); });
  zone.addEventListener("click", (event) => { if (event.target === pick || pick.contains(event.target)) return; if (!readOnly()) input.click(); });
  input.addEventListener("change", () => { handleFiles(input.files); input.value = ""; });
  for (const type of ["dragenter", "dragover"]) {
    zone.addEventListener(type, (event) => {
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = readOnly() ? "none" : "copy";
      zone.classList.toggle("is-dragover", !readOnly());
    });
  }
  zone.addEventListener("dragleave", () => zone.classList.remove("is-dragover"));
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    zone.classList.remove("is-dragover");
    handleFiles(event.dataTransfer && event.dataTransfer.files);
  });

  function syncMode() {
    const ro = readOnly();
    card.classList.toggle("is-readonly", ro);
    byId("transfer-dropzone-hint").textContent = ro ? "File transfers unavailable" : "Drop files here";
    notice.hidden = !ro;
    pick.disabled = ro;
    if (ro) pick.title = notice.textContent;
    else pick.removeAttribute("title");
    input.disabled = ro;

    if (ro) {
      for (const it of items) if (["uploading", "resuming", "hashing", "queued"].includes(it.state)) pause(it);
    } else if (!card.dataset.restored) {
      card.dataset.restored = "1";
      restore();
    }
  }

  render();
  return syncMode;
}
