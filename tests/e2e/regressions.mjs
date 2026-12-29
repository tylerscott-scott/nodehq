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
  await page.goto(url);
  await visibleText(page, "#mode-label", "Read-only demo");
  await page.click("#activity-open");
  await page.waitForSelector("#activity-list li");
  assert.ok(await page.isDisabled("#activity-test"));
  assert.ok(await page.isDisabled("#activity-notify"));
  assert.equal(await page.locator("[data-ack]").count(), 0);
  await page.selectOption("#activity-kind", "device");
  await page.selectOption("#activity-device", "mini-pc");
  assert.equal(await page.locator("#activity-list li").count(), 1);
  await page.click("#activity-close");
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

  // Publish a second copy, but hide the successful response from the uploader.
  await page.route("**/api/transfers/*/complete?*", async route => {
    const published = await route.fetch();
    assert.ok(published.ok());
    await route.fulfill({status: 400, json: {detail: "Confirmation unavailable"}});
  }, {times: 1});
  await page.setInputFiles("#transfer-file-input", file("sample.txt"));
  await visibleText(page, "#transfer-live", "sample.txt failed");
  const late = page.locator(".tx-row").filter({hasText: "Confirmation unavailable"});
  await late.getByText("Cancel", {exact: true}).click();
  await visibleText(page, "#transfer-live", "sample.txt completed");
  await visibleText(page, '.tx-row[data-state="done"]', "Saved as sample (2).txt");
  await page.locator(".file-row").getByText("sample (2).txt").waitFor();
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

async function verifyDeepAlertFocus(page, width, screenshot) {
  const events = Array.from({length: 50}, (_, index) => ({
    id: "fixture-" + index, time: 1700000000 - index, device_id: "lab",
    kind: "alert", message: "Disk nearly full", acked: false,
  }));
  const routes = /\/api\/(alerts|timeline)(\/|\?|$)/;
  const respond = route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/ack")) {
      const event = events.find(item => item.id === path.split("/")[3]);
      event.acked = true;
      return route.fulfill({json: {alert: event}});
    }
    return route.fulfill({json: path.endsWith("/alerts")
      ? {mode: "live", config: {}, alerts: events} : {mode: "live", events}});
  };
  await page.route(routes, respond);
  try {
    await page.click("#activity-open");
    await page.selectOption("#activity-kind", "unread");
    const button = index => page.locator('[data-ack="fixture-' + index + '"]');
    for (const [current, next] of [[38, 39], [49, 48]]) {
      await button(current).focus();
      await page.keyboard.press("Enter");
      await page.waitForSelector('[data-ack="fixture-' + next + '"]:focus');
      assert.ok(await button(next).evaluate(el => {
        const viewport = el.closest(".activity-body").getBoundingClientRect();
        const rect = el.getBoundingClientRect();
        return rect.top >= viewport.top && rect.bottom <= viewport.bottom;
      }), "Focused acknowledgement must remain visible");
    }
    await screenshot(page, "activity-scrolled-" + width + ".png");
    await page.keyboard.press("Escape");
    await page.waitForSelector("#activity-open:focus");
  } finally {
    await page.unroute(routes, respond);
  }
}

export async function verifyLive(browser, url, screenshot, checkWidth) {
  const setup = await fetch(url);
  assert.ok(setup.ok && (await setup.text()).includes("serve --bg --https=" + new URL(url).port));
  const preview = await browser.newPage({extraHTTPHeaders: {"Tailscale-User-Login": "operator@example.test"}});
  for (const query of ["demo=true", "demo=0&demo=1", "demo=1&demo=0"]) {
    const activity = endpoint => preview.waitForResponse(res => new URL(res.url()).pathname === "/api/" + endpoint);
    const [alerts] = await Promise.all([activity("alerts"), preview.goto(url + "/?" + query)]);
    const [timeline] = await Promise.all([activity("timeline"), preview.click("#activity-open")]);
    for (const response of [alerts, timeline]) {
      assert.deepEqual(new URL(response.url()).searchParams.getAll("demo"), ["1"], query);
      assert.equal((await response.json()).mode, "demo", query);
    }
    assert.ok(await preview.isDisabled("#activity-test"));
  }
  await preview.close();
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
    // Exercise opt-in and delivery without displaying a real system notification.
    await page.addInitScript(() => {
      window.alertProof = { prompts: 0, messages: [] };
      Object.defineProperty(window, "Notification", {value: {
        permission: "default",
        async requestPermission() {
          window.alertProof.prompts++;
          return this.permission = "granted";
        },
      }});
      Object.defineProperty(navigator, "serviceWorker", {value: {
        async register() {
          return { active: true, showNotification: (_, options) => window.alertProof.messages.push(options.body) };
        },
      }});
    });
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
    await page.click("#activity-open");
    assert.equal(await page.evaluate(() => window.alertProof.prompts), 0);
    assert.ok(!await page.isChecked("#activity-notify"));
    await page.check("#activity-notify");
    await page.click("#activity-test");
    await visibleText(page, "#activity-result", "Test alert added to the local feed.");
    await page.waitForFunction(() => window.alertProof.messages.length > 0);
    assert.deepEqual(await page.evaluate(() => window.alertProof), { prompts: 1, messages: ["NodeHQ test alert"] });
    await page.selectOption("#activity-kind", "unread");
    const testRow = page.locator("#activity-list li").filter({hasText: "NodeHQ test alert"});
    await testRow.getByRole("button").waitFor();
    assert.ok(await page.isVisible("#activity-badge"));
    assert.ok(await page.locator("#activity-sheet").evaluate(el =>
      el.matches(":modal") && el.scrollWidth <= el.clientWidth &&
      el.querySelector(".activity-body").scrollWidth <= el.clientWidth));
    await checkWidth(page, "activity " + width);
    await screenshot(page, "activity-" + width + ".png");
    await testRow.getByRole("button").click();
    await testRow.waitFor({state: "detached"});
    await page.keyboard.press("Escape");
    await page.waitForSelector("#activity-open:focus");
    await verifyDeepAlertFocus(page, width, screenshot);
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
