const preference = "nodehq.mapOverlay";
const svgNS = "http://www.w3.org/2000/svg";
export const LATENCY_TTL_MS = 30000;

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

export function stampLatencyAge(items, payloadUpdatedAt, receivedAtMs = Date.now()) {
  const hasServerNow = Number.isFinite(payloadUpdatedAt);
  for (const item of items || []) {
    if (!item || !Number.isFinite(item.latency_ms) || item.latency_ms <= 0) {
      if (item) item._latencyMeasuredAtMs = null;
      continue;
    }
    const updatedAt = item.latency_updated_at ?? item.ping_updated_at;
    if (Number.isFinite(updatedAt)) {
      if (hasServerNow) {
        const ageMs = Math.max(0, (payloadUpdatedAt - updatedAt) * 1000);
        item._latencyMeasuredAtMs = receivedAtMs - ageMs;
      } else {
        item._latencyMeasuredAtMs = updatedAt < 1e12 ? updatedAt * 1000 : updatedAt;
      }
    } else {
      item._latencyMeasuredAtMs = receivedAtMs;
    }
  }
}

export function freshLatencyMs(item, nowMs = Date.now()) {
  const ms = item?.latency_ms;
  if (!Number.isFinite(ms) || ms <= 0) return null;
  if (Number.isFinite(item._latencyMeasuredAtMs)) {
    const age = nowMs - item._latencyMeasuredAtMs;
    if (age < 0 || age > LATENCY_TTL_MS) return null;
  } else if (Number.isFinite(item.latency_updated_at)) {
    const tsMs = item.latency_updated_at < 1e12 ? item.latency_updated_at * 1000 : item.latency_updated_at;
    const age = nowMs - tsMs;
    if (age < 0 || age > LATENCY_TTL_MS) return null;
  }
  return ms;
}

export function nextLatencyExpiryMs(items, nowMs = Date.now()) {
  let earliest = Infinity;
  for (const item of items || []) {
    if (!item || !Number.isFinite(item.latency_ms) || item.latency_ms <= 0) continue;
    let measuredAt = null;
    if (Number.isFinite(item._latencyMeasuredAtMs)) {
      measuredAt = item._latencyMeasuredAtMs;
    } else if (Number.isFinite(item.latency_updated_at)) {
      measuredAt = item.latency_updated_at < 1e12 ? item.latency_updated_at * 1000 : item.latency_updated_at;
    }
    if (measuredAt === null) continue;
    const age = nowMs - measuredAt;
    const delay = age < 0 ? 0 : Math.max(0, LATENCY_TTL_MS + 1 - age);
    if (delay < earliest) earliest = delay;
  }
  return Number.isFinite(earliest) ? earliest : null;
}

export function resolveTopologyNode(nodes, deviceId, deviceName = "", devices = null) {
  const list = Array.isArray(nodes) ? nodes : [];
  if (deviceId != null && deviceId !== "") {
    const exact = list.find(n => n && n.id === deviceId);
    if (exact) return exact;
  }
  if (!deviceName || (devices && devices.filter(d => d.name === deviceName).length !== 1)) return null;
  const labelMatches = list.filter(n => n && n.label === deviceName);
  return labelMatches.length === 1 ? labelMatches[0] : null;
}

export function mapLabel(node, mode, nowMs = Date.now()) {
  switch (mode) {
    case "host": return node.hostname?.split(".")[0] || "";
    case "ip": return node.ip || "";
    case "mac": return node.mac_address || "";
    case "wifi": {
      const value = node.wifi_rssi_dbm;
      return Number.isInteger(value) && value < 0 ? value + " dBm" : "";
    }
    case "latency": {
      if (node.status !== "online") return "";
      const ms = freshLatencyMs(node, nowMs);
      if (ms === null) return "";
      return (ms < 0.01 ? "<0.01" : Number(ms.toFixed(2))) + " ms";
    }
    default: return "";
  }
}

export function latencyBand(ms) {
  return ms < 25 ? "low" : ms <= 80 ? "medium" : "high";
}

// Use rows on narrow or busy maps so even full MACs have their own space.
export function layoutConstellation(nodes, mobile, paired = false, availableWidth = 920) {
  // Keep SVG text close to its CSS size on tablets, with space for two columns.
  const width = mobile ? 340 : Math.max(660, Math.min(920, availableWidth || 920));
  const hub = nodes.find(n => n.is_hub) || nodes[0];
  if (!hub) return { placed: [], width, height: 540 };
  const others = nodes.filter(n => n !== hub);
  const count = others.length;
  if (paired) {
    // Give long names a full column and leave the hub clear of the first row.
    const columns = mobile ? 1 : 2;
    const placed = [{ ...hub, x: width / 2, y: 48, r: 32, hub: true }];
    others.forEach((node, i) => placed.push({
      ...node, x: (i % columns + 0.5) * width / columns,
      y: 178 + Math.floor(i / columns) * 122, r: 26, hub: false,
    }));
    return { placed, width, height: 132 + Math.ceil(count / columns) * 122 };
  }
  const columns = mobile ? 2 : 4;
  const rows = Math.ceil(count / columns);
  const grid = mobile || count > 8;
  const spacing = 126;
  const edge = 92;
  const compact = mobile && count <= 6;
  const height = compact ? 150 + rows * 110 : grid ? 250 + rows * spacing : 540;
  const cx = width / 2;
  const aboveRows = compact ? Math.floor(rows / 2) : Math.ceil(rows / 2);
  const belowRows = rows - aboveRows;
  const cy = compact ? 65 + aboveRows * 110 : !grid ? 262
    : rows === 0 ? Math.round(height / 2)
    : belowRows > 0
      ? Math.round((edge + (aboveRows - 1) * spacing + (height - edge - (belowRows - 1) * spacing)) / 2)
      : Math.min(height - 96, edge + (aboveRows - 1) * spacing + 138);
  const placed = [{ ...hub, x: cx, y: cy, r: mobile ? 32 : 36, hub: true }];
  others.forEach((node, i) => {
    let x, y;
    if (grid) {
      const row = Math.floor(i / columns);
      const above = row < aboveRows;
      const inRow = Math.min(columns, count - row * columns);
      x = (i % columns + 0.5) * width / inRow;
      y = compact ? 66 + row * 110 + (above ? 0 : 120) : above ? edge + row * spacing : height - edge - (rows - row - 1) * spacing;
    } else {
      const angle = -Math.PI / 2 + (2 * Math.PI * i) / count + (count > 1 ? Math.PI / count : 0);
      x = cx + width * 0.375 * Math.cos(angle);
      y = cy + 192 * Math.sin(angle);
    }
    placed.push({ ...node, x: Math.round(x), y: Math.round(y), r: mobile ? 25 : 27,
      hub: false, labelAbove: y < cy - 60 });
  });
  return { placed, width, height, compact };
}

export function segmentHitsCircle(x1, y1, x2, y2, c, pad = 6) {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const len2 = dx * dx + dy * dy;
  const t = len2 ? Math.max(0, Math.min(1, ((c.x - x1) * dx + (c.y - y1) * dy) / len2)) : 0;
  const px = x1 + dx * t;
  const py = y1 + dy * t;
  const rr = c.r + pad;
  return (c.x - px) ** 2 + (c.y - py) ** 2 < rr * rr;
}

function trimEndpoint(from, toward, radius) {
  const dx = toward.x - from.x;
  const dy = toward.y - from.y;
  const len = Math.hypot(dx, dy) || 1;
  return { x: from.x + (dx / len) * (radius + 2), y: from.y + (dy / len) * (radius + 2) };
}

function dedupePoints(points) {
  const out = [];
  for (const pt of points) {
    const prev = out[out.length - 1];
    if (!prev || Math.hypot(pt.x - prev.x, pt.y - prev.y) > 0.5) out.push(pt);
  }
  return out;
}

function polylineClear(points, obstacles, pad, bounds, margin = 6) {
  if (points.length < 2) return false;
  for (const pt of points) {
    if (pt.x < margin || pt.x > bounds.width - margin || pt.y < margin || pt.y > bounds.height - margin) {
      return false;
    }
  }
  for (let i = 0; i < points.length - 1; i++) {
    const p1 = points[i];
    const p2 = points[i + 1];
    for (const obs of obstacles) {
      if (segmentHitsCircle(p1.x, p1.y, p2.x, p2.y, obs, pad)) return false;
    }
  }
  return true;
}

function polylineLength(points) {
  let total = 0;
  for (let i = 0; i < points.length - 1; i++) {
    total += Math.hypot(points[i + 1].x - points[i].x, points[i + 1].y - points[i].y);
  }
  return total;
}

function makeSampler(points) {
  const lengths = [0];
  for (let i = 0; i < points.length - 1; i++) {
    lengths.push(lengths[i] + Math.hypot(points[i + 1].x - points[i].x, points[i + 1].y - points[i].y));
  }
  const total = lengths[lengths.length - 1] || 1;
  return t => {
    const target = Math.max(0, Math.min(1, t)) * total;
    let idx = 0;
    while (idx < lengths.length - 2 && lengths[idx + 1] < target) idx++;
    const segLen = (lengths[idx + 1] - lengths[idx]) || 1;
    const local = (target - lengths[idx]) / segLen;
    const p1 = points[idx];
    const p2 = points[idx + 1] || p1;
    const dx = p2.x - p1.x;
    const dy = p2.y - p1.y;
    const len = Math.hypot(dx, dy) || 1;
    return { x: p1.x + dx * local, y: p1.y + dy * local, tx: dx / len, ty: dy / len };
  };
}

function quadPoints(p0, ctrl, p2, steps = 36) {
  const pts = [];
  for (let i = 0; i <= steps; i++) {
    const u = i / steps;
    const m = 1 - u;
    pts.push({
      x: m * m * p0.x + 2 * m * u * ctrl.x + u * u * p2.x,
      y: m * m * p0.y + 2 * m * u * ctrl.y + u * u * p2.y,
    });
  }
  return pts;
}

function roundedPath(points, radius = 12) {
  if (points.length === 2) {
    return {
      d: `M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)} L ${points[1].x.toFixed(1)} ${points[1].y.toFixed(1)}`,
      points,
    };
  }
  const cmds = [`M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)}`];
  const sampled = [points[0]];
  for (let i = 1; i < points.length - 1; i++) {
    const prev = points[i - 1];
    const curr = points[i];
    const next = points[i + 1];
    const d1 = Math.hypot(curr.x - prev.x, curr.y - prev.y);
    const d2 = Math.hypot(next.x - curr.x, next.y - curr.y);
    const r = Math.min(radius, d1 / 2.5, d2 / 2.5);
    if (r < 2) {
      cmds.push(`L ${curr.x.toFixed(1)} ${curr.y.toFixed(1)}`);
      sampled.push(curr);
      continue;
    }
    const start = { x: curr.x - ((curr.x - prev.x) / d1) * r, y: curr.y - ((curr.y - prev.y) / d1) * r };
    const end = { x: curr.x + ((next.x - curr.x) / d2) * r, y: curr.y + ((next.y - curr.y) / d2) * r };
    cmds.push(`L ${start.x.toFixed(1)} ${start.y.toFixed(1)} Q ${curr.x.toFixed(1)} ${curr.y.toFixed(1)} ${end.x.toFixed(1)} ${end.y.toFixed(1)}`);
    for (const pt of quadPoints(start, curr, end, 6)) sampled.push(pt);
  }
  const last = points[points.length - 1];
  cmds.push(`L ${last.x.toFixed(1)} ${last.y.toFixed(1)}`);
  sampled.push(last);
  return { d: cmds.join(" "), points: dedupePoints(sampled) };
}

function uniqueSorted(values) {
  return [...new Set(values.map(v => Math.round(v)))].sort((a, b) => a - b);
}

// Route connectors around unrelated node circles on dense desktop and mobile grids.
export function routeLink(a, b, placed, bounds, pad = 6) {
  const obstacles = placed.filter(node => node !== a && node !== b && node.id !== a.id && node.id !== b.id);
  const directStart = trimEndpoint(a, b, a.r);
  const directEnd = trimEndpoint(b, a, b.r);
  const directPts = [directStart, directEnd];
  if (polylineClear(directPts, obstacles, pad, bounds)) {
    return {
      d: `M ${directStart.x.toFixed(1)} ${directStart.y.toFixed(1)} L ${directEnd.x.toFixed(1)} ${directEnd.y.toFixed(1)}`,
      points: directPts,
      sample: makeSampler(directPts),
    };
  }

  const xs = uniqueSorted(placed.map(n => n.x));
  const ys = uniqueSorted(placed.map(n => n.y));
  const lanesX = [a.x, b.x, 12, bounds.width - 12, 22, bounds.width - 22];
  for (let i = 0; i < xs.length - 1; i++) lanesX.push((xs[i] + xs[i + 1]) / 2);
  const corridorsY = [a.y, b.y, 12, bounds.height - 12];
  for (let i = 0; i < ys.length - 1; i++) corridorsY.push((ys[i] + ys[i + 1]) / 2);

  // 1. Prefer a smooth single-arc quadratic Bezier that clears all unrelated circles.
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const len = Math.hypot(dx, dy) || 1;
  const px = -dy / len;
  const py = dx / len;
  const mx = (a.x + b.x) / 2;
  const my = (a.y + b.y) / 2;
  const controls = [{ x: a.x, y: b.y }, { x: b.x, y: a.y }];
  for (const off of [40, -40, 76, -76, 116, -116, 160, -160, 210, -210]) {
    controls.push({ x: mx + px * off, y: my + py * off });
  }
  for (const lx of uniqueSorted(lanesX)) {
    controls.push({ x: lx, y: b.y }, { x: lx, y: my }, { x: lx, y: a.y });
  }

  let bestCurve = null;
  for (const ctrl of controls) {
    const p0 = trimEndpoint(a, ctrl, a.r);
    const p2 = trimEndpoint(b, ctrl, b.r);
    const pts = quadPoints(p0, ctrl, p2, 36);
    if (!polylineClear(pts, obstacles, pad, bounds)) continue;
    const cost = polylineLength(pts);
    if (!bestCurve || cost < bestCurve.cost) {
      bestCurve = {
        cost,
        d: `M ${p0.x.toFixed(1)} ${p0.y.toFixed(1)} Q ${ctrl.x.toFixed(1)} ${ctrl.y.toFixed(1)} ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`,
        points: pts,
      };
    }
  }
  if (bestCurve) {
    return { d: bestCurve.d, points: bestCurve.points, sample: makeSampler(bestCurve.points) };
  }

  // 2. Fallback to a guaranteed clear orthogonal corridor route for arbitrary grid density.
  const uniqLanes = uniqueSorted(lanesX).filter(x => x >= 8 && x <= bounds.width - 8);
  const uniqCorridors = uniqueSorted(corridorsY).filter(y => y >= 8 && y <= bounds.height - 8);
  const nearA = uniqCorridors
    .filter(y => Math.abs(y - a.y) <= 95 && y !== a.y)
    .sort((u, v) => Math.abs(u - b.y) - Math.abs(v - b.y));
  const nearB = uniqCorridors
    .filter(y => Math.abs(y - b.y) <= 95 && y !== b.y)
    .sort((u, v) => Math.abs(u - a.y) - Math.abs(v - a.y));

  const candidates = [
    [a, { x: a.x, y: b.y }, b],
    [a, { x: b.x, y: a.y }, b],
  ];
  for (const lx of uniqLanes) {
    candidates.push([a, { x: lx, y: a.y }, { x: lx, y: b.y }, b]);
  }
  for (const cy of uniqCorridors) {
    candidates.push([a, { x: a.x, y: cy }, { x: b.x, y: cy }, b]);
  }
  for (const cy1 of [a.y, ...nearA.slice(0, 2)]) {
    for (const cy2 of [b.y, ...nearB.slice(0, 2)]) {
      for (const lx of uniqLanes) {
        candidates.push([a, { x: a.x, y: cy1 }, { x: lx, y: cy1 }, { x: lx, y: cy2 }, { x: b.x, y: cy2 }, b]);
      }
    }
  }

  let bestPoly = null;
  for (const raw of candidates) {
    const clean = dedupePoints(raw);
    if (clean.length < 2) continue;
    const trimmed = [
      trimEndpoint(a, clean[1], a.r),
      ...clean.slice(1, -1),
      trimEndpoint(b, clean[clean.length - 2], b.r),
    ];
    if (!polylineClear(trimmed, obstacles, pad, bounds)) continue;
    const rounded = roundedPath(trimmed, 12);
    const useRounded = polylineClear(rounded.points, obstacles, Math.max(4, pad - 1), bounds);
    const pts = useRounded ? rounded.points : trimmed;
    const d = useRounded
      ? rounded.d
      : "M " + trimmed.map(p => `${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(" L ");
    const cost = polylineLength(pts) + (trimmed.length - 2) * 18;
    if (!bestPoly || cost < bestPoly.cost) {
      bestPoly = { cost, d, points: pts };
    }
  }
  if (bestPoly) {
    return { d: bestPoly.d, points: bestPoly.points, sample: makeSampler(bestPoly.points) };
  }
  return {
    d: `M ${directStart.x.toFixed(1)} ${directStart.y.toFixed(1)} L ${directEnd.x.toFixed(1)} ${directEnd.y.toFixed(1)}`,
    points: directPts,
    sample: makeSampler(directPts),
  };
}

export function drawMapLabels(svg, nodeMap, mode, width, paired = false) {
  const nowMs = Date.now();
  const light = !document.body || document.body.classList.contains("theme-glacier");
  const labels = [];
  const makeText = (group, cls, value) => {
    const text = document.createElementNS(svgNS, "text");
    text.setAttribute("class", cls);
    text.setAttribute("text-anchor", "middle");
    text.textContent = value;
    group.append(text);
    return text;
  };
  for (const group of svg.querySelectorAll(".const-node")) {
    const node = nodeMap.get(group.dataset.nodeId);
    const value = mode === "host" ? "" : mapLabel(node, mode, nowMs);
    const name = String(node.label || mapLabel(node, "host", nowMs) || node.id || "");
    const sub = value || node.sub == null ? "" : String(node.sub);
    const description = [name, sub, value].filter(Boolean).join(" ");
    group.setAttribute("aria-label", description);
    const entries = [{ text: makeText(group, "const-node-title", name), kind: "name" }];
    if (value || sub) group.append(document.createTextNode(" "));
    if (sub) entries.push({ text: makeText(group, "const-node-sub", sub), kind: "sub" });
    if (value) entries.push({ text: makeText(group, "map-label-value", value), kind: "value" });
    entries[0].text.setAttribute("fill", light ? "#0B1B33" : "#fff");
    if (sub) entries[1].text.setAttribute("fill", light ? "#334155" : "#e2e8f0");
    labels.push({ node, group, entries });
  }
  // Read all widths before positioning labels or adding backgrounds.
  for (const { entries } of labels) {
    for (const e of entries) {
      e.size = e.text.getComputedTextLength();
      if (!e.size && e.text.textContent) {
        e.size = [...e.text.textContent].length * (e.kind === "name" ? 7.5 : 6.2);
      }
    }
  }
  // A phone row can lend space to its longer name. Keep each caption
  // close to its disc and use the row fallback when both need that space.
  // With one peer on either side the three names can share the full width.
  let maxWidth = width <= 340 ? 230 : 208;
  if (paired) maxWidth = width <= 340 ? 324 : width / 2 - 20;
  else if (width > 340 && labels.length === 3) maxWidth = Math.floor((width - 20) / 3);
  // Reserve a gutter between the four columns before accepting a dense map.
  else if (width > 340 && labels.length > 9) maxWidth = Math.min(maxWidth, width / 4 - 8);
  for (const label of labels) {
    const natural = label.entries.map(e => Math.ceil(e.size) + (e.kind === "value" ? 16 : 8));
    label.w = Math.min(maxWidth, Math.max(...natural));
    label.x = Math.max(5, Math.min(label.node.x - label.w / 2, width - label.w - 5));
    label.crowded = Math.max(...natural) > maxWidth;
  }
  if (!paired && width <= 340) {
    for (let i = 1; i < labels.length; i++) {
      const left = labels[i - 1], right = labels[i];
      if (left.node.y !== right.node.y || left.x + left.w <= right.x) continue;
      const boundary = Math.min(width - 5 - right.w, Math.max(5 + left.w, width / 2));
      left.x = Math.min(left.x, boundary - left.w);
      right.x = Math.max(right.x, boundary);
      if (left.x < 5 || left.node.x - left.x - left.w / 2 > 50) left.crowded = true;
    }
  }
  return labels.map(({ node, group, entries, x, w, crowded }) => {
    const center = x + w / 2;
    const hasSub = entries.some(e => e.kind === "sub");
    const hasValue = entries.some(e => e.kind === "value");

    // Build downwards from the name baseline, then place the whole block.
    const subOffset = node.labelAbove && !hasValue ? 14 : 15;
    const valueOffset = (hasSub ? subOffset : 0) + 5;
    const bottomOffset = hasValue ? valueOffset + 17
      : hasSub ? subOffset + (node.labelAbove ? 8 : 4) : 4;
    const titleY = node.labelAbove
      ? node.y - node.r - bottomOffset - (hasValue ? 5 : 0)
      : node.y + node.r + 17;
    const top = titleY - 14;

    for (const e of entries) {
      e.text.setAttribute("x", center);
      if (e.kind === "name") e.text.setAttribute("y", titleY);
      if (e.kind === "sub") e.text.setAttribute("y", titleY + subOffset);
      if (e.kind === "value") {
        const vw = Math.min(maxWidth, Math.ceil(e.size) + 16);
        const rect = document.createElementNS(svgNS, "rect");
        rect.setAttribute("class", "map-label-bg");
        for (const [key, val] of Object.entries({
          x: center - vw / 2, y: titleY + valueOffset, width: vw, height: 17, rx: 8.5,
        })) rect.setAttribute(key, val);
        e.text.before(rect);
        e.text.setAttribute("y", titleY + valueOffset + 12.5);
        if (mode === "latency") group.dataset.latency = latencyBand(freshLatencyMs(node, nowMs));
      }
      const available = maxWidth - (e.kind === "value" ? 12 : 8);
      if (e.size > available) {
        e.text.setAttribute("textLength", available);
        e.text.setAttribute("lengthAdjust", "spacingAndGlyphs");
      }
    }
    return { kind: "rect", x, y: top, w, h: titleY + bottomOffset - top, crowded };
  });
}
