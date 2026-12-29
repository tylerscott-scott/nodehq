import assert from "node:assert/strict";

const visibleText = (page, selector, text) =>
  page.locator(selector).filter({hasText: text}).waitFor({state: "visible", timeout: 5000});
const toast = (page, text) => visibleText(page, "#deck-toast", text);

export async function verifyFeedback(page) {
  const model = page.locator("#local-ai-model-select");
  const active = await model.inputValue();
  const other = (await model.locator("option").evaluateAll(opts => opts.map(o => o.value))).find(id => id !== active);
  assert.ok(active && other);
  await page.route("**/api/local-ai/switch?*", route =>
    route.fulfill({status: 409, json: {detail: "Model busy"}}), {times: 1});
  await model.selectOption(other);
  await toast(page, /Model switch failed.*Model busy/);
  assert.equal(await model.inputValue(), active);
  assert.equal(await page.inputValue("#side-model-select"), active);

  // Hold a second run open so a fast server cannot hide the pending state.
  const speed = "**/api/local-ai/speedtest?*";
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route(speed, async route => {
    await pending;
    await route.fulfill({status: 503, json: {detail: "Model offline"}});
  }, {times: 1});
  const buttons = ["#run-speedtest-btn", "#side-speedtest-btn"];
  const labels = await Promise.all(buttons.map(id => page.textContent(id)));
  await page.click(buttons[0]);
  try {
    assert.equal(await page.textContent("#speedtest-badge"), "Running");
    await visibleText(page, "#speedtest-headline", /Running/);
    assert.match(await page.textContent("#side-speed-result"), /Running/);
    for (const id of buttons) {
      assert.ok(await page.isDisabled(id));
      assert.match(await page.textContent(id), /Running/);
    }
    assert.equal(await page.locator("#speedtest-bars > *").count(), 0);
  } finally { release(); }
  await visibleText(page, "#speedtest-badge", "Failed");
  assert.equal(await page.textContent("#speedtest-headline"), "Throughput test failed");
  for (const id of ["#speedtest-meta", "#side-speed-result"]) assert.match(await page.textContent(id), /Model offline/);
  assert.ok(await page.isHidden("#connection-error"));
  for (const [i, id] of buttons.entries()) {
    assert.ok(await page.isEnabled(id));
    assert.equal(await page.textContent(id), labels[i]);
  }

  await page.click("#tab-btn-constellation");
  // Reselect the node to clear any success toast from the earlier wake check.
  await page.click('.const-node[data-node-id="gaming-pc"]');
  assert.ok(await page.isHidden("#wol-toast"));
  await page.route("**/api/fleet/wol?*", route => route.abort(), {times: 1});
  await page.click("#wol-device-btn");
  await toast(page, /Wake-on-LAN failed.*connection/);
  const [wake] = await Promise.all([
    page.waitForResponse(res => res.request().method() === "POST" && new URL(res.url()).pathname === "/api/fleet/wol"),
    page.click("#wol-device-btn"),
  ]);
  assert.ok(wake.ok());
  assert.equal((await wake.json()).ok, true);
  await visibleText(page, "#wol-toast", "Magic packet dispatched to windows-pc (Demo dry-run)");
  await page.locator("#deck-toast").waitFor({state: "hidden", timeout: 5000});
  await page.waitForSelector("#connection-error", {state: "hidden"});

  await page.click("#tab-btn-services");
  await page.route("**/api/services/*/action?*", route =>
    route.fulfill({status: 409, json: {detail: "Service busy"}}), {times: 1});
  await page.locator("#services-grid [data-act=health]").first().click();
  await toast(page, "Service busy");
  await visibleText(page, "#service-toast", "Service busy");
  console.log("Model rollback, throughput running/failure, wake and service feedback passed.");
}

export async function verifyIdle(page) {
  await page.route("**/api/local-ai?*", route => route.fulfill({json: {
    mode: "live", configured: true, reachable: true, model: {name: "Lab model"},
    performance: {gen_tps: 4.2, draft_accept_pct: 23.3, metrics_source: "speedtest",
      metrics_filled: ["gen_tps", "draft_accept_pct"]},
  }}));
  await page.click("#tab-btn-local-ai");
  await visibleText(page, "#kpi-gen-tps", "4.2");
  assert.equal(await page.textContent("#kpi-draft-pct"), "23.3%");
  for (const id of ["#side-model-select", "#local-ai-model-select"]) {
    assert.equal(await page.textContent(id + " option:checked"), "Lab model");
    assert.ok(await page.isDisabled(id));
  }
  for (const id of ["#side-gen-tps", "#side-draft-pct"]) {
    assert.match(await page.getAttribute(id, "title"), /latest throughput test/);
  }
}

export async function verifyReadOnly(browser, url) {
  const page = await browser.newPage();
  await page.clock.install();
  await page.goto(url);
  await visibleText(page, "#mode-label", "Read-only demo");
  const badge = page.locator("#fleet-grid .device-key-warning");
  await badge.click();
  await page.clock.fastForward(3 * 3600000);
  assert.equal(await page.textContent("#fleet-grid .device-last-seen"), "Last seen 3h ago");
  await page.clock.fastForward(4 * 86400000);
  assert.equal(await page.textContent("#fleet-grid .device-last-seen"), "Last seen 4d ago");
  assert.equal(await badge.textContent(), "Key expired");
  assert.equal(await page.textContent("#cmd-device-times .device-key-warning"), "Key expired — re-authenticate on device");
  await page.click("#cmd-close-btn");
  await page.click("#tab-btn-files");
  for (const id of ["quick-upload-btn", "nodehq-upload-btn", "clipboard-push-btn", "clipboard-pull-btn",
    "run-speedtest-btn", "side-speedtest-btn", "wol-device-btn", "clipboard-paste", "transfer-pick-btn"]) {
    assert.ok(await page.isDisabled("#" + id), id);
    assert.match(await page.getAttribute("#" + id, "title") || "", /read-only demo/i, id);
  }
  await page.close();
  console.log("Hosted read-only controls passed.");
}

async function verifyClipboard(page) {
  const input = "#clipboard-input";
  await page.fill(input, "unsent draft");
  await page.click("#clipboard-pull-btn");
  await toast(page, "No clipboard items yet");
  const api = "**/api/clipboard?*";
  await page.route(api, route => route.fulfill({status: 400, json: {detail: "Clipboard full"}}));
  await page.click("#clipboard-push-btn");
  await toast(page, "Clipboard full");
  assert.ok(await page.isEnabled("#clipboard-push-btn"));
  await page.click("#clipboard-pull-btn");
  await toast(page, /load the clipboard/);
  await visibleText(page, "#clipboard-history [role=status]", "Clipboard unavailable");
  assert.equal(await page.inputValue(input), "unsent draft");
  await page.unroute(api);
  await page.route(api, route => route.request().method() === "POST" ? route.abort() : route.continue());
  await page.click("#clipboard-push-btn");
  await toast(page, /send.*connection/i);
  assert.equal(await page.inputValue(input), "unsent draft");
  assert.ok(await page.isEnabled("#clipboard-push-btn"));
  await page.unroute(api);

  const body = "sample ".repeat(20) + "end of clip";
  await page.fill(input, body);
  await page.click("#clipboard-push-btn");
  await visibleText(page, ".clip-latest .clip-preview", "end of clip");
  assert.ok(await page.isHidden(".clip-status"));
  await page.click("#clipboard-pull-btn");
  await page.waitForFunction(text => document.querySelector("#clipboard-input").value === text, body);
  // Exercise the fallback in browsers without navigator.clipboard.
  await page.evaluate(() => Object.defineProperty(navigator, "clipboard", {configurable: true, value: undefined}));
  await page.click(".clip-latest .clip-copy");
  await toast(page, "Copied");
  await page.evaluate(() => delete navigator.clipboard);
  assert.equal(await page.evaluate(() => navigator.clipboard.readText()), body);
}

async function verifyTransfers(page) {
  const file = name => ({name, mimeType: "text/plain", buffer: Buffer.from("sample text")});
  assert.equal(await page.locator('#transfer-dropzone[role=button]').count(), 0);
  assert.equal(await page.getAttribute("#transfer-list", "aria-live"), null);
  await page.evaluate(() => Object.defineProperty(crypto, "subtle", {configurable: true, value: undefined}));
  await page.setInputFiles("#transfer-file-input", file("sample.txt"));
  await visibleText(page, "#transfer-live[role=status]", "sample.txt completed");
  await page.evaluate(() => delete crypto.subtle);
  await page.locator(".file-row").getByText("sample.txt").click();
  await visibleText(page, "#preview-content", "sample text");

  // Failed cancellation must preserve the row and transfer ID for retry.
  await page.route("**/api/transfers/*/chunks/*", route =>
    route.fulfill({status: 400, json: {detail: "Chunk rejected"}}), {times: 1});
  await page.setInputFiles("#transfer-file-input", file("retry.txt"));
  await visibleText(page, "#transfer-list", "Chunk rejected");
  await page.route("**/api/transfers/*", route =>
    route.fulfill({status: 503, json: {detail: "Unavailable"}}), {times: 1});
  const retry = page.locator(".tx-row").filter({hasText: "retry.txt"});
  async function cancel() {
    const [response] = await Promise.all([
      page.waitForResponse(res => res.request().method() === "DELETE" &&
        new URL(res.url()).pathname.startsWith("/api/transfers/")),
      retry.getByText("Cancel", {exact: true}).click(),
    ]);
    const path = new URL(response.url()).pathname;
    assert.match(path, /^\/api\/transfers\/[^/]+$/);
    return {response, id: path.split("/").at(-1)};
  }
  const failed = await cancel();
  assert.equal(failed.response.status(), 503);
  await retry.getByText("Try Cancel again").waitFor({state: "visible", timeout: 5000});
  assert.ok(await retry.isVisible());
  const retried = await cancel();
  assert.equal(retried.id, failed.id);
  assert.ok(retried.response.ok());
  await retry.waitFor({state: "detached"});
}

async function verifyPreview(page) {
  const row = page.locator(".file-row").getByText("sample.txt");
  for (const failure of ["http", "network"]) {
    await row.click();
    await page.waitForSelector("#preview-download:visible");
    await page.route("**/api/files/preview?*", route => failure === "http"
      ? route.fulfill({status: 404, json: {detail: "File gone"}}) : route.abort(), {times: 1});
    await row.click();
    await visibleText(page, "#preview-title", "Preview unavailable");
    assert.match(await page.textContent("#preview-meta"), failure === "http" ? /File gone/ : /connection/);
    assert.match(await page.textContent("#preview-content"), /could not be previewed/);
    assert.ok(await page.isHidden("#preview-download"));
    assert.equal(await page.getAttribute("#preview-download", "href"), null);
  }
  await row.click();
  await visibleText(page, "#preview-content", "sample text");
}

async function verifyLiveKeyWindow(browser, url, days, screenshot, checkWidth) {
  const mobile = days === 0;
  const page = await browser.newPage({
    viewport: mobile ? {width: 390, height: 844} : {width: 1440, height: 900},
    hasTouch: mobile, isMobile: mobile, timezoneId: "America/Denver",
    extraHTTPHeaders: {"Tailscale-User-Login": "operator@example.test"},
  });
  const start = Date.parse("2026-06-01T12:00:00Z");
  const iso = seconds => new Date(start + seconds * 1000).toISOString();
  // The browser is three minutes fast. Only the server can decide when
  // the warning window opens, and its clock advances between snapshots.
  await page.clock.install({time: new Date(start + 180000)});
  let elapsed = 0;
  await page.route("**/api/fleet?demo=0", route => route.fulfill({json: {
    mode: "live", updated_at: start / 1000 + elapsed,
    devices: [
      {id: "lab", name: "Lab", status: elapsed >= 60 ? "online" : "offline",
        last_seen: iso(-890), key_expiry: iso(elapsed >= 60 ? 90 * 86400 : 30 + days * 86400),
        key_expiry_warning: elapsed === 30, key_expired: days === 0 && elapsed === 30},
      {id: "soon", name: "Soon", status: "online", key_expiry: iso(120), key_expiry_warning: days > 0},
      {id: "expired", name: "Expired", status: "online", key_expiry: null,
        key_expired: true, key_expiry_warning: true},
    ],
  }}));
  await page.goto(url);
  const lab = '[data-device-id="lab"]';
  await visibleText(page, lab + " .device-last-seen", "Last seen 14m ago");
  if (days > 0) {
    assert.equal(await page.textContent('[data-device-id="soon"] .device-key-warning'), "Key expires in under an hour");
  }
  const warning = lab + " .device-key-warning";
  const detail = "#cmd-device-times .device-key-warning";
  assert.equal(await page.locator(warning).count(), 0);
  if (mobile) await page.tap(lab + " .hw-name");
  else await page.locator(lab + " [data-menu-device]").press("Enter");
  await page.waitForSelector("#cmd-device-times .device-key-schedule");
  assert.equal(await page.locator(detail).count(), 0);
  await page.fill("#cmd-filter-input", "copy");
  await page.clock.fastForward(15000);
  assert.equal(await page.textContent("#cmd-device-times .device-last-seen"), "Last seen 15m ago");
  elapsed = 30;
  await page.clock.fastForward(15000);
  const expected = days ? "Key expires in 7 days" : "Key expired";
  await visibleText(page, warning, expected);
  await visibleText(page, detail, days ? expected : "Key expired — re-authenticate on device");
  assert.equal(await page.inputValue("#cmd-filter-input"), "copy");
  assert.equal(await page.locator("#cmd-device-times .device-time-absolute").count(), 2);
  await checkWidth(page, "key warning window " + days);
  await screenshot(page, "live-key-window-" + days + ".png");
  // The peer comes back online with a renewed key while details are open.
  elapsed = 60;
  await page.clock.fastForward(30000);
  await page.waitForSelector("#cmd-device-times .device-key-schedule");
  assert.equal(await page.locator(warning).count(), 0);
  assert.equal(await page.locator(detail).count(), 0);
  assert.equal(await page.locator(".device-last-seen").count(), 0);
  await page.click("#cmd-close-btn");
  await page.click('[data-device-id="expired"] .device-key-warning');
  await page.clock.fastForward(15000);
  assert.equal(await page.textContent(detail), "Key expired — re-authenticate on device");
  assert.equal(await page.locator("#cmd-device-times .device-time-absolute").count(), 0);
  if (!mobile) {
    await page.click("#cmd-close-btn");
    const qr = page.locator(lab + " .hw-qr");
    await qr.press("Enter");
    await page.waitForSelector(".qr-sheet[open]");
    await page.clock.fastForward(30000);
    await page.keyboard.press("Escape");
    await page.waitForSelector(".qr-sheet", {state: "hidden"});
    assert.ok(await qr.evaluate(el => document.activeElement === el));
  }
  await page.close();
}

async function verifyFleetRefresh(browser, url) {
  const page = await browser.newPage({
    viewport: {width: 1440, height: 900},
    extraHTTPHeaders: {"Tailscale-User-Login": "operator@example.test"},
  });
  await page.clock.install();
  const fleet = "**/api/fleet?demo=0";
  const device = {id: "lab", name: "Lab", status: "online", ip: "192.0.2.1"};
  let snapshots = 0;
  await page.route(fleet, route => route.fulfill({json: {
    mode: "live", updated_at: 1780315200 + snapshots,
    devices: [{...device, name: "Lab " + ++snapshots}],
  }}));
  let wakes = 0;
  await page.route("**/api/fleet/wol?*", route => {
    wakes++;
    return route.fulfill({json: {ok: true}});
  });
  await page.goto(url);
  await visibleText(page, ".hw-name", "Lab 1");
  const poll = async () => {
    const next = snapshots + 1;
    await page.clock.fastForward(30000);
    await visibleText(page, ".hw-name", "Lab " + next);
  };

  // A new wake action takes the old first slot. Keep the map selected.
  await page.locator('[data-menu-device="lab"]').press("Enter");
  const selected = page.locator("#cmd-list .selected .cmd-item-title");
  assert.equal(await selected.textContent(), "View on Tailnet Constellation");
  device.wol_eligible = true;
  device.wol_id = "desk";
  await poll();
  assert.match(await page.locator("#cmd-list .cmd-item-title").first().textContent(), /^Wake Lab/);
  assert.equal(await selected.textContent(), "View on Tailnet Constellation");
  await page.keyboard.press("ArrowDown");
  assert.equal(await selected.textContent(), "Copy SSH");
  delete device.ip;
  await poll();
  assert.equal(await selected.count(), 0);
  await page.keyboard.press("Enter");
  assert.ok(await page.isVisible("#cmd-modal"));
  await page.keyboard.press("ArrowDown");
  assert.match(await selected.textContent(), /^Wake Lab/);
  device.wol_id = "other";
  await poll();
  assert.equal(await selected.count(), 0);
  await page.keyboard.press("Enter");
  assert.ok(await page.isVisible("#cmd-modal"));
  assert.equal(wakes, 0);
  await page.keyboard.press("Escape");

  // Quick Actions must also drop a revoked wake target, even with a filter active.
  await page.click("#cmd-open-btn");
  await page.fill("#cmd-filter-input", "wake");
  assert.match(await selected.textContent(), /^Wake Lab/);
  device.wol_eligible = false;
  await poll();
  assert.equal(await page.locator("#cmd-list .cmd-item").count(), 0);
  device.wol_eligible = true;
  await poll();
  assert.equal(await selected.count(), 0);
  await page.keyboard.press("Enter");
  assert.ok(await page.isVisible("#cmd-modal"));
  assert.equal(wakes, 0);
  await page.keyboard.press("Escape");

  // Only an abort can settle the next fleet request.
  const stallNextFleet = () => page.evaluate(() => {
    const original = window.fetch;
    window.fetch = (url, options) => {
      if (!String(url).startsWith("/api/fleet?")) return original(url, options);
      window.fetch = original;
      return new Promise((resolve, reject) => {
        options?.signal?.addEventListener("abort", () => reject(options.signal.reason), {once: true});
      });
    };
  });
  await stallNextFleet();
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await page.clock.fastForward(11000);
  await visibleText(page, "#connection-error", "Connection failed");
  const next = snapshots + 1;
  await page.click("#refresh-btn");
  await visibleText(page, ".hw-name", "Lab " + next);
  assert.ok(await page.isHidden("#connection-error"));
  await poll();

  // Fail an already pending poll while the native dialog owns focus.
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route(fleet, async route => {
    await pending;
    await route.fulfill({status: 503, json: {detail: "Fleet offline"}});
  }, {times: 1});
  const started = page.waitForRequest(fleet);
  await page.clock.fastForward(30000);
  await started;
  const trigger = await page.locator(".hw-qr").elementHandle();
  try {
    await trigger.press("Enter");
    await page.waitForSelector(".qr-sheet[open]");
  } finally { release(); }
  await visibleText(page, "#connection-error", "Fleet offline");
  await page.keyboard.press("Escape");
  await page.waitForSelector(".qr-sheet", {state: "hidden"});
  assert.ok(await trigger.evaluate(el => el.isConnected && document.activeElement === el));
  await poll();
  assert.ok(await page.isHidden("#connection-error"));

  // A manual refresh can time out after the user opens the QR dialog.
  await stallNextFleet();
  await page.click("#refresh-btn");
  const manualTrigger = await page.locator(".hw-qr").elementHandle();
  await manualTrigger.press("Enter");
  await page.waitForSelector(".qr-sheet[open]");
  await page.clock.fastForward(11000);
  await visibleText(page, "#connection-error", "Connection failed");
  await page.keyboard.press("Escape");
  await page.waitForSelector(".qr-sheet", {state: "hidden"});
  assert.ok(await manualTrigger.evaluate(el => el.isConnected && document.activeElement === el));
  await poll();
  assert.ok(await page.isHidden("#connection-error"));
  await page.close();
}

export async function verifyLive(browser, url, screenshot, checkWidth) {
  const setup = await fetch(url);
  assert.ok(setup.ok && (await setup.text()).includes("serve --bg --https=" + new URL(url).port));
  for (const days of [7, 0]) await verifyLiveKeyWindow(browser, url, days, screenshot, checkWidth);
  await verifyFleetRefresh(browser, url);
  for (const width of [1440, 390]) {
    const mobile = width === 390;
    const page = await browser.newPage({
      viewport: {width, height: mobile ? 844 : 900}, hasTouch: mobile, isMobile: mobile,
      extraHTTPHeaders: {"Tailscale-User-Login": "operator@example.test"},
      permissions: ["clipboard-read", "clipboard-write"],
    });
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    page.on("response", response => {
      const path = new URL(response.url()).pathname;
      // Only these deliberate failures are expected during the desktop exercises.
      if (response.status() < 400) return;
      if (!mobile && (
        (path === "/api/clipboard" && response.status() === 400) ||
        (path === "/api/files/preview" && response.status() === 404) ||
        (path.startsWith("/api/transfers/") && [400, 503].includes(response.status()))
      )) return;
      errors.push(response.status() + " " + path);
    });
    const tab = name => page.click(mobile ? '.mobile-bottom-nav [data-tab="' + name + '"]' : "#tab-btn-" + name);
    const [meta] = await Promise.all([
      page.waitForResponse(res => new URL(res.url()).pathname === "/api/meta"),
      page.goto(url),
    ]);
    assert.equal((await meta.json()).demo_mode, false);
    await page.waitForSelector(".hw-qr");
    assert.equal(await page.textContent("#mode-label"), "Live");
    await page.click(".hw-qr");
    const link = await page.textContent(".qr-url");
    assert.equal(link, url + "/#device=lab");
    await page.keyboard.press("Escape");
    await page.goto(link);
    await page.waitForSelector('[data-device-id="lab"].device-deeplink:focus');
    // The card can receive focus before its artwork has decoded.
    await page.locator(".device-deeplink .hw-img").evaluate(img => img.decode());
    await checkWidth(page, "live fleet " + width);
    await screenshot(page, "live-fleet-" + width + ".png");
    const card = await page.locator(".device-deeplink").elementHandle();
    const [refresh] = await Promise.all([
      page.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet"),
      page.click("#refresh-btn"),
    ]);
    assert.equal((await refresh.json()).mode, "live");
    await page.waitForFunction(el => !el.isConnected, card);
    assert.ok(await page.locator("#refresh-btn:focus").count(), "Refresh stole focus back to the linked device");
    await tab("files");
    if (!mobile) {
      await verifyClipboard(page);
      await verifyTransfers(page);
      await verifyPreview(page);
    } else {
      await page.click("#clipboard-pull-btn");
      await page.waitForFunction(() => document.querySelector("#clipboard-input").value.endsWith("end of clip"));
      await page.locator(".file-row").getByText("sample.txt").click();
      await visibleText(page, "#preview-content", "sample text");
    }
    await checkWidth(page, "live files " + width);
    await screenshot(page, "live-files-" + width + ".png");
    await tab("constellation");
    await page.waitForSelector("#constellation-svg .const-node");
    await tab("terminal");
    await page.fill("#term-input", "echo live-check");
    await page.press("#term-input", "Enter");
    await visibleText(page, "#term-output > div", /^live-check$/);
    await tab("screen");
    await visibleText(page, "#screen-unavailable", /disabled/);
    await tab("services");
    await page.waitForSelector("#panel-services.active");
    await tab("connections");
    await page.waitForSelector(".hw-card");
    assert.ok(await page.isHidden("#connection-error"));
    assert.deepEqual(errors, []);
    await page.close();
    console.log("Live loopback browser checks passed at " + width + "px.");
  }
}
