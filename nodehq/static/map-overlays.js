const preference = "nodehq.mapOverlay";
const svgNS = "http://www.w3.org/2000/svg";

export function initMapOverlays(group, redraw) {
  const radios = [...group.querySelectorAll('input[type="radio"]')];
  let mode = "host";
  try {
    const saved = localStorage.getItem(preference);
    if (radios.some(input => input.value === saved)) mode = saved;
  } catch { /* Storage can be disabled in private browsing. */ }
  radios.find(input => input.value === mode).checked = true;
  group.addEventListener("change", event => {
    if (!radios.includes(event.target) || !event.target.checked) return;
    mode = event.target.value;
    try { localStorage.setItem(preference, mode); } catch { /* Keep the in-memory choice. */ }
    redraw(mode);
  });
  return mode;
}

export function mapLabel(node, mode) {
  switch (mode) {
    case "host": return node.hostname?.split(".")[0] || "";
    case "ip": return node.ip || "";
    case "mac": return node.mac_address || "";
    case "wifi": {
      const value = node.wifi_rssi_dbm;
      return Number.isInteger(value) && value < 0 ? value + " dBm" : "";
    }
    case "latency": {
      const ms = node.latency_ms;
      if (node.status !== "online" || !Number.isFinite(ms) || ms <= 0) return "";
      return (ms < 0.01 ? "<0.01" : Number(ms.toFixed(2))) + " ms";
    }
    default: return "";
  }
}

export function latencyBand(ms) {
  return ms < 25 ? "low" : ms <= 80 ? "medium" : "high";
}

// Use rows on narrow or busy maps so even full MACs have their own space.
export function layoutConstellation(nodes, mobile) {
  const width = mobile ? 340 : 920;
  const hub = nodes.find(n => n.is_hub) || nodes[0];
  if (!hub) return { placed: [], width, height: 540 };
  const others = nodes.filter(n => n !== hub);
  const count = others.length;
  const columns = mobile ? 2 : 4;
  const rows = Math.ceil(count / columns);
  const grid = mobile || count > 8;
  const height = grid ? 240 + rows * 110 : 540;
  const cx = width / 2;
  const cy = grid ? height / 2 : 262;
  const placed = [{ ...hub, x: cx, y: cy, r: mobile ? 32 : 36, hub: true }];
  others.forEach((node, i) => {
    let x, y;
    if (grid) {
      const row = Math.floor(i / columns);
      const above = row < Math.ceil(rows / 2);
      const inRow = Math.min(columns, count - row * columns);
      x = (i % columns + 0.5) * width / inRow;
      y = above ? 88 + row * 110 : height - 88 - (rows - row - 1) * 110;
    } else {
      const angle = -Math.PI / 2 + (2 * Math.PI * i) / count + (count > 1 ? Math.PI / count : 0);
      x = cx + 345 * Math.cos(angle);
      y = cy + 172 * Math.sin(angle);
    }
    placed.push({ ...node, x: Math.round(x), y: Math.round(y), r: mobile ? 25 : 27,
      hub: false, labelAbove: y < cy - 60 });
  });
  return { placed, width, height };
}

// Read widths together before writing backgrounds. The link layout reserves
// the whole pill, including padding, even when the label is close to an edge.
export function drawMapLabels(svg, nodeMap, mode, width) {
  const labels = [];
  for (const group of svg.querySelectorAll(".const-node")) {
    const node = nodeMap.get(group.dataset.nodeId);
    const value = mapLabel(node, mode);
    const description = [node.label, value].filter(Boolean).join(", ");
    group.setAttribute("aria-label", description);
    const title = document.createElementNS(svgNS, "title");
    title.textContent = description;
    group.prepend(title);
    if (!value) continue;
    const text = document.createElementNS(svgNS, "text");
    text.setAttribute("class", "const-node-title");
    text.setAttribute("text-anchor", "middle");
    text.textContent = value;
    group.append(text);
    labels.push({ node, text });
  }
  const sizes = labels.map(({ text }) => text.getComputedTextLength());
  return labels.map(({ node, text }, i) => {
    const maxWidth = width <= 340 ? 160 : 184;
    const w = Math.min(maxWidth, Math.ceil(sizes[i]) + 20);
    const x = Math.max(5, Math.min(node.x - w / 2, width - w - 5));
    const y = node.labelAbove ? node.y - node.r - 34 : node.y + node.r + 8;
    const rect = document.createElementNS(svgNS, "rect");
    rect.setAttribute("class", "map-label-bg");
    for (const [key, val] of Object.entries({ x, y, width: w, height: 26, rx: 13 })) {
      rect.setAttribute(key, val);
    }
    if (mode === "latency") text.parentNode.dataset.latency = latencyBand(node.latency_ms);
    text.before(rect);
    text.setAttribute("x", x + w / 2);
    text.setAttribute("y", y + 17);
    if (sizes[i] > w - 16) {
      if (mode === "host") {
        const chars = Math.max(1, Math.floor([...text.textContent].length * (w - 28) / sizes[i]));
        text.textContent = [...text.textContent].slice(0, chars).join("") + "…";
      }
      text.setAttribute("textLength", w - 16);
      text.setAttribute("lengthAdjust", "spacingAndGlyphs");
    }
    return { kind: "rect", x, y, w, h: 26 };
  });
}
