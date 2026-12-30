import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { accessSync, constants, existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { createServer } from "node:net";
import { once } from "node:events";
import path from "node:path";
import { verifyMapOverlayHardening, verifyUpdateBadges, verifyLocalHardware, verifyConstellationLayout, verifyHelperCards, verifyLive, verifyReadOnly, verifyFeedback, verifyIdle } from "./regressions.mjs";

import { verifyJobControls } from "./job-controls.mjs";
import { verifySettings, verifySettingsDemo } from "./settings.mjs";
import { verifyHistory, verifyHistoryRefresh } from "./history.mjs";
const ROOT = fileURLToPath(new URL("../..", import.meta.url));
const PROOF_DIR = path.resolve(process.env.NODEHQ_PROOF_DIR || path.join(ROOT, "proof"));

function findChrome() {
  const names = ["chromium", "google-chrome", "chromium-browser"];
  const dirs = (process.env.PATH || "").split(path.delimiter);
  const candidates = process.env.CHROME_PATH ? [process.env.CHROME_PATH] : [
    ...dirs.flatMap(dir => names.map(name => path.join(dir, name))),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
  ];
  return candidates.find(candidate => {
    try { accessSync(candidate, constants.X_OK); return true; }
    catch { return false; }
  });
}

const executablePath = findChrome();
const { chromium } = await import("playwright-core").catch(() => ({}));
if (!chromium || !executablePath) {
  console.error(!chromium ? "playwright-core is unavailable." : "Chrome/Chromium is unavailable. Check CHROME_PATH.");
  process.exit(process.argv.includes("--check") ? 77 : 1);
}
const launchOptions = {
  executablePath,
  headless: true,
  args: ["--no-sandbox", "--disable-dev-shm-usage"],
};
if (process.argv.includes("--check")) {
  try {
    const probe = await chromium.launch(launchOptions);
    await probe.close();
  } catch (error) {
    console.error("Chrome/Chromium could not start: " + error.message.split("\n")[0]);
    process.exit(77);
  }
  process.exit(0);
}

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

async function screenshot(page, filename) {
  const options = { path: path.join(PROOF_DIR, filename) };
  try {
    await page.screenshot(options);
  } catch (error) {
    if (!error.message.includes("Page.captureScreenshot") || !error.message.includes("Unable to capture screenshot")) throw error;
    await page.screenshot(options);
  }
}

async function assertNoHorizontalOverflow(page, label) {
  const metrics = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  assert.ok(
    metrics.scrollWidth <= metrics.clientWidth + 1,
    `Horizontal overflow on ${label}: scrollWidth=${metrics.scrollWidth} > clientWidth=${metrics.clientWidth}`
  );
}

async function verifyDeviceTimes(page, openDetails = false) {
  const grid = page.locator("#fleet-grid");
  const warning = grid.locator('[data-device-id="windows-pc"] .device-key-warning');
  const seen = grid.locator('[data-device-id="iphone"] .device-last-seen');
  assert.equal(await grid.locator(".device-key-warning").count(), 1);
  assert.equal(await grid.locator(".device-last-seen").count(), 1);
  assert.equal(await warning.innerText(), "Key expires in 4 days");
  assert.match(await seen.innerText(), /^Last seen \d+m ago$/);
  for (const label of [warning, seen]) {
    assert.ok(await label.isVisible());
    assert.ok(await label.evaluate(el => el.title === new Date(el.dateTime).toLocaleString()
      && el.scrollWidth <= el.clientWidth + 1));
    if (!openDetails) continue;
    await label.click();
    const detail = page.locator("#cmd-device-times time");
    await detail.waitFor();
    assert.equal(await detail.getAttribute("title"), await label.getAttribute("title"));
    assert.equal(await detail.innerText(), await label.innerText());
    const absolute = page.locator("#cmd-device-times .device-time-absolute");
    assert.ok(await absolute.isVisible());
    assert.equal(await absolute.textContent(), await label.getAttribute("title"));
    assert.ok(await absolute.evaluate(el => el.scrollWidth <= el.clientWidth + 1 &&
      el.getBoundingClientRect().bottom <= document.getElementById("cmd-device-head").getBoundingClientRect().bottom));
    const kind = label === warning ? "expiry" : "last-seen";
    await screenshot(page, `device-${kind}-${page.viewportSize().width}.png`);
    await page.click("#cmd-close-btn");
  }
}

function themeColors(theme) {
  return theme === "glacier"
    ? {info: "rgb(0, 102, 214)", online: "rgb(16, 185, 129)", line: "rgb(0, 102, 214)", fill: "rgb(0, 122, 255)"}
    : {info: "rgb(135, 205, 255)", online: "rgb(16, 185, 129)", line: "rgb(145, 223, 255)", fill: "rgb(145, 223, 255)"};
}

async function verifyPalette(page, theme) {
  const colors = themeColors(theme);
  const danger = theme === "glacier" ? "rgb(0, 60, 143)" : "rgb(255, 255, 255)";
  const actual = await page.evaluate(() => {
    const style = selector => getComputedStyle(document.querySelector(selector));
    // Probe the real transfer selectors without uploading files or changing the queue.
    const state = document.createElement("span");
    state.className = "tx-state";
    document.querySelector("#transfers-card").append(state);
    const transfers = ["failed", "expired"].map(value => {
      state.dataset.state = value;
      return getComputedStyle(state).color;
    });
    state.remove();
    return {
      idle: getComputedStyle(document.querySelector("#speedtest-badge"), "::before").backgroundColor,
      mode: style("#mode-dot").backgroundColor,
      online: style('[data-device-id="workstation"] .status-dot').backgroundColor,
      spark: style("#side-spark-gen polyline").stroke,
      line: style("#local-ai-chart polyline").stroke,
      fill: style("#local-ai-chart stop").stopColor,
      send: style("#clipboard-push-btn").backgroundColor,
      transfers,
    };
  });
  assert.deepEqual(actual, {
    idle: "rgb(245, 158, 11)",
    mode: colors.info, online: colors.online, spark: colors.line, line: colors.line,
    fill: colors.fill, send: "rgb(0, 87, 194)", transfers: [danger, danger],
  }, theme + " dashboard palette");
}

async function verifyMapOverlays(page) {
  const group = page.getByRole("radiogroup", { name: "Map labels" });
  const radio = name => group.getByRole("radio", { name, exact: true });
  const values = page.locator("#constellation-svg .map-label-value");
  const names = ["Mac Studio", "Workstation PC", "iPhone 17 Pro", "iPad", "Linux Mini PC", "Alienware PC"];
  const subtitles = ["Local Tailscale Host", "Windows 11", "iOS · Mobile", "Desk Display", "Linux Build Server", "Not joined"];

  async function checkMap(mode) {
    await page.waitForFunction(() => document.querySelectorAll("#constellation-svg .const-node").length === 6);
    const result = await page.evaluate(() => {
      const svg = document.getElementById("constellation-svg");
      const vb = svg.viewBox.baseVal;
      const rect = e => {
        const b = e.getBBox();
        return { x: b.x, y: b.y, w: b.width, h: b.height };
      };
      const boxes = [];
      const nodes = [...svg.querySelectorAll(".const-node")].map(g => {
        const lines = [...g.querySelectorAll(".const-node-title, .const-node-sub, .map-label-value")];
        for (const line of lines) boxes.push(rect(line));
        return {
          name: g.querySelector(".const-node-title")?.textContent,
          sub: g.querySelector(".const-node-sub")?.textContent,
          value: g.querySelector(".map-label-value")?.textContent ?? null,
          sizes: lines.map(line => parseFloat(getComputedStyle(line).fontSize)),
          ys: lines.map(line => Number(line.getAttribute("y"))),
          dot: g.querySelector(".const-node-dot").getAttribute("fill"),
        };
      });
      for (const pulse of svg.querySelectorAll(".const-pulse, .const-pill line")) {
        if (pulse.getAttribute("mask") !== "url(#const-label-mask)") throw Error("Link markers cover device names");
      }
      for (const pill of svg.querySelectorAll(".const-pill")) {
        boxes.push(rect(pill.querySelector(".const-pill-bg")));
      }
      const good = boxes.every((a, i) => a.x >= 0 && a.y >= 0 &&
        a.x + a.w <= vb.width && a.y + a.h <= vb.height &&
        boxes.slice(i + 1).every(b =>
          Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x) <= 0.5 ||
          Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y) <= 0.5));
      return { nodes, good, pills: [...svg.querySelectorAll(".const-pill-text")].map(e => e.textContent) };
    });
    assert.deepEqual(result.nodes.map(n => n.name), names, mode);
    assert.deepEqual(result.nodes.map(n => n.sub), subtitles.map((sub, i) => result.nodes[i].value ? undefined : sub), mode);
    assert.ok(result.good, "Overlapping or clipped map labels in " + mode);
    assert.equal(result.pills.length, 3, mode);
    assert.ok(result.pills.every(p => /^(Direct|Relay) · \d+ms$/.test(p)), mode);
    assert.equal(result.nodes[0].dot, "#10B981");
    assert.equal(result.nodes[5].dot, "#64748B");
    for (const n of result.nodes) {
      if (["Host", "Wi-Fi", "Latency"].includes(mode)) assert.equal(n.value, null, mode);
      if (n.value !== null) {
        assert.ok(n.sizes.at(-1) < n.sizes[0]);
        assert.ok(n.ys.length === 2 && n.ys[1] > n.ys[0]);
      }
    }
    await assertNoHorizontalOverflow(page, "map-" + mode + "-" + page.viewportSize().width);
  }

  assert.ok(await radio("Host").isChecked());
  if (page.viewportSize().width <= 640) {
    const fit = await page.evaluate(() => {
      const map = document.querySelector("#constellation-svg").getBoundingClientRect();
      const nav = document.querySelector('.mob-nav-btn[data-tab="constellation"]').getBoundingClientRect();
      return map.left >= 0 && map.right <= innerWidth && map.top >= 0 && map.bottom < nav.top;
    });
    assert.ok(fit, "Phone map must clear the navigation bar without scrolling");
  }
  await checkMap("Host");
  assert.equal(await page.locator('.hw-card[data-device-id="windows-pc"] .status-dot').first().evaluate(
    el => getComputedStyle(el).backgroundColor), "rgb(16, 185, 129)");
  await radio("Host").press("ArrowRight");
  assert.ok(await radio("IP").isChecked());
  assert.equal(await values.count(), 5);
  assert.ok((await values.allTextContents()).every(value => /^100\.64\.x\.\d+$/.test(value)));
  await checkMap("IP");
  assert.equal(await page.evaluate(() => localStorage.getItem("nodehq.mapOverlay")), "ip");
  assert.ok(await group.evaluate(bar =>
    bar.getBoundingClientRect().bottom <= document.getElementById("constellation-svg").getBoundingClientRect().top));
  const { width, height } = page.viewportSize();
  await screenshot(page, "map-ip-" + width + "x" + height + ".png");
  for (const name of ["Wi-Fi", "Latency"]) {
    await radio(name).check();
    assert.equal(await values.count(), 0);
    assert.equal(await page.locator(".const-node").count(), 6);
    await checkMap(name);
  }
  await radio("MAC").check();
  assert.deepEqual(await values.allTextContents(), ["xx:xx:xx:xx:xx:47"]);
  await checkMap("MAC");
  await radio("Host").check();
  assert.equal(await values.count(), 0);
  await checkMap("Host");
}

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

async function verifyUpdates(page) {
  const {width, height} = page.viewportSize();
  const host = page.locator('[data-device-id="workstation"]');
  assert.equal(await host.locator(".update-count").textContent(), "1 update");
  await host.locator(".hw-dots-btn").click();
  const panel = page.getByRole("region", {name: "Updates & Uptime"});
  await panel.getByText("1 pending").waitFor();
  assert.match(await panel.textContent(), /macOS 15\.2/);
  assert.match(await panel.textContent(), /3 running/);
  assert.match(await panel.locator("time").textContent(), /days ago/);
  assert.ok(await panel.evaluate(el => el.scrollWidth <= el.clientWidth));
  await assertNoHorizontalOverflow(page, "updates-" + width);
  await screenshot(page, `updates-${width}x${height}.png`);
  if (width >= 1024) {
    const session = await page.context().newCDPSession(page);
    for (const [name, value] of [["prefers-contrast", "more"], ["prefers-reduced-transparency", "reduce"]]) {
      await session.send("Emulation.setEmulatedMedia", {features: [{name, value}]});
      const style = await page.locator("#cmd-sheet.device-scoped").evaluate(sheet => {
        const css = getComputedStyle(sheet);
        return [css.backgroundColor, css.backgroundImage, css.backdropFilter, css.webkitBackdropFilter || "none"];
      });
      assert.deepEqual(style, ["rgb(248, 251, 255)", "none", "none", "none"], name);
    }
    await session.send("Emulation.setEmulatedMedia", {features: []});
    await session.detach();
  }
  await page.click("#cmd-close-btn");
  await page.click('[data-device-id="iphone"] .hw-dots-btn');
  await panel.getByText("None pending").waitFor();
  assert.doesNotMatch(await panel.textContent(), /Containers|macOS/);
  await page.keyboard.press("Escape");
  await page.click("#other-nodes-toggle");
  await page.click('[data-device-id="mini-pc"] .hw-dots-btn');
  await panel.getByText("Reboot needed").waitFor();
  assert.match(await panel.textContent(), /6 pending/);
  await page.click("#cmd-close-btn");
  await page.click("#other-nodes-toggle");
  await page.evaluate(() => window.scrollTo(0, 0));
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
echo '{"BackendState":"Running","Self":{"ID":"lab","HostName":"lab","OS":"linux","Online":true},"Peer":{}}'
`, {mode: 0o755});
  // The launcher must discover settings in its working directory, as after init.
  writeFileSync(path.join(work, ".env"), 'NODEHQ_PORT="' + port + '" # temporary port\n');
  const python = path.join(ROOT, ".venv/bin/python");
  // Live UI fixtures must not query daemons or show the test runner's update badges.
  const args = mode === "live" ? ["-c", `
from nodehq.helper import updates
from nodehq.__main__ import main
updates._os_info = lambda: {"name": "Linux", "version": None, "pending_updates": None}
updates._tailscale = updates.docker_summary = updates._boot = updates._reboot_required = lambda: None
main()
`] : ["-m", "nodehq"];
  const server = spawn(existsSync(python) ? python : "python3", args, {
    cwd: work,
    env: {
      PATH: work + path.delimiter + process.env.PATH,
      HOME: work, TMPDIR: work, PYTHONPATH: ROOT, PYTHONDONTWRITEBYTECODE: "1",
      NODEHQ_HOST: "127.0.0.1",
      NODEHQ_ALIASES: '{"managed":"Managed host"}',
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
  await verifyHistoryRefresh(browser, url);
  await verifySettings(browser, url, screenshot, assertNoHorizontalOverflow);
  await verifyUpdateBadges(browser, url);
}

async function verifyCardSparklines(page) {
  const plots = page.locator(".hw-card .card-sparklines");
  const gaps = await page.locator(".spark-net:visible").evaluateAll(charts => charts.map(el => {
    const captions = el.querySelector("div").getBoundingClientRect();
    const line = el.querySelector("svg").getBoundingClientRect();
    return Math.max(captions.top - line.bottom, line.top - captions.bottom);
  }));
  assert.ok(gaps.length && gaps.every(gap => gap >= 5), "Network plot must clear Rx/Tx captions");
  assert.equal(await page.locator('[data-device-id="iphone"] .card-spark').count(), 0);
  for (const id of ["workstation", "windows-pc", "ipad", "mini-pc"]) {
    const inset = page.locator(`[data-device-id="${id}"] .card-sparklines`);
    assert.equal(await inset.locator('.card-spark[role="img"][aria-label]').count(), 3);
    assert.equal(await inset.locator("svg .spark-line").count(), 4);
    assert.ok(await inset.locator(".spark-line").evaluateAll(lines =>
      lines.every(line => /^M.*L/.test(line.getAttribute("d")) && !/NaN|Infinity/.test(line.getAttribute("d")))));
  }
  assert.equal(await page.locator('[data-device-id="gaming-pc"] .card-spark').count(), 0);
  assert.equal(await page.locator('[data-device-id="workstation"] .rx b').textContent(), "1.2 MB/s");
  assert.ok(await plots.evaluateAll(elements => elements.every(el =>
    !el.clientWidth || (el.scrollWidth <= el.clientWidth + 1 && el.getBoundingClientRect().bottom <=
      el.closest(".hw-card").getBoundingClientRect().bottom))));
  assert.equal(await page.evaluate(() => performance.getEntriesByType("resource")
    .filter(entry => /\/api\/fleet\/[^/]+\/history/.test(entry.name)).length), 0);
  // Reduced transparency must keep sparkline cards opaque in both Library and Live.
  const session = await page.context().newCDPSession(page);
  try {
    await session.send("Emulation.setEmulatedMedia", {
      features: [{name: "prefers-reduced-transparency", value: "reduce"}],
    });
    await page.waitForFunction(() => matchMedia("(prefers-reduced-transparency: reduce)").matches);
    const opaqueCards = page.locator(".hw-card:has(.card-sparklines:not(:empty))");
    assert.equal(await opaqueCards.count(), 4);
    for (const card of await opaqueCards.all()) {
      const styles = await card.evaluate(el => {
        const css = getComputedStyle(el);
        return [css.backgroundColor, css.backgroundImage, css.backdropFilter,
          css.getPropertyValue("-webkit-backdrop-filter") || "none"];
      });
      assert.deepEqual(styles, ["rgb(248, 251, 255)", "none", "none", "none"]);
    }
  } finally {
    await session.send("Emulation.setEmulatedMedia", {features: []});
    await session.detach();
  }
}

async function verifyDemo(BASE_URL) {
  await verifyReleaseThemes(browser, BASE_URL);
  await verifyLocalHardware(browser, BASE_URL);
  await verifyJobControls(browser, BASE_URL, screenshot, assertNoHorizontalOverflow);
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
  assert.ok(await page.locator("#mode-dot.dot-info").count());
  assert.ok(await page.locator("#tailnet-dot.dot-info").count());
  assert.ok(title.includes("NodeHQ"), `Expected NodeHQ title, got ${title}`);
  assert.ok((await page.textContent("#fleet-grid")).includes("Alienware PC"));
  assert.ok((await page.textContent("#fleet-grid")).includes("Mac Studio"));
  assert.ok((await page.textContent("#fleet-grid")).includes("Workstation PC"));
  assert.ok((await page.textContent("#fleet-grid")).includes("iPhone 17 Pro"));
  await assertNoHorizontalOverflow(page, "connections-1440x900");
  await verifyCardSparklines(page);
  const logo = page.locator("header .brand-logo");
  assert.ok(await logo.isVisible());
  assert.equal(await logo.getAttribute("src"), "/static/icon-192.png");
  await logo.evaluate(img => img.decode());
  assert.equal(await logo.evaluate(img => img.naturalWidth), 192);
  await screenshot(page, "v2-connections-home-1440x900.png");
  await screenshot(page, "v21-library-1440x900.png");
  await verifyUpdates(page);
  await verifyDeviceTimes(page, true);
  await verifySettingsDemo(page);
  await verifyQR(page, "glacier");
  assert.equal(await page.getAttribute("#fleet-grid", "data-view"), "library");
  assert.ok(await page.locator("#jobs-strip").isVisible());
  assert.ok(await page.locator("#refresh-btn").isVisible());
  await page.click('.view-switch-btn[data-view="live"]');
  await page.waitForSelector(".hw-live");
  await verifyHardwareHealth(page);
  assert.ok((await page.locator(".hw-act").first().evaluate((el) => el.getBoundingClientRect().height)) >= 44);
  assert.equal(await page.locator('[data-copy-ssh="gaming-pc"], [data-copy-ssh="iphone"], [data-copy-ssh="ipad"]').count(), 0);
  await page.click('[data-copy-ssh="windows-pc"]');
  await page.waitForFunction(() => document.querySelector("#deck-toast").textContent.includes("Copied ssh"));
  assert.equal(await page.evaluate(() => navigator.clipboard.readText()), "ssh workstation-pc.tailnet.ts.net");
  assert.ok(await page.locator("#panel-connections").isVisible());
  assert.equal(await page.locator('#fleet-grid [data-jump="terminal"]').count(), 1);
  assert.ok(await page.locator('[data-device-id="workstation"] [data-jump="terminal"]').isVisible());
  await assertNoHorizontalOverflow(page, "live-1440x900");
  await verifyCardSparklines(page);
  await screenshot(page, "v21-live-1440x900.png");
  await verifyHistory(page, screenshot);
  await verifyDeviceTimes(page);
  for (const theme of ["glacier", "slate", "dusk"]) {
    await page.waitForSelector("body.theme-" + theme);
    await verifyPalette(page, theme);
    const wallpaper = page.locator(".wallpaper-layer");
    if (theme === "slate") {
      assert.match(await wallpaper.evaluate(el => getComputedStyle(el).backgroundImage), /rgba\(76, 161, 255,/);
    }
    if (theme === "dusk") {
      assert.match(await wallpaper.evaluate(el => getComputedStyle(el).backgroundBlendMode), /luminosity/);
    }
    await page.click("#activity-open");
    await page.waitForSelector("#activity-close:focus");
    await page.keyboard.press("Tab");
    await page.waitForSelector("#activity-sheet :focus-visible");
    const outline = await page.locator("#activity-sheet :focus-visible").evaluate(el => {
      const style = getComputedStyle(el);
      return [style.outlineColor, style.outlineStyle, style.outlineWidth];
    });
    assert.deepEqual(outline, [theme === "glacier" ? "rgb(0, 87, 194)" : "rgb(145, 223, 255)", "solid", "3px"], theme);
    await page.keyboard.press("Escape");
    if (theme !== "glacier") await verifyQR(page, theme);
    await screenshot(page, "desktop-metrics-" + theme + ".png");
    await page.click("#theme-cycle-btn");
  }
  await page.click('.view-switch-btn[data-view="compact"]');
  await page.waitForSelector(".hw-row");
  await assertNoHorizontalOverflow(page, "compact-1440x900");
  await screenshot(page, "v21-compact-1440x900.png");
  await verifyDeviceTimes(page);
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
  await verifyMapOverlays(page);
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

  // Exercise failure and recovery without connecting the test server to a real tailnet.
  await page.route("**/api/meta", route => route.fulfill({ status: 401, json: { detail: "Missing identity" } }));
  await page.reload();
  await page.waitForSelector("#connection-error");
  assert.match(await page.textContent("#connection-error"), /401.*Missing identity/);
  assert.ok(await page.locator("#mode-dot.dot-gray").count());
  assert.ok(await page.locator("#panel-connections").isHidden());
  assert.ok(await page.locator("#tab-btn-local-ai").isHidden());
  await page.unroute("**/api/meta");
  await page.route("**/api/meta", route => route.fulfill({ json: { demo_mode: false, local_ai_configured: true, screen_control_enabled: false } }));
  await page.route("**/api/fleet?*", route => route.fulfill({ status: 503, json: { detail: "No authentication credentials configured" } }));
  await page.route("**/api/local-ai?*", route => route.fulfill({ json: {
    mode: "live", configured: true, history: [{ gen_tps: 12 }, { gen_tps: 10 }], models: { models: [{ id: "installed", label: "Installed" }], switch_supported: false }
  } }));
  await page.click("#connection-retry");
  await page.waitForFunction(() => document.querySelector("#connection-error").textContent.includes("503"));
  assert.match(await page.textContent("#connection-error"), /Run nodehq init/);
  assert.equal(await page.textContent("#side-tailnet-meta"), "Disconnected");
  await page.unroute("**/api/fleet?*");
  await page.route("**/api/fleet?*", route => route.fulfill({ json: { mode: "live", devices: [], notice: "No peers found" } }));
  await page.click("#refresh-btn");
  await page.waitForFunction(() => document.querySelector("#fleet-grid").textContent.includes("No peers found"));
  assert.ok(await page.locator("#connection-error").isHidden());
  await page.route("**/api/fleet/topology?*", route => route.fulfill({ json: { nodes: [], links: [] } }));
  await page.click("#tab-btn-constellation");
  await page.waitForSelector("#constellation-empty");
  assert.ok(await page.locator("#constellation-svg").isHidden());
  assert.ok(await page.locator("#side-model-select").isDisabled());
  await page.click("#tab-btn-services");
  await page.waitForSelector("#services-grid [data-act=health]");
  assert.equal(await page.locator("#services-grid [data-act=restart]").count(), 0);
  await page.click("#tab-btn-local-ai");
  await page.waitForFunction(() => document.querySelector("#kpi-gen-tps").textContent === "—");
  assert.equal(await page.locator("#local-ai-chart").getByText(/Baseline/).count(), 0);
  assert.equal(await page.textContent("#kpi-ctx-tokens"), "— / — tokens");
  assert.equal(await page.textContent("#kpi-draft-pct"), "N/A");
  assert.equal(await page.textContent("#kpi-ttft"), "");
  assert.ok(await page.locator("#job-blender").isHidden());
  await verifyIdle(page);
  await page.route("**/api/services?*", route => route.fulfill({ status: 500, json: { detail: "Service probe failed" } }));
  await page.click("#tab-btn-services");
  await page.waitForFunction(() => document.querySelector("#connection-message").textContent.includes("Service probe failed"));
  await page.unroute("**/api/services?*");
  await page.route("**/api/services?*", route => route.fulfill({ json: {
    services: ["unreachable", "not configured"].map(status => ({ name: "Example", status }))
  } }));
  await page.click("#tab-btn-services");
  await page.waitForFunction(() => document.querySelector("#services-grid").textContent.includes("unreachable"));
  assert.equal(await page.locator("#services-grid .badge-active").count(), 0);
  await page.route("**/api/files/list?*", route => route.fulfill({ status: 500, json: { detail: "Directory unavailable" } }));
  await page.click("#tab-btn-files");
  await page.waitForFunction(() => document.querySelector("#connection-message").textContent.includes("Directory unavailable"));
  await page.locator("#files-list").getByText("Directory unavailable").waitFor();
  await page.unroute("**/api/files/list?*");
  await page.click("#tab-btn-files");
  await page.waitForSelector("#connection-error", { state: "hidden" });
  await page.route("**/api/screen/info?*", route => route.fulfill({ json: { snapshot_enabled: false } }));
  let snapshots = 0;
  page.on("request", req => { if (new URL(req.url()).pathname === "/api/screen/snapshot") snapshots++; });
  await page.click("#tab-btn-screen");
  assert.match(await page.textContent("#screen-unavailable"), /NODEHQ_ENABLE_SCREEN_CONTROL=1/);
  assert.ok(await page.locator("#screen-refresh-btn").isDisabled());
  assert.equal(snapshots, 0);
  const socketPromise = page.waitForEvent("websocket");
  await page.click("#tab-btn-terminal");
  const socket = await socketPromise;
  assert.equal(new URL(socket.url()).searchParams.get("demo"), "0");
  await page.waitForFunction(() => document.querySelector("#term-ws-badge").textContent === "Connected");
  assert.ok(await page.locator("#term-demo-notice").isHidden());
  // Switching from Live to Demo must close the live socket and show the read-only notice without opening a demo socket.
  const leaving = Promise.race([
    socket.waitForEvent("close"),
    page.waitForRequest(req => req.isNavigationRequest() && new URL(req.url()).searchParams.get("demo") === "1"),
  ]);
  const postToggleSockets = [];
  const trackToggleSocket = ws => postToggleSockets.push(ws.url());
  page.on("websocket", trackToggleSocket);
  await page.click("#demo-toggle");
  await leaving;
  await page.waitForFunction(() => document.querySelector("#mode-label").textContent === "Demo");
  await page.waitForSelector("#panel-terminal.active");
  await page.waitForSelector("#term-demo-notice:visible");
  assert.ok(await page.locator("#term-live-layout").isHidden());
  assert.deepEqual(postToggleSockets, []);
  page.off("websocket", trackToggleSocket);

  // The transport is stubbed here so live toolbar checks never touch a host terminal.
  await page.unroute("**/api/meta");
  await page.route("**/api/meta", route => route.fulfill({ json: {
    demo_mode: false, terminal_mode: "tmux", local_ai_configured: false, screen_control_enabled: false
  } }));
  const sessions = [{ name: "example", session_id: "$4", generation: "42-90-100", mode: "tmux", can_stop: true, windows: 1 }];
  await page.route("**/api/terminal/sessions?*", route => route.fulfill({ json: { sessions } }));
  await page.routeWebSocket("**/ws/terminal?*", ws => {
    ws.send(JSON.stringify({ type: "attached", session: "example", session_id: "$4", generation: "42-90-100", pane_id: "%3", sessions,
      mode: "tmux", host: "localhost" }));
    for (const lines of [["immediate"], ["immediate", "late-output-marker"]]) {
      ws.send(JSON.stringify({ type: "snapshot", session: "example", pane_id: "%3", lines }));
    }
  });
  const sentKeys = [];
  await page.route("**/api/terminal/key?*", route => {
    const { key, session } = route.request().postDataJSON();
    assert.equal(session, "example");
    sentKeys.push(key);
    return route.fulfill({ json: { ok: true } });
  });
  let localAIPolls = 0;
  page.on("request", req => { if (new URL(req.url()).pathname === "/api/local-ai") localAIPolls++; });
  await page.clock.install();
  await page.goto(BASE_URL);
  await page.waitForSelector("#tab-btn-local-ai", { state: "hidden" });
  await page.clock.runFor(3100);
  assert.equal(localAIPolls, 0);
  await page.click("#tab-btn-screen");
  await page.clock.runFor(3100);
  assert.equal(snapshots, 0);
  assert.ok(await page.locator("#connection-error").isHidden());
  // A running tab can outlive a host configuration change.
  await page.unroute("**/api/screen/info?*");
  await page.route("**/api/screen/info?*", route => route.fulfill({ json: { snapshot_enabled: true } }));
  await page.route("**/api/screen/snapshot?*", route => route.fulfill({
    status: 403, headers: { "X-Screen-Status": "disabled" }, json: { detail: "Disabled by configuration" }
  }));
  const disabledSnapshot = page.waitForResponse(res => new URL(res.url()).pathname === "/api/screen/snapshot");
  await page.click("#tab-btn-screen");
  await disabledSnapshot;
  await page.waitForFunction(() => document.querySelector("#screen-refresh-btn").disabled);
  await page.clock.runFor(4000);
  assert.equal(snapshots, 1);
  assert.ok(await page.locator("#connection-error").isHidden());
  await page.unroute("**/api/screen/snapshot?*");
  await page.route("**/api/screen/snapshot?*", route => route.fulfill({ status: 403, json: { detail: "Forbidden identity" } }));
  await page.click("#tab-btn-screen");
  await page.waitForFunction(() => document.querySelector("#connection-message").textContent.includes("Forbidden identity"));
  await page.click("#tab-btn-terminal");
  await page.click('.session-btn[data-session="example"]');
  await page.waitForFunction(() => document.querySelector("#term-mode-badge").textContent === "TMUX");
  await page.waitForFunction(() => document.querySelector("#term-output").textContent.includes("late-output-marker"));
  assert.equal(await page.textContent("#term-output"), "immediate\nlate-output-marker");
  await page.fill("#term-input", "lla");
  for (const [index, key] of ["C-c", "C-l", "Escape", "Tab", "Up", "Down"].entries()) {
    const reply = page.waitForResponse(res => new URL(res.url()).pathname === "/api/terminal/key");
    await page.click('[data-tmux-key="' + key + '"]');
    await reply;
    assert.equal(sentKeys[index], key);
  }
  assert.equal(await page.inputValue("#term-input"), "lla");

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
  await mPage.click("#other-nodes-toggle");
  const status = id => mPage.locator('[data-device-id="' + id + '"] .hw-status-pill');
  await status("ipad").waitFor({state: "visible"});
  assert.equal(await status("workstation").innerText(), "Online");
  assert.equal(await status("ipad").innerText(), "Idle");
  const shape = id => status(id).locator(".status-dot").evaluate(el => getComputedStyle(el).clipPath);
  assert.notEqual(await shape("workstation"), await shape("ipad"));
  await mPage.click("#other-nodes-toggle");
  await mPage.evaluate(() => window.scrollTo(0, 0));
  await assertNoHorizontalOverflow(mPage, "connections-390x844");
  await verifyCardSparklines(mPage);
  await screenshot(mPage, "v2-connections-home-390x844.png");
  await screenshot(mPage, "v21-library-390x844.png");
  await verifyUpdates(mPage);
  await verifyDeviceTimes(mPage, true);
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
  await verifyHardwareHealth(mPage);
  await assertNoHorizontalOverflow(mPage, "live-390x844");
  await verifyCardSparklines(mPage);
  await screenshot(mPage, "v21-live-390x844.png");
  await verifyHistory(mPage, screenshot);
  await verifyDeviceTimes(mPage);
  await mPage.click('.view-switch-btn[data-view="compact"]');
  await mPage.waitForSelector(".hw-row");
  await assertNoHorizontalOverflow(mPage, "compact-390x844");
  await screenshot(mPage, "v21-compact-390x844.png");
  await verifyDeviceTimes(mPage);
  await mPage.click('.view-switch-btn[data-view="library"]');

  // Mobile Constellation
  await mPage.click('.mobile-bottom-nav [data-tab="constellation"]');
  await mPage.waitForSelector("#constellation-svg .const-node");
  await verifyConstellationLayout(mPage, "demo-390x844");
  await verifyMapOverlays(mPage);
  await assertNoHorizontalOverflow(mPage, "constellation-390x844");
  await screenshot(mPage, "v2-fleet-constellation-390x844.png");
  const idle = mPage.locator('[data-node-id="ipad"] .const-node-dot');
  const relay = mPage.locator('#constellation-svg path.const-link[stroke-dasharray="6 4"]');
  const online = mPage.locator('[data-node-id="workstation"] .const-node-dot');
  const direct = mPage.locator("#constellation-svg path.const-link:not([stroke-dasharray])");
  for (const theme of ["glacier", "slate", "dusk"]) {
    await mPage.waitForSelector("body.theme-" + theme);
    const colors = themeColors(theme);
    const light = theme === "glacier";
    assert.equal(await idle.evaluate(el => getComputedStyle(el).fill), "rgb(245, 158, 11)");
    assert.equal(await relay.evaluate(el => getComputedStyle(el).stroke), light ? "rgb(2, 132, 199)" : "rgb(125, 211, 252)");
    assert.equal(await online.evaluate(el => getComputedStyle(el).fill), colors.online);
    assert.deepEqual(await direct.evaluateAll(lines => lines.map(el => getComputedStyle(el).stroke)),
      ["rgb(0, 102, 214)", "rgb(0, 102, 214)"]);
    await mPage.click("#mob-theme-btn");
  }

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

  await verifyMapOverlayHardening(browser, BASE_URL, assertNoHorizontalOverflow);

  console.log("NodeHQ desktop and mobile browser checks passed.");
}

async function verifyHardwareHealth(page) {
  const panel = page.locator("#live-hardware");
  assert.ok(await panel.isVisible());
  assert.ok((await panel.innerText()).includes("Apple M2 Max"));
  assert.equal(await panel.locator(".health-pill").textContent(), "Normal");
  assert.equal(await panel.getByRole("meter", {name: "Swap"}).getAttribute("value"), "12.5");
  assert.equal(await panel.locator(".health-status").textContent(), "Healthy");
  const peer = page.locator('[data-device-id="windows-pc"] .hardware-health');
  assert.ok(await peer.locator(".health-warning").isVisible());
  assert.match(await peer.innerText(), /Disk 2 warning/);
  assert.ok(await peer.getByRole("meter", {name: "VRAM"}).isVisible());
  assert.ok(await page.locator(".hardware-health:visible").evaluateAll(
    nodes => nodes.every(node => node.scrollWidth <= node.clientWidth + 1)));
}

async function verifyReleaseThemes(browser, url) {
  const page = await browser.newPage({viewport: {width: 1440, height: 900}, reducedMotion: "reduce"});
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.addInitScript(() => { Object.hasOwn = undefined; });
  const statuses = ["online", "offline", "idle", "degraded", "warning", "stalled"];
  await page.route("**/api/settings/devices?*", async route => {
    const data = await (await route.fetch()).json();
    data.devices.forEach((row, i) => { row.status = statuses[i]; });
    await route.fulfill({json: data});
  });
  await page.goto(url);
  assert.equal(await page.locator("#clipboard-editor textarea").getAttribute("id"), "clip-edit-text");
  const style = (selector, property = "backgroundColor") =>
    page.evaluate(([sel, key]) => getComputedStyle(document.querySelector(sel))[key], [selector, property]);
  await page.click('[data-device-id="workstation"] .hw-star');
  await page.click('.view-switch-btn[data-view="live"]');
  const cdp = await page.context().newCDPSession(page);
  for (const theme of ["glacier", "slate", "dusk"]) {
    const light = theme === "glacier";
    const accent = light ? "rgb(0, 87, 194)" : "rgb(145, 223, 255)";
    await page.waitForSelector("body.theme-" + theme);
    await page.waitForFunction(color => getComputedStyle(document.querySelector(".hw-star.on")).color === color, accent);
    assert.equal(await style(".tx-drop-icon", "stroke"), light ? "rgb(0, 122, 255)" : accent);
    assert.ok(await page.locator("#clipboard-sheet").evaluate(el => getComputedStyle(el).getPropertyValue("--clip-accent").trim()));
    assert.notEqual(await style(".pill-icon-accent"), "rgba(0, 0, 0, 0)");
    for (const button of ["#term-demo-install-link", "#transfer-pick-btn", "#run-speedtest-btn"]) {
      assert.equal(await style(button), light ? "rgb(0, 102, 214)" : "rgba(89, 178, 255, 0.24)", button);
    }
    await page.click("#settings-open-btn");
    await page.waitForSelector(".stg-dot");
    const dots = await page.locator(".stg-dot").evaluateAll(nodes => nodes.map(n => getComputedStyle(n).backgroundColor));
    assert.equal(dots.filter(c => c === "rgb(245, 158, 11)").length, 4);
    assert.ok(dots.includes("rgb(16, 185, 129)"));
    await page.keyboard.press("Escape");
    await page.click('[data-device-id="windows-pc"] [data-history]');
    const slider = page.locator('.history-plot[role="slider"]').first();
    await slider.press("Home");
    assert.equal(await slider.getAttribute("aria-valuenow"), "0");
    await page.keyboard.press("Escape");
    if (!light) {
      assert.equal(await style("#side-saved-usd", "color"), accent);
      await page.click("#activity-open");
      assert.ok(await page.isDisabled("#activity-test"));
      assert.equal(await style("#activity-test"), "rgb(32, 62, 96)");
      await page.keyboard.press("Escape");
      for (const selector of ["#activity-open", "#activity-sheet", ".activity-body", "#history-sheet",
        ".hw-live [data-history]", "#live-hardware .hardware-health", ".hw-card .hardware-health:not(:empty)",
        ".card-sparklines", ".device-key-warning", "#updates-panel", "#stop-sheet", "#jobs-strip"]) {
        assert.match(await style(selector), /^rgb\((15|20|32), /, theme + " " + selector);
      }
      assert.equal(await style(".spark-line", "stroke"), accent);
    }
    await page.click("#tab-btn-constellation");
    await page.waitForFunction(line => {
      const trace = document.querySelector("#constellation-links-list polyline");
      return trace && getComputedStyle(trace).stroke === line;
    }, themeColors(theme).line, {timeout: 3000});
    assert.notEqual(await style("#constellation-links-list .badge-info"), "rgba(0, 0, 0, 0)");
    if (!light) {
      for (const features of [[], [{name: "prefers-reduced-transparency", value: "reduce"}]]) {
        await cdp.send("Emulation.setEmulatedMedia", {features});
        assert.equal(await style(".map-overlays"), "rgb(15, 32, 54)");
        assert.equal(await style(".map-overlays input:not(:checked) + span", "color"), "rgb(255, 255, 255)");
      }
      await cdp.send("Emulation.setEmulatedMedia", {features: []});
    }
    await page.click("#tab-btn-connections");
    await page.click("#theme-cycle-btn");
  }
  await cdp.detach();
  await page.setViewportSize({width: 844, height: 390});
  await page.waitForFunction(() => [".left-rail", "#tab-btn-services"].every(selector => {
    const box = document.querySelector(selector).getBoundingClientRect();
    return box.height >= 40 && box.top >= 0 && box.bottom <= innerHeight;
  }), null, {timeout: 3000});
  await page.click("#tab-btn-services");
  assert.ok(await page.isVisible("#panel-services"));
  await page.route("**/api/fleet?*", route => route.fulfill({json: {mode: "demo", devices: [], hardware: null}}));
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    await page.setViewportSize({width, height});
    await page.reload();
    await page.locator("#fleet-grid .empty-state").filter({hasText: "No devices found"}).waitFor();
  }
  assert.deepEqual(errors, []);
  await page.close();
}
