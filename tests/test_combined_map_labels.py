"""Every map mode keeps device names and adds the selected value beneath them."""

import json
from pathlib import Path
import re
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]

HARNESS = r"""
import fs from "node:fs";

const input = JSON.parse(fs.readFileSync(0, "utf8"));
class Element {
  constructor(tag, attrs = {}) {
    this.tag = tag;
    this.attrs = attrs;
    this.children = [];
    this.parentNode = null;
    this._text = "";
    this.dataset = {};
    for (const [k, v] of Object.entries(attrs)) {
      if (k.startsWith("data-")) this.dataset[k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = v;
    }
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(""); }
  set textContent(v) { this._text = String(v); this.children = []; }
  append(...nodes) { for (const n of nodes) { n.parentNode = this; this.children.push(n); } }
  appendChild(n) { this.append(...(n.tag === "fragment" ? n.children.splice(0) : [n])); return n; }
  prepend(n) { n.parentNode = this; this.children.unshift(n); }
  before(n) {
    n.parentNode = this.parentNode;
    this.parentNode.children.splice(this.parentNode.children.indexOf(this), 0, n);
  }
  insertBefore(n, ref) {
    const list = n.tag === "fragment" ? n.children.splice(0) : [n];
    const i = this.children.indexOf(ref);
    for (const c of list) c.parentNode = this;
    this.children.splice(i, 0, ...list);
  }
  get childNodes() { return this.children; }
  descendants() { return this.children.flatMap(c => [c, ...c.descendants()]); }
  querySelectorAll(selector) {
    return this.descendants().filter(e => (e.attrs.class || "").split(" ").includes(selector.slice(1)));
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  getComputedTextLength() {
    const cls = this.attrs.class;
    return [...this.textContent].length * (cls === "const-node-title" ? 7 : 5.5);
  }
  addEventListener() {}
  contains() { return false; }
  focus() {}
}
class Svg extends Element {
  constructor() {
    super("svg");
    this.classList = { toggle() {}, add() {}, remove() {} };
  }
  set innerHTML(html) {
    this._html = html;
    this.children = [];
    this.append(new Element("defs"));
    for (const m of html.matchAll(/<g class="const-node"[^>]*>/g)) {
      const attrs = Object.fromEntries([...m[0].matchAll(/([\w-]+)="([^"]*)"/g)].map(a => [a[1], a[2]]));
      this.append(new Element("g", attrs));
    }
  }
  get innerHTML() { return this._html; }
  querySelector(selector) {
    return selector === "defs" ? this.children.find(c => c.tag === "defs") : super.querySelector(selector);
  }
}

const svg = new Svg();
const elements = { "constellation-svg": svg };
globalThis.window = { innerWidth: input.mobile ? 390 : 1440 };
globalThis.document = {
  body: { classList: { contains: c => c === "theme-glacier" } },
  activeElement: null,
  createElementNS: (_, tag) => new Element(tag),
  createDocumentFragment: () => new Element("fragment"),
  getElementById: id => elements[id] ||= new Element("div"),
};

const app = fs.readFileSync("nodehq/static/app.js", "utf8");
const overlays = await import("./nodehq/static/map-overlays.js");
const start = app.indexOf("function constImageFor");
const end = app.indexOf("let topologyReqSeq", start);
const statusStart = app.indexOf("function dotClassFor");
const statusEnd = app.indexOf("\n}", statusStart) + 2;
const escapeHtml = v => String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;")
  .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const state = { mapOverlay: input.mode };
const deps = {
  state, qs: id => document.getElementById(id), escapeHtml, safeUrl: v => v || "",
  clearWolToast() {}, statusLabel: v => v,
};
for (const key of ["layoutConstellation", "routeLink", "drawMapLabels", "freshLatencyMs"]) deps[key] = overlays[key];
const renderer = new Function(...Object.keys(deps),
  app.slice(start, end) + "\n" + app.slice(statusStart, statusEnd) + "\nreturn { renderTopology, dotClassFor };"
)(...Object.values(deps));
renderer.renderTopology(input.data);

const nodes = svg.querySelectorAll(".const-node").map(g => ({
  id: g.dataset.nodeId,
  texts: g.querySelectorAll(".const-node-title").concat(
    g.querySelectorAll(".const-node-sub"), g.querySelectorAll(".map-label-value")
  ).map(t => ({ cls: t.getAttribute("class"), text: t.textContent, y: Number(t.getAttribute("y")) })),
  aria: g.getAttribute("aria-label"),
}));
const first = (html, cls) => [...html.matchAll(new RegExp('<circle class="' + cls + '"[^>]*>', "g"))].map(m => m[0]);
console.log(JSON.stringify({
  nodes,
  pills: svg.querySelectorAll(".const-pill-text").map(t => t.textContent),
  dots: first(svg.innerHTML, "const-node-dot").map(t => t.match(/ fill="([^"]+)"/)[1]),
  cards: input.data.nodes.map(n => renderer.dotClassFor(n.status)),
}));
"""


NODE_POPEN = subprocess.Popen


@pytest.fixture()
def render(monkeypatch):
    def run(data, mode, mobile=False):
        # Permit only the local Node renderer; keep other host processes blocked.
        blocked = subprocess.Popen

        def run_node(args, *rest, **kwargs):
            if isinstance(args, list) and args and args[0] == "node":
                return NODE_POPEN(args, *rest, **kwargs)
            return blocked(args, *rest, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(subprocess, "Popen", run_node)
            result = subprocess.run(
                ["node", "--input-type=module", "-e", HARNESS],
                input=json.dumps({"data": data, "mode": mode, "mobile": mobile}),
                text=True, capture_output=True, cwd=ROOT, timeout=15,
            )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    return run


@pytest.fixture()
def topology():
    return {
        "mode": "live",
        "nodes": [
            {"id": "hub", "label": "Home Studio", "sub": "macOS", "hostname": "studio.example",
             "ip": "100.64.x.1", "mac_address": "xx:xx:xx:xx:xx:01", "wifi_rssi_dbm": -48,
             "status": "online", "is_hub": True, "latency_ms": None},
            {"id": "pc", "label": "Workstation <PC>", "sub": "Windows 11", "hostname": "pc.example",
             "ip": "100.64.x.2", "mac_address": "xx:xx:xx:xx:xx:02", "wifi_rssi_dbm": -62,
             "status": "online", "latency_ms": 24},
            {"id": "old", "label": "Old Laptop", "sub": "Linux", "status": "offline"},
        ],
        "links": [
            {"from": "hub", "to": "pc", "transport": "DIRECT", "latency_ms": 24},
            {"from": "hub", "to": "old", "transport": "DERP", "latency_ms": 55},
        ],
    }


@pytest.mark.parametrize("mobile", [False, True], ids=["desktop", "phone"])
@pytest.mark.parametrize("mode,expected", [
    ("host", ["", "", ""]),
    ("ip", ["100.64.x.1", "100.64.x.2", ""]),
    ("wifi", ["-48 dBm", "-62 dBm", ""]),
    ("latency", ["", "24 ms", ""]),
    ("mac", ["xx:xx:xx:xx:xx:01", "xx:xx:xx:xx:xx:02", ""]),
])
def test_names_always_show_with_selected_value_below(render, topology, mode, expected, mobile):
    result = render(topology, mode, mobile)
    for source, shown, value in zip(topology["nodes"], result["nodes"], expected):
        lines = shown["texts"]
        wanted = [
            ("const-node-title", source["label"]),
            ("const-node-sub", source["sub"]),
        ]
        if value:
            wanted.append(("map-label-value", value))
        assert [(line["cls"], line["text"]) for line in lines] == wanted
        assert all(a["y"] < b["y"] for a, b in zip(lines, lines[1:]))
        assert source["label"] in shown["aria"]
    assert result["pills"] == ["Direct · 24ms", "Relay · 55ms"]


def test_demo_map_keeps_subtitles_and_masked_addresses(render, client):
    payload = client.get("/api/fleet/topology", params={"demo": 1}).json()
    subtitles = {n["id"]: n["sub"] for n in payload["nodes"]}
    assert subtitles["windows-pc"] == "Windows 11"
    assert subtitles["iphone"] == "iOS · Mobile"
    for mode in ("host", "ip", "mac"):
        result = render(payload, mode)
        shown = [line["text"] for n in result["nodes"] for line in n["texts"]]
        assert [n["texts"][0]["text"] for n in result["nodes"]] == [n["label"] for n in payload["nodes"]]
        assert not re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b|\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b",
                             " ".join(shown), re.I)
        assert len(result["pills"]) == len(payload["links"]) == 4
        assert all(re.fullmatch(r"(Direct|Relay) · \d+ms", pill) for pill in result["pills"])


def test_map_and_cards_use_status_colors(render, topology):
    template = topology["nodes"][1]
    statuses = ["online", "offline", "not_joined", "idle", "degraded", "stalled", "warning"]
    topology["nodes"] = [
        {**template, "id": f"n{i}", "status": status, "is_hub": i == 0}
        for i, status in enumerate(statuses)
    ]
    topology["links"] = []
    result = render(topology, "host")
    assert result["dots"] == ["#10B981", "#64748B", "#64748B"] + ["#a65a00"] * 4
    assert result["cards"] == ["dot-green", "dot-gray", "dot-gray"] + ["dot-amber"] * 4


def test_map_preserves_shared_glass_and_smaller_overlay_text():
    css = (ROOT / "nodehq/static/map-overlays.css").read_text()
    card = re.search(r"#panel-constellation \.constellation-card\s*\{([^}]*)\}", css).group(1)
    assert "background" not in card
    sizes = {
        cls: float(re.search(r"\." + cls + r"\s*\{[^}]*font:[^;]*?([\d.]+)px", css).group(1))
        for cls in ("const-node-title", "map-label-value")
    }
    assert sizes["map-label-value"] < sizes["const-node-title"]
