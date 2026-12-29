// Run via pytest so all live API and WebSocket traffic stays on the fixture server.
import assert from "node:assert/strict";
import { chromium, launchOptions } from "./browser.mjs";

const port = Number(process.argv[2]);
assert.ok(Number.isInteger(port) && port > 0 && port < 65536, "Expected the fixture port");
const origin = "http://localhost:" + port;
const insets = { top: 24, bottom: 20 };
const screenControls = ["#screen-refresh-btn", "#screen-auto-btn", "#trackpad-surface",
  "#tp-left-btn", "#tp-right-btn", "#tp-scroll-up", "#tp-scroll-down",
  "#mob-screen-refresh-btn", "#mob-screen-keyboard-btn"];

async function requireControls(page, ...selectors) {
  await Promise.all(selectors.map(async selector => {
    const control = page.locator(selector);
    assert.equal(await control.count(), 1, selector);
    assert.ok(await control.isVisible(), selector + " is hidden");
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
  assert.ok(await page.locator("#term-output").evaluate(el => el.clientHeight >= parseFloat(getComputedStyle(el).lineHeight)));
  assert.deepEqual(await page.evaluate(reachability, {
    selector: "#term-input, #term-input-form button", scroll: false,
  }), [], mode + " prompt must be visible on entry");
}

async function checkMap(page) {
  const problems = await page.locator("#constellation-svg").evaluate(svg => {
    const bounds = svg.getBoundingClientRect();
    const issues = [];
    const labels = [...svg.querySelectorAll("text")];
    const nodes = svg.querySelectorAll(".const-node");
    if (!nodes.length || labels.length < nodes.length * 2) issues.push("missing captions");
    for (const node of nodes) {
      const hit = node.querySelector(".const-hit").getBoundingClientRect();
      if (hit.width < 44 || hit.height < 44) issues.push("small map target");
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
  });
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
  await page.focus(trigger);
  await page.keyboard.press("Enter");
  await checkSheet(page);
  if (trigger === '[data-menu-device="pc"]') {
    assert.equal(await page.textContent(".cmd-item.selected .cmd-item-title"), "Wake Alienware PC (Wake-on-LAN)");
  }
  await input.focus();
  await page.keyboard.press("Shift+Tab");
  assert.ok(await page.locator(".cmd-item:last-child:focus").count());
  await page.keyboard.press("Tab");
  assert.ok(await input.evaluate(el => el === document.activeElement));
  for (const key of ["ArrowUp", "ArrowDown"]) {
    await page.keyboard.press(key);
    const selected = page.locator(".cmd-item.selected");
    const expected = page.locator(key === "ArrowUp" ? ".cmd-item:last-child" : ".cmd-item:first-child");
    assert.equal(await selected.textContent(), await expected.textContent());
    assert.ok((await page.textContent("#cmd-selection")).includes(await selected.locator(".cmd-item-title").innerText()));
    assert.deepEqual(await page.evaluate(reachability, { selector: ".cmd-item.selected", scroll: false }), []);
  }
  await page.keyboard.press("Tab");
  assert.ok(await page.locator("#cmd-close-btn:focus").count());
  await page.keyboard.press("Enter");
  assert.ok(await page.locator("#cmd-modal").isHidden());
  assert.ok(await page.locator("#panel-connections.active").isVisible(), "Close ran a command");
  assert.ok(await page.locator(trigger).evaluate(el => el === document.activeElement), "focus not restored");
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

async function checkLayout(page, state) {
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
    for (const button of nav.querySelectorAll("button:not([hidden])")) {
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
  }, insets);
  const root = await page.locator("dialog[open]").count() ? "dialog[open]" : ".tab-panel.active";
  failures.push(...await page.evaluate(reachability, {
    selector: root + " :is(button, a[href], select, textarea, input:not([type=checkbox], .tx-file-input), " +
      "label:has(input), .const-hit, .trackpad-surface)", scroll: true,
  }));
  assert.deepEqual(failures, [], page.viewportSize().width + "px " + state + ": " + failures.join(", "));
}

const mockFailure = (status, detail) => route => route.fulfill({
  status, json: { detail }, headers: { "X-Fixture-Failure": "expected" },
});
const responseFor = (page, path) => page.waitForResponse(res => new URL(res.url()).pathname === path);

async function verify(page, width) {
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("response", res => {
    if (res.status() >= 400 && res.headers()["x-fixture-failure"] !== "expected") errors.push(res.status() + " " + new URL(res.url()).pathname);
  });
  await page.addInitScript(() => {
    let value = "";
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: async text => { value = text; }, readText: async () => value },
    });
  });
  const tap = selector => page.locator(selector).tap();
  const tab = async (name, ready) => {
    await tap('.mob-nav-btn[data-tab="' + name + '"]');
    await page.waitForSelector('#panel-' + name + '.active ' + ready);
    assert.equal(await page.locator(".mob-nav-btn.active").getAttribute("data-tab"), name);
    await checkLayout(page, name);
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
    for (const device of fleetData.devices) {
      const selector = '[data-device-id="' + device.id + '"] ';
      await requireControls(page, selector + ".hw-star", selector + ".hw-qr", selector + "[data-menu-device]");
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
  assert.ok((await page.evaluate(() => navigator.clipboard.readText())).startsWith(origin + "/#device="));
  await tap(".qr-sheet button[type=submit]");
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
  await tab("constellation", ".const-node");
  await checkMap(page);
  await tap('[data-node-id="studio"]');
  await page.waitForSelector('#focus-node-title:text-is("Mac Studio")');
  await tab("terminal", '#term-ws-badge:text-is("Connected")');
  const input = await page.locator("#term-input").boundingBox();
  const nav = await page.locator(".mobile-bottom-nav").boundingBox();
  assert.ok(input.y >= 0 && input.y + input.height <= nav.y, "Terminal prompt hidden on entry");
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

  await tab("services", "[data-svc=nodehq]");
  await tap("[data-svc=nodehq]");
  await page.waitForSelector("#service-toast");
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
  const frame = responseFor(page, snapshot);
  await tap("#tp-left-btn");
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
  await tap("#tp-right-btn");
  assert.equal((await recovered).status(), 200);
  await waitForFrame(last);
  assert.equal(requests, 2);
  await tap("#mob-screen-keyboard-btn");
  await page.waitForSelector("#panel-terminal.active");
  await tab("connections", ".hw-card");
  await verifyRecovery(page, sockets, tab);
  assert.deepEqual(wakes, [{ device_id: "pc" }]);
  assert.deepEqual(errors, []);
  console.log(width + "px live navigation, touch controls and layout passed");
}

async function verifyRecovery(page, sockets, tab) {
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
    await checkMap(page);
    await page.tap('[data-node-id="build"] .const-hit');
    await page.waitForSelector('#focus-node-title:text-is("' + label + '")');
    await tab("connections", ".hw-card");
    await page.unroute("**/api/fleet/topology?*");
  }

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
  await page.routeWebSocket("**/ws/terminal?*", ws => {
    ws.send(JSON.stringify({ type: "attached", session: "example", mode: "tmux", host: "sample",
      cwd: "/example".repeat(24), lines: ["Attached"] }));
    ws.send(JSON.stringify({ type: "snapshot", session: "example", lines: ["Attached", "New output"] }));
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
  await tab("screen", "#screen-unavailable");
  await page.clock.runFor(3100);
  assert.match(await page.textContent("#screen-unavailable"), /disabled/);
  assert.equal(await page.getAttribute("#trackpad-surface", "aria-disabled"), "true");
  for (const id of screenControls.filter(id => !["#trackpad-surface", "#mob-screen-keyboard-btn"].includes(id))) {
    assert.ok(await page.isDisabled(id), id);
  }
  assert.deepEqual(forbidden, []);
  await tab("terminal", '#term-output:has-text("New output")');
  await checkPrompt(page, "TMUX");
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
  assert.deepEqual(keys, expected.map(key => ({ session: "example", key })));
  assert.equal(await page.inputValue("#term-input"), "draft");
  await checkPrompt(page, "TMUX");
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

async function verifyDesktop(page) {
  page.setDefaultTimeout(8000);
  await page.goto(origin);
  await page.waitForSelector(".hw-card");
  await page.focus("#demo-toggle");
  await page.keyboard.press("Tab");
  assert.ok(await page.locator(".rail-btn:focus").count());
  assert.equal(await page.evaluate(() => scrollY), 0);
  await checkKeyboard(page, "#cmd-open-btn");
  await checkKeyboard(page, '[data-menu-device="pc"]');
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

const width = Number(process.argv[3]);
const height = Number(process.argv[4]);
assert.ok(Number.isInteger(width) && Number.isInteger(height), "Expected fixture viewport dimensions");
const browser = await chromium.launch(launchOptions);
try {
  const extraHTTPHeaders = { "Tailscale-User-Login": "tester" };
  // Run the desktop regression checks once alongside the primary phone.
  if (width === 390) {
    const desktop = await browser.newPage({
      viewport: { width: 1440, height: 900 }, contrast: "more", extraHTTPHeaders,
    });
    await verifyDesktop(desktop);
    await desktop.close();
  }
  const page = await browser.newPage({
    viewport: { width, height }, hasTouch: true, isMobile: true, reducedMotion: "reduce", extraHTTPHeaders,
  });
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Emulation.setSafeAreaInsetsOverride", { insets });
  await verify(page, width);
  await page.close();
} finally {
  await browser.close();
}
