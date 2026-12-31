import { paths } from "./history-charts.js";

const keys = ["cpu_percent", "memory_percent", "net_rx_bps", "net_tx_bps"];
const labels = ["CPU", "RAM", "Rx", "Tx"];
const units = ["B/s", "KB/s", "MB/s", "GB/s", "TB/s", "PB/s"];
const limit = 24;
const generations = new WeakMap();

function hasReading(point) {
  const ram = point.ram && point.ram.total > 0 ? 100 * point.ram.used / point.ram.total : point.memory_percent;
  const disk = point.disk && point.disk.total > 0 ? 100 * point.disk.used / point.disk.total : point.disk_percent;
  return [point.cpu_percent ?? point.cpu_pct, ram, disk, point.gpu_percent ?? point.gpu_pct,
    point.net_rx_bps, point.net_tx_bps].some(Number.isFinite);
}

function format(value, index) {
  if (!Number.isFinite(value)) return "—";
  if (index < 2) return Math.round(value) + "%";
  let unit = 0;
  while (value >= 999.95 && unit < units.length - 1) {
    value /= 1000;
    unit++;
  }
  if (value > 0 && value < 0.05) return "<0.1 B/s";
  return Number(value.toFixed(1)) + " " + units[unit];
}

// Extend the fleet snapshot from the existing polls. Never persist readings across fleets.
function append(device, point) {
  const series = device.sparklines ??= {ts: []};
  const ts = point.ts ?? point.timestamp;
  if (!Number.isFinite(ts) || (series.ts.length && ts <= series.ts.at(-1))) return;
  const memory = point.ram ? 100 * point.ram.used / point.ram.total : point.memory_percent;
  const values = [point.cpu_percent ?? point.cpu_pct, memory, point.net_rx_bps, point.net_tx_bps];
  keys.forEach((key, index) => {
    const previous = series[key] ?? Array(series.ts.length).fill(null);
    series[key] = [...previous, values[index] ?? null].slice(-limit);
  });
  series.ts = [...series.ts, ts].slice(-limit);
}

function plot(series, indices, maxGap) {
  const lines = [];
  const captions = [];
  const descriptions = [];
  const end = series.ts.at(-1);
  const duration = end - series.ts[0];
  const network = indices[0] === 2;
  const peak = network ? Math.max(1, ...indices.flatMap(i => series[keys[i]] ?? []).filter(Number.isFinite)) : 100;
  for (const i of indices) {
    const values = series[keys[i]];
    if (!values) continue;
    const samples = [];
    for (const [j, value] of values.entries()) {
      const ts = series.ts[j];
      if (!Number.isFinite(ts) || !Number.isFinite(value) || value < 0 || value > peak) continue;
      const x = duration ? 3 + 94 * (ts - series.ts[0]) / duration : 97;
      samples.push({ts, x, value, breakBefore: !Number.isFinite(values[j - 1])});
    }
    if (!samples.length) continue;
    // Keep small RAM changes legible without magnifying sub-percent noise.
    const numbers = samples.map(s => s.value);
    const min = Math.min(...numbers), max = Math.max(...numbers);
    const span = network ? peak : Math.max(10, max - min);
    const base = network ? 0 : Math.max(0, Math.min(100 - span, (max + min - span) / 2));
    for (const sample of samples) {
      sample.x = Number(sample.x.toFixed(2));
      sample.y = Number((88 - 76 * ((sample.value - base) / span)).toFixed(2));
    }
    const {line, area} = paths(samples, maxGap);
    const name = labels[i];
    const latest = samples.at(-1).ts === end ? format(samples.at(-1).value, i) : "—";
    const kind = i === 3 ? "tx" : i === 2 ? "rx" : "usage";
    captions.push(`<span class="${kind}">${name} <b>${latest}</b></span>`);
    descriptions.push(`${name} ${latest === "—" ? "unavailable" : latest}, range ${format(min, i)} to ${format(max, i)}`);
    if (!network) lines.push(`<path class="spark-fill" d="${area}"/>`);
    lines.push(`<path class="spark-line ${kind}" vector-effect="non-scaling-stroke" d="${line}"/>`);
  }
  if (!lines.length) return "";
  const kind = network ? "net" : indices[0] === 0 ? "cpu" : "ram";
  return `<div class="card-spark spark-${kind}" role="img" aria-label="${descriptions.join(", ")}">
    <div aria-hidden="true">${captions.join("")}</div>
    <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${lines.join("")}</svg>
  </div>`;
}

export function renderSparklines(card, device, demo, point) {
  const target = card.querySelector(".card-sparklines");
  if (!target) return;
  const available = device.history_available !== false && (device.helper ? device.helper.state === "live" : device.is_self);
  if (!demo && (!available || point === null || (point && !hasReading(point)))) {
    delete device.sparklines;
  } else if (!demo && device.helper) {
    const generation = device.helper.series ?? null;
    if (point) {
      if (device.sparklines && generations.get(device.sparklines) !== generation) {
        delete device.sparklines;
      }
      append(device, point);
    }
    if (device.sparklines) generations.set(device.sparklines, generation);
  } else if (!demo && point) {
    append(device, point);
  }
  const series = device.sparklines;
  const gap = demo ? 60 : 30;
  target.innerHTML = series?.ts?.length && !["offline", "not_joined"].includes(device.status)
    ? [[0], [1], [2, 3]].map(group => plot(series, group, gap)).join("") : "";
}
