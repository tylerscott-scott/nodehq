import assert from "node:assert/strict";
import test from "node:test";
import { renderMap } from "./fixture-map.mjs";
import { layoutConstellation } from "../nodehq/static/map-overlays.js";

function constellationFixture({ width, hidden }) {
  return { render(data) {
    const mobile = width <= 640;
    const { svg } = renderMap({ data, mobile, hidden, mode: "host" });
    const layout = layoutConstellation(data.nodes, mobile);
    const box = (el, scale, height) => {
      const w = el.textContent.length * scale;
      return { x: +el.attrs.x - w / 2, y: +el.attrs.y - height + 3, w, h: height };
    };
    return {
      viewBox: { w: layout.width, h: layout.height },
      nodes: svg.querySelectorAll(".const-node").map(g => {
        const title = g.querySelector(".const-node-title");
        const sub = g.querySelector(".const-node-sub");
        const id = g.dataset.nodeId;
        return { id, circle: layout.placed.find(n => n.id === id),
          title: box(title, 7, 14), sub: box(sub, 5.5, 12),
          titleText: title.textContent, subText: sub.textContent };
      }),
      pills: svg.querySelectorAll(".const-pill").map(g => {
        const bg = g.querySelector(".const-pill-bg").attrs;
        const text = g.querySelector(".const-pill-text").textContent;
        return { to: g.attrs["data-link-to"], text, textW: text.length * 6,
          bg: { x: +bg.x, y: +bg.y, w: +bg.width, h: +bg.height } };
      }),
    };
  }};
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

test("tabletCaptionSpacing", function tabletCaptionSpacing() {
  const data = syntheticTopology(10);
  data.nodes[1].label = "Shared build workstation A";
  data.nodes[2].label = "Shared build workstation B";
  for (const clientWidth of [660, 700, 920]) {
    const {svg} = renderMap({data, clientWidth, mode: "host"});
    const [a, b] = svg.querySelectorAll(".const-node-title").slice(1, 3);
    assert.equal(a.textContent, data.nodes[1].label);
    assert.equal(b.textContent, data.nodes[2].label);
    const gap = Number(b.attrs.x) - Number(a.attrs.x) - (a.getComputedTextLength() + b.getComputedTextLength()) / 2;
    assert.ok(gap >= 4, clientWidth + "px tablet caption gap was " + gap);
    assert.equal(svg.dataset.layout, clientWidth === 920 ? "radial" : "paired");
  }
});
