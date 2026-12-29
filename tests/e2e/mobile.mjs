// Run via pytest so all live API and WebSocket traffic stays on the fixture server.
import assert from "node:assert/strict";
import { accessSync, constants } from "node:fs";
import path from "node:path";
import { chromium } from "playwright-core";

const port = Number(process.argv[2]);
assert.ok(Number.isInteger(port) && port > 0 && port < 65536, "Expected the fixture port");
const origin = "http://localhost:" + port;
const executablePath = process.env.CHROME_PATH || [
  ...process.env.PATH.split(path.delimiter).flatMap(dir =>
    ["chromium", "google-chrome", "chromium-browser"].map(name => path.join(dir, name))),
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/Applications/Chromium.app/Contents/MacOS/Chromium",
].find(file => {
  try { accessSync(file, constants.X_OK); return true; }
  catch { return false; }
});

async function checkLayout(page, state) {
  const failures = await page.evaluate(() => {
    const issues = [];
    const nav = document.querySelector(".mobile-bottom-nav");
    const deck = document.querySelector(".deck-body");
    const panel = document.querySelector(".tab-panel.active");
    const modal = document.querySelector("dialog[open], #cmd-modal:not(.hidden)");
    const rect = nav.getBoundingClientRect();
    if (innerWidth === 320 && (rect.bottom > innerHeight - 20 ||
        document.querySelector(".brand-logo").getBoundingClientRect().top < 24))
      issues.push("controls inside simulated safe areas");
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
  });
  assert.deepEqual(failures, [], page.viewportSize().width + "px " + state + ": " + failures.join(", "));
}

async function verify(page, width) {
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("response", res => {
    if (res.status() >= 400) errors.push(res.status() + " " + new URL(res.url()).pathname);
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
  }
  await Promise.all([page.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet"), tap("#refresh-btn")]);
  for (const [view, card] of [["live", ".hw-live"], ["compact", ".hw-row"], ["library", ".hw-card-bottom"]]) {
    await tap('.view-switch-btn[data-view="' + view + '"]');
    await page.waitForSelector('#fleet-grid[data-view="' + view + '"] ' + card);
    await tap("#other-nodes-toggle[aria-expanded=false]");
    await page.waitForSelector(".other-grid " + card);
    await checkLayout(page, view);
    await tap("#other-nodes-toggle");
  }
  const host = '[data-device-id="studio"] ';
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
  await checkLayout(page, "device menu");
  await tap('.cmd-item:has-text("Copy Address")');
  await page.waitForSelector("#deck-toast");
  await checkLayout(page, "toast");
  await tap("#mob-bottom-search-btn");
  await checkLayout(page, "quick actions");
  await page.fill("#cmd-filter-input", "no-such-action");
  await page.waitForSelector(".cmd-empty");
  await page.fill("#cmd-filter-input", "terminal");
  await checkLayout(page, "filtered actions");
  await tap("#cmd-close-btn");

  await tab("local-ai", "#run-speedtest-btn");
  await tap("#run-speedtest-btn");
  await page.waitForSelector('#speedtest-badge:text-is("Complete")');
  await checkLayout(page, "benchmark");
  await tab("constellation", ".const-node");
  await tap('[data-node-id="studio"]');
  await page.waitForSelector('#focus-node-title:text-is("Mac Studio")');
  await tab("terminal", '#term-ws-badge:text-is("Connected")');
  const input = await page.locator("#term-input").boundingBox();
  const nav = await page.locator(".mobile-bottom-nav").boundingBox();
  assert.ok(input.y >= 0 && input.y + input.height <= nav.y, "Terminal prompt hidden on entry");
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
  await page.setInputFiles("#nodehq-file-input", { ...sample, name: "upload-" + width + ".txt" });
  await tap("#nodehq-upload-btn");
  await page.waitForSelector('#upload-status-badge:text-is("Verified SHA-256")');
  const picker = page.waitForEvent("filechooser");
  await tap("#transfer-pick-btn");
  await (await picker).setFiles({ ...sample, name: "workstation-reference-notes-" + width + ".txt" });
  await page.waitForSelector(".tx-state[data-state=done]");
  await checkLayout(page, "transfer");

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
  await tab("screen", "#screen-snapshot-img");
  await tap("#screen-auto-btn");
  // Pointer feedback requests another snapshot. Live capture allows one per second.
  await page.waitForTimeout(1000);
  const frame = page.waitForResponse(res => new URL(res.url()).pathname === "/api/screen/snapshot");
  await tap("#tp-left-btn");
  assert.equal((await frame).status(), 200);
  await page.waitForSelector('#trackpad-feedback:has-text("click")');
  await tap("#mob-screen-keyboard-btn");
  await page.waitForSelector("#panel-terminal.active");
  await tab("connections", ".hw-card");
  assert.deepEqual(errors, []);
  console.log(width + "px live navigation, touch controls and layout passed");
}

const browser = await chromium.launch({ executablePath, args: ["--disable-dev-shm-usage"] });
try {
  for (const [width, height] of [[390, 844], [375, 667], [768, 1024], [320, 568]]) {
    const page = await browser.newPage({
      viewport: { width, height }, hasTouch: true, isMobile: true, reducedMotion: "reduce",
      extraHTTPHeaders: { "Tailscale-User-Login": "tester" },
    });
    if (width === 320) {
      const cdp = await page.context().newCDPSession(page);
      await cdp.send("Emulation.setSafeAreaInsetsOverride", { insets: { top: 24, bottom: 20 } });
    }
    await verify(page, width);
    await page.close();
  }
} finally {
  await browser.close();
}
