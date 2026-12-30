import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { createServer } from "node:net";
import { once } from "node:events";
import path from "node:path";
import { chromium, launchOptions } from "./browser.mjs";
import { screenshot as capture, assertNoHorizontalOverflow, verifyConstellationLayout, verifyHelperCards, verifyLive, verifyReadOnly, verifyFeedback, verifyLiveRecovery, verifyMobileActions, verifyMobileLandscape, verifyMobileModals } from "./regressions.mjs";

const ROOT = fileURLToPath(new URL("../..", import.meta.url));
const PROOF_DIR = path.resolve(process.env.NODEHQ_PROOF_DIR || path.join(ROOT, "proof"));

mkdirSync(PROOF_DIR, { recursive: true });

async function waitForHealth(url, timeoutMs = 15000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const r = await fetch(url);
      if (r.ok) return;
    } catch {}
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error("Server did not become healthy in time");
}

const screenshot = (page, filename) => capture(page, filename, PROOF_DIR);

async function verifyQR(page, theme) {
  const errors = [];
  const collect = message => { if (message.type() === "error") errors.push(message.text()); };
  page.on("console", collect);
  const {width, height} = page.viewportSize();
  const trigger = page.getByRole("button", {name: "Show QR code for Mac Studio"});
  const dialog = page.getByRole("dialog", {name: "Share Mac Studio"});
  const expected = "https://nodehq.apps.grok.bot/#device=workstation";
  assert.equal(await page.locator("#fleet-grid [data-device-id] .hw-qr").count(), 6);
  assert.equal(await page.locator(".other-grid .hw-qr").count(), 2);
  await trigger.click();
  await dialog.waitFor();
  assert.ok(await dialog.evaluate(el => el.matches(":modal") && el.scrollWidth <= el.clientWidth));
  assert.ok(await page.locator("#cmd-modal").isHidden());
  assert.equal(await dialog.locator(".qr-url").textContent(), expected);
  assert.ok(await dialog.getByText("Demo preview").isVisible());
  assert.ok(await dialog.locator("svg").evaluate(svg => {
    const {width, height} = svg.viewBox.baseVal;
    return width === height && width >= 29 && svg.querySelector("path").getAttribute("d").split("M").length > 200;
  }));
  await dialog.evaluate(el => Promise.all(el.getAnimations().map(a => a.finished)));
  const filename = `qr-${theme}-${width}x${height}.png`;
  await screenshot(page, filename);
  console.log(path.join(PROOF_DIR, filename));
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });
  if (theme === "glacier") {
    assert.ok(await trigger.evaluate(el => document.activeElement === el));
    await trigger.press("Enter");
    await dialog.getByRole("button", { name: "Copy link" }).click();
    await dialog.getByRole("button", { name: "Copied" }).waitFor();
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), expected);
    await dialog.getByRole("button", { name: "Close" }).click();
    await dialog.waitFor({ state: "hidden" });
    await trigger.click();
    await page.mouse.click(8, 8);
    await dialog.waitFor({ state: "hidden" });
  }
  page.off("console", collect);
  assert.deepEqual(errors, []);
}

async function withServer(mode, check) {
  const listener = createServer();
  listener.listen(0, "127.0.0.1");
  await once(listener, "listening");
  const port = listener.address().port;
  await new Promise(resolve => listener.close(resolve));

  const work = mkdtempSync(path.join(PROOF_DIR, "e2e-"));
  const shared = path.join(work, "shared");
  mkdirSync(shared);
  // Exercise the live API and storage without discovering the developer's devices.
  writeFileSync(path.join(work, "tailscale"), `#!/bin/sh
echo '{"BackendState":"Running","Self":{"HostName":"lab","OS":"linux","Online":true},"Peer":{}}'
`, {mode: 0o755});
  // The launcher must discover settings in its working directory, as after init.
  writeFileSync(path.join(work, ".env"), 'NODEHQ_PORT="' + port + '" # temporary port\n');
  const python = path.join(ROOT, ".venv/bin/python");
  const server = spawn(existsSync(python) ? python : "python3", ["-m", "nodehq"], {
    cwd: work,
    env: {
      PATH: work + path.delimiter + process.env.PATH,
      HOME: work, TMPDIR: work, PYTHONPATH: ROOT, PYTHONDONTWRITEBYTECODE: "1",
      NODEHQ_HOST: "127.0.0.1",
      TAILSCALE_ALLOWED_USERS: mode === "live" ? "operator@example.test" : "",
      FILE_BROWSER_ROOT: shared, NODEHQ_DB_PATH: ":memory:", TERMINAL_MODE: "sandbox",
      NODEHQ_DEMO: mode === "live" ? "0" : "1",
      NODEHQ_ALLOW_NO_AUTH: mode === "demo" ? "1" : "0",
      NODEHQ_HOSTED_DEMO: mode === "hosted" ? "1" : "0",
    },
    stdio: ["ignore", "ignore", "inherit"],
  });
  const stopped = new Promise(resolve => server.once("close", resolve));
  server.on("error", error => console.error(error.message));
  const url = `http://127.0.0.1:${port}`;
  try {
    await waitForHealth(url + "/api/health");
    await check(url);
  } finally {
    server.kill("SIGTERM");
    const forceStop = setTimeout(() => server.kill("SIGKILL"), 5000);
    await stopped;
    clearTimeout(forceStop);
    rmSync(work, { recursive: true, force: true });
  }
}

const browser = await chromium.launch(launchOptions);
try {
  await withServer("live", verifyLiveWithHelpers);
  await withServer("hosted", url => verifyReadOnly(browser, url));
  await withServer("demo", verifyDemo);
} finally {
  await browser.close();
}

async function verifyLiveWithHelpers(url) {
  await verifyLive(browser, url, screenshot, assertNoHorizontalOverflow);
  await verifyHelperCards(browser, url, screenshot, assertNoHorizontalOverflow);
}

async function verifyDemo(BASE_URL) {
  // 1. Desktop 1440x900 @ 2x
  const desktopCtx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2, permissions: ["clipboard-read", "clipboard-write"] });
  const page = await desktopCtx.newPage();
  const pageErrors = [];
  page.on("pageerror", (e) => pageErrors.push(String(e)));

  await page.goto(`${BASE_URL}/`, { waitUntil: "networkidle" });
  await page.waitForSelector(".hw-card");
  await page.waitForFunction(() => document.querySelectorAll(".hw-card").length === 6);
  const title = await page.title();
  assert.equal(await page.textContent("#mode-label"), "Demo");
  assert.ok(await page.locator("#mode-dot.dot-amber").count());
  assert.ok(await page.locator("#tailnet-dot.dot-amber").count());
  assert.ok(title.includes("NodeHQ"), `Expected NodeHQ title, got ${title}`);
  assert.ok((await page.textContent("#fleet-grid")).includes("Alienware PC"));
  assert.ok((await page.textContent("#fleet-grid")).includes("Mac Studio"));
  assert.ok((await page.textContent("#fleet-grid")).includes("Workstation PC"));
  assert.ok((await page.textContent("#fleet-grid")).includes("iPhone 17 Pro"));
  await assertNoHorizontalOverflow(page, "connections-1440x900");
  const logo = page.locator("header .brand-logo");
  assert.ok(await logo.isVisible());
  assert.equal(await logo.getAttribute("src"), "/static/icon-192.png");
  await logo.evaluate(img => img.decode());
  assert.equal(await logo.evaluate(img => img.naturalWidth), 192);
  await screenshot(page, "v2-connections-home-1440x900.png");
  await screenshot(page, "v21-library-1440x900.png");
  await verifyQR(page, "glacier");
  assert.equal(await page.getAttribute("#fleet-grid", "data-view"), "library");
  assert.ok(await page.locator("#jobs-strip").isVisible());
  assert.ok(await page.locator("#refresh-btn").isVisible());
  await page.click('.view-switch-btn[data-view="live"]');
  await page.waitForSelector(".hw-live");
  assert.ok((await page.locator(".hw-act").first().evaluate((el) => el.getBoundingClientRect().height)) >= 44);
  assert.equal(await page.locator('[data-copy-ssh="gaming-pc"], [data-copy-ssh="iphone"], [data-copy-ssh="ipad"]').count(), 0);
  await page.click('[data-copy-ssh="windows-pc"]');
  await page.waitForFunction(() => document.querySelector("#deck-toast").textContent.includes("Copied ssh"));
  assert.equal(await page.evaluate(() => navigator.clipboard.readText()), "ssh workstation-pc.tailnet.ts.net");
  assert.ok(await page.locator("#panel-connections").isVisible());
  assert.equal(await page.locator('#fleet-grid [data-jump="terminal"]').count(), 1);
  assert.ok(await page.locator('[data-device-id="workstation"] [data-jump="terminal"]').isVisible());
  await assertNoHorizontalOverflow(page, "live-1440x900");
  await screenshot(page, "v21-live-1440x900.png");
  for (const theme of ["glacier", "slate", "dusk"]) {
    await page.waitForSelector("body.theme-" + theme);
    if (theme !== "glacier") await verifyQR(page, theme);
    await screenshot(page, "desktop-metrics-" + theme + ".png");
    await page.click("#theme-cycle-btn");
  }
  await page.click('.view-switch-btn[data-view="compact"]');
  await page.waitForSelector(".hw-row");
  await assertNoHorizontalOverflow(page, "compact-1440x900");
  await screenshot(page, "v21-compact-1440x900.png");
  await page.click("#other-nodes-toggle");
  for (const width of [768, 1150, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    assert.ok(await page.locator(".hw-row").evaluateAll(rows =>
      rows.every(row => row.scrollWidth <= row.clientWidth + 1)), `Compact actions overflow at ${width}px`);
  }
  await page.locator(".other-grid .hw-qr").first().click();
  await page.locator("dialog:modal svg").waitFor();
  await page.keyboard.press("Escape");
  await page.click("#other-nodes-toggle");
  await page.click('.view-switch-btn[data-view="library"]');
  await page.waitForSelector(".hw-card .hw-img");
  await page.click('.hw-star[data-star="windows-pc"]');
  await page.waitForFunction(() => document.querySelector("#fleet-grid .hw-card")?.dataset.deviceId === "windows-pc");
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForSelector(".hw-card");
  assert.equal(await page.locator("#fleet-grid .hw-card").first().getAttribute("data-device-id"), "windows-pc");
  await page.click('.hw-star[data-star="windows-pc"]');
  await page.click("#cmd-open-btn");
  await page.fill("#cmd-filter-input", "refresh");
  await Promise.all([
    page.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet" && res.ok()),
    page.locator("#cmd-list").getByText("Refresh", { exact: true }).click(),
  ]);

  // Constellation Map + WoL
  await page.click("#tab-btn-constellation");
  await page.waitForSelector("#constellation-svg .const-node");
  await verifyConstellationLayout(page, "demo-1440x900");
  await page.click('.const-node[data-node-id="gaming-pc"]');
  assert.match(await page.textContent("#focus-node-sub"), /Status: Not on Tailscale$/);
  await page.click("#wol-device-btn");
  await page.waitForSelector("#wol-toast:not(.hidden)");
  await assertNoHorizontalOverflow(page, "constellation-1440x900");
  await screenshot(page, "v2-fleet-constellation-1440x900.png");

  // Local AI Dashboard + Throughput Test
  await page.click("#tab-btn-local-ai");
  await page.waitForFunction(() => parseFloat(document.getElementById("kpi-gen-tps")?.textContent || "0") > 20);
  await page.click("#run-speedtest-btn");
  await page.waitForFunction(() => document.getElementById("speedtest-badge")?.textContent === "Complete");
  await assertNoHorizontalOverflow(page, "local-ai-1440x900");
  await screenshot(page, "v2-local-ai-speedtest-1440x900.png");

  await verifyFeedback(page);

  // Files & Clipboard Sync
  await page.click("#tab-btn-files");
  await page.waitForSelector(".file-row");
  assert.equal(await page.textContent("#files-count"), "1 item");
  await page.click("#clipboard-push-btn");
  assert.match(await page.textContent("#deck-toast"), /Enter text/);
  const uploadCalls = [];
  page.on("request", req => {
    const pathname = new URL(req.url()).pathname;
    if (pathname.startsWith("/api/files/upload/")) uploadCalls.push(pathname.split("/").pop());
  });
  await page.setInputFiles("#nodehq-file-input", { name: "empty.txt", mimeType: "text/plain", buffer: Buffer.alloc(0) });
  await page.click("#nodehq-upload-btn");
  await page.waitForFunction(() => document.querySelector("#upload-feedback").textContent.includes("empty.txt (0 B)"));
  assert.deepEqual(uploadCalls, ["init", "complete"]);
  await page.evaluate(() => Object.defineProperty(window.crypto, "subtle", { configurable: true, value: undefined }));
  await page.click("#nodehq-upload-btn");
  assert.match(await page.textContent("#upload-feedback"), /HTTPS.*localhost/);
  assert.deepEqual(uploadCalls, ["init", "complete"]);
  await page.evaluate(() => delete window.crypto.subtle);

  // The server checks the digest across a chunk boundary and a two-block padding boundary.
  const fileBytes = Buffer.alloc(262144 + 57);
  for (let i = 0; i < fileBytes.length; i++) fileBytes[i] = i % 251;
  await page.evaluate(() => {
    File.prototype.arrayBuffer = () => { throw new Error("Whole-file read"); };
  });
  await page.setInputFiles("#nodehq-file-input", { name: "chunks.bin", mimeType: "application/octet-stream", buffer: fileBytes });
  await page.click("#nodehq-upload-btn");
  await page.waitForFunction(() => document.querySelector("#upload-feedback").textContent.includes("Uploaded chunks.bin"));
  assert.deepEqual(uploadCalls.slice(2), ["init", "chunk", "chunk", "complete"]);
  await page.route("**/api/files/upload/init?*", route => route.fulfill({ status: 400, json: { detail: "Quota exhausted" } }));
  await page.evaluate(() => { File.prototype.slice = () => { throw new Error("Read before admission"); }; });
  await page.click("#nodehq-upload-btn");
  await page.waitForFunction(() => document.querySelector("#upload-feedback").textContent === "Quota exhausted");
  await page.evaluate(() => { delete File.prototype.arrayBuffer; delete File.prototype.slice; });
  await page.unroute("**/api/files/upload/init?*");
  await page.fill("#clipboard-input", "NodeHQ v2 synced snippet");
  await page.click("#clipboard-push-btn");
  await page.waitForFunction(() => document.getElementById("clipboard-history")?.textContent?.includes("NodeHQ v2 synced snippet"));
  await assertNoHorizontalOverflow(page, "files-1440x900");
  await screenshot(page, "v2-files-clipboard-1440x900.png");

  // Services & Blender Render
  await page.click("#tab-btn-services");
  await page.waitForSelector("#panel-services.active");
  await page.waitForSelector("#blender-hero-card");
  assert.ok((await page.textContent("#panel-services")).includes("Blender") || (await page.textContent("#blender-project-title")).length > 0);
  assert.ok(await page.evaluate(() => document.body.classList.contains("theme-glacier")), "Services view should stay on Glacier");
  await assertNoHorizontalOverflow(page, "services-1440x900");
  await screenshot(page, "v2-services-blender-1440x900.png");

  // ⌘K Command Palette
  await page.keyboard.press("Control+k");
  await page.waitForSelector("#cmd-modal:not(.hidden)");
  await page.waitForSelector("#cmd-sheet");
  await assertNoHorizontalOverflow(page, "command-palette-1440x900");
  await screenshot(page, "v2-command-palette-1440x900.png");
  await page.keyboard.press("Escape");
  await page.waitForSelector("#cmd-modal", { state: "hidden" });

  // Demo mode must never open a terminal WebSocket or show a fake shell.
  const demoTermSockets = [];
  const trackDemoSocket = ws => demoTermSockets.push(ws.url());
  page.on("websocket", trackDemoSocket);
  await page.click("#tab-btn-terminal");
  await page.waitForSelector("#panel-terminal.active");
  await page.waitForSelector("#term-demo-notice:visible");
  assert.ok(await page.locator("#term-live-layout").isHidden());
  assert.equal(await page.getAttribute("#term-demo-install-link", "href"),
    "https://github.com/tylerscott-scott/nodehq#quick-start-30-seconds");
  await page.evaluate(() => {
    document.querySelector("#term-input").value = "help";
    document.querySelector("#term-input-form").requestSubmit();
  });
  assert.deepEqual(demoTermSockets, []);
  page.off("websocket", trackDemoSocket);

  await verifyLiveRecovery(page, BASE_URL);

  assert.equal(pageErrors.length, 0, `Desktop page errors: ${pageErrors.join("; ")}`);
  await desktopCtx.close();

  // 2. Mobile 390x844 @ 2x
  const mobileCtx = await browser.newContext({
    viewport: { width: 390, height: 844 },
    deviceScaleFactor: 2,
    hasTouch: true,
    isMobile: true,
    permissions: ["clipboard-read", "clipboard-write"],
  });
  const mPage = await mobileCtx.newPage();
  const mErrors = [];
  mPage.on("pageerror", (e) => mErrors.push(String(e)));

  await mPage.route("**/api/meta", route => route.fulfill({ status: 401, json: { detail: "Missing identity" } }));
  await mPage.goto(BASE_URL);
  await mPage.waitForSelector("#connection-error");
  assert.ok(await mPage.locator(".mobile-bottom-nav").isHidden());
  assert.equal(await mPage.locator('[data-tab="local-ai"]:visible').count(), 0);
  await mPage.unroute("**/api/meta");
  await mPage.goto(`${BASE_URL}/`, { waitUntil: "networkidle" });
  await mPage.waitForFunction(() => document.querySelectorAll(".hw-card").length === 6);
  await assertNoHorizontalOverflow(mPage, "connections-390x844");
  await screenshot(mPage, "v2-connections-home-390x844.png");
  await screenshot(mPage, "v21-library-390x844.png");
  assert.ok(await mPage.locator("#demo-toggle").isVisible());
  assert.ok(await mPage.locator("#refresh-btn").isVisible());
  for (const theme of ["glacier", "slate", "dusk"]) {
    await mPage.waitForSelector("body.theme-" + theme);
    await verifyQR(mPage, theme);
    await screenshot(mPage, "mobile-header-" + theme + ".png");
    await mPage.click("#mob-bottom-search-btn");
    assert.ok(await mPage.getByText("Switch Theme", { exact: true }).isVisible());
    await screenshot(mPage, "mobile-palette-" + theme + ".png");
    await mPage.fill("#cmd-filter-input", "no-such-action");
    assert.ok(await mPage.getByText("No matching actions").isVisible());
    await mPage.click("#cmd-close-btn");
    await mPage.click("#mob-theme-btn");
  }
  await mPage.click('.view-switch-btn[data-view="live"]');
  await mPage.waitForSelector(".hw-live");
  await assertNoHorizontalOverflow(mPage, "live-390x844");
  await screenshot(mPage, "v21-live-390x844.png");
  await mPage.click('.view-switch-btn[data-view="compact"]');
  await mPage.waitForSelector(".hw-row");
  await assertNoHorizontalOverflow(mPage, "compact-390x844");
  await screenshot(mPage, "v21-compact-390x844.png");
  await mPage.click('.view-switch-btn[data-view="library"]');

  // Mobile Constellation
  await mPage.click('.mobile-bottom-nav [data-tab="constellation"]');
  await mPage.waitForSelector("#constellation-svg .const-node");
  await verifyConstellationLayout(mPage, "demo-390x844");
  await assertNoHorizontalOverflow(mPage, "constellation-390x844");
  await screenshot(mPage, "v2-fleet-constellation-390x844.png");

  // Mobile Quick-Action bottom sheet
  await mPage.click("#mob-bottom-search-btn");
  await mPage.waitForSelector("#cmd-modal:not(.hidden)");
  await mPage.waitForSelector("#cmd-sheet");
  await assertNoHorizontalOverflow(mPage, "action-sheet-390x844");
  await screenshot(mPage, "v2-action-sheet-390x844.png");
  await mPage.keyboard.press("Escape");
  await mPage.waitForSelector("#cmd-modal", { state: "hidden" });

  // Mobile Action Sheet -> jump to Terminal read-only notice (no WebSocket in demo mode)
  const mobileDemoSockets = [];
  const trackMobileSocket = ws => mobileDemoSockets.push(ws.url());
  mPage.on("websocket", trackMobileSocket);
  await mPage.click("#mob-bottom-search-btn");
  await mPage.waitForSelector("#cmd-modal:not(.hidden)");
  await mPage.fill("#cmd-filter-input", "terminal");
  await mPage.keyboard.press("Enter");
  await mPage.waitForSelector("#panel-terminal.active");
  await mPage.waitForSelector("#term-demo-notice:visible");
  assert.ok(await mPage.locator("#term-live-layout").isHidden());
  const cta = await mPage.locator("#term-demo-install-link").boundingBox();
  const nav = await mPage.locator(".mobile-bottom-nav").boundingBox();
  assert.ok(cta.height >= 44 && cta.y >= 0 && cta.y + cta.height <= nav.y,
    "Terminal demo CTA must be fully visible above the navigation on entry");
  assert.deepEqual(mobileDemoSockets, []);
  mPage.off("websocket", trackMobileSocket);
  await assertNoHorizontalOverflow(mPage, "terminal-390x844");
  await screenshot(mPage, "v2-terminal-modbar-390x844.png");

  // Mobile Action Sheet -> jump to Screen & Touch Trackpad
  await mPage.click("#mob-bottom-search-btn");
  await mPage.waitForSelector("#cmd-modal:not(.hidden)");
  await mPage.fill("#cmd-filter-input", "trackpad");
  await mPage.keyboard.press("Enter");
  await mPage.waitForSelector("#panel-screen.active");
  assert.ok(await mPage.locator("#screen-auto-btn").isVisible());
  await mPage.click("#tp-left-btn");
  await mPage.waitForFunction(() => document.getElementById("trackpad-feedback")?.textContent?.includes("click"));
  await assertNoHorizontalOverflow(mPage, "screen-390x844");
  await screenshot(mPage, "v2-screen-trackpad-390x844.png");

  for (const tab of ["connections", "local-ai", "constellation", "terminal", "files", "screen", "services"]) {
    await mPage.click('.mobile-bottom-nav [data-tab="' + tab + '"]');
    if (tab === "files") {
      // Both requests can add rows after the initial scroll to the bottom.
      await mPage.waitForSelector("#files-list .file-row");
      await mPage.waitForSelector("#clipboard-history > *");
    }
    const measured = await mPage.waitForFunction(async tab => {
      const body = document.querySelector(".deck-body");
      const panel = document.querySelector("#panel-" + tab + ".active");
      if (!panel) return false;
      body.scrollTop = body.scrollHeight;
      const bottom = panel.getBoundingClientRect().bottom;
      await new Promise(requestAnimationFrame);
      if (Math.abs(bottom - panel.getBoundingClientRect().bottom) > 0.5 ||
          body.scrollHeight - body.clientHeight - body.scrollTop > 1) return false;
      return { bottom, scrollport: body.getBoundingClientRect().bottom,
        navigation: document.querySelector(".mobile-bottom-nav").getBoundingClientRect().top };
    }, tab);
    const { bottom, scrollport, navigation } = await measured.jsonValue();
    assert.ok(bottom <= Math.min(scrollport, navigation) + 1,
      `${tab} content ends at ${bottom}, scrollport ends at ${scrollport}, navigation starts at ${navigation}`);
  }
  assert.equal(mErrors.length, 0, `Mobile page errors: ${mErrors.join("; ")}`);
  await mobileCtx.close();

  await verifyMobileActions(browser, BASE_URL);
  await verifyMobileLandscape(browser, BASE_URL);
  await verifyMobileModals(browser, BASE_URL);

  console.log("NodeHQ desktop and mobile browser checks passed.");
}
