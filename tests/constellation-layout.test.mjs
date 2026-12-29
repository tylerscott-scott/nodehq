import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

function constellationFixture({ width = 1440, hidden = false } = {}) {
  const app = readFileSync("nodehq/static/app.js", "utf8");
  const start = app.indexOf("/* ---------- ANIMATED SVG TAILNET CONSTELLATION MAP ---------- */");
  const end = app.indexOf("async function fetchTopology() {");
  assert.ok(start >= 0 && end > start, "Could not locate Constellation block in app.js");

  const attrs = new Map();
  const classes = new Set();
  const elements = {
    "constellation-empty": { hidden: true, textContent: "" },
    "constellation-focus-card": { hidden: false },
    "constellation-links-list": { innerHTML: "" },
    "focus-node-title": { textContent: "" },
    "focus-node-sub": { textContent: "" },
  };

  function parseTagAttrs(raw) {
    const out = {};
    for (const m of raw.matchAll(/([\w:-]+)="([^"]*)"/g)) out[m[1]] = m[2];
    return out;
  }

  function decodeHtml(str) {
    return str
      .replaceAll("&amp;", "&")
      .replaceAll("&lt;", "<")
      .replaceAll("&gt;", ">")
      .replaceAll("&quot;", '"')
      .replaceAll("&#39;", "'");
  }

  function measureText(text, fontSize, fontWeight) {
    if (hidden) return { x: 0, y: 0, width: 0, height: 0 };
    const factor = fontWeight >= 700 ? 0.59 : fontWeight >= 600 ? 0.56 : 0.53;
    const width = text.length * fontSize * factor;
    const height = fontSize * 1.15;
    return { width, height };
  }

  function parseSvg(html) {
    const nodes = [];
    const pills = [];
    const textEls = [];

    for (const m of html.matchAll(/<g class="const-node"([^>]*)>([\s\S]*?)<\/g>/g)) {
      const gAttrs = parseTagAttrs(m[1]);
      const body = m[2];
      const discMatch = body.match(/<circle class="const-node-disc"([^>]*)\/>/);
      const titleMatch = body.match(/<text class="const-node-title"([^>]*)>([\s\S]*?)<\/text>/);
      const subMatch = body.match(/<text class="const-node-sub"([^>]*)>([\s\S]*?)<\/text>/);
      const disc = discMatch ? parseTagAttrs(discMatch[1]) : {};
      const titleAttrs = titleMatch ? parseTagAttrs(titleMatch[1]) : {};
      const subAttrs = subMatch ? parseTagAttrs(subMatch[1]) : {};
      const titleText = titleMatch ? decodeHtml(titleMatch[2]) : "";
      const subText = subMatch ? decodeHtml(subMatch[2]) : "";

      const makeTextNode = (cls, tAttrs, text) => {
        const fs = Number(tAttrs["font-size"] || 12);
        const fw = Number(tAttrs["font-weight"] || 400);
        const x = Number(tAttrs.x || 0);
        const y = Number(tAttrs.y || 0);
        const el = {
          className: cls,
          textContent: text,
          getAttribute: (k) => tAttrs[k] ?? null,
          getBBox: () => {
            if (hidden) return { x: 0, y: 0, width: 0, height: 0 };
            const mSize = measureText(text, fs, fw);
            const anchor = tAttrs["text-anchor"] || "start";
            const left = anchor === "middle" ? x - mSize.width / 2 : anchor === "end" ? x - mSize.width : x;
            return { x: left, y: y - fs * 0.88, width: mSize.width, height: mSize.height };
          },
          realBox: () => {
            const factor = fw >= 700 ? 0.59 : fw >= 600 ? 0.56 : 0.53;
            const w = text.length * fs * factor;
            const h = fs * 1.15;
            const anchor = tAttrs["text-anchor"] || "start";
            const left = anchor === "middle" ? x - w / 2 : anchor === "end" ? x - w : x;
            return { x: left, y: y - fs * 0.88, w, h };
          },
        };
        textEls.push(el);
        return el;
      };

      const titleEl = makeTextNode("const-node-title", titleAttrs, titleText);
      const subEl = makeTextNode("const-node-sub", subAttrs, subText);
      nodes.push({
        dataset: { nodeId: gAttrs["data-node-id"] },
        circle: { x: Number(disc.cx || 0), y: Number(disc.cy || 0), r: Number(disc.r || 0) },
        title: titleEl,
        sub: subEl,
        addEventListener() {},
      });
    }

    for (const m of html.matchAll(/<g class="const-pill"([^>]*)>([\s\S]*?)<\/g>/g)) {
      const gAttrs = parseTagAttrs(m[1]);
      const body = m[2];
      const bgMatch = body.match(/<rect class="const-pill-bg"([^>]*)\/>/);
      const txtMatch = body.match(/<text class="const-pill-text"([^>]*)>([\s\S]*?)<\/text>/);
      const bgAttrs = bgMatch ? parseTagAttrs(bgMatch[1]) : {};
      const txtAttrs = txtMatch ? parseTagAttrs(txtMatch[1]) : {};
      const txt = txtMatch ? decodeHtml(txtMatch[2]) : "";
      const fs = Number(txtAttrs["font-size"] || 10.5);
      const fw = Number(txtAttrs["font-weight"] || 600);
      const textW = txt.length * fs * (fw >= 600 ? 0.56 : 0.53);
      pills.push({
        to: gAttrs["data-link-to"],
        text: txt,
        bg: {
          x: Number(bgAttrs.x || 0),
          y: Number(bgAttrs.y || 0),
          w: Number(bgAttrs.width || 0),
          h: Number(bgAttrs.height || 0),
        },
        textW,
      });
    }

    return { nodes, pills, textEls };
  }

  let parsed = { nodes: [], pills: [], textEls: [] };
  let rawHtml = "";
  const svg = {
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: (k) => attrs.get(k) ?? null,
    getBoundingClientRect: () => (hidden ? { width: 0, height: 0 } : { width: width <= 640 ? 340 : 920, height: 540 }),
    classList: {
      toggle: (c, force) => (force ? classes.add(c) : classes.delete(c)),
      contains: (c) => classes.has(c),
    },
    get innerHTML() {
      return rawHtml;
    },
    set innerHTML(val) {
      rawHtml = String(val);
      parsed = parseSvg(rawHtml);
    },
    querySelectorAll(sel) {
      if (sel === ".const-node-title, .const-node-sub") return parsed.textEls;
      if (sel === ".const-node") return parsed.nodes;
      return [];
    },
  };

  const context = {
    window: { innerWidth: width },
    state: { lastTopology: null },
    qs: (id) => (id === "constellation-svg" ? svg : elements[id]),
    safeUrl: (u) => (typeof u === "string" && u.startsWith("/") ? u : ""),
    escapeHtml: (s) =>
      String(s ?? "")
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;"),
    statusLabel: (s) => String(s || "Unknown"),
    clearWolToast() {},
    chartPalette: () => ({
      line: "#0066D6",
      direct: "#0066D6",
      relay: "#0284C7",
      labelBg: "rgba(255,255,255,0.92)",
      labelText: "#0B1B33",
      unlinked: "rgba(11,27,51,0.35)",
      nodeText: "#0B1B33",
      nodeSub: "#334155",
      online: "#10B981",
      idle: "#0284C7",
      offline: "#64748B",
    }),
    Math,
    Map,
    Set,
    Number,
    String,
    Object,
    Array,
  };

  runInNewContext(app.slice(start, end), context);

  return {
    render(data) {
      context.renderTopology(data);
      const vb = (svg.getAttribute("viewBox") || "0 0 0 0").split(/\s+/).map(Number);
      return {
        viewBox: { w: vb[2], h: vb[3] },
        nodes: parsed.nodes.map((n) => ({
          id: n.dataset.nodeId,
          circle: n.circle,
          title: n.title.realBox(),
          sub: n.sub.realBox(),
          titleText: n.title.textContent,
          subText: n.sub.textContent,
        })),
        pills: parsed.pills,
      };
    },
  };
}

function rectsOverlap(a, b, pad = 0) {
  return !(a.x + a.w + pad <= b.x || b.x + b.w + pad <= a.x || a.y + a.h + pad <= b.y || b.y + b.h + pad <= a.y);
}

function circleHitsRect(c, rc, pad = 0) {
  const nx = Math.max(rc.x, Math.min(c.x, rc.x + rc.w));
  const ny = Math.max(rc.y, Math.min(c.y, rc.y + rc.h));
  const dx = c.x - nx;
  const dy = c.y - ny;
  return dx * dx + dy * dy < (c.r + pad) * (c.r + pad);
}

function demoTopology() {
  return {
    mode: "demo",
    nodes: [
      { id: "workstation", label: "Mac Studio", sub: "Local Tailscale Host", status: "online", is_hub: true },
      { id: "windows-pc", label: "Workstation PC", sub: "Windows 11", status: "online", is_hub: false },
      { id: "iphone", label: "iPhone 17 Pro", sub: "iOS · Mobile", status: "online", is_hub: false },
      { id: "ipad", label: "iPad", sub: "Desk Display", status: "idle", is_hub: false },
      { id: "mini-pc", label: "Linux Mini PC", sub: "Linux Build Server", status: "online", is_hub: false },
      { id: "gaming-pc", label: "Alienware PC", sub: "Not joined", status: "not_joined", is_hub: false },
    ],
    links: [
      { from: "workstation", to: "windows-pc", transport: "DIRECT", latency_ms: 2.6, sparkline: [2.6] },
      { from: "workstation", to: "iphone", transport: "DIRECT", latency_ms: 19.2, sparkline: [19.2] },
      { from: "workstation", to: "ipad", transport: "DIRECT", latency_ms: 25.0, sparkline: [25.0] },
      { from: "workstation", to: "mini-pc", transport: "DERP", relay: "nyc", latency_ms: 34.0, sparkline: [34.0] },
    ],
  };
}

function syntheticTopology(totalNodes) {
  const nodes = [{ id: "hub", label: "Mac Studio", sub: "Local Tailscale Host", status: "online", is_hub: true }];
  const links = [];
  const fleet = [
    ["workstation", "Workstation PC", "Windows 11", "DIRECT", 3, "ok"],
    ["iphone", "iPhone 17 Pro", "iOS · Mobile", "DIRECT", 19, "ok"],
    ["ipad", "iPad", "Desk Display", "DIRECT", 25, "ok"],
    ["mini-pc", "Linux Mini PC", "Linux Build Server", "DERP", 34, "ok"],
    ["gaming-pc", "Alienware PC", "Not joined", null, null, null],
    ["nas", "Studio NAS", "TrueNAS Scale", "DIRECT", 1.4, "ok"],
    ["laptop", "MacBook Pro 16", "macOS · Mobile", "DERP", null, "stale"],
    ["pi", "Raspberry Pi 5", "Home Lab", "DIRECT", 9, "ok"],
    ["render-2", "Render Node 02", "Ubuntu 24.04", "DERP", null, "no_ping_yet"],
    ["render-3", "Render Node 03", "Ubuntu 24.04", "DIRECT", 14, "ok"],
    ["tablet-2", "Studio Tablet", "Android", "DIRECT", 29, "ok"],
    ["edge-1", "Edge Relay 01", "Debian 12", "DERP", 52, "ok"],
    ["edge-2", "Edge Relay 02", "Debian 12", "DIRECT", 18, "ok"],
    ["work-2", "Dev Box 02", "Fedora", "DIRECT", 7, "ok"],
    ["work-3", "Dev Box 03", "Arch Linux", "DERP", 44, "ok"],
  ];
  for (let i = 0; i < totalNodes - 1; i++) {
    const [id, label, sub, transport, latency_ms, ping_status] = fleet[i % fleet.length];
    const uid = i < fleet.length ? id : `${id}-${i}`;
    nodes.push({
      id: uid,
      label: i < fleet.length ? label : `${label} ${i}`,
      sub,
      status: transport ? "online" : "not_joined",
      is_hub: false,
    });
    if (transport) {
      links.push({ from: "hub", to: uid, transport, latency_ms, ping_status, sparkline: latency_ms ? [latency_ms] : [] });
    }
  }
  return { mode: "live", nodes, links };
}

function assertCleanLayout(result, label, { minLabelGap = 4, minCircleGap = 2, minPillGap = 3 } = {}) {
  const { viewBox, nodes, pills } = result;
  for (const p of pills) {
    assert.ok(
      p.bg.x >= 0 && p.bg.y >= 0 && p.bg.x + p.bg.w <= viewBox.w && p.bg.y + p.bg.h <= viewBox.h,
      `${label}: pill "${p.text}" (${p.to}) clipped outside viewBox ${viewBox.w}x${viewBox.h}`
    );
    assert.ok(
      p.textW <= p.bg.w - 6,
      `${label}: pill "${p.text}" text width ${p.textW.toFixed(1)} overflows pill width ${p.bg.w}`
    );
    for (const n of nodes) {
      assert.ok(
        !circleHitsRect(n.circle, p.bg, minCircleGap),
        `${label}: pill "${p.text}" (${p.to}) intersects circle of ${n.id}`
      );
      assert.ok(
        !rectsOverlap(p.bg, n.title, minLabelGap),
        `${label}: pill "${p.text}" (${p.to}) overlaps title "${n.titleText}" of ${n.id}`
      );
      assert.ok(
        !rectsOverlap(p.bg, n.sub, minLabelGap),
        `${label}: pill "${p.text}" (${p.to}) overlaps subtitle "${n.subText}" of ${n.id}`
      );
    }
  }
  for (let i = 0; i < pills.length; i++) {
    for (let j = i + 1; j < pills.length; j++) {
      assert.ok(
        !rectsOverlap(pills[i].bg, pills[j].bg, minPillGap),
        `${label}: pill "${pills[i].text}" overlaps pill "${pills[j].text}"`
      );
    }
  }
  for (let i = 0; i < nodes.length; i++) {
    const a = nodes[i];
    for (const box of [a.title, a.sub]) {
      assert.ok(
        box.x >= 0 && box.x + box.w <= viewBox.w && box.y >= 0 && box.y + box.h <= viewBox.h,
        `${label}: label of ${a.id} clipped outside viewBox`
      );
    }
    for (let j = i + 1; j < nodes.length; j++) {
      const b = nodes[j];
      assert.ok(
        !rectsOverlap(a.title, b.title, 2) &&
          !rectsOverlap(a.title, b.sub, 2) &&
          !rectsOverlap(a.sub, b.title, 2) &&
          !rectsOverlap(a.sub, b.sub, 2),
        `${label}: device labels of ${a.id} and ${b.id} overlap`
      );
      assert.ok(
        !circleHitsRect(a.circle, b.title, 1) &&
          !circleHitsRect(a.circle, b.sub, 1) &&
          !circleHitsRect(b.circle, a.title, 1) &&
          !circleHitsRect(b.circle, a.sub, 1),
        `${label}: device label intersects another node circle (${a.id}/${b.id})`
      );
    }
  }
}

test("constellationDemoDirectLabelClearsMacStudio", function constellationDemoDirectLabelClearsMacStudio() {
  for (const width of [1440, 390]) {
    for (const hidden of [false, true]) {
      const f = constellationFixture({ width, hidden });
      const res = f.render(demoTopology());
      assertCleanLayout(res, `demo-${width}-hidden=${hidden}`, { minLabelGap: 10, minCircleGap: 4, minPillGap: 6 });
      const hub = res.nodes.find((n) => n.id === "workstation");
      const ipadPill = res.pills.find((p) => p.to === "ipad");
      assert.ok(hub && ipadPill);
      const gapBelowHubSub = ipadPill.bg.y - (hub.sub.y + hub.sub.h);
      assert.ok(
        gapBelowHubSub >= 16,
        `demo-${width}-hidden=${hidden}: expected Direct · 25ms at least 16px clear of Mac Studio label, got ${gapBelowHubSub.toFixed(1)}px`
      );
    }
  }
});

test("constellationAnyDeviceCountNoOverlap", function constellationAnyDeviceCountNoOverlap() {
  for (const width of [1440, 390]) {
    for (const count of [1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 16]) {
      const f = constellationFixture({ width });
      const res = f.render(syntheticTopology(count));
      assertCleanLayout(res, `fleet-${width}-n=${count}`, { minLabelGap: 3, minCircleGap: 2, minPillGap: 2 });
    }
  }
});
