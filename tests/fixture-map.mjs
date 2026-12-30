import fs from "node:fs";
import * as overlays from "../nodehq/static/map-overlays.js";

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
    if (globalThis.hidden) return 0;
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

export function renderMap(input) {
  globalThis.hidden = input.hidden;
  const svg = new Svg();
  svg.clientWidth = input.clientWidth;
  const elements = { "constellation-svg": svg };
  globalThis.window = { innerWidth: input.mobile ? 390 : 1440 };
  globalThis.document = {
    body: { classList: { contains: c => c === "theme-glacier" } },
    activeElement: null,
    createTextNode: value => Object.assign(new Element("textNode"), {textContent: value}),
    createElementNS: (_, tag) => new Element(tag),
    createDocumentFragment: () => new Element("fragment"),
    getElementById: id => elements[id] ||= new Element("div"),
  };

  const app = fs.readFileSync("nodehq/static/app.js", "utf8");

  const start = app.indexOf("function constImageFor");
  const end = app.indexOf("let topologyReqSeq", start);
  const colors = app.slice(app.indexOf("function chartPalette("), app.indexOf("let chartResizeTimer"));
  const statusStart = app.indexOf("function dotClassFor");
  const statusEnd = app.indexOf("\n}", statusStart) + 2;
  const escapeHtml = v => String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  const state = { mapOverlay: input.mode };
  const deps = {
    state, qs: id => document.getElementById(id), escapeHtml, safeUrl: v => v || "",
    clearFeedback() {}, renderNodeSelection() {}, statusLabel: v => v,
  };
  for (const key of ["layoutConstellation", "routeLink", "drawMapLabels", "freshLatencyMs"]) deps[key] = overlays[key];
  const renderer = new Function(...Object.keys(deps),
    colors + app.slice(start, end) + "\n" + app.slice(statusStart, statusEnd) + "\nreturn { renderTopology, dotClassFor };"
  )(...Object.values(deps));
  renderer.renderTopology(input.data);

  return { svg, renderer };
}
