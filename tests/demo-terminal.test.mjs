import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

function terminalFixture(initialState) {
  const app = readFileSync("nodehq/static/app.js", "utf8");
  const start = app.indexOf("// Demo mode never opens a terminal WebSocket or shows a fake shell.");
  const end = app.indexOf("/* ---------- FILES + NODEHQ CHUNKED UPLOAD + CLIPBOARD ---------- */");
  assert.ok(start >= 0 && end > start, "Could not locate terminal section in app.js");

  const elements = new Map();
  function element(id) {
    if (!elements.has(id)) {
      const classes = new Set();
      elements.set(id, {
        id,
        hidden: id === "term-demo-notice",
        textContent: "",
        innerHTML: "",
        classList: {
          add: (c) => classes.add(c),
          remove: (c) => classes.delete(c),
          contains: (c) => classes.has(c),
        },
        replaceChildren() { this.textContent = ""; },
      });
    }
    return elements.get(id);
  }

  const sockets = [];
  class FakeWebSocket {
    static CONNECTING = 0;
    static OPEN = 1;
    static CLOSING = 2;
    static CLOSED = 3;
    constructor(url) {
      this.url = url;
      this.readyState = FakeWebSocket.OPEN;
      this.sent = [];
      this.listeners = new Map();
      sockets.push(this);
    }
    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(fn);
    }
    send(data) { this.sent.push(data); }
    close() {
      this.readyState = FakeWebSocket.CLOSED;
      for (const fn of this.listeners.get("close") || []) fn({ reason: "" });
    }
  }

  const state = {
    demo: false,
    serverDemo: false,
    readOnly: false,
    ws: null,
    requestedSession: {name: "host"},
    activeSession: "host",
    liveTmux: false,
    ...initialState,
  };

  const context = {
    state,
    qs: (id) => element(id),
    jobControls: {nextRevision: () => 1},
    URLSearchParams, WebSocket: FakeWebSocket,
    window: { location: { protocol: "https:", host: "nodehq.example" } },
    setTimeout,
    clearTimeout,
    updateTerminalKeys() {},
    appendTermLines() {},
    renderTmuxPane() {},
    renderSessions() {},
  };

  runInNewContext(app.slice(start, end), context);
  return { context, state, sockets, el: element };
}

test("demoTerminalSkipsWebSocketAndShowsNotice", function demoTerminalSkipsWebSocketAndShowsNotice() {
  for (const mode of [
    { demo: true, serverDemo: true, readOnly: true },
    { demo: true, serverDemo: false, readOnly: false },
    { demo: null, serverDemo: false, readOnly: false },
  ]) {
    const f = terminalFixture(mode);
    f.context.syncTerminalMode();
    f.context.ensureTerminalWS();
    f.context.sendTerminal({ type: "input", data: "help" });

    assert.equal(f.sockets.length, 0, "Demo mode must never create a terminal WebSocket");
    assert.equal(f.state.ws, null);
    assert.equal(f.el("term-demo-notice").hidden, false);
    assert.equal(f.el("term-live-layout").hidden, true);
    assert.equal(f.el("term-live-badges").hidden, true);
  }

  const html = readFileSync("nodehq/static/index.html", "utf8");
  assert.match(html, /id="term-demo-notice"/);
  assert.match(html, /Terminal is turned off in the read-only demo/);
  assert.match(html, /https:\/\/github\.com\/tylerscott-scott\/nodehq#quick-start-30-seconds/);
});

test("liveTerminalUsesWebSocket", function liveTerminalUsesWebSocket() {
  const f = terminalFixture({ demo: false, serverDemo: false, readOnly: false, activeSession: "host" });
  f.context.syncTerminalMode();
  assert.equal(f.el("term-demo-notice").hidden, true);
  assert.equal(f.el("term-live-layout").hidden, false);
  assert.equal(f.el("term-live-badges").hidden, false);

  f.context.ensureTerminalWS();
  assert.equal(f.sockets.length, 1);
  assert.equal(f.sockets[0].url, "wss://nodehq.example/ws/terminal?session=host&demo=0");

  f.context.sendTerminal({ type: "input", data: "pwd" });
  assert.deepEqual(f.sockets[0].sent, [JSON.stringify({ type: "input", data: "pwd" })]);
});
