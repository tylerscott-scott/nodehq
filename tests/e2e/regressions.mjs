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

export async function verifyLive(browser, url, screenshot, checkWidth) {
  const setup = await fetch(url);
  assert.ok(setup.ok && (await setup.text()).includes("serve --bg --https=" + new URL(url).port));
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

// Use a mixed fleet without exposing the browser to any pairing configuration.
export async function verifyHelperCards(browser, url, screenshot, checkWidth) {
  for (const width of [1440, 390]) {
    const page = await browser.newPage({
      viewport: {width, height: width === 390 ? 844 : 900},
      extraHTTPHeaders: {"Tailscale-User-Login": "operator@example.test"},
    });
    const sample = {state: "live", fresh_ms: 20000, cpu_pct: 23, gpu_pct: 10, ram: {used: 2 ** 30, total: 2 ** 32}, disk: {used: 2 ** 36, total: 2 ** 38}};
    let paired = false;
    await page.route("**/api/fleet?*", async route => {
      const response = await route.fetch();
      const fleet = await response.json();
      const box = {...fleet.devices[0], tier: "primary"};
      const peer = {...box, id: "peer", is_self: false, name: "Peer", hostname: "peer", os: "linux",
        role: "Tailnet Peer", ip: "100.64.10.12", image: "/static/devices/mini-pc.png"};
      // The server says the reading is ten seconds old. The browser is 45s ahead.
      if (paired) peer.helper = {...sample, timestamp: Date.now() / 1000 - 55};
      await route.fulfill({json: {...fleet, devices: [box, peer]}});
    });
    await page.goto(url);
    await page.waitForSelector(".hw-card");
    await page.click('.view-switch-btn[data-view="live"]');
    // With no helper markup and the helper sheet disabled these are main's
    // original Live cards. Preserve the row stretch caused by the peer's actions.
    const measure = baseline => page.evaluate(async baseline => {
      await document.fonts.ready;
      await Promise.all([...document.querySelectorAll(".hw-live img")].map(img => img.decode()));
      const sheet = [...document.styleSheets].find(s => s.href?.endsWith("/helper-stats.css"));
      sheet.disabled = baseline;
      const result = [...document.querySelectorAll(".hw-live")].map(card => ({
        height: card.offsetHeight,
        actions: [...card.querySelectorAll(".hw-act")].map(button => [button.offsetLeft, button.offsetTop]),
      }));
      sheet.disabled = false;
      return result;
    }, baseline);
    const before = await measure(true);
    assert.deepEqual(await measure(false), before, "Unpaired Live layout at " + width);
    assert.notEqual(before[0].actions.length, before[1].actions.length);
    if (width === 1440) assert.ok(before[1].actions.at(-1)[1] > before[1].actions[0][1]);
    await screenshot(page, "unpaired-helpers-" + width + ".png");
    await page.clock.install();
    await page.evaluate(sample => {
      const fetch = window.fetch;
      let polls = 0;
      const stamp = Date.now() / 1000 + 35;
      window.fetch = async (url, options) => {
        if (url !== "/api/fleet/helpers") return fetch(url, options);
        if (++polls === 1) {
          // Headers arrived, but the response body hangs until aborted.
          return {ok: true, json: () => new Promise((resolve, reject) =>
            options.signal.addEventListener("abort", () => reject(options.signal.reason), {once: true}))};
        }
        // Now the browser is 45s behind the server.
        if (polls === 3) {
          return Response.json({peer: {...sample, cpu_pct: 41, timestamp: stamp, fresh_ms: 30000}});
        }
        if (polls === 4) {
          await new Promise(resolve => setTimeout(resolve, 8000));
          return Response.json({peer: {...sample, cpu_pct: 42, timestamp: stamp + 1, fresh_ms: 500}});
        }
        return Response.json({peer: {...sample, cpu_pct: 41, timestamp: stamp}});
      };
    }, sample);
    paired = true;
    await page.click("#refresh-btn");
    const cpu = page.getByRole("meter", {name: "CPU usage"});
    await cpu.waitFor();
    const [after] = await measure(false);
    assert.deepEqual(after, before[0], "Pairing moved the unpaired card at " + width);
    await checkWidth(page, "mixed helper fleet " + width);
    await screenshot(page, "mixed-helpers-" + width + ".png");
    await page.clock.fastForward(1000);
    assert.equal(await page.textContent(".helper-note"), "", "Clock ahead expired a live reading");
    await page.clock.fastForward(9000);
    assert.equal(await page.textContent(".helper-note"), "Helper offline");
    assert.equal(await page.textContent('.helper-stats [role="status"]'), "Peer. Helper offline");
    assert.equal(await cpu.getAttribute("value"), "23");
    await page.clock.fastForward(5100);
    await page.waitForSelector('meter[aria-label="CPU usage"][value="41"]', {timeout: 2000});
    assert.equal(await page.textContent(".helper-note"), "");
    assert.equal(await page.textContent('.helper-stats [role="status"]'), "Peer. Helper live");
    assert.deepEqual((await measure(false))[0], before[0]);
    await page.locator("#fleet-grid").evaluate(grid => { grid.hidden = true; });
    await page.clock.fastForward(18500);
    assert.equal(await page.textContent(".helper-note"), "");
    await page.clock.fastForward(2000);
    assert.equal(await page.textContent(".helper-note"), "Stale");
    await page.locator("#fleet-grid").evaluate(grid => { grid.hidden = false; });
    await page.clock.fastForward(5100);
    assert.equal(await page.textContent(".helper-note"), "Stale", "A repeat extended an expired sample");
    await page.clock.fastForward(5100);
    await page.clock.fastForward(8000);
    await page.waitForSelector('meter[aria-label="CPU usage"][value="42"]', {timeout: 2000});
    assert.equal(await page.textContent(".helper-note"), "Stale", "Time in transit revived a reading");
    // A full fleet refresh also carries cached samples. Hold its response
    // until well past expiry and leave the following poll outstanding.
    await page.evaluate(() => {
      const fetch = window.fetch;
      window.fetch = async (path, options) => {
        if (path === "/api/fleet/helpers") return new Promise(() => {});
        const response = await fetch(path, options);
        if (!String(path).startsWith("/api/fleet?")) return response;
        const fleet = await response.json();
        // Continue the newer clock used by the helper polls above.
        Object.assign(fleet.devices[1].helper, {timestamp: Date.now() / 1000 + 37, fresh_ms: 500, cpu_pct: 43});
        await new Promise(resolve => { window.releaseFleet = resolve; });
        return Response.json(fleet);
      };
    });
    await page.click("#refresh-btn");
    await page.waitForFunction(() => !!window.releaseFleet);
    await page.clock.fastForward(1000);
    await page.evaluate(() => window.releaseFleet());
    await page.waitForSelector('meter[aria-label="CPU usage"][value="43"]', {timeout: 2000});
    assert.equal(await page.textContent(".helper-note"), "Stale", "Fleet refresh reset the deadline");
    await verifyHostExpiry(page);
    await page.close();
    console.log("Mixed cards, timed-out poll, recovery and delayed responses passed at " + width + "px.");
  }
}

// Run under the mixed fleet's controlled clock, at desktop and phone widths.
async function verifyHostExpiry(page) {
  const host = "#live-hardware .hardware-health";
  const view = name => page.click(`.view-switch-btn[data-view="${name}"]`);
  await view("library");
  await page.evaluate(() => {
    const fetch = window.fetch;
    let polls = 0;
    window.fetch = async (url, options) => {
      if (url !== "/api/telemetry/host") return fetch(url, options);
      polls++;
      if (polls === 2) return new Response(null, {status: 503});
      if (polls === 3) return new Promise((resolve, reject) =>
        options.signal.addEventListener("abort", () => reject(options.signal.reason), {once: true}));
      return Response.json({source: "live", instance_id: "expiry", generation: polls,
        smart_status: "healthy", fresh_ms: polls === 1 ? 30000 : 2000});
    };
  });
  await view("live");
  await visibleText(page, host, /Healthy/);
  await page.clock.fastForward(5100);
  await visibleText(page, host, /Host readings unavailable/);
  await view("compact");
  await view("live");
  assert.doesNotMatch(await page.innerText(host), /Healthy/, "Reopened Live revived a failed sample");
  await page.clock.fastForward(3100);
  await page.clock.fastForward(5100);
  await visibleText(page, host, /Healthy/);
  await page.clock.fastForward(2100);
  await visibleText(page, host, /Host readings unavailable/);
}

// Exercise the real Local AI poller, including recovery after an ignored abort.
export async function verifyLocalHardware(browser, url) {
  const page = await browser.newPage();
  await page.clock.install();
  await page.addInitScript(() => {
    const fetch = window.fetch;
    window.scenario = "healthy";
    let generation = 0;
    window.fetch = async (path, options) => {
      if (!String(path).startsWith("/api/local-ai?")) return fetch(path, options);
      if (window.scenario === "failed") return new Response(null, {status: 502});
      if (window.scenario === "stalled") {
        window.stalledSignal = options.signal;
        return {ok: true, json: () => new Promise(() => {})};
      }
      return Response.json({
        mode: "live", configured: true, reachable: true, model: {name: "Lab model"},
        performance: {gen_tps: 31.5, prompt_tps: 101, draft_accept_pct: 75},
        hardware: {source: "live", instance_id: "local", generation: ++generation, smart_status: "healthy",
          fresh_ms: window.scenario === "short" ? 1000 : 30000},
      });
    };
  });
  await page.goto(url);
  await page.click("#tab-btn-local-ai");
  const healthy = () => visibleText(page, "#hw-metrics", /Healthy/);
  const unavailable = () => visibleText(page, "#hw-metrics", /Host readings unavailable/);
  const checkAI = async reachable => {
    await visibleText(page, "#local-ai-status-badge", reachable ? /^Healthy$/ : /^Unreachable$/);
    assert.equal(await page.textContent("#kpi-gen-tps"), reachable ? "31.5" : "—");
    assert.equal(await page.textContent("#side-gen-tps"), reachable ? "31.5 tok/s" : "—");
    assert.equal(await page.textContent("#kpi-prompt-tps"), reachable ? "101.0" : "—");
    assert.equal(await page.textContent("#kpi-draft-pct"), reachable ? "75.0%" : "N/A");
  };
  const poll = async scenario => {
    await page.evaluate(value => { window.scenario = value; }, scenario);
    await page.clock.fastForward(2600);
  };
  await healthy();
  await checkAI(true);
  await poll("failed");
  await unavailable();
  await checkAI(false);
  await poll("short");
  await healthy();
  await page.clock.fastForward(1100);
  await unavailable();
  await checkAI(true);
  await poll("healthy");
  await healthy();
  await poll("stalled");
  await page.waitForFunction(() => !!window.stalledSignal);
  await page.clock.fastForward(3100);
  await unavailable();
  await checkAI(false);
  assert.ok(await page.evaluate(() => window.stalledSignal.aborted));
  await poll("healthy");
  await healthy();
  await checkAI(true);
  await page.close();
}
