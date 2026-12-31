// MIT — minimal byte-mode QR encoder (versions 1-10), written for NodeHQ per ISO/IEC 18004.

// Tables 1, 9 and E.1, indexed by version. Each group is [data, parity, blocks].
const TOTAL = [0, 26, 44, 70, 100, 134, 172, 196, 242, 292, 346];
const GROUPS = {
  L: [[], [[19,7,1]], [[34,10,1]], [[55,15,1]], [[80,20,1]], [[108,26,1]],
      [[68,18,2]], [[78,20,2]], [[97,24,2]], [[116,30,2]], [[68,18,2],[69,18,2]]],
  M: [[], [[16,10,1]], [[28,16,1]], [[44,26,1]], [[32,18,2]], [[43,24,2]],
      [[27,16,4]], [[31,18,4]], [[38,22,2],[39,22,2]], [[36,22,3],[37,22,2]], [[43,26,4],[44,26,1]]],
};
const ALIGNMENT = [[], [], [6,18], [6,22], [6,26], [6,30], [6,34],
                   [6,22,38], [6,24,42], [6,26,46], [6,28,50]];
const MASKS = [
  (r, c) => (r + c) % 2,
  r => r % 2,
  (_, c) => c % 3,
  (r, c) => (r + c) % 3,
  (r, c) => (Math.floor(r / 2) + Math.floor(c / 3)) % 2,
  (r, c) => (r * c) % 2 + (r * c) % 3,
  (r, c) => ((r * c) % 2 + (r * c) % 3) % 2,
  (r, c) => ((r + c) % 2 + (r * c) % 3) % 2,
];

export class QrTooLongError extends RangeError {
  constructor() {
    super("Too long to encode");
    this.name = "QrTooLongError";
  }
}

function multiply(a, b) {
  let product = 0;
  while (b) {
    if (b & 1) product ^= a;
    a = (a << 1) ^ (a & 128 ? 0x11d : 0);
    b >>= 1;
  }
  return product;
}

function parity(data, degree) {
  // Multiply the generator by (x + alpha^i) for each root in GF(256).
  const generator = [1];
  let root = 1;
  for (let i = 0; i < degree; i++) {
    generator.push(0);
    for (let j = i + 1; j > 0; j--) generator[j] ^= multiply(generator[j - 1], root);
    root = multiply(root, 2);
  }
  const work = new Uint8Array(data.length + degree);
  work.set(data);
  for (let i = 0; i < data.length; i++) {
    const factor = work[i];
    for (let j = 0; j <= degree; j++) work[i + j] ^= multiply(generator[j], factor);
  }
  return work.subarray(data.length);
}

function dataCapacity(version, ecc) {
  return GROUPS[ecc][version].reduce((n, [length, , count]) => n + length * count, 0);
}

function codewords(bytes, version, ecc) {
  const groups = GROUPS[ecc][version];
  const capacity = dataCapacity(version, ecc);
  const countBits = version < 10 ? 8 : 16;
  if (4 + countBits + bytes.length * 8 > capacity * 8) throw new QrTooLongError();

  const data = new Uint8Array(capacity);
  let bit = 0;
  function append(value, width) {
    for (let i = width - 1; i >= 0; i--, bit++) {
      data[bit >> 3] |= ((value >> i) & 1) << (7 - bit % 8);
    }
  }
  append(0b0100, 4);
  append(bytes.length, countBits);
  for (const byte of bytes) append(byte, 8);
  // Byte segments always leave exactly four zero terminator bits to the next byte.
  bit += 4;
  for (let i = 0; bit < capacity * 8; i++) append(i % 2 ? 0x11 : 0xec, 8);

  const blocks = [], checks = [];
  let offset = 0;
  for (const [length, degree, count] of groups) {
    for (let i = 0; i < count; i++) {
      const block = data.subarray(offset, offset + length);
      blocks.push(block);
      checks.push(parity(block, degree));
      offset += length;
    }
  }
  const result = [];
  for (const parts of [blocks, checks]) {
    for (let col = 0; col < parts.at(-1).length; col++) {
      for (const block of parts) if (col < block.length) result.push(block[col]);
    }
  }
  return result;
}

function bch(value, degree, polynomial) {
  let remainder = value << degree;
  for (let i = 31 - Math.clz32(remainder); i >= degree; i--) {
    if ((remainder >> i) & 1) remainder ^= polynomial << (i - degree);
  }
  return (value << degree) | remainder;
}

function draw(words, ecc, version, mask) {
  const size = 17 + 4 * version;
  const modules = new Uint8Array(size * size);
  const reserved = new Uint8Array(size * size);
  function mark(r, c, dark) {
    modules[r * size + c] = Number(dark);
    reserved[r * size + c] = 1;
  }
  function target(row, col, finder) {
    const radius = finder ? 4 : 2;
    for (let r = Math.max(0, row - radius); r <= Math.min(size - 1, row + radius); r++) {
      for (let c = Math.max(0, col - radius); c <= Math.min(size - 1, col + radius); c++) {
        const d = Math.max(Math.abs(r - row), Math.abs(c - col));
        mark(r, c, finder ? d !== 2 && d !== 4 : d !== 1);
      }
    }
  }
  for (let i = 8; i < size - 8; i++) {
    mark(6, i, i % 2 === 0);
    mark(i, 6, i % 2 === 0);
  }
  target(3, 3, true);
  target(3, size - 4, true);
  target(size - 4, 3, true);
  const last = size - 7;
  for (const r of ALIGNMENT[version]) {
    for (const c of ALIGNMENT[version]) {
      if ((r === 6 && (c === 6 || c === last)) || (r === last && c === 6)) continue;
      target(r, c, false);
    }
  }

  const format = bch((ecc === "L" ? 8 : 0) | mask, 10, 0x537) ^ 0x5412;
  const positions = [0, 1, 2, 3, 4, 5, 7, 8];
  for (let i = 0; i < 15; i++) {
    const bit = (format >> i) & 1;
    if (i < 8) {
      mark(positions[i], 8, bit);
      mark(8, size - i - 1, bit);
    } else {
      mark(8, positions[14 - i], bit);
      mark(size - 15 + i, 8, bit);
    }
  }
  mark(size - 8, 8, 1);
  if (version >= 7) {
    const info = bch(version, 12, 0x1f25);
    for (let i = 0; i < 18; i++) {
      const a = Math.floor(i / 3), b = size - 11 + i % 3;
      mark(a, b, (info >> i) & 1);
      mark(b, a, (info >> i) & 1);
    }
  }

  let index = 0, up = true;
  for (let right = size - 1; right > 0; right -= 2) {
    if (right === 6) right--;
    for (let i = 0; i < size; i++) {
      const r = up ? size - i - 1 : i;
      for (let c = right; c >= right - 1; c--) {
        if (reserved[r * size + c]) continue;
        const word = words[index >> 3] ?? 0; // remainder bits are zero before masking
        const bit = (word >> (7 - index % 8)) & 1;
        modules[r * size + c] = bit ^ Number(MASKS[mask](r, c) === 0);
        index++;
      }
    }
    up = !up;
  }
  const remainder = version >= 2 && version <= 6 ? 7 : 0;
  if (words.length !== TOTAL[version] || index !== words.length * 8 + remainder) {
    throw new Error("Invalid QR layout");
  }
  return { version, size, mask, ecc, modules, getModule: (r, c) => modules[r * size + c] };
}

function penalty({ size, modules, getModule }) {
  let score = 0;
  function line(read) {
    const runs = [0]; // start with a light run, including the quiet zone for N3
    for (let i = 0; i < size; i++) {
      if (read(i) !== (runs.length - 1) % 2) runs.push(0);
      runs[runs.length - 1]++;
    }
    for (const n of runs) if (n >= 5) score += n - 2; // N1
    if (runs.length % 2 === 0) runs.push(0);
    runs[0] += size;
    runs[runs.length - 1] += size;
    for (let i = 1; i + 5 < runs.length; i += 2) {
      const n = runs[i];
      if (runs[i + 1] !== n || runs[i + 2] !== 3 * n || runs[i + 3] !== n || runs[i + 4] !== n) continue;
      const before = runs[i - 1], after = runs[i + 5];
      if (before >= 4 * n && after >= n) score += 40; // N3, both orientations
      if (after >= 4 * n && before >= n) score += 40;
    }
  }
  for (let r = 0; r < size; r++) {
    line(i => getModule(r, i));
    line(i => getModule(i, r));
    for (let c = 1; r > 0 && c < size; c++) {
      const v = getModule(r, c);
      if (v === getModule(r - 1, c) && v === getModule(r, c - 1) &&
          v === getModule(r - 1, c - 1)) score += 3; // N2
    }
  }
  const dark = modules.reduce((sum, v) => sum + v, 0);
  return score + 10 * Math.floor(Math.abs(20 * dark / modules.length - 10)); // N4
}

function validate(ecc, min, max) {
  if (!Object.prototype.hasOwnProperty.call(GROUPS, ecc) || !Number.isInteger(min) || !Number.isInteger(max) ||
      min < 1 || min > max || max > 10) throw new RangeError("Invalid QR options");
}

export function encodeMasked(text, ecc, version, mask) {
  validate(ecc, version, version);
  if (!Number.isInteger(mask) || mask < 0 || mask > 7) throw new RangeError("Invalid QR mask");
  return draw(codewords(new TextEncoder().encode(text), version, ecc), ecc, version, mask);
}

export function encode(text, { ecc = "M", minVersion = 1, maxVersion = 10 } = {}) {
  validate(ecc, minVersion, maxVersion);
  const bytes = new TextEncoder().encode(text);
  for (let version = minVersion; version <= maxVersion; version++) {
    const capacity = dataCapacity(version, ecc);
    if (bytes.length + (version < 10 ? 2 : 3) > capacity) continue;
    const words = codewords(bytes, version, ecc);
    let best, lowest = Infinity;
    for (let mask = 0; mask < 8; mask++) {
      const matrix = draw(words, ecc, version, mask);
      const score = penalty(matrix);
      if (score < lowest) { best = matrix; lowest = score; }
    }
    return best;
  }
  throw new QrTooLongError();
}

export function toSvg({ size, getModule }, { scale = 8, margin = 4 } = {}) {
  if (!Number.isInteger(size) || size < 1 || !Number.isInteger(scale) || scale < 1 ||
      !Number.isInteger(margin) || margin < 0) {
    throw new RangeError("Invalid SVG dimensions");
  }
  const side = size + 2 * margin;
  let path = "";
  for (let r = 0; r < size; r++) {
    for (let c = 0; c < size; c++) {
      if (getModule(r, c)) path += 'M' + (c + margin) + ' ' + (r + margin) + 'h1v1h-1z';
    }
  }
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${side} ${side}" width="${side * scale}" height="${side * scale}" shape-rendering="crispEdges">` +
    `<rect width="${side}" height="${side}" fill="#fff"/><path fill="#000" d="${path}"/></svg>`;
}

function slugify(value) {
  return String(value ?? "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
}

function hostLabelSlug(device) {
  const host = String(device?.hostname ?? "").trim().replace(/\.$/, "");
  return slugify(host.split(".")[0] || "");
}

function safeIdSlug(device) {
  const rawId = String(device?.id ?? "");
  const id = /@|[?&][^#]*=|(?:^|#)token=|:\/\//.test(rawId) ? "" : rawId;
  return slugify(id);
}

export function liveDeviceSlug(device, devices = []) {
  // Prefer the MagicDNS label when unambiguous so a scanned link names the device people recognize.
  const label = hostLabelSlug(device);
  const id = safeIdSlug(device);
  const generic = label === "localhost" || label === "unknown";
  const ambiguous = Boolean(label) && (
    generic || (Array.isArray(devices) && devices.filter((d) => hostLabelSlug(d) === label).length > 1)
  );
  if (ambiguous && id) return id;
  return label || id || slugify(device?.name) || "device";
}

export function shareUrlForDevice(device, { demo, serverDemo, readOnly, origin, devices } = {}) {
  // A configured ID can be arbitrary text. Do not carry embedded credentials
  // or query strings into the demo slug or dashboard fragment.
  const rawId = String(device.id ?? "");
  const id = /@|[?&][^#]*=|(?:^|#)token=|:\/\//.test(rawId) ? "device" : rawId;
  if (demo || serverDemo || readOnly) {
    const slug = id.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
    return "https://nodehq.apps.grok.bot/#device=" + (slug || "device");
  }
  // Live and Tailscale Serve links stay on the dashboard origin that is open now.
  // That origin keeps a non-default port such as :8840. A peer hostname or LAN
  // address is not the NodeHQ server, and https://<magicdns>/ is port 443.
  let base = "";
  try { base = new URL(origin).origin; } catch { base = ""; }
  const fragment = "/#device=" + encodeURIComponent(liveDeviceSlug(device, devices));
  if (!base || base === "null") return fragment;
  return base + fragment;
}

if (typeof window !== "undefined") {
  window.NodeHQQR = { encode, encodeMasked, toSvg, QrTooLongError, shareUrlForDevice };
}

async function copyLink(dialog, url) {
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    try { await navigator.clipboard.writeText(url); return true; }
    catch { /* Permission denied. Try selection-based copy inside the modal. */ }
  }
  if (!dialog.open) return false;
  const field = document.createElement("textarea");
  field.readOnly = true;
  field.value = url;
  field.style.cssText = "position:fixed;opacity:0";
  dialog.append(field);
  try {
    field.select();
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    field.remove();
    dialog.querySelector(".qr-copy").focus({ preventScroll: true });
  }
}

export function showDeviceQR(device, state, restoreFocus, devices = []) {
  const demo = state.demo || state.serverDemo || state.readOnly;
  const url = shareUrlForDevice(device, { demo, origin: location.origin, devices });
  const dialog = document.createElement("dialog");
  dialog.className = "qr-sheet";
  dialog.setAttribute("closedby", "any");
  dialog.setAttribute("aria-labelledby", "qr-title");
  dialog.innerHTML = `
    <h1 id="qr-title"></h1>
    <span class="qr-demo">Demo preview</span>
    <div class="qr-tile"></div>
    <p class="qr-url mono" dir="ltr"></p>
    <form method="dialog">
      <button type="submit">Close</button>
      <button type="button" class="qr-copy" aria-live="polite" autofocus>Copy link</button>
    </form>`;
  dialog.querySelector("h1").textContent = "Share " + device.name;
  dialog.querySelector(".qr-demo").hidden = !demo;
  const split = url.indexOf("/", url.indexOf("//") + 2);
  dialog.querySelector(".qr-url").append(url.slice(0, split), document.createElement("wbr"), url.slice(split));
  const tile = dialog.querySelector(".qr-tile");
  try {
    tile.innerHTML = toSvg(encode(url)); // numeric geometry only
    tile.setAttribute("aria-hidden", "true");
  } catch (error) {
    if (!(error instanceof QrTooLongError)) throw error;
    tile.textContent = error.message;
  }

  const copy = dialog.querySelector(".qr-copy");
  let timer;
  copy.addEventListener("click", async () => {
    const success = await copyLink(dialog, url);
    clearTimeout(timer);
    copy.textContent = success ? "Copied" : "Copy failed";
    timer = setTimeout(() => { copy.textContent = "Copy link"; }, 2000);
  });
  if (!("closedBy" in dialog)) {
    const outside = event => {
      const box = dialog.getBoundingClientRect();
      return event.clientX < box.left || event.clientX > box.right ||
             event.clientY < box.top || event.clientY > box.bottom;
    };
    let pressedOutside = false;
    dialog.addEventListener("pointerdown", e => { pressedOutside = outside(e); });
    dialog.addEventListener("pointerup", e => {
      if (pressedOutside && outside(e)) dialog.close();
    });
  }
  dialog.addEventListener("close", () => {
    clearTimeout(timer);
    dialog.remove();
    // Native restoration handles an intact trigger. A fleet redraw can have
    // detached it, leaving focus on the document instead.
    if (document.activeElement === document.body) restoreFocus?.();
  });
  document.body.append(dialog);
  dialog.showModal();
}
