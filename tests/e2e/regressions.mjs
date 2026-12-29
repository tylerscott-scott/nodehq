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

function makeDenseTopology(peerCount, nowSec) {
  const nodes = [{
    id: "hub", label: "Studio Hub", hostname: "studio.example.test", ip: "100.64.x.1",
    mac_address: "xx:xx:xx:xx:xx:01", wifi_rssi_dbm: -48, latency_ms: null, latency_updated_at: null,
    sub: "Local Tailscale Host", status: "online", is_hub: true, image: "/static/devices/mac-studio.png",
  }];
  const links = [];
  for (let i = 1; i <= peerCount; i++) {
    const id = "peer-" + i;
    nodes.push({
      id, label: "Peer " + i, hostname: "peer-" + i + ".example.test", ip: "100.64.x." + (10 + i),
      mac_address: "xx:xx:xx:xx:xx:" + String(10 + i).padStart(2, "0"),
      wifi_rssi_dbm: null, latency_ms: i % 3 === 0 ? 95 : 18, latency_updated_at: nowSec,
      sub: "Direct", status: "online", is_hub: false, image: "/static/devices/mini-pc.png",
    });
    links.push({
      from: "hub", to: id, transport: i % 4 === 0 ? "DERP" : "DIRECT", relay: i % 4 === 0 ? "nyc" : null,
      latency_ms: i % 3 === 0 ? 95 : 18, latency_updated_at: nowSec, ping_status: "ok", sparkline: [18, 19],
    });
  }
  return { mode: "live", telemetry_label: "Live", updated_at: nowSec, nodes, links };
}

export async function verifyMapOverlayHardening(browser, baseUrl, checkWidth) {
  // 1. Dense-fleet connector routing (9 peers on desktop 1440px, 16 peers on mobile 390px)
  for (const [width, height, mobile, peerCount] of [[1440, 900, false, 9], [390, 844, true, 16]]) {
    const ctx = await browser.newContext({ viewport: { width, height }, hasTouch: mobile, isMobile: mobile });
    const page = await ctx.newPage();
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/api/fleet/topology?*", route => route.fulfill({
      json: makeDenseTopology(peerCount, Math.floor(Date.now() / 1000)),
    }));
    await page.goto(baseUrl + "/", { waitUntil: "networkidle" });
    await page.click(mobile ? '.mobile-bottom-nav [data-tab="constellation"]' : "#tab-btn-constellation");
    await page.waitForFunction(n => document.querySelectorAll("#constellation-svg .const-node").length === n, peerCount + 1);
    await checkWidth(page, `dense-map-${peerCount}-${width}`);
    const crossings = await page.evaluate(() => {
      const circles = [...document.querySelectorAll("#constellation-svg .const-node")].map(g => {
        const c = g.querySelector(".const-node-disc");
        return { id: g.dataset.nodeId, x: Number(c.getAttribute("cx")), y: Number(c.getAttribute("cy")), r: Number(c.getAttribute("r")) };
      });
      let hits = 0;
      for (const path of document.querySelectorAll("#constellation-svg .const-link")) {
        const from = path.dataset.linkFrom;
        const to = path.dataset.linkTo;
        const total = path.getTotalLength();
        const steps = Math.max(24, Math.ceil(total / 6));
        for (let i = 0; i <= steps; i++) {
          const pt = path.getPointAtLength((total * i) / steps);
          for (const c of circles) {
            if (c.id === from || c.id === to) continue;
            if ((pt.x - c.x) ** 2 + (pt.y - c.y) ** 2 < (c.r + 2) ** 2) { hits++; break; }
          }
        }
      }
      return hits;
    });
    assert.equal(crossings, 0, `Dense ${peerCount}-peer map at ${width}px had ${crossings} circle crossings`);
    assert.deepEqual(errors, []);
    await ctx.close();
  }

  // 2. Auth failure clears cached topology/details & rejects late earlier responses;
  //    30s latency expiry works on Connections and during failed Map refreshes;
  //    IPv6-only compute peers keep Copy SSH while Map IP overlay stays blank.
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    permissions: ["clipboard-read", "clipboard-write"],
  });
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.clock.install();
  const baseSec = Math.floor(await page.evaluate(() => Date.now()) / 1000);

  await page.route("**/api/meta", route => route.fulfill({
    json: { demo_mode: false, local_ai_configured: false, screen_control_enabled: false, read_only: false },
  }));
  await page.route("**/api/fleet?*", route => route.fulfill({
    json: {
      mode: "live", tailnet: "example.test", updated_at: baseSec,
      devices: [
        { id: "self", name: "Host", hostname: "host.example.test", ip: "100.64.x.1", tailscale_ip: "100.64.x.1",
          role: "Local Tailscale Host", os: "macOS", status: "online", status_label: "This host",
          image: "/static/devices/mac-studio.png", is_self: true, latency_ms: null, latency_updated_at: null, tier: "primary" },
        { id: "v6peer", name: "IPv6 Box", hostname: null, ip: null, tailscale_ip: "fd00::2",
          role: "Tailnet Peer", os: "linux", status: "online", status_label: "Direct",
          image: "/static/devices/mini-pc.png", is_self: false, latency_ms: 17, latency_updated_at: baseSec, tier: "primary" },
      ],
    },
  }));

  let topoCall = 0;
  let releaseLate;
  let markLateStarted;
  const latePending = new Promise(resolve => { releaseLate = resolve; });
  const lateStarted = new Promise(resolve => { markLateStarted = resolve; });
  await page.route("**/api/fleet/topology?*", async route => {
    topoCall++;
    if (topoCall === 1) {
      return route.fulfill({
        json: {
          mode: "live", updated_at: baseSec,
          nodes: [
            { id: "self", label: "Host", hostname: "host.example.test", ip: "100.64.x.1", mac_address: "xx:xx:xx:xx:xx:11",
              wifi_rssi_dbm: null, latency_ms: null, latency_updated_at: null, sub: "Local Tailscale Host", status: "online", is_hub: true, image: "/static/devices/mac-studio.png" },
            { id: "v6peer", label: "IPv6 Box", hostname: null, ip: null, mac_address: "xx:xx:xx:xx:xx:22",
              wifi_rssi_dbm: null, latency_ms: 17, latency_updated_at: baseSec, sub: "Direct", status: "online", is_hub: false, image: "/static/devices/mini-pc.png" },
          ],
          links: [{ from: "self", to: "v6peer", transport: "DIRECT", relay: null, latency_ms: 17, latency_updated_at: baseSec, ping_status: "ok", sparkline: [17] }],
        },
      });
    }
    if (topoCall === 2) {
      // Transient 500 during which displayed latency must still expire after 30s.
      return route.fulfill({ status: 500, json: { detail: "Temporary error" } });
    }
    if (topoCall === 3) {
      // Slow earlier authorized response that resolves AFTER the 401 response below.
      markLateStarted();
      await latePending;
      return route.fulfill({
        json: {
          mode: "live", updated_at: baseSec + 40,
          nodes: [
            { id: "self", label: "Stale Host", hostname: "stale.example.test", ip: "100.64.x.99", mac_address: "xx:xx:xx:xx:xx:99",
              wifi_rssi_dbm: null, latency_ms: null, latency_updated_at: null, sub: "Local", status: "online", is_hub: true, image: "/static/devices/mac-studio.png" },
          ],
          links: [],
        },
      });
    }
    return route.fulfill({ status: 401, json: { detail: "Unauthorized" } });
  });

  await page.goto(baseUrl + "/");
  await page.waitForSelector('[data-device-id="v6peer"]');
  await page.click('.view-switch-btn[data-view="live"]');
  await page.waitForSelector('[data-copy-ssh="v6peer"]');
  await visibleText(page, '[data-device-id="v6peer"]', "17 ms");

  // Open Map, confirm IP overlay stays blank for IPv6-only peer, then leave Latency active.
  await page.click("#tab-btn-constellation");
  await page.waitForSelector('.const-node[data-node-id="v6peer"]');
  await page.click('.const-node[data-node-id="v6peer"]');
  assert.equal(await page.textContent("#focus-node-title"), "IPv6 Box");
  const radio = name => page.getByRole("radiogroup", { name: "Map labels" }).getByRole("radio", { name, exact: true });
  await radio("IP").check();
  assert.deepEqual(await page.locator("#constellation-svg .map-label-value").allTextContents(), ["100.64.x.1"]);
  assert.deepEqual(await page.locator("#constellation-svg .const-node-title").allTextContents(), ["Host", "IPv6 Box"]);
  await radio("Latency").check();
  assert.deepEqual(await page.locator("#constellation-svg .map-label-value").allTextContents(), ["17 ms"]);

  // Return to Connections (which does not auto-poll /api/fleet) and advance 31 seconds -> latency expires to "—".
  await Promise.all([
    page.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet" && res.ok()),
    page.click("#tab-btn-connections"),
  ]);
  await page.clock.runFor(31000);
  const cardText = await page.textContent('[data-device-id="v6peer"]');
  assert.ok(!cardText.includes("17 ms"), "Stale fleet latency stayed visible after 30s");

  // Return to Map -> topoCall 2 fails with 500; cached SVG and link list must immediately redraw expired.
  await Promise.all([
    page.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet/topology" && res.status() === 500),
    page.click("#tab-btn-constellation"),
  ]);
  assert.equal(await page.locator("#constellation-svg .map-label-value").count(), 0);
  assert.deepEqual(await page.locator("#constellation-svg .const-node-title").allTextContents(), ["Host", "IPv6 Box"]);
  assert.match(await page.textContent("#constellation-links-list"), /Ping expired/);

  // Trigger topoCall 3 (slow 200) and then topoCall 4 (401); 401 must clear both caches, sidebar, and reject late 200 & its error clear.
  await Promise.all([lateStarted, page.click("#tab-btn-constellation")]);
  await Promise.all([
    page.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet/topology" && res.status() === 401),
    page.click("#tab-btn-constellation"),
  ]);
  await page.waitForSelector("#constellation-empty:not([hidden])");
  assert.equal(await page.locator("#constellation-svg .const-node").count(), 0);
  assert.equal(await page.textContent("#focus-node-title"), "Select a node");
  assert.equal(await page.textContent("#side-tailnet-meta"), "Disconnected");
  assert.equal(await page.locator("#fleet-grid [data-device-id]").count(), 0);
  assert.ok(await page.locator("#connection-error").isVisible());
  assert.match(await page.textContent("#connection-error"), /401/);
  await radio("MAC").check();
  assert.equal(await page.locator("#constellation-svg .const-node-title").count(), 0);
  const lateReply = page.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet/topology" && res.ok());
  releaseLate();
  await lateReply;
  await page.evaluate(() => new Promise(resolve => queueMicrotask(resolve)));
  assert.equal(await page.locator("#constellation-svg .const-node").count(), 0);
  assert.ok(!((await page.textContent("#panel-constellation")) || "").includes("xx:xx:xx:xx:xx:99"));
  assert.ok(await page.locator("#connection-error").isVisible());
  assert.match(await page.textContent("#connection-error"), /401/);
  assert.deepEqual(errors, []);
  await ctx.close();

  // 3. Duplicate peer names focus exact ID; slow >2.5s topology 401 is not discarded by polling;
  //    fleet 401 clears cached topology & device details.
  const ctx3 = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page3 = await ctx3.newPage();
  const errors3 = [];
  page3.on("pageerror", e => errors3.push(e.message));
  await page3.clock.install();
  const sec3 = Math.floor(await page3.evaluate(() => Date.now()) / 1000);
  let fleetMode = "ok";
  let topoMode = "ok";
  let slowTopoCount = 0;
  let releaseSlow401;
  let markSlow401Started;
  const slow401Pending = new Promise(resolve => { releaseSlow401 = resolve; });
  const slow401Started = new Promise(resolve => { markSlow401Started = resolve; });

  await page3.route("**/api/meta", route => route.fulfill({
    json: { demo_mode: false, local_ai_configured: false, screen_control_enabled: false, read_only: false },
  }));
  await page3.route("**/api/fleet?*", route => {
    if (fleetMode === "401") return route.fulfill({ status: 401, json: { detail: "Unauthorized" } });
    return route.fulfill({
      json: {
        mode: "live", tailnet: "example.test", updated_at: sec3,
        devices: [
          { id: "self", name: "Host", hostname: "host.example.test", ip: "100.64.x.1", tailscale_ip: "100.64.x.1",
            role: "Local Tailscale Host", os: "macOS", status: "online", status_label: "This host",
            image: "/static/devices/mac-studio.png", is_self: true, latency_ms: null, latency_updated_at: null, tier: "primary" },
          { id: "nodekey:aaa", name: "worker", hostname: "worker-a.example.test", ip: "100.64.x.2", tailscale_ip: "100.64.x.2",
            role: "Tailnet Peer", os: "linux", status: "online", status_label: "Direct",
            image: "/static/devices/mini-pc.png", is_self: false, latency_ms: null, latency_updated_at: null, tier: "primary" },
          { id: "nodekey:bbb", name: "worker", hostname: "worker-b.example.test", ip: "100.64.x.3", tailscale_ip: "100.64.x.3",
            role: "Tailnet Peer", os: "linux", status: "online", status_label: "DERP nyc",
            image: "/static/devices/mini-pc.png", is_self: false, latency_ms: null, latency_updated_at: null, tier: "primary" },
        ],
      },
    });
  });
  await page3.route("**/api/fleet/topology?*", async route => {
    if (topoMode === "slow401") {
      slowTopoCount++;
      markSlow401Started();
      await slow401Pending;
      return route.fulfill({ status: 401, json: { detail: "Session expired" } });
    }
    if (topoMode === "500") return route.fulfill({ status: 500, json: { detail: "Temporary error" } });
    return route.fulfill({
      json: {
        mode: "live", updated_at: sec3,
        nodes: [
          { id: "self", label: "Host", hostname: "host.example.test", ip: "100.64.x.1", mac_address: "xx:xx:xx:xx:xx:11",
            wifi_rssi_dbm: null, latency_ms: null, latency_updated_at: null, sub: "Local Tailscale Host", status: "online", is_hub: true, image: "/static/devices/mac-studio.png" },
          { id: "nodekey:aaa", label: "worker", hostname: "worker-a.example.test", ip: "100.64.x.2", mac_address: "xx:xx:xx:xx:xx:22",
            wifi_rssi_dbm: null, latency_ms: null, latency_updated_at: null, sub: "Direct", status: "online", is_hub: false, image: "/static/devices/mini-pc.png" },
          { id: "nodekey:bbb", label: "worker", hostname: "worker-b.example.test", ip: "100.64.x.3", mac_address: "xx:xx:xx:xx:xx:33",
            wifi_rssi_dbm: null, latency_ms: null, latency_updated_at: null, sub: "DERP nyc", status: "online", is_hub: false, image: "/static/devices/mini-pc.png" },
        ],
        links: [
          { from: "self", to: "nodekey:aaa", transport: "DIRECT", relay: null, latency_ms: null, latency_updated_at: null, ping_status: "no_ping_yet", sparkline: [] },
          { from: "self", to: "nodekey:bbb", transport: "DERP", relay: "nyc", latency_ms: null, latency_updated_at: null, ping_status: "no_ping_yet", sparkline: [] },
        ],
      },
    });
  });

  await page3.goto(baseUrl + "/");
  await page3.waitForSelector('[data-device-id="nodekey:bbb"]');
  await page3.click('[data-device-id="nodekey:bbb"] [data-menu-device="nodekey:bbb"]');
  await page3.waitForSelector('#cmd-list .cmd-item');
  await Promise.all([
    page3.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet/topology" && res.ok()),
    page3.getByRole("button", { name: /View on Tailnet Constellation/ }).click(),
  ]);
  await page3.clock.runFor(450);
  await page3.waitForSelector('.const-node[data-node-id="nodekey:bbb"].const-node-focus');
  assert.equal(await page3.locator('.const-node[data-node-id="nodekey:aaa"].const-node-focus').count(), 0);
  assert.match(await page3.textContent("#focus-node-sub"), /DERP nyc/);

  // Slow >2.5s topology request must not be overlapped by polling and must still apply its 401.
  topoMode = "slow401";
  await Promise.all([slow401Started, page3.click("#tab-btn-constellation")]);
  await page3.clock.runFor(3500);
  assert.equal(slowTopoCount, 1, "Periodic polling overlapped an in-flight topology request");
  const slow401Reply = page3.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet/topology" && res.status() === 401);
  releaseSlow401();
  await slow401Reply;
  await page3.waitForSelector("#constellation-empty:not([hidden])");
  assert.equal(await page3.locator("#constellation-svg .const-node").count(), 0);
  assert.equal(await page3.textContent("#side-tailnet-meta"), "Disconnected");
  assert.equal(await page3.locator("#fleet-grid [data-device-id]").count(), 0);

  // Repopulate caches, then trigger /api/fleet 401 and prove cached topology is cleared too.
  topoMode = "ok";
  await Promise.all([
    page3.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet/topology" && res.ok()),
    page3.click("#tab-btn-constellation"),
  ]);
  await page3.waitForSelector('.const-node[data-node-id="nodekey:bbb"]');
  fleetMode = "401";
  await Promise.all([
    page3.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet" && res.status() === 401),
    page3.click("#tab-btn-connections"),
  ]);
  assert.equal(await page3.locator("#constellation-svg .const-node").count(), 0);
  assert.equal(await page3.textContent("#side-tailnet-meta"), "Disconnected");
  topoMode = "500";
  await Promise.all([
    page3.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet/topology" && res.status() === 500),
    page3.click("#tab-btn-constellation"),
  ]);
  const radio3 = name => page3.getByRole("radiogroup", { name: "Map labels" }).getByRole("radio", { name, exact: true });
  await radio3("MAC").check();
  assert.equal(await page3.locator("#constellation-svg .const-node").count(), 0);
  assert.equal(await page3.locator("#constellation-svg .const-node-title").count(), 0);
  assert.deepEqual(errors3, []);
  await ctx3.close();
  console.log("Map overlay hardening (dense routing, 401 clear, 30s expiry, IPv6 SSH) passed.");
}
