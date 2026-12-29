// Run via pytest so all live API and WebSocket traffic stays on the fixture server.
import assert from "node:assert/strict";
import { createInterface } from "node:readline";
import { chromium, launchOptions } from "./browser.mjs";
import { fixtureFailure as mockFailure, verifyLiveFiles } from "./regressions.mjs";

const insets = { top: 24, bottom: 20 };
const screenControls = ["#screen-refresh-btn", "#screen-auto-btn", "#trackpad-surface",
  "#tp-left-btn", "#tp-right-btn", "#tp-scroll-up", "#tp-scroll-down",
  "#mob-screen-refresh-btn", "#mob-screen-keyboard-btn"];

async function requireControls(page, ...selectors) {
  await Promise.all(selectors.map(async selector => {
    const control = page.locator(selector);
    assert.equal(await control.count(), 1, selector);
    assert.ok(await control.isVisible(), selector + " is hidden");
    assert.ok(await control.evaluate(el => el.checkVisibility({ opacityProperty: true, visibilityProperty: true })),
      selector + " is transparent");
    const box = await control.boundingBox();
    assert.ok(box.width >= 44 && box.height >= 44, selector + " below 44px");
  }));
}

// Exercise real scroll ranges inside-out. Never programmatically scroll a
// hidden ancestor, which would make a clipped control appear reachable.
function reachability({ selector, scroll }) {
  const issues = [];
  const saved = new Map();
  const controls = document.querySelectorAll(selector);
  for (const el of controls) {
    if (!el.getClientRects().length || getComputedStyle(el).visibility === "hidden") continue;
    const name = el.id || el.getAttribute("class") || el.tagName;
    if (!el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) issues.push(name + " invisible");
    const ancestors = [];
    for (let parent = el.parentElement; parent; parent = parent.parentElement) {
      const style = getComputedStyle(parent);
      if (style.overflowX === "visible" && style.overflowY === "visible") continue;
      ancestors.push(parent);
      if (!scroll) continue;
      if (!saved.has(parent)) saved.set(parent, [parent.scrollLeft, parent.scrollTop]);
      const bounds = parent.getBoundingClientRect();
      const box = el.getBoundingClientRect();
      if (["scroll", "auto"].includes(style.overflowY)) {
        parent.scrollTop += box.top - bounds.top + (box.height - parent.clientHeight) / 2;
      }
      if (["scroll", "auto"].includes(style.overflowX)) {
        parent.scrollLeft += box.left - bounds.left + (box.width - parent.clientWidth) / 2;
      }
    }
    const b = el.getBoundingClientRect();
    for (const parent of ancestors) {
      const rect = parent.getBoundingClientRect();
      const left = rect.left + parent.clientLeft, top = rect.top + parent.clientTop;
      if (b.left < left - 1 || b.right > left + parent.clientWidth + 1 ||
          b.top < top - 1 || b.bottom > top + parent.clientHeight + 1)
        issues.push(name + " clipped by " + (parent.id || parent.className || parent.tagName));
    }
    const nav = document.querySelector(".mobile-bottom-nav");
    const bottom = el.closest(".deck-body") ? nav.getBoundingClientRect().top : innerHeight;
    if (b.top < -1 || b.left < -1 || b.bottom > bottom + 1 || b.right > innerWidth + 1)
      issues.push(name + " outside usable viewport");
    const hit = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2);
    if (!el.contains(hit) && !el.disabled) issues.push(name + " covered by " + (hit?.id || hit?.tagName));
  }
  for (const [el, [x, y]] of saved) { el.scrollLeft = x; el.scrollTop = y; }
  return [...new Set(issues)];
}

async function checkPrompt(page, mode) {
  await page.waitForSelector('#term-mode-badge:text-is("' + mode + '")');
  await requireControls(page, "#term-input", "#term-input-form button");
  assert.equal(await page.textContent("#term-cwd"), "/example".repeat(24));
  assert.ok(await page.locator("#term-output").evaluate(el => {
    const s = getComputedStyle(el);
    const usable = el.clientHeight - parseFloat(s.paddingTop) - parseFloat(s.paddingBottom);
    return el.checkVisibility({ opacityProperty: true, visibilityProperty: true }) &&
      usable >= parseFloat(s.lineHeight) && el.textContent.trim().length > 0;
  }), mode + " needs one visible transcript line excluding padding");
  if (mode === "TMUX") {
    await page.waitForFunction(() => {
      const output = document.querySelector("#term-output");
      const range = new Range();
      range.selectNodeContents(output);
      const last = [...range.getClientRects()].at(-1);
      const box = output.getBoundingClientRect();
      return last && last.top >= box.top && last.bottom <= box.bottom;
    });
  }
  assert.deepEqual(await page.evaluate(reachability, {
    selector: "#term-output, #term-input, #term-input-form button", scroll: false,
  }), [], mode + " prompt must be visible on entry");
}

const captions = {
  studio: ["Mac Studio", "Local Tailscale Host"], pc: ["Alienware PC", "Online"],
  tablet: ["iPad", "Online"], build: ["Shared build workstation", "Offline"],
};

async function checkMap(page, expected = captions, links = null) {
  const problems = await page.locator("#constellation-svg").evaluate((svg, { expected, links }) => {
    const visible = el => el?.checkVisibility({ opacityProperty: true, visibilityProperty: true });
    const bounds = svg.getBoundingClientRect();
    const issues = [];
    const labels = [...svg.querySelectorAll("text")];
    const nodes = [...svg.querySelectorAll(".const-node")];
    const ids = nodes.map(n => n.dataset.nodeId);
    if (JSON.stringify(ids.sort()) !== JSON.stringify(Object.keys(expected).sort())) issues.push("wrong nodes " + ids);
    for (const node of nodes) {
      const id = node.dataset.nodeId;
      const [title, sub] = expected[id] || [];
      if (!visible(node) || node.getAttribute("role") !== "button" || node.tabIndex !== 0 ||
          node.getAttribute("aria-label") !== title + " " + sub) issues.push(id + " inaccessible");
      for (const [selector, value] of [[".const-node-title", title], [".const-node-sub", sub]]) {
        const texts = node.querySelectorAll(selector);
        if (texts.length !== 1 || !value?.trim() || texts[0].textContent !== value || !visible(texts[0]))
          issues.push(id + " missing or incorrect " + selector);
      }
      const hit = node.querySelector(".const-hit").getBoundingClientRect();
      if (hit.width < 44 || hit.height < 44) issues.push("small map target");
    }
    const pills = [...svg.querySelectorAll(".const-pill")];
    const rows = [...document.querySelectorAll("#constellation-links-list .list-row")];
    const peers = Object.keys(expected).filter(id => id !== "studio");
    if (rows.length !== peers.length) issues.push("missing link details");
    for (const id of peers) {
      const row = rows.find(r => r.querySelector("strong").textContent === expected[id][0]);
      const value = links ? links[id].latency_ms + " ms" : "No ping yet";
      if (!visible(row) || row.querySelector(".mono").textContent !== value) issues.push(id + " link");
    }
    if (!links && pills.length !== peers.length) issues.push("missing latency pills");
    for (const pill of pills) {
      const id = pill.dataset.linkTo;
      const text = pill.querySelector(".const-pill-text");
      const link = links?.[id];
      const value = link ? (link.transport === "DIRECT" ? "Direct" : "Relay") + " · " + link.latency_ms + "ms" : "Idle";
      if (!peers.includes(id) || !visible(text) || text.textContent !== value) issues.push(id + " latency");
    }
    const obstacles = [...svg.querySelectorAll(".const-pill-bg, .const-node-title, .const-node-sub")];
    for (const [i, el] of obstacles.entries()) {
      const a = el.getBoundingClientRect();
      for (const other of obstacles.slice(0, i)) {
        const b = other.getBoundingClientRect();
        if (a.left < b.right && b.left < a.right && a.top < b.bottom - 1 && b.top < a.bottom - 1)
          issues.push("overlapping backgrounds or captions");
      }
    }
    labels.forEach((el, i) => {
      const r = el.getBoundingClientRect();
      if (!r.width || r.left < bounds.left || r.top < bounds.top ||
          r.right > bounds.right || r.bottom > bounds.bottom) issues.push(el.textContent + " clipped");
      for (const other of labels.slice(0, i)) {
        const b = other.getBoundingClientRect();
        if (r.left < b.right && b.left < r.right && r.top < b.bottom - 1 && b.top < r.bottom - 1)
          issues.push(el.textContent + " overlaps " + other.textContent);
      }
    });
    return issues;
  }, { expected, links });
  assert.deepEqual(problems, []);
}

async function checkSheet(page) {
  await page.locator("#cmd-modal:modal").waitFor();
  assert.ok(await page.getByRole("button", { name: "Close", exact: true }).isVisible());
  assert.ok(await page.getByRole("group", { name: "Quick actions" }).isVisible());
  assert.ok(await page.locator("#cmd-filter-input").evaluate(input => {
    const context = document.createElement("canvas").getContext("2d");
    const style = getComputedStyle(input, "::placeholder");
    if (style.fontSize !== getComputedStyle(input).fontSize) return false;
    context.font = style.font || style.fontSize + " " + style.fontFamily;
    return context.measureText(input.placeholder).width <=
      input.clientWidth - parseFloat(getComputedStyle(input).paddingInlineStart) -
      parseFloat(getComputedStyle(input).paddingInlineEnd);
  }), "placeholder clipped");
  assert.ok(await page.locator("#deck-toast").isHidden());
}

async function checkKeyboard(page, trigger) {
  const input = page.locator("#cmd-filter-input");
  const device = trigger === '[data-menu-device="pc"]';
  const assertSelection = async expected => {
    const selected = page.locator(".cmd-item.selected");
    assert.equal(await selected.count(), 1);
    assert.equal(await selected.getAttribute("data-cmd-idx"), await expected.getAttribute("data-cmd-idx"));
    const title = await selected.locator(".cmd-item-title").innerText();
    const index = Number(await selected.getAttribute("data-cmd-idx"));
    assert.equal(await page.textContent("#cmd-selection"), title + ", " + (index + 1) + " of " + await page.locator(".cmd-item").count());
    assert.deepEqual(await page.evaluate(reachability, { selector: ".cmd-item.selected", scroll: false }), []);
  };
  await page.focus(trigger);
  await page.keyboard.press("Enter");
  await checkSheet(page);
  if (!device && page.viewportSize().width === 1440) {
    assert.deepEqual(await page.evaluate(reachability, { selector: ".cmd-item:last-child", scroll: false }), []);
    assert.ok(await page.locator(".cmd-item").evaluateAll(rows => rows.every(r => r.offsetHeight >= 48)));
  }
  if (device) {
    assert.equal(await page.textContent(".cmd-item.selected .cmd-item-title"), "Wake Alienware PC (Wake-on-LAN)");
  }
  await input.focus();
  await page.keyboard.press("Shift+Tab");
  assert.ok(await page.locator(".cmd-item:last-child:focus").count());
  await assertSelection(page.locator(".cmd-item:focus"));
  await page.keyboard.press("Tab");
  assert.ok(await input.evaluate(el => el === document.activeElement));
  await assertSelection(page.locator(".cmd-item:last-child"));
  // Start a new search at the first row and retain the original arrow-wrap checks.
  await input.fill("test");
  await input.fill("");
  for (const key of ["ArrowUp", "ArrowDown"]) {
    await page.keyboard.press(key);
    const selected = page.locator(".cmd-item.selected");
    const expected = page.locator(key === "ArrowUp" ? ".cmd-item:last-child" : ".cmd-item:first-child");
    assert.equal(await selected.textContent(), await expected.textContent());
    assert.ok((await page.textContent("#cmd-selection")).includes(await selected.locator(".cmd-item-title").innerText()));
    assert.deepEqual(await page.evaluate(reachability, { selector: ".cmd-item.selected", scroll: false }), []);
  }
  if (device) {
    await page.keyboard.press("ArrowDown");
    await assertSelection(page.locator(".cmd-item").nth(1));
    await page.keyboard.press("Tab");
    await page.keyboard.press("Tab");
    await assertSelection(page.locator(".cmd-item:first-child:focus"));
    await input.focus();
    await page.keyboard.press("Enter");
    await assertSelection(page.locator(".cmd-item:first-child:focus")); // No implicit Wake.
    await input.focus();
  }
  if (await page.locator("#cmd-list").evaluate(el => el.scrollHeight > el.clientHeight + 60)) {
    await page.locator("#cmd-list").evaluate(el => { el.scrollTop = el.scrollHeight; });
    await page.keyboard.press("Enter");
    assert.ok(await page.isVisible("#cmd-modal"));
    await assertSelection(page.locator(".cmd-item:first-child"));
  }
  await page.keyboard.press("Tab");
  assert.ok(await page.locator("#cmd-close-btn:focus").count());
  await page.keyboard.press("Enter");
  assert.ok(await page.locator("#cmd-modal").isHidden());
  assert.ok(await page.locator("#panel-connections.active").isVisible(), "Close ran a command");
  assert.ok(await page.locator(trigger).evaluate(el => el === document.activeElement), "focus not restored");
  if (device) {
    for (const shortcut of ["Control+k", "Meta+k"]) {
      await page.keyboard.press("Enter");
      await page.focus(".cmd-item");
      await page.keyboard.press(shortcut);
      const touch = await page.evaluate(() => matchMedia("(pointer: coarse)").matches);
      assert.ok(await page.locator((touch ? "#cmd-close-btn" : "#cmd-filter-input") + ":focus").count());
      assert.ok(await page.isHidden("#cmd-device-head"));
      if (touch) await page.keyboard.press("Shift+Tab");
      await page.keyboard.type("terminal");
      assert.deepEqual(await page.locator(".cmd-item-title").allTextContents(), ["Jump to Terminal & tmux"]);
      await page.keyboard.press("Tab");
      assert.ok(await page.locator("#cmd-close-btn:focus").count());
      await page.keyboard.press(shortcut);
      assert.ok(await page.isHidden("#cmd-modal"));
      assert.ok(await page.locator(trigger + ":focus").count());
    }
  }
}

async function checkTerminalContrast(page) {
  await page.emulateMedia({ contrast: "more" });
  await page.waitForFunction(() => matchMedia("(prefers-contrast: more)").matches);
  const results = await page.evaluate(() => {
    const rgb = value => value.match(/[\d.]+/g).map(Number);
    function luminance(channels) {
      return channels.reduce((sum, c, i) => {
        const v = c / 255;
        return sum + [0.2126, 0.7152, 0.0722][i] * (v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
      }, 0);
    }
    return ["term-input", "new-session-name"].map(id => {
      const el = document.getElementById(id);
      const placeholder = getComputedStyle(el, "::placeholder");
      const foreground = rgb(placeholder.color);
      const background = [0, 0, 0];
      let remaining = 1;
      for (let parent = el; parent && remaining; parent = parent.parentElement) {
        const style = getComputedStyle(parent);
        if (style.backgroundImage !== "none") throw Error("Expected an opaque contrast surface");
        const color = rgb(style.backgroundColor);
        const alpha = color[3] ?? 1;
        for (let i = 0; i < 3; i++) background[i] += remaining * alpha * color[i];
        remaining *= 1 - alpha;
      }
      const alpha = (foreground[3] ?? 1) * Number(placeholder.opacity);
      const fg = luminance(background.map((c, i) => c * (1 - alpha) + foreground[i] * alpha));
      const bg = luminance(background);
      return (Math.max(fg, bg) + .05) / (Math.min(fg, bg) + .05);
    });
  });
  assert.ok(results.every(value => value >= 4.5), "terminal placeholder contrast " + results);
  await page.emulateMedia({ contrast: "no-preference" });
}

async function checkContrast(page, selectors) {
  await page.waitForFunction(() => matchMedia("(prefers-contrast: more)").matches);
  await page.evaluate(selectors => Promise.all(selectors.flatMap(selector =>
    document.querySelector(selector).getAnimations().map(animation => animation.finished))), selectors);
  const problems = await page.evaluate(selectors => {
    function luminance(rgb) {
      const [r, g, b] = rgb.match(/\d+/g).map(value => Number(value) / 255)
        .map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
      return r * .2126 + g * .7152 + b * .0722;
    }
    return selectors.filter(selector => {
      const el = document.querySelector(selector);
      const style = getComputedStyle(el);
      const fg = luminance(style.color), bg = luminance(style.backgroundColor);
      return !el.getClientRects().length || style.backgroundImage !== "none" ||
        !style.backgroundColor.startsWith("rgb(") || style.backdropFilter !== "none" ||
        (Math.max(fg, bg) + .05) / (Math.min(fg, bg) + .05) < 4.5;
    });
  }, selectors);
  assert.deepEqual(problems, []);
}

async function checkLayout(page, state, localAI = true) {
  const failures = await page.evaluate(insets => {
    const issues = [];
    const nav = document.querySelector(".mobile-bottom-nav");
    const deck = document.querySelector(".deck-body");
    const panel = document.querySelector(".tab-panel.active");
    const modal = document.querySelector("dialog[open]");
    const rect = nav.getBoundingClientRect();
    if (parseFloat(getComputedStyle(nav).marginBottom) < insets.bottom + 8 ||
        rect.bottom > innerHeight - insets.bottom - 8 ||
        document.querySelector(".brand-logo").getBoundingClientRect().top < insets.top)
      issues.push("controls inside simulated safe areas");
    const toast = document.querySelector("#deck-toast");
    if (toast.getClientRects().length && (toast.getBoundingClientRect().bottom > rect.top ||
        parseFloat(getComputedStyle(toast).bottom) < insets.bottom + (innerWidth <= 640 ? 136 : 84)))
      issues.push("toast too low");
    if (document.documentElement.scrollHeight > innerHeight || scrollY !== 0)
      issues.push("page scroll moves navigation");
    if (rect.height < 44 || rect.top < 0 || rect.bottom > innerHeight ||
        deck.getBoundingClientRect().bottom > rect.top + 1) issues.push("navigation obscures content");
    const tabs = ["connections", "local-ai", "constellation", "screen", "files", "terminal", "services", "search"];
    const expected = insets.localAI ? tabs : tabs.filter(tab => tab !== "local-ai");
    const buttons = [...nav.querySelectorAll("button:not([hidden])")];
    const actual = buttons.map(b => b.id === "mob-bottom-search-btn" ? "search" : b.dataset.tab);
    if (JSON.stringify(actual) !== JSON.stringify(expected)) issues.push("navigation inventory " + actual);
    for (const button of buttons) {
      if (!button.checkVisibility({ opacityProperty: true, visibilityProperty: true }))
        issues.push(button.id + " invisible");
      const b = button.getBoundingClientRect();
      if (b.top < rect.top || b.bottom > rect.bottom || b.left < 0 || b.right > innerWidth)
        issues.push("navigation item out of bounds");
    }
    if (!modal) {
      const top = deck.scrollTop;
      deck.scrollTop = deck.scrollHeight;
      if (panel.getBoundingClientRect().bottom > deck.getBoundingClientRect().bottom + 1)
        issues.push("cannot reach panel end");
      deck.scrollTop = top;
    }
    if (document.documentElement.scrollWidth > innerWidth || deck.scrollWidth > deck.clientWidth)
      issues.push("horizontal scroll");

    // Checkbox labels are the hit area. The transparent transfer picker has
    // its own visible button. Pinned clips intentionally scroll as a shelf.
    const targets = 'button, a[href], input:not([type=checkbox]), textarea, select, label:has(input), ' +
      '[role=button], .const-node, .trackpad-surface';
    for (const el of (modal || document).querySelectorAll("*")) {
      const box = el.getBoundingClientRect();
      if (!box.width || !box.height || el.matches(".sr-only, .tx-file-input") ||
          getComputedStyle(el).visibility === "hidden") continue;
      const name = el.id || el.getAttribute("class") || el.tagName;
      if (el.matches(targets)) {
        if (box.width < 44 || box.height < 44) issues.push(name + " below 44px");
        if (!el.closest(".clip-shelf") && (box.left < -1 || box.right > innerWidth + 1))
          issues.push(name + " outside viewport");
      }
      if (!(el instanceof HTMLElement) || !el.clientWidth || el.matches("textarea, input, .clip-shelf")) continue;
      if (el.scrollWidth > el.clientWidth + 1) issues.push(name + " horizontal overflow");
      if (el.scrollHeight > el.clientHeight + 1 &&
          (el.matches(targets) || ["hidden", "clip"].includes(getComputedStyle(el).overflowY)))
        issues.push(name + " clipped vertically");
    }
    return [...new Set(issues)];
  }, { ...insets, localAI });
  const root = await page.locator("dialog[open]").count() ? "dialog[open]" : ".tab-panel.active";
  failures.push(...await page.evaluate(reachability, {
    selector: root + " :is(button, a[href], select, textarea, input:not([type=checkbox], .tx-file-input), " +
      "label:has(input), .const-hit, .trackpad-surface)", scroll: true,
  }));
  assert.deepEqual(failures, [], page.viewportSize().width + "px " + state + ": " + failures.join(", "));
}

const responseFor = (page, path) => page.waitForResponse(res => new URL(res.url()).pathname === path);

async function verify(page, width, origin) {
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("response", res => {
    if (res.status() >= 400 && res.headers()["x-fixture-failure"] !== "expected") errors.push(res.status() + " " + new URL(res.url()).pathname);
  });
  await page.addInitScript(() => {
    let value = "";
    Object.defineProperty(navigator, "clipboard", {
      configurable: true, value: { writeText: async text => { value = text; }, readText: async () => value },
    });
  });
  const tap = selector => page.locator(selector).tap();
  const tab = async (name, ready, localAI = true) => {
    await tap('.mob-nav-btn[data-tab="' + name + '"]');
    await page.waitForSelector('#panel-' + name + '.active ' + ready);
    assert.equal(await page.locator(".mob-nav-btn.active").getAttribute("data-tab"), name);
    await checkLayout(page, name, localAI);
  };
  const sockets = [];
  const wakes = [];
  page.on("websocket", socket => sockets.push(socket));
  page.on("request", request => {
    if (new URL(request.url()).pathname === "/api/fleet/wol") wakes.push(request.postDataJSON());
  });
  const fleet = page.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet");
  await page.goto(origin);
  const fleetData = await (await fleet).json();
  assert.equal(fleetData.mode, "live");
  await page.waitForSelector("#mode-label:text-is('Live')");
  assert.ok(await page.locator(".brand-logo").evaluate(img => img.naturalWidth > 0));
  await tab("connections", ".hw-card");
  for (const theme of ["slate", "dusk", "glacier"]) {
    await tap("#mob-theme-btn");
    await page.waitForSelector("body.theme-" + theme);
    await checkLayout(page, theme);
    await requireControls(page, "#job-blender", "#job-coding", "#job-local-ai", "#refresh-btn", "#mob-bottom-search-btn");
    assert.equal(await page.getAttribute('.mob-nav-btn[data-tab="local-ai"]', "aria-label"),
      "Local AI, Studio Inference Server");
    await tap("#other-nodes-toggle[aria-expanded=false]");
    await checkLayout(page, theme + " expanded");
    await page.waitForFunction(() => {
      const deck = document.querySelector(".deck-body");
      return (deck.tabIndex === 0) === (deck.scrollHeight > deck.clientHeight);
    });
    await tap("#other-nodes-toggle");
    await tap("#mob-bottom-search-btn");
    await checkSheet(page);
    await checkLayout(page, theme + " search");
    await page.emulateMedia({ contrast: "more" });
    await checkContrast(page, ["#cmd-sheet"]);
    await tap("#cmd-close-btn");
    await page.emulateMedia({ contrast: "no-preference" });
    await tab("local-ai", "#run-speedtest-btn");
    await tab("constellation", ".const-node");
    await checkMap(page);
    await tab("terminal", '#term-ws-badge:text-is("Connected")');
    await checkPrompt(page, "SANDBOX");
    if (theme !== "glacier") await checkTerminalContrast(page);
    await tab("files", '[data-path="notes.txt"]');
    await page.emulateMedia({ contrast: "more" });
    await checkContrast(page, ["#clipboard-input", "#clipboard-ttl", "#clipboard-pull-btn"]);
    await page.emulateMedia({ contrast: "no-preference" });
    await tab("services", "[data-svc=nodehq]");
    await tab("screen", "#screen-snapshot-img");
    await requireControls(page, ...screenControls);
    if (theme === "slate") await tap("#screen-auto-btn");
    await tab("connections", ".hw-card");
  }
  await Promise.all([page.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet"), tap("#refresh-btn")]);
  for (const [view, card] of [["live", ".hw-live"], ["compact", ".hw-row"], ["library", ".hw-card-bottom"]]) {
    await tap('.view-switch-btn[data-view="' + view + '"]');
    await page.waitForSelector('#fleet-grid[data-view="' + view + '"] ' + card);
    await tap("#other-nodes-toggle[aria-expanded=false]");
    await page.waitForSelector(".other-grid " + card);
    assert.deepEqual(fleetData.devices.map(d => d.id).sort(), Object.keys(captions).sort());
    assert.deepEqual((await page.locator("[data-device-id]").evaluateAll(cards => cards.map(c => c.dataset.deviceId))).sort(),
      Object.keys(captions).sort());
    for (const {id, name} of fleetData.devices) {
      const selector = '[data-device-id="' + id + '"] ';
      const actions = [".hw-star[data-star=" + id + "]", ".hw-qr", "[data-menu-device=" + id + "]"];
      if (view !== "library") actions.push(id === "studio" ? '[data-jump="terminal"]' : '[data-jump="files"]');
      if (id === "pc" && (view !== "library" || width > 640)) actions.push('[data-wol="pc"]');
      await requireControls(page, ...actions.map(action => selector + action));
      assert.equal(await page.locator(selector + "button:visible").count(), actions.length);
      if (view === "library") {
        await tap(selector + "[data-menu-device]");
        await checkSheet(page);
        const expected = [
          ...(id === "pc" ? ["Wake Alienware PC (Wake-on-LAN)"] : []), "View on Tailnet Constellation",
          ...(id === "studio" ? ["Live Local AI", "Host Terminal", "Screen & Trackpad", "Services"] : ["Host Files & Clipboard"]),
          "Copy Address", "Star " + name,
        ];
        assert.deepEqual(await page.locator(".cmd-item-title").allTextContents(), expected);
        await requireControls(page, ...expected.map((_, i) => '[data-cmd-idx="' + i + '"]'));
        await checkLayout(page, id + " menu");
        await tap("#cmd-close-btn");
      }
    }
    if (view === "library") {
      const columns = await page.locator("#fleet-grid").evaluate(el => getComputedStyle(el).gridTemplateColumns.split(" ").length);
      assert.equal(columns, width === 320 ? 1 : 2);
      assert.ok(await page.locator(".hw-card-top").evaluateAll(rows => rows.every(row => {
        const dots = row.querySelector(".hw-dots-btn").getBoundingClientRect();
        const status = row.querySelector(".hw-status-pill").getBoundingClientRect();
        return status.top >= dots.top && status.bottom <= dots.bottom;
      })), "device options wrapped");
    } else {
      await requireControls(page, '[data-wol="pc"]', '[data-device-id="studio"] [data-jump="terminal"]',
        '[data-device-id="pc"] [data-jump="files"]');
      if (view === "live") {
        const wake = responseFor(page, "/api/fleet/wol");
        await tap('[data-wol="pc"]');
        assert.equal((await wake).status(), 200);
        await page.waitForSelector('#deck-toast:text-is("Magic packet dispatched to pc")');
      }
    }
    await checkLayout(page, view);
    await tap("#other-nodes-toggle");
  }
  const host = '[data-device-id="studio"] ';
  await checkKeyboard(page, '[data-menu-device="pc"]');
  assert.deepEqual(wakes, [{ device_id: "pc" }]);
  await checkKeyboard(page, "#mob-bottom-search-btn");
  await tap(host + ".hw-star");
  await page.waitForSelector(host + '.hw-star[aria-pressed=true]');
  await tap(host + ".hw-qr");
  await page.waitForSelector("dialog:modal .qr-tile svg");
  await checkLayout(page, "QR");
  await tap(".qr-copy");
  await page.waitForSelector('.qr-copy:text-is("Copied")');
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  assert.equal(copied, origin + "/#device=mac-studio");
  assert.equal(await page.textContent(".qr-url"), copied);
  await tap(".qr-sheet button[type=submit]");
  await page.goto(copied);
  await page.waitForSelector('[data-device-id="studio"].device-deeplink:focus');
  await page.goBack();
  assert.equal(page.url(), origin + "/");
  await tap(host + ".hw-dots-btn");
  await page.waitForSelector("#cmd-device-head");
  await checkSheet(page);
  await checkLayout(page, "device menu");
  await tap('.cmd-item:has-text("Copy Address")');
  await page.waitForSelector('#deck-toast:text-is("Copied Mac Studio address: studio.invalid")');
  assert.equal(await page.evaluate(() => navigator.clipboard.readText()), "studio.invalid");
  await checkLayout(page, "toast");
  await tap("#other-nodes-toggle");
  await tap('[data-menu-device="build"]');
  await checkSheet(page);
  await tap('.cmd-item:has-text("Copy Address")');
  await page.waitForSelector('#deck-toast:text-is("No address available for Shared build workstation")');
  assert.equal(await page.evaluate(() => navigator.clipboard.readText()), "studio.invalid");
  await tap('[data-menu-device="build"]');
  await tap('.cmd-item:has-text("Star Shared build workstation")');
  await page.waitForSelector('#deck-toast:text-is("Starred Shared build workstation")');
  await tap("#mob-bottom-search-btn");
  await checkSheet(page);
  await checkLayout(page, "quick actions");
  await page.fill("#cmd-filter-input", "no-such-action");
  await page.waitForSelector(".cmd-empty");
  await page.fill("#cmd-filter-input", "terminal");
  assert.deepEqual(await page.locator(".cmd-item-title").allTextContents(), ["Jump to Terminal & tmux"]);
  await requireControls(page, ".cmd-item");
  await checkLayout(page, "filtered actions");
  await page.keyboard.press("Enter");
  await page.waitForSelector("#panel-terminal.active");
  await checkPrompt(page, "SANDBOX");

  await tab("local-ai", "#run-speedtest-btn");
  await tap("#run-speedtest-btn");
  await page.waitForSelector('#speedtest-badge:text-is("Complete")');
  await checkLayout(page, "benchmark");
  await tab("connections", ".hw-card");
  await checkNodeSelection(page);
  await tab("constellation", ".const-node");
  await checkMap(page);
  await tap('[data-node-id="studio"]');
  await page.waitForSelector('#focus-node-title:text-is("Mac Studio")');
  await requireControls(page, "#wol-device-btn");
  assert.equal(await page.getAttribute("#wol-device-btn", "data-wol-id"), "pc");
  assert.deepEqual(await page.evaluate(reachability, {selector: "#wol-device-btn", scroll: true}), []);
  const failWake = async () => {
    await page.route("**/api/fleet/wol?*", route => route.abort(), {times: 1});
    await tap("#wol-device-btn");
    await page.waitForSelector('#deck-toast:has-text("Wake-on-LAN failed")');
    assert.ok(await page.isHidden("#wol-toast"));
  };
  await failWake();
  const dispatch = responseFor(page, "/api/fleet/wol");
  await tap("#wol-device-btn");
  const response = await dispatch;
  assert.ok(response.ok());
  assert.deepEqual(response.request().postDataJSON(), { device_id: "pc" });
  assert.equal((await response.json()).device_id, "pc");
  await page.waitForSelector('#wol-toast:text-is("Magic packet dispatched to pc")');
  assert.ok(await page.isHidden("#deck-toast"));
  await failWake();
  await tab("terminal", '#term-ws-badge:text-is("Connected")');
  assert.ok(await page.isHidden("#deck-toast"));
  assert.ok(await page.isHidden("#wol-toast"));
  const input = await page.locator("#term-input").boundingBox();
  const nav = await page.locator(".mobile-bottom-nav").boundingBox();
  assert.ok(input.y >= 0 && input.y + input.height <= nav.y, "Terminal prompt hidden on entry " +
    JSON.stringify({input, nav, deck: await page.locator(".deck-body").evaluate(el => el.scrollTop)}));
  await checkPrompt(page, "SANDBOX");
  await tap('[data-mod="Ctrl"]');
  assert.equal(await page.getAttribute('[data-mod="Ctrl"]', "aria-pressed"), "true");
  await tap('[data-mod="Ctrl"]');
  await tap('[data-cmd="help"]');
  await page.waitForSelector('#term-output:has-text("Sandbox commands")');

  await tab("files", '[data-path="notes.txt"]');
  await tap('[data-path="notes.txt"]');
  await page.waitForSelector("#preview-download");
  await checkLayout(page, "preview");
  const sample = { mimeType: "text/plain", buffer: Buffer.from("Notes") };
  await page.route("**/api/files/upload/init?*", mockFailure(400, "Quota exhausted"), { times: 1 });
  await page.setInputFiles("#nodehq-file-input", { ...sample, name: "retry.txt" });
  await tap("#nodehq-upload-btn");
  await page.waitForSelector('#upload-feedback:text-is("Quota exhausted")');
  await checkLayout(page, "upload rejected");
  await page.setInputFiles("#nodehq-file-input", { ...sample, name: "upload-" + width + ".txt" });
  await tap("#nodehq-upload-btn");
  await page.waitForSelector('#upload-status-badge:text-is("Verified SHA-256")');
  // Hold the first PUT until Pause aborts it, then resume against the real spool.
  const chunk = "**/api/transfers/*/chunks/*";
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route(chunk, async route => { await held; await route.abort(); }, { times: 1 });
  const uploading = page.waitForRequest(chunk);
  const picker = page.waitForEvent("filechooser");
  await tap("#transfer-pick-btn");
  await (await picker).setFiles({ ...sample, name: "workstation-reference-notes-" + width + ".txt" });
  await uploading;
  await requireControls(page, '.tx-btn:text-is("Pause")', '.tx-btn:text-is("Cancel")');
  await checkLayout(page, "uploading");
  await tap('.tx-btn:text-is("Pause")');
  release();
  await page.waitForSelector(".tx-state[data-state=paused]");
  await requireControls(page, '.tx-btn:text-is("Resume")', '.tx-btn:text-is("Cancel")');
  await checkLayout(page, "paused");
  await tap('.tx-btn:text-is("Resume")');
  await page.waitForSelector(".tx-state[data-state=done]");
  await checkLayout(page, "transfer");
  await page.route(chunk, mockFailure(400, "Chunk rejected"), { times: 1 });
  await page.setInputFiles("#transfer-file-input", { ...sample, name: "reject-" + width + ".txt" });
  await page.waitForSelector('.tx-row[data-state=failed]:has-text("Chunk rejected")');
  await page.route("**/api/transfers/*", mockFailure(503, "Unavailable"), { times: 1 });
  const cancel = async () => {
    const response = page.waitForResponse(res => res.request().method() === "DELETE" &&
      new URL(res.url()).pathname.startsWith("/api/transfers/"));
    await tap('.tx-row[data-state=failed] .tx-cancel');
    return response;
  };
  const failed = await cancel();
  assert.equal(failed.status(), 503);
  await page.waitForSelector('.tx-row:has-text("Try Cancel again")');
  await checkLayout(page, "cancel retry");
  const retried = await cancel();
  assert.equal(retried.url(), failed.url());
  assert.ok(retried.ok());
  await page.locator(".tx-row[data-state=failed]").waitFor({ state: "detached" });

  await page.fill("#clipboard-input", "Sample " + width);
  await tap("#clipboard-push-btn");
  await tap(".clip-latest .clip-pin");
  await tap(".clip-latest .clip-edit");
  await checkLayout(page, "edit clip");
  await page.fill("#clipboard-editor textarea", "Updated");
  await tap("#clip-save");
  await page.waitForSelector('.clip-latest .clip-preview:text-is("Updated")');
  await page.waitForSelector("#clipboard-editor", { state: "hidden" });
  await checkLayout(page, "pinned clips");
  await tap(".clip-latest .clip-delete");
  await page.waitForSelector(".clip-empty");
  await verifyLiveFiles(page);

  await tab("services", "[data-svc=nodehq]");
  const health = responseFor(page, "/api/services/nodehq/action");
  await tap("[data-svc=nodehq][data-act=health]");
  const service = await health;
  assert.equal(service.status(), 200);
  assert.deepEqual(service.request().postDataJSON(), {action: "health"});
  assert.deepEqual(await service.json(), {ok: true, service_id: "nodehq", action: "health",
    status: "running", message: "running", mode: "live"});
  await page.waitForSelector('#service-toast:text-is("running")');
  const snapshot = "/api/screen/snapshot";
  const img = page.locator("#screen-snapshot-img");
  const waitForFrame = async previous => {
    await page.waitForFunction(previous => {
      const image = document.querySelector("#screen-snapshot-img");
      return image.src !== previous && image.complete && image.naturalWidth > 0;
    }, previous);
    await img.evaluate(el => el.decode());
    return img.getAttribute("src");
  };
  const oldFrame = await img.getAttribute("src");
  const initialFrame = responseFor(page, snapshot);
  await tab("screen", "#screen-snapshot-img");
  assert.equal((await initialFrame).status(), 200);
  const initial = await waitForFrame(oldFrame);
  await requireControls(page, ...screenControls);
  const pointer = async (selector, type) => {
    const applied = responseFor(page, "/api/screen/input");
    await tap(selector);
    const reply = await applied;
    assert.deepEqual(reply.request().postDataJSON(), {type});
    assert.equal(reply.status(), 200);
    assert.equal((await reply.json()).applied, true);
  };
  const frame = responseFor(page, snapshot);
  await pointer("#tp-left-btn", "click");
  assert.equal((await frame).status(), 200);
  await page.waitForSelector('#trackpad-feedback:has-text("click")');
  const last = await waitForFrame(initial);
  let requests = 0;
  page.on("request", req => { if (new URL(req.url()).pathname === snapshot) requests++; });
  await page.route("**/api/screen/snapshot?*", mockFailure(429, "Capture busy"), { times: 1 });
  const busy = responseFor(page, snapshot);
  await page.evaluate(() => {
    for (let i = 0; i < 6; i++) document.querySelector("#mob-screen-refresh-btn").click();
  });
  assert.equal((await busy).status(), 429);
  await page.evaluate(() => new Promise(done => requestAnimationFrame(done)));
  assert.equal(await img.getAttribute("src"), last);
  assert.ok(await img.isVisible() && await page.isHidden("#screen-unavailable"));
  const recovered = responseFor(page, snapshot);
  await pointer("#tp-right-btn", "right_click");
  assert.equal((await recovered).status(), 200);
  const restored = await waitForFrame(last);
  assert.equal(requests, 2);
  await checkCaptureRecovery(page, img, waitForFrame, restored);
  await tap("#mob-screen-keyboard-btn");
  await page.waitForSelector("#panel-terminal.active");
  await tab("connections", ".hw-card");
  await verifyRecovery(page, sockets, tab, origin);
  assert.deepEqual(wakes, Array.from({length: 4}, () => ({ device_id: "pc" })));
  assert.deepEqual(errors, []);
}

async function checkCaptureRecovery(page, img, waitForFrame, restored) {
  const path = "/api/screen/snapshot";
  const pattern = "**" + path + "?*";
  const refresh = () => page.tap("#mob-screen-refresh-btn");
  const sequence = [];
  page.on("request", request => {
    if (new URL(request.url()).pathname === path) sequence.push(request.url());
  });
  // Hold the actual first capture open. Independent touch events must produce
  // exactly one subsequent request, even across multiple event-loop turns.
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route(pattern, async route => { await held; await route.continue(); }, {times: 1});
  const started = page.waitForRequest(pattern);
  const first = responseFor(page, path);
  await refresh();
  await started;
  try {
    for (let i = 0; i < 4; i++) await refresh();
    assert.equal(sequence.length, 1);
    assert.equal(await img.getAttribute("src"), restored);
  } finally { release(); }
  const one = await first;
  assert.equal(one.status(), 200);
  const followup = responseFor(page, path);
  const interim = await waitForFrame(restored);
  const two = await followup;
  assert.equal(two.status(), 200);
  const current = await waitForFrame(interim);
  assert.deepEqual(sequence, [one.url(), two.url()]);

  const unavailable = route => route.fulfill({json: {available: false, message: "Live Screen Sharing not connected yet"}});
  const status = async (handler, expected, title) => {
    await page.route(pattern, handler, {times: 1});
    const pending = responseFor(page, path);
    await refresh();
    assert.equal((await pending).status(), expected);
    await page.waitForSelector('#screen-unavailable strong:text-is("' + title + '")');
    assert.ok(await img.isHidden());
    for (const attr of ["src", "data-blob-url"]) assert.equal(await img.getAttribute(attr), null);
  };
  await status(unavailable, 200, "Live Screen Sharing not connected yet");
  assert.ok(await page.evaluate(async url => {
    try { await fetch(url); return false; } catch { return true; }
  }, current), "discarded frame URL still works");
  await status(mockFailure(429, "Capture busy"), 429, "Screen capture busy");
  await status(unavailable, 200, "Live Screen Sharing not connected yet");
  assert.doesNotMatch(await page.textContent("#screen-unavailable"), /busy|in a moment/i);
  await status(route => route.fulfill({contentType: "image/png", body: "invalid"}), 200, "Screen capture failed");
  const final = responseFor(page, path);
  await refresh();
  assert.equal((await final).status(), 200);
  const decoded = await waitForFrame(current);
  assert.equal(await img.getAttribute("data-blob-url"), decoded);
  assert.ok(await img.isVisible() && await page.isHidden("#screen-unavailable"));
}

async function checkNodeSelection(page) {
  await page.click('[data-menu-device="pc"]');
  await page.click('.cmd-item:has-text("View on Tailnet Constellation")');
  await page.waitForSelector('#focus-node-title:text-is("Alienware PC")');
  const tablet = page.getByRole("button", { name: "iPad Online", exact: true });
  await tablet.click();
  await page.waitForSelector('#focus-node-title:text-is("iPad")');
  await tablet.focus();
  // Wait through both former deferred selections and the next server redraw.
  await page.waitForFunction(start => performance.now() >= start + 1250, await page.evaluate(() => performance.now()));
  const previous = await tablet.elementHandle();
  await page.waitForFunction(node => !node.isConnected, previous);
  assert.equal(await page.textContent("#focus-node-title"), "iPad");
  assert.equal(await tablet.getAttribute("aria-pressed"), "true");
  assert.ok(await tablet.evaluate(el => el === document.activeElement));
  await page.keyboard.press("Shift+Tab");
  const focused = page.getByRole("button", {name: "Alienware PC Online", exact: true});
  assert.ok(await focused.evaluate(el => el.matches(":focus-visible") && getComputedStyle(el).outlineStyle !== "none"));
  await page.keyboard.press("Enter");
  assert.equal(await page.textContent("#focus-node-title"), "Alienware PC");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Space");
  assert.equal(await page.textContent("#focus-node-title"), "iPad");
}

async function verifyRecovery(page, sockets, tab, origin) {
  await tab("terminal", '#term-ws-badge:text-is("Connected")');
  const live = sockets.at(-1);
  assert.equal(new URL(live.url()).searchParams.get("demo"), "0");
  const replacement = page.waitForEvent("websocket", ws => new URL(ws.url()).searchParams.get("demo") === "1");
  await Promise.all([live.waitForEvent("close"), page.tap("#demo-toggle")]);
  const demo = await replacement;
  assert.notEqual(demo, live);
  await page.waitForSelector('#mode-label:text-is("Demo")');
  await page.waitForSelector('#term-ws-badge:text-is("Connected")');
  const restored = page.waitForEvent("websocket", ws => new URL(ws.url()).searchParams.get("demo") === "0");
  await Promise.all([demo.waitForEvent("close"), page.tap("#demo-toggle")]);
  assert.notEqual(await restored, demo);
  await page.waitForSelector('#mode-label:text-is("Live")');
  await page.waitForSelector('#term-ws-badge:text-is("Connected")');

  await page.route("**/api/meta", mockFailure(401, "Missing identity"), { times: 1 });
  await page.goto(origin);
  await page.waitForSelector('#connection-message:has-text("Missing identity")');
  assert.equal(await page.textContent("#mode-label"), "Disconnected");
  assert.ok(await page.isHidden("#panel-connections"));
  await requireControls(page, "#connection-retry");
  await page.route("**/api/fleet?*", mockFailure(503, "No authentication credentials configured"), { times: 1 });
  await page.tap("#connection-retry");
  await page.waitForSelector('#connection-message:has-text("Run nodehq init")');
  assert.equal(await page.textContent("#mode-label"), "Disconnected");
  await page.tap("#refresh-btn");
  await page.waitForSelector(".hw-card");
  assert.ok(await page.isHidden("#connection-error"));
  assert.equal(await page.textContent("#mode-label"), "Live");

  // Both reported names must fit with a hub and exactly two peers.
  for (const label of ["Shared build workstation", "Shared development workstation"]) {
    await page.route("**/api/fleet/topology?*", async route => {
      const response = await route.fetch();
      const data = await response.json();
      data.nodes = data.nodes.filter(n => n.id !== "tablet");
      data.links = data.links.filter(l => l.to !== "tablet");
      data.nodes.find(n => n.id === "build").label = label;
      await route.fulfill({ response, json: data });
    });
    const topology = responseFor(page, "/api/fleet/topology");
    await tab("constellation", '.const-node-title:text-is("' + label + '")');
    await topology;
    await page.waitForFunction(() => document.querySelectorAll(".const-node").length === 3);
    assert.equal(await page.locator(".const-node").count(), 3);
    await checkMap(page, { studio: captions.studio, pc: captions.pc, build: [label, "Offline"] });
    await page.tap('[data-node-id="build"] .const-hit');
    await page.waitForSelector('#focus-node-title:text-is("' + label + '")');
    await tab("connections", ".hw-card");
    await page.unroute("**/api/fleet/topology?*");
  }

  await checkDenseMaps(page, tab);

  // Stop polling in the configured document before counting requests from
  // the unconfigured one, including requests made during its initial load.
  await page.goto("about:blank");
  await page.route("**/api/meta", route => route.fulfill({ json: {
    demo_mode: false, terminal_mode: "tmux", local_ai_configured: false, screen_control_enabled: false,
  } }));
  await page.route("**/api/screen/info?*", route => route.fulfill({ json: { snapshot_enabled: false } }));
  const forbidden = [];
  page.on("request", request => {
    const path = new URL(request.url()).pathname;
    if (["/api/local-ai", "/api/screen/snapshot", "/api/screen/input"].includes(path)) forbidden.push(path);
  });
  const session = "project-integration-development";
  const host = "studio-sample-workstation-02.office.example.invalid";
  let attach;
  await page.routeWebSocket("**/ws/terminal?*", ws => {
    attach = (host, session) => {
      ws.send(JSON.stringify({ type: "attached", session, mode: "tmux", host,
        cwd: "/example".repeat(24), lines: ["Attached"] }));
      ws.send(JSON.stringify({ type: "snapshot", session, lines: ["Attached", "New output"] }));
    };
    attach("sample", "example");
  });
  const keys = [];
  await page.route("**/api/terminal/key?*", route => {
    keys.push(route.request().postDataJSON());
    return route.fulfill({ json: { ok: true } });
  });
  await page.clock.install();
  await page.goto(origin);
  await page.waitForSelector(".hw-card");
  for (const selector of ['[data-tab="local-ai"]', "#job-local-ai", '[data-cmd="llama-status"]']) {
    assert.ok(await page.locator(selector).evaluateAll(nodes => nodes.length && nodes.every(el => el.hidden)));
  }
  await page.clock.runFor(3100);
  await page.tap("#mob-bottom-search-btn");
  assert.equal(await page.locator('.cmd-item:has-text("Local AI")').count(), 0);
  await page.tap("#cmd-close-btn");
  await tab("screen", "#screen-unavailable", false);
  await page.clock.runFor(3100);
  assert.match(await page.textContent("#screen-unavailable"), /disabled/);
  assert.equal(await page.getAttribute("#trackpad-surface", "aria-disabled"), "true");
  for (const id of screenControls.filter(id => !["#trackpad-surface", "#mob-screen-keyboard-btn"].includes(id))) {
    assert.ok(await page.isDisabled(id), id);
  }
  assert.deepEqual(forbidden, []);
  await tab("terminal", '#term-output:has-text("New output")', false);
  assert.equal(await page.textContent("#term-active-label"), "sample · example");
  await checkPrompt(page, "TMUX");
  attach(host, session);
  await page.waitForSelector('#term-active-label:text-is("' + host + ' · ' + session + '")');
  await page.waitForSelector('#term-output:has-text("New output")');
  assert.equal(await page.textContent("#term-active-label"), host + " · " + session);
  await checkPrompt(page, "TMUX");
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Emulation.setSafeAreaInsetsOverride", { insets: { top: 59, bottom: 34 } });
  assert.ok(await page.locator(".brand-logo").evaluate(el => el.getBoundingClientRect().top >= 59));
  assert.ok(await page.locator(".mobile-bottom-nav").evaluate(el => el.getBoundingClientRect().bottom <= innerHeight - 42));
  await checkPrompt(page, "TMUX");
  await cdp.send("Emulation.setSafeAreaInsetsOverride", { insets });
  const expected = ["C-c", "C-l", "Escape", "Tab", "Up", "Down"];
  assert.equal(await page.locator(".mod-btn:visible").count(), 6);
  await page.fill("#term-input", "draft");
  for (const key of expected) {
    const selector = '[data-tmux-key="' + key + '"]';
    await requireControls(page, selector);
    const reply = responseFor(page, "/api/terminal/key");
    await page.tap(selector);
    assert.equal((await reply).status(), 200);
    await page.waitForSelector('#term-output:has-text("Sent ' + key + '")');
  }
  assert.deepEqual(keys, expected.map(key => ({ session, key })));
  assert.equal(await page.inputValue("#term-input"), "draft");
  await checkPrompt(page, "TMUX");
}

async function checkDenseMaps(page, tab) {
  const names = ["Office machine", "Guest workstation", "Kitchen computer", "Shared development workstation",
    "Design laptop", "Work tablet", "Study computer", "Living room desktop", "Media server", "Guest phone"];
  for (const count of [8, 10]) {
    const expected = {studio: captions.studio};
    const nodes = [{id: "studio", label: "Mac Studio", sub: captions.studio[1], is_hub: true, status: "online"}];
    const links = {};
    for (const [i, label] of names.slice(0, count).entries()) {
      const id = "peer" + i;
      expected[id] = [label, "Online"];
      nodes.push({id, label, sub: "Online", status: "online"});
      links[id] = {from: "studio", to: id, transport: i % 2 ? "DIRECT" : "DERP", latency_ms: 12 + i};
    }
    const pattern = "**/api/fleet/topology?*";
    await page.route(pattern, route => route.fulfill({ json: {nodes, links: Object.values(links)} }));
    await tab("constellation", '[data-node-id="peer' + (count - 1) + '"]');
    for (const theme of ["slate", "dusk", "glacier"]) {
      await page.tap("#mob-theme-btn");
      await page.waitForSelector("body.theme-" + theme);
      await checkMap(page, expected, links);
    }
    await tab("connections", ".hw-card");
    await page.unroute(pattern);
  }
}

async function checkChartBaseline(page, theme) {
  await page.waitForSelector("#local-ai-chart:has(*)");
  // Polls replace all SVG children. Resolve and measure the same line in one browser task.
  const baseline = await page.evaluate(() => {
    const lines = document.querySelectorAll("#local-ai-chart line[stroke-dasharray]");
    if (lines.length !== 1) throw new Error("Expected one chart baseline, found " + lines.length);
    const line = lines[0];
    // A horizontal SVG line has zero height in Chromium.
    const rendered = line.isConnected && line.getClientRects().length > 0 &&
      line.getBoundingClientRect().width > 0 &&
      line.checkVisibility({ opacityProperty: true, visibilityProperty: true });
    const style = getComputedStyle(line);
    return {
      rendered, length: rendered ? line.getTotalLength() : 0,
      stroke: line.getAttribute("stroke"), color: style.stroke,
      strokeWidth: parseFloat(style.strokeWidth), strokeOpacity: Number(style.strokeOpacity),
    };
  });
  assert.ok(baseline.rendered && baseline.length > 0, theme + " baseline hidden or empty");
  assert.ok(baseline.strokeWidth > 0 && baseline.strokeOpacity > 0, theme + " baseline stroke invisible");
  assert.equal(baseline.stroke, theme === "glacier" ? "#0369A1" : "#8bd1ff");
  assert.equal(baseline.color, theme === "glacier" ? "rgb(3, 105, 161)" : "rgb(139, 209, 255)");
}

async function verifyDesktop(page, origin) {
  page.setDefaultTimeout(8000);
  await page.goto(origin);
  await page.waitForSelector(".hw-card");
  await page.focus("#demo-toggle");
  await page.keyboard.press("Tab");
  assert.ok(await page.locator(".rail-btn:focus").count());
  assert.equal(await page.evaluate(() => scrollY), 0);
  await checkKeyboard(page, "#cmd-open-btn");
  await checkKeyboard(page, '[data-menu-device="pc"]');
  await checkNodeSelection(page);
  await page.click("#tab-btn-terminal");
  await page.waitForSelector('#term-ws-badge:text-is("Connected")');
  assert.equal(await page.textContent("#term-cwd"), "/example".repeat(24));
  assert.ok(await page.locator(".term-main").evaluate(card =>
    card.scrollWidth <= card.clientWidth && card.querySelector(".term-bar").scrollWidth <= card.clientWidth &&
    card.querySelector("#term-cwd").scrollWidth <= card.querySelector("#term-cwd").clientWidth));
  await page.click("#tab-btn-connections");
  for (const theme of ["slate", "dusk", "glacier"]) {
    await page.click("#theme-cycle-btn");
    await page.waitForSelector("body.theme-" + theme);
    await page.click("#cmd-open-btn");
    await checkContrast(page, ["#cmd-sheet"]);
    await page.keyboard.press("Escape");
    await page.waitForSelector("#cmd-open-btn:focus");
    await page.click("#tab-btn-files");
    await checkContrast(page, ["#clipboard-input", "#clipboard-ttl", "#clipboard-pull-btn"]);
    await page.click("#tab-btn-local-ai");
    await checkChartBaseline(page, theme);
    await page.click("#tab-btn-connections");
  }
}

async function runViewport(browser, port, width, height) {
  assert.ok(Number.isInteger(port) && port > 0 && port < 65536, "Expected the fixture port");
  assert.ok(Number.isInteger(width) && Number.isInteger(height), "Expected fixture viewport dimensions");
  const origin = "http://localhost:" + port;
  const extraHTTPHeaders = { "Tailscale-User-Login": "tester" };
  // Run the desktop regression checks once alongside the primary phone.
  if (width === 390) {
    const desktop = await browser.newPage({
      viewport: { width: 1440, height: 900 }, contrast: "more", extraHTTPHeaders,
    });
    await verifyDesktop(desktop, origin);
    await desktop.close();
  }
  const page = await browser.newPage({
    permissions: ["clipboard-read", "clipboard-write"],
    viewport: { width, height }, hasTouch: true, isMobile: true, reducedMotion: "reduce", extraHTTPHeaders,
  });
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Emulation.setSafeAreaInsetsOverride", { insets });
  await verify(page, width, origin);
  await page.close();
}

const browser = await chromium.launch(launchOptions);
try {
  if (process.argv[2] === "--batch") {
    const commands = createInterface({ input: process.stdin });
    for await (const line of commands) {
      const [port, width, height] = line.split(" ").map(Number);
      await runViewport(browser, port, width, height);
      console.log("passed " + line);
    }
  } else {
    await runViewport(browser, ...process.argv.slice(2).map(Number));
    console.log("Live navigation, touch controls and layout passed");
  }
} finally {
  await browser.close();
}
