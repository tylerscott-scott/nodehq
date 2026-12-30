import path from "node:path";
import assert from "node:assert/strict";

const visibleText = (page, selector, text) =>
  page.locator(selector).filter({hasText: text}).waitFor({state: "visible", timeout: 5000});
const toast = (page, text) => visibleText(page, "#deck-toast", text);

export async function verifyFeedback(page) {
  const model = page.locator("#local-ai-model-select");
  const active = await model.inputValue();
  const other = (await model.locator("option").evaluateAll(opts => opts.map(o => o.value))).find(id => id !== active);
  assert.ok(active && other);
  const switchUrl = "**/api/local-ai/switch?*";
  await page.route(switchUrl, route =>
    route.fulfill({status: 409, json: {detail: "Model busy"}}), {times: 1});
  await model.selectOption(other);
  await toast(page, /Model switch failed.*Model busy/);
  assert.equal(await model.inputValue(), active);
  assert.equal(await page.inputValue("#side-model-select"), active);

  await page.route(switchUrl, route => route.fulfill({status: 409, body: "Busy"}), {times: 1});
  await model.selectOption(other);
  await toast(page, "Model switch failed: HTTP 409");
  assert.equal(await model.inputValue(), active);
  assert.equal(await page.inputValue("#side-model-select"), active);

  await page.route(switchUrl, route => route.abort(), {times: 1});
  await model.selectOption(other);
  await toast(page, /Model switch failed.*connection.*try again/);
  assert.equal(await model.inputValue(), active);
  assert.equal(await page.inputValue("#side-model-select"), active);
  for (const id of [other, active]) {
    const [response] = await Promise.all([page.waitForResponse(switchUrl), model.selectOption(id)]);
    assert.ok(response.ok());
    assert.equal((await response.json()).active_model.id, id);
    await page.waitForFunction(value => document.querySelector("#side-model-select").value === value, id);
  }

  // Switch for real, but lose the response body. Leave the polling tabs
  // before releasing it so a periodic refresh cannot mask a broken handler.
  for (const [id, body] of [[other, "OK"], [active, "{}"], [other, "null"], [active, "{}"]]) {
    let intercept;
    const heldSwitch = new Promise(resolve => { intercept = resolve; });
    await page.route(switchUrl, intercept, {times: 1});
    await Promise.all([page.waitForRequest(switchUrl), model.selectOption(id)]);
    const route = await heldSwitch;
    await page.click("#tab-btn-services");
    const response = await route.fetch();
    assert.ok(response.ok());
    assert.equal((await response.json()).active_model.id, id);
    const [refresh] = await Promise.all([
      page.waitForResponse("**/api/local-ai?*"),
      route.fulfill({status: 200, body}),
    ]);
    assert.equal((await refresh.json()).models.active_model_id, id);
    await page.waitForFunction(value => document.querySelector("#side-model-select").value === value, id);
    assert.equal(await model.inputValue(), id);
    await Promise.all([page.waitForResponse("**/api/local-ai?*"), page.click("#tab-btn-local-ai")]);
  }

  // Disconnect after a successful run, then retry before checking HTTP errors.
  const speed = "**/api/local-ai/speedtest?*";
  const buttons = ["#run-speedtest-btn", "#side-speedtest-btn"];
  const labels = await Promise.all(buttons.map(id => page.textContent(id)));
  async function checkSpeedFailure(message) {
    await visibleText(page, "#speedtest-badge", "Failed");
    assert.equal(await page.textContent("#speedtest-headline"), "Throughput test failed");
    assert.equal(await page.locator("#speedtest-bars > *").count(), 0);
    for (const id of ["#speedtest-meta", "#side-speed-result"]) assert.match(await page.textContent(id), message);
    for (const [i, id] of buttons.entries()) {
      assert.ok(await page.isEnabled(id));
      assert.equal(await page.textContent(id), labels[i]);
    }
  }
  assert.equal(await page.textContent("#speedtest-badge"), "Complete");
  await page.route(speed, route => route.abort(), {times: 1});
  await page.click(buttons[0]);
  await checkSpeedFailure(/Speed test failed/);
  await page.click(buttons[0]);
  await visibleText(page, "#speedtest-badge", "Complete");
  assert.ok(await page.locator("#speedtest-bars > *").count() > 0);

  // Hold the request open so a fast server cannot hide the pending state.
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route(speed, async route => {
    await pending;
    await route.fulfill({status: 503, json: {detail: "Model offline"}});
  }, {times: 1});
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
  await checkSpeedFailure(/Model offline/);
  assert.ok(await page.isHidden("#connection-error"));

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
  assert.ok(await page.isHidden("#deck-toast"), "Wake retry retained the failure toast");
  await page.locator("#deck-toast").waitFor({state: "hidden", timeout: 5000});
  await page.waitForSelector("#connection-error", {state: "hidden"});
  await page.route("**/api/fleet/wol?*", route =>
    route.fulfill({status: 409, body: "Unavailable"}), {times: 1});
  await page.click("#wol-device-btn");
  await visibleText(page, "#wol-toast", "WoL failed");
  await page.route("**/api/fleet/wol?*", route =>
    route.fulfill({status: 200, contentType: "text/plain", body: "OK"}), {times: 1});
  await page.click("#wol-device-btn");
  await visibleText(page, "#wol-toast", "Wake packet sent");

  const services = "**/api/services?*";
  await Promise.all([page.waitForResponse(services), page.click("#tab-btn-services")]);
  await page.route("**/api/services/*/action?*", route =>
    route.fulfill({status: 409, json: {detail: "Service busy"}}), {times: 1});
  const health = page.locator("#services-grid [data-act=health]").first();
  const previous = await health.elementHandle();
  await health.click();
  await toast(page, "Service busy");
  await visibleText(page, "#service-toast", "Service busy");
  // The error handler refreshes the grid. Exercise the replacement button.
  await page.waitForFunction(button => !button.isConnected, previous);
  const action = "**/api/services/*/action?*";
  let resume;
  const held = new Promise(resolve => { resume = resolve; });
  let requests = 0;
  const holdAction = async route => {
    requests++;
    await held;
    await route.fulfill({status: 200, body: "OK"});
  };
  await page.route(action, holdAction);
  try {
    await Promise.all([page.waitForRequest(action), health.click()]);
    assert.ok(await health.isDisabled());
    await health.dispatchEvent("click");
    const original = await health.elementHandle();
    await page.click("#tab-btn-files");
    await Promise.all([page.waitForResponse(services), page.click("#tab-btn-services")]);
    await page.waitForFunction(button => !button.isConnected, original);
    assert.ok(await health.isDisabled());
    assert.ok(await page.locator("#services-grid .svc-act-btn:enabled").count());
    await health.dispatchEvent("click");
  } finally { resume(); }
  await page.waitForFunction(() => {
    const button = document.querySelector("#services-grid [data-act=health]");
    return button && !button.disabled;
  });
  // Navigating away retires the earlier action's notification.
  assert.ok(await page.isHidden("#deck-toast"), "Service completion restored a message retired by navigation");
  assert.equal(requests, 1);
  assert.ok(await health.isEnabled());

  // A refresh on the same tab also keeps the pending action locked,
  // while a completion on that tab still displays the empty-response fallback.
  let resumeSameTab;
  const sameTabPending = new Promise(resolve => { resumeSameTab = resolve; });
  const sameTabAction = async route => {
    requests++;
    await sameTabPending;
    await route.fulfill({status: 200, body: "OK"});
  };
  await page.unroute(action, holdAction);
  await page.route(action, sameTabAction);
  try {
    await Promise.all([page.waitForRequest(action), health.click()]);
    const original = await health.elementHandle();
    await Promise.all([page.waitForResponse(services), page.click("#tab-btn-services")]);
    await page.waitForFunction(button => !button.isConnected, original);
    assert.ok(await health.isDisabled());
    await health.dispatchEvent("click");
  } finally { resumeSameTab(); }
  await visibleText(page, "#service-toast", "Action complete");
  await page.unroute(action, sameTabAction);
  assert.equal(requests, 2);
  assert.ok(await health.isEnabled());

  await page.route(action, route => route.abort(), {times: 1});
  await health.click();
  await toast(page, /Service action failed.*connection.*try again/);
  assert.ok(await health.isEnabled());
  const [retry] = await Promise.all([page.waitForResponse(action), health.click()]);
  assert.ok(retry.ok());
  const result = await retry.json();
  assert.ok(result.ok && result.message);
  await visibleText(page, "#service-toast", result.message);
  assert.ok(await health.isEnabled());

  await page.route(action, route => route.fulfill({status: 502, body: "Unavailable"}), {times: 1});
  await health.click();
  await toast(page, "Action failed (HTTP 502)");
  await visibleText(page, "#service-toast", "Action failed (HTTP 502)");
  assert.ok(await health.isEnabled());
  console.log("Model rollback, throughput running/failure, wake and service feedback passed.");
  await page.route("**/api/files/list?*", route =>
    route.fulfill({status: 400, body: "Unavailable"}), {times: 1});
  await page.click("#tab-btn-files");
  await visibleText(page, "#files-list", "Could not list this folder (HTTP 400)");
  assert.equal(await page.locator("#files-list .file-row").count(), 0);
  const completed = new Set();
  await verifyUploadErrors(page, completed);
  assert.ok(completed.has(verifyUploadErrors));
}

async function verifyUploadErrors(page, completed) {
  await page.setInputFiles("#nodehq-file-input", {name: "empty.txt", mimeType: "text/plain", buffer: Buffer.alloc(0)});
  const init = "**/api/files/upload/init?*";
  const unavailable = route => route.fulfill({status: 502, contentType: "text/plain", body: "Unavailable"});
  async function checkFailure(message) {
    await page.click("#nodehq-upload-btn");
    await visibleText(page, "#upload-feedback", message);
    assert.equal(await page.textContent("#upload-status-badge"), "Failed");
    assert.ok(await page.isEnabled("#nodehq-upload-btn"));
  }
  await page.route(init, unavailable, {times: 1});
  await checkFailure("Upload init failed");
  await page.route(init, route => route.fulfill({json: {upload_id: "sample"}}), {times: 1});
  await page.route("**/api/files/upload/complete?*", unavailable, {times: 1});
  await checkFailure("Completion failed");
  completed.add(verifyUploadErrors);
}

export async function verifyIdle(page, tab = name => page.click("#tab-btn-" + name)) {
  const performance = {gen_tps: 4.2, draft_accept_pct: 23.3, metrics_source: "speedtest",
    metrics_filled: ["gen_tps", "draft_accept_pct"]};
  await page.route("**/api/local-ai?*", route => route.fulfill({json: {
    mode: "live", configured: true, reachable: true, model: {name: "Lab model"}, performance,
  }}));
  await tab("local-ai");
  await visibleText(page, "#kpi-gen-tps", "4.2");
  assert.equal(await page.textContent("#kpi-draft-pct"), "23.3%");
  for (const id of ["#side-model-select", "#local-ai-model-select"]) {
    assert.equal(await page.textContent(id + " option:checked"), "Lab model");
    assert.ok(await page.isDisabled(id));
  }
  for (const id of ["#side-gen-tps", "#side-draft-pct"]) {
    assert.match(await page.getAttribute(id, "title"), /latest throughput test/);
  }
  const subtitle = page.locator("#side-prompt-tps");
  assert.equal(await subtitle.textContent(), "Lab model");
  assert.equal(await subtitle.getAttribute("title"), "");

  async function checkReading(fields, text, fromTest, fromRun = [], cached = []) {
    Object.assign(performance, fields);
    await tab("local-ai");
    await page.waitForFunction(value => document.querySelector("#side-prompt-tps").textContent === value, text);
    for (const field of ["gen-tps", "prompt-tps", "draft-pct"]) {
      const title = await page.getAttribute("#side-" + field, "title");
      const expected = fromTest.includes(field) ? "From the latest throughput test"
        : fromRun.includes(field) ? "From the last generation"
        : cached.includes(field) ? "From an earlier reading" : "";
      assert.equal(title, expected, field);
    }
  }
  await checkReading({peak_tps: 9}, "Peak 9.0 tok/s", ["gen-tps", "prompt-tps", "draft-pct"]);
  await checkReading({prompt_tps: 123}, "123 t/s prefill", ["gen-tps", "draft-pct"]);
  await checkReading({prompt_tps: 75, metrics_filled: ["prompt_tps"]}, "75 t/s prefill", ["prompt-tps"]);

  // A generation-only poll leaves the test's prefill, draft and higher peak intact.
  await checkReading({prompt_tps: 80, metrics_filled: ["gen_tps", "prompt_tps", "draft_accept_pct"]},
    "80 t/s prefill", ["gen-tps", "prompt-tps", "draft-pct"]);
  await checkReading({gen_tps: 8, prompt_tps: null, draft_accept_pct: null, peak_tps: null,
    metrics_filled: [], metrics_source: null}, "Lab model", []);
  assert.equal(await page.locator("#side-reading-sources").evaluate(el => el.hidden), true);
  await checkReading({prompt_tps: 80, draft_accept_pct: 23.3, peak_tps: 9, metrics_source: "mixed",
    metrics_filled: ["gen_tps", "prompt_tps", "draft_accept_pct"],
    metrics_sources: {gen_tps: "last_run", prompt_tps: "speedtest", draft_accept_pct: "speedtest", peak_tps: "speedtest"}},
    "80 t/s prefill", ["prompt-tps", "draft-pct"], ["gen-tps"]);
  assert.equal(await page.textContent("#side-gen-tps"), "8.0 tok/s");
  assert.equal(await page.textContent("#side-draft-pct"), "23.3%");
  await checkReading({prompt_tps: null, metrics_filled: ["gen_tps", "draft_accept_pct"]},
    "Peak 9.0 tok/s", ["prompt-tps", "draft-pct"], ["gen-tps"]);
  // The second run supplies only generation speed. Other readings predate it.
  const previous = {gen_tps: "last_run", prompt_tps: "cached", draft_accept_pct: "cached", peak_tps: "cached"};
  await checkReading({prompt_tps: 90, draft_accept_pct: 50, peak_tps: 12, metrics_sources: previous,
    metrics_filled: ["gen_tps", "prompt_tps", "draft_accept_pct"]},
    "90 t/s prefill", [], ["gen-tps"], ["prompt-tps", "draft-pct"]);
  await tab("connections");
  const summary = page.locator("#side-reading-sources summary");
  // Phones and tablets hide the sidebar; the main view shows the same sources.
  const sidebarVisible = page.viewportSize().width > 640;
  if (sidebarVisible) {
    await summary.press("Enter");
    await visibleText(page, "#side-prompt-tps-source", "Prefill from an earlier reading");
    await visibleText(page, "#side-draft-pct-source", "Draft acceptance from an earlier reading");
    await visibleText(page, "#side-gen-tps-source", "Speed from the last generation");
    await summary.click();
    assert.ok(await page.isHidden("#side-gen-tps-source"));
  }
  if (!sidebarVisible) {
    await tab("local-ai");
    await visibleText(page, "#kpi-prompt-tps-source", "From an earlier reading");
    await visibleText(page, "#kpi-draft-pct-source", "From an earlier reading");
    await visibleText(page, "#kpi-gen-tps-source", "From the last generation");
  }
  await checkReading({prompt_tps: null, metrics_filled: ["gen_tps", "draft_accept_pct"]},
    "Peak 12.0 tok/s", [], ["gen-tps"], ["prompt-tps", "draft-pct"]);

  // A live counter ratio and its idle fallback are never a single run.
  const counters = {gen_tps: 40, prompt_tps: 200, draft_accept_pct: 13, peak_tps: null};
  const fields = ["gen-tps", "prompt-tps", "draft-pct"];
  await checkReading({...counters, metrics_source: "cached",
    metrics_sources: {gen_tps: "cached", prompt_tps: "cached", draft_accept_pct: "cached"},
    metrics_filled: ["gen_tps", "prompt_tps", "draft_accept_pct"]},
    "200 t/s prefill", [], [], fields);
  for (const field of fields) await visibleText(page, "#kpi-" + field + "-source", "From an earlier reading");
  Object.assign(performance, {metrics_filled: [], metrics_source: null,
    metrics_sources: {gen_tps: "aggregate", prompt_tps: "aggregate", draft_accept_pct: "aggregate"}});
  await tab("local-ai");
  for (const field of fields) {
    await visibleText(page, "#kpi-" + field + "-source", "From server totals");
    assert.equal(await page.getAttribute("#side-" + field, "title"), "From server totals");
  }
  await tab("connections");
  if (sidebarVisible) {
    await summary.click();
    for (const field of fields) await visibleText(page, "#side-" + field + "-source", "from server totals");
    await summary.click();

  } else {
    await tab("local-ai");
    for (const field of fields) await visibleText(page, "#kpi-" + field + "-source", "From server totals");
  }

  // A reachable server can lose model metadata after a valid selection.
  await page.route("**/api/local-ai?*", route => route.fulfill({json: {
    mode: "live", configured: true, reachable: true, model: {name: "llama-server model"},
    models: {models: [], switch_supported: false},
  }}));
  await tab("local-ai");
  await visibleText(page, "#kpi-gen-tps", "—");
  for (const field of fields) assert.ok(await page.isHidden("#kpi-" + field + "-source"));
  for (const id of ["#side-model-select", "#local-ai-model-select"]) {
    assert.equal(await page.locator(id + " option").count(), 0);
    assert.equal(await page.inputValue(id), "");
    assert.ok(await page.isDisabled(id));
  }
}

export async function verifyReadOnly(browser, url) {
  for (const [label, viewport, mobile] of [
    ["1440x900", {width: 1440, height: 900}, false],
    ["390x844", {width: 390, height: 844}, true],
  ]) {
    const context = await browser.newContext({
      viewport,
      deviceScaleFactor: 2,
      hasTouch: mobile,
      isMobile: mobile,
    });
    const page = await context.newPage();
    const consoleErrors = [];
    const pageErrors = [];
    const failedRequests = [];
    const badResponses = [];
    const webSockets = [];
    page.on("console", msg => { if (msg.type() === "error") consoleErrors.push(msg.text()); });
    page.on("pageerror", err => pageErrors.push(String(err)));
    page.on("requestfailed", req => failedRequests.push(req.url() + " " + (req.failure()?.errorText || "")));
    page.on("response", res => { if (res.status() >= 400) badResponses.push(res.status() + " " + res.url()); });
    page.on("websocket", ws => webSockets.push(ws.url()));

    await page.goto(url, {waitUntil: "networkidle"});
    await visibleText(page, "#mode-label", "Read-only demo");
    const tabSel = name => mobile ? `.mobile-bottom-nav [data-tab="${name}"]` : `#tab-btn-${name}`;

    for (const tab of ["connections", "local-ai", "constellation", "terminal", "files", "screen", "services"]) {
      await page.click(tabSel(tab));
      await page.waitForSelector(`#panel-${tab}.active`);
      if (tab === "terminal") {
        await visibleText(page, "#term-demo-notice", /Terminal is turned off in the read-only demo/);
        assert.ok(await page.locator("#term-live-layout").isHidden(), `Live terminal layout should be hidden (${label})`);
        assert.ok(await page.locator("#term-input").isHidden(), `Terminal input should be hidden (${label})`);
        const href = await page.getAttribute("#term-demo-install-link", "href");
        assert.equal(href, "https://github.com/tylerscott-scott/nodehq#quick-start-30-seconds");
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1);
        assert.equal(overflow, false, `Horizontal overflow on read-only terminal (${label})`);
      }
      if (tab === "files" && !mobile) {
        for (const id of ["quick-upload-btn", "nodehq-upload-btn", "clipboard-push-btn", "clipboard-pull-btn",
          "run-speedtest-btn", "side-speedtest-btn", "wol-device-btn", "clipboard-paste", "transfer-pick-btn"]) {
          assert.ok(await page.isDisabled("#" + id), id);
          assert.match(await page.getAttribute("#" + id, "title") || "", /read-only demo/i, id);
        }
      }
    }

    assert.deepEqual(webSockets, [], `Unexpected WebSockets in read-only demo (${label}): ${webSockets.join(", ")}`);
    assert.deepEqual(consoleErrors, [], `Console errors in read-only demo (${label}): ${consoleErrors.join("; ")}`);
    assert.deepEqual(pageErrors, [], `Page errors in read-only demo (${label}): ${pageErrors.join("; ")}`);
    assert.deepEqual(failedRequests, [], `Failed requests in read-only demo (${label}): ${failedRequests.join("; ")}`);
    assert.deepEqual(badResponses, [], `HTTP error responses in read-only demo (${label}): ${badResponses.join("; ")}`);
    await context.close();
  }
  console.log("Hosted read-only controls and clean demo tabs passed.");
}

async function verifyClipboard(page, completed) {
  const input = "#clipboard-input";
  await page.fill(input, "unsent draft");
  await page.click("#clipboard-pull-btn");
  await toast(page, "No clipboard items yet");
  const api = "**/api/clipboard?*";
  await page.route(api, fixtureFailure(400, "Clipboard full"));
  await page.click("#clipboard-push-btn");
  await toast(page, "Clipboard full");
  assert.equal(await page.inputValue(input), "unsent draft");
  assert.ok(await page.isEnabled("#clipboard-push-btn"));
  await page.click("#clipboard-pull-btn");
  await toast(page, /load the clipboard/);
  await visibleText(page, "#clipboard-history [role=status]", "Clipboard unavailable");
  assert.equal(await page.inputValue(input), "unsent draft");
  await page.unroute(api);
  await page.route(api, route => route.fulfill({status: 400, body: "Unavailable", headers: expectedFailure}));
  await page.click("#clipboard-push-btn");
  await toast(page, /update the clipboard/);
  assert.equal(await page.inputValue(input), "unsent draft");
  await page.unroute(api);
  await page.route(api, route => route.request().method() === "POST" ? route.abort() : route.continue());
  await page.click("#clipboard-push-btn");
  await toast(page, /send.*connection/i);
  assert.equal(await page.inputValue(input), "unsent draft");
  assert.ok(await page.isEnabled("#clipboard-push-btn"));
  await page.unroute(api);

  // The preceding Send toast is distinct, so stale Pull feedback cannot pass.
  await page.route(api, route => route.abort());
  await page.click("#clipboard-pull-btn");
  await toast(page, /load the clipboard/);
  await visibleText(page, "#clipboard-history [role=status]", "Clipboard unavailable");
  assert.equal(await page.inputValue(input), "unsent draft");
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

  // Let the scheduled GET fail and recover without Pull or another write.
  await page.fill(input, "new draft");
  await page.route(api, route => route.fulfill({status: 400, json: {detail: "Unavailable"}, headers: expectedFailure}));
  await visibleText(page, "#clipboard-history > .clip-status[role=status]", "Clipboard unavailable");
  assert.equal(await page.textContent(".clip-latest .clip-preview"), body);
  assert.equal(await page.inputValue(input), "new draft");
  await page.unroute(api);
  const recovered = await page.waitForResponse(api, {timeout: 5000});
  assert.ok(recovered.ok());
  await page.locator(".clip-status").waitFor({state: "detached", timeout: 5000});
  assert.equal(await page.textContent(".clip-latest .clip-preview"), body);
  assert.equal(await page.inputValue(input), "new draft");
  completed.add(verifyClipboard);
}

async function verifyTransfers(page, completed) {
  const file = name => ({name, mimeType: "text/plain", buffer: Buffer.from("sample text")});
  assert.ok(await page.locator("#transfer-dropzone").evaluate(el => el.tabIndex < 0));
  assert.equal(await page.locator('#transfer-dropzone[role=button]').count(), 0);
  assert.equal(await page.getAttribute("#transfer-list", "aria-live"), null);
  await page.evaluate(() => Object.defineProperty(crypto, "subtle", {configurable: true, value: undefined}));
  await page.setInputFiles("#transfer-file-input", file("sample.txt"));
  await visibleText(page, "#transfer-live[role=status]", "sample.txt completed");
  await page.evaluate(() => delete crypto.subtle);
  await page.locator(".file-row").getByText("sample.txt").click();
  await visibleText(page, "#preview-content", "sample text");
  assert.equal(await page.textContent("#preview-content"), "sample text");
  const href = await page.getAttribute("#preview-download", "href");
  const download = await page.request.get(new URL(href, page.url()).href);
  assert.ok(download.ok());
  assert.equal(await download.text(), "sample text");

  // Failed cancellation must preserve the row and transfer ID for retry.
  await page.route("**/api/transfers/*/chunks/*", fixtureFailure(400, "Chunk rejected"), {times: 1});
  await page.setInputFiles("#transfer-file-input", file("retry.txt"));
  await visibleText(page, "#transfer-list", "Chunk rejected");
  await page.route("**/api/transfers/*", fixtureFailure(503, "Unavailable"), {times: 1});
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
  completed.add(verifyTransfers);
}

async function verifyPreview(page, completed) {
  const row = page.locator(".file-row").getByText("sample.txt");
  for (const failure of ["http", "unreadable", "network"]) {
    await row.click();
    await page.waitForSelector("#preview-download:visible");
    await page.route("**/api/files/preview?*", route => {
      if (failure === "network") return route.abort();
      if (failure === "unreadable") return route.fulfill({status: 404, body: "Unavailable", headers: expectedFailure});
      return fixtureFailure(404, "File gone")(route);
    }, {times: 1});
    await row.click();
    await visibleText(page, "#preview-title", "Preview unavailable");
    const messages = {http: /File gone/, unreadable: /HTTP 404/, network: /connection/};
    assert.match(await page.textContent("#preview-meta"), messages[failure]);
    assert.match(await page.textContent("#preview-content"), /could not be previewed/);
    assert.ok(await page.isHidden("#preview-download"));
    assert.equal(await page.getAttribute("#preview-download", "href"), null);
  }
  await row.click();
  await visibleText(page, "#preview-content", "sample text");
  assert.ok(await page.isVisible("#preview-download"));
  assert.match(await page.getAttribute("#preview-download", "href"), /path=sample\.txt/);
  completed.add(verifyPreview);
}

const expectedFailure = {"X-Fixture-Failure": "expected"};
export const fixtureFailure = (status, detail) => route => route.fulfill({
  status, json: {detail}, headers: {"X-Fixture-Failure": "expected"},
});

// Notification lifetime must not decide whether completed actions update state.
async function verifyDelayedCompletion(page) {
  const mobile = (page.viewportSize()?.width || 1440) <= 768;
  const tab = name => page.click(mobile ? '.mobile-bottom-nav [data-tab="' + name + '"]' : "#tab-btn-" + name);
  const api = "**/api/clipboard?*";
  for (const newerDraft of [false, true]) {
    let release, reached;
    const held = new Promise(resolve => { release = resolve; });
    const started = new Promise(resolve => { reached = resolve; });
    const handler = async route => {
      if (route.request().method() !== "POST") return route.continue();
      reached();
      await held;
      await route.fulfill({status: 200, json: {ok: true}});
    };
    await page.route(api, handler);
    try {
      await page.fill("#clipboard-input", "Delayed clipboard item");
      await page.click("#clipboard-push-btn");
      await started;
      await tab("connections");
      if (newerDraft) {
        await tab("files");
        await page.fill("#clipboard-input", "Newer unsent draft");
      }
      release();
      await page.waitForFunction(() => !document.querySelector("#clipboard-push-btn").disabled);
      if (!newerDraft) {
        assert.equal(await page.inputValue("#clipboard-input"), "", "A sent clip remained after changing tabs");
        assert.ok(await page.isHidden("#deck-toast"), "Delayed clipboard result appeared on another tab");
        await tab("files");
      } else {
        assert.equal(await page.inputValue("#clipboard-input"), "Newer unsent draft");
      }
    } finally {
      release();
      await page.unroute(api, handler);
    }
  }
  await page.fill("#clipboard-input", "");

  const preview = "**/api/files/preview?*";
  let release, reached;
  const held = new Promise(resolve => { release = resolve; });
  const started = new Promise(resolve => { reached = resolve; });
  const handler = async route => {
    reached();
    await held;
    await route.fulfill({json: {name: "Delayed preview", content: "Completed preview", is_binary: false}});
  };
  const original = await page.textContent("#preview-title");
  await page.route(preview, handler);
  try {
    await page.locator('.file-row[data-path="sample.txt"]').click();
    await started;
    await page.click(".clip-latest .clip-copy");
    await toast(page, "Copied");
    release();
    await visibleText(page, "#preview-title", "Delayed preview");
    assert.equal(await page.textContent("#preview-content"), "Completed preview");
    await toast(page, "Copied");
  } finally {
    release();
    await page.unroute(preview, handler);
  }
  // Restore the preview that the preceding test opened.
  await page.locator('.file-row[data-path="sample.txt"]').click();
  await page.waitForFunction(title => document.querySelector("#preview-title").textContent === title, original);
}

async function verifyClipboardEditorRaces(page) {
  const mobile = (page.viewportSize()?.width || 1440) <= 768;
  const tab = name => page.click(mobile ? '.mobile-bottom-nav [data-tab="' + name + '"]' : "#tab-btn-" + name);
  const editor = page.locator("#clipboard-editor");
  const draft = editor.locator("textarea");
  let hold = null;
  const pending = [];
  const defer = method => {
    const h = {method};
    h.held = new Promise(resolve => { h.release = resolve; });
    h.started = new Promise(resolve => { h.reached = resolve; });
    hold = h;
    pending.push(h);
    return h;
  };
  let pulled = "";
  const pattern = u => u.pathname === "/api/clipboard" || u.pathname.startsWith("/api/clipboard/");
  const handler = async route => {
    const req = route.request();
    if (req.method() === "GET") {
      const resp = await route.fetch();
      const data = await resp.json();
      const clip = data.history[0];
      assert.ok(clip);
      const pinned = {...clip, pinned: true, ttl_expires_at: null, updated_at: -1};
      data.history = [pinned, ...data.history.slice(1)];
      pulled = "Pulled clipboard text";
      data.latest = {...(data.latest || {}), sensitive: false, text: pulled};
      if (hold?.method === "GET" && req.frame() === page.mainFrame()) {
        const h = hold; hold = null;
        h.reached(); await h.held;
      }
      return route.fulfill({response: resp, json: data});
    }
    if (req.method() === "PUT") {
      const h = hold; hold = null;
      assert.ok(h && h.method === "PUT");
      h.reached(); await h.held;
      if (h.fail) return route.abort();
      return route.fulfill({status: 200, json: {ok: true}});
    }
    return route.continue();
  };
  const open = async text => {
    await page.locator("#clipboard-history .clip-edit").first().click();
    await editor.waitFor({state: "visible"});
    if (text !== undefined) await draft.fill(text);
  };
  const cancel = async () => {
    await page.click("#clip-cancel");
    await editor.waitFor({state: "hidden"});
  };
  const saved = async () => {
    await page.waitForFunction(() => !document.querySelector("#clip-save").disabled);
    await page.waitForTimeout(100);
  };
  await page.route(pattern, handler);
  try {
    // Show the existing clip as pinned without changing stored data.
    await tab("connections"); await tab("files");
    await page.locator("#clipboard-history .clip-edit").first().waitFor();

    await open("Submitted edit");
    let h = defer("PUT");
    await page.click("#clip-save"); await h.started;
    await draft.fill("Newer unsaved edit");
    h.release(); await saved();
    assert.ok(await editor.evaluate(e => e.open), "Save closed the editor over a newer edit");
    assert.equal(await draft.inputValue(), "Newer unsaved edit");

    // Saving the remaining text closes the same editor normally.
    h = defer("PUT");
    await page.click("#clip-save"); await h.started;
    h.release(); await saved();
    await editor.waitFor({state: "hidden"});

    for (const fail of [false, true]) {
      await open("Original editor");
      h = defer("PUT"); h.fail = fail;
      await page.click("#clip-save"); await h.started;
      await cancel();
      await open("Reopened editor draft");
      h.release(); await saved();
      assert.ok(await editor.evaluate(e => e.open), "Late save closed a reopened editor");
      assert.equal(await draft.inputValue(), "Reopened editor draft");
      assert.equal(await editor.locator('[role="alert"]').textContent(), "");
      if (fail) {
        h = defer("PUT"); h.fail = true;
        await page.click("#clip-save"); await h.started;
        h.release(); await saved();
        assert.match(await editor.locator('[role="alert"]').textContent(), /Failed to fetch|fetch|network|Couldn.t/i);
      }
      await cancel();
    }

    // Another notification does not discard a pending pull or paste.
    const copy = () => page.locator("#clipboard-history .clip-copy").first().click();
    await page.fill("#clipboard-input", "");
    h = defer("GET");
    await page.click("#clipboard-pull-btn"); await h.started;
    await copy(); await toast(page, "Copied");
    h.release();
    await page.waitForFunction(text => document.querySelector("#clipboard-input").value === text, pulled);

    await page.fill("#clipboard-input", "");
    h = defer("GET");
    await page.click("#clipboard-pull-btn"); await h.started;
    await page.fill("#clipboard-input", "Typed during pull");
    const pullDone = page.waitForResponse(r => r.request().method() === "GET" && new URL(r.url()).pathname === "/api/clipboard");
    h.release(); await pullDone;
    await page.waitForTimeout(100);
    assert.equal(await page.inputValue("#clipboard-input"), "Typed during pull");

    // A pull still fills the input after switching tabs, unless the user typed newer text.
    for (const [newer, returnEarly] of [[false, false], [false, true], [true, false]]) {
      await page.fill("#clipboard-input", "");
      h = defer("GET");
      await page.click("#clipboard-pull-btn"); await h.started;
      await tab("connections");
      if (returnEarly) await tab("files");
      if (newer) {
        await tab("files");
        await page.fill("#clipboard-input", "Typed after leaving");
        await tab("connections");
      }
      h.release();
      const expected = newer ? "Typed after leaving" : pulled;
      await page.waitForFunction(text => document.querySelector("#clipboard-input").value === text, expected);
      assert.notEqual(await page.evaluate(() => document.activeElement?.id), "clipboard-input",
        "Delayed pull moved focus after navigation");
      if (!returnEarly && !newer) {
        assert.equal(await page.locator("#panel-connections").evaluate(e => e.classList.contains("active")), true);
      }
      if (!returnEarly) await tab("files");
    }

    await page.evaluate(() => {
      window.__clipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, "clipboard");
      Object.defineProperty(navigator, "clipboard", {configurable: true, value: {
        writeText: async () => {},
        readText: () => new Promise(resolve => { window.__releasePaste = resolve; }),
      }});
    });
    try {
      for (const newer of [false, true]) {
        await page.fill("#clipboard-input", "");
        await page.click("#clipboard-paste");
        await page.waitForFunction(() => typeof window.__releasePaste === "function");
        await tab("connections");
        await tab("files");
        if (newer) await page.fill("#clipboard-input", "Typed during paste");
        else await page.locator("#clipboard-sensitive").focus();
        await page.evaluate(() => { window.__releasePaste("Pasted clipboard text"); delete window.__releasePaste; });
        await page.waitForTimeout(100);
        assert.equal(await page.inputValue("#clipboard-input"), newer ? "Typed during paste" : "Pasted clipboard text");
        assert.equal(await page.evaluate(() => document.activeElement?.id === "clipboard-input"), newer);
      }
    } finally {
      await page.evaluate(() => {
        if (window.__clipboardDescriptor) Object.defineProperty(navigator, "clipboard", window.__clipboardDescriptor);
        else delete navigator.clipboard;
        delete window.__clipboardDescriptor;
        delete window.__releasePaste;
      });
    }
    await page.fill("#clipboard-input", "");
  } finally {
    for (const h of pending) h.release();
    await page.unroute(pattern, handler);
    await tab("connections"); await tab("files");
  }
}

// Each caller starts with an isolated live share and empty clipboard.
export async function verifyLiveFiles(page, completed = new Set()) {
  await verifyClipboard(page, completed);
  await verifyTransfers(page, completed);
  await verifyPreview(page, completed);
  assert.deepEqual(completed, new Set([verifyClipboard, verifyTransfers, verifyPreview]));
  await verifyDelayedCompletion(page);
  await verifyClipboardEditorRaces(page);
}

export async function verifySetup(url) {
  const setup = await fetch(url);
  assert.ok(setup.ok && (await setup.text()).includes("serve --bg --https=" + new URL(url).port));
}

export async function verifyLinkedRefresh(page, width, screenshot, checkWidth) {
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
}

export async function verifyLiveCommand(page) {
  await page.fill("#term-input", "echo live-check");
  await page.press("#term-input", "Enter");
  await visibleText(page, "#term-output > div", /^live-check$/);
}

export async function verifyLive(browser, url, screenshot, checkWidth) {
  const completed = new Set();
  await verifySetup(url);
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
    await verifyLinkedRefresh(page, width, screenshot, checkWidth);
    await tab("files");
    if (!mobile) {
      await verifyLiveFiles(page, completed);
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
    await verifyConstellationLayout(page, "live-" + width);
    await tab("terminal");
    assert.ok(await page.locator("#term-demo-notice").isHidden(), "Demo notice must stay hidden in live mode");
    assert.ok(await page.locator("#term-live-layout").isVisible(), "Live terminal must be visible in live mode");
    if (mobile) {
      await page.waitForSelector("#term-mod-bar .mod-btn");
      const input = await page.locator("#term-input").boundingBox();
      const nav = await page.locator(".mobile-bottom-nav").boundingBox();
      assert.ok(input.height >= 44 && input.y >= 0 && input.y + input.height <= nav.y,
        "Live terminal input must be fully visible above the navigation on entry");
    }
    await verifyLiveCommand(page);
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
  assert.deepEqual(completed, new Set([verifyClipboard, verifyTransfers, verifyPreview]));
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
        if (window.configRetry != null) {
          fleet.helpers_pending = ++window.configRetry < 3;
          if (fleet.helpers_pending) delete fleet.devices[1].helper;
          fleet.devices[1].name = "Peer " + window.configRetry;
          return Response.json(fleet);
        }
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

    // A config timeout refreshes the entire fleet. Keep focus on the host
    // action while its neighbor is pending and through the recovery render.
    await page.evaluate(() => { window.configRetry = 0; });
    await page.click("#refresh-btn");
    await page.getByRole("heading", {name: "Peer 1"}).waitFor();
    const options = page.locator(".hw-live [data-menu-device]").first();
    await options.focus();
    for (const [delay, name] of [[5100, "Peer 2"], [10100, "Peer 3"]]) {
      await page.clock.fastForward(delay);
      await page.getByRole("heading", {name}).waitFor({timeout: 2000});
      assert.ok(await options.evaluate(button => button === document.activeElement), "Lost focus at " + width);
    }
    await page.close();
    console.log("Mixed cards, timed-out poll, recovery and delayed responses passed at " + width + "px.");
  }
}

// Exercise the same response transitions on both rails. The mobile runner
// supplies a fresh page because these routes, clock and socket live until close.
export async function verifyLiveRecovery(page, BASE_URL, touch = false) {
  const tab = name => touch ? page.tap('.mob-nav-btn[data-tab="' + name + '"]') : page.click("#tab-btn-" + name);
  // Exercise failure and recovery without connecting the test server to a real tailnet.
  await page.route("**/api/meta", fixtureFailure(401, "Missing identity"));
  if (touch) await page.goto(BASE_URL);
  else await page.reload();
  await page.waitForSelector("#connection-error");
  assert.match(await page.textContent("#connection-error"), /401.*Missing identity/);
  assert.ok(await page.locator("#mode-dot.dot-gray").count());
  assert.ok(await page.locator("#panel-connections").isHidden());
  assert.ok(await page.locator("#tab-btn-local-ai").isHidden());
  if (touch) {
    assert.ok(await page.locator(".mobile-bottom-nav").isHidden());
    assert.equal(await page.locator('[data-tab="local-ai"]:visible').count(), 0);
  }
  await page.unroute("**/api/meta");
  await page.route("**/api/meta", route => route.fulfill({ json: { demo_mode: false, local_ai_configured: true, screen_control_enabled: false } }));
  await page.route("**/api/fleet?*", fixtureFailure(503, "No authentication credentials configured"));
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
  await tab("constellation");
  await page.waitForSelector("#constellation-empty");
  assert.ok(await page.locator("#constellation-svg").isHidden());
  assert.ok(await page.locator("#side-model-select").isDisabled());
  await tab("services");
  await page.waitForSelector("#services-grid [data-act=health]");
  assert.equal(await page.locator("#services-grid [data-act=restart]").count(), 0);
  await tab("local-ai");
  await page.waitForFunction(() => document.querySelector("#kpi-gen-tps").textContent === "—");
  assert.equal(await page.locator("#local-ai-chart").getByText(/Baseline/).count(), 0);
  assert.equal(await page.textContent("#kpi-ctx-tokens"), "— / — tokens");
  assert.equal(await page.textContent("#kpi-draft-pct"), "N/A");
  assert.equal(await page.textContent("#kpi-ttft"), "");
  assert.ok(await page.locator("#job-blender").isHidden());
  await verifyIdle(page, tab);
  await page.route("**/api/services?*", fixtureFailure(500, "Service probe failed"));
  await tab("services");
  await page.waitForFunction(() => document.querySelector("#connection-message").textContent.includes("Service probe failed"));
  await page.unroute("**/api/services?*");
  await page.route("**/api/services?*", route => route.fulfill({ json: {
    services: ["unreachable", "not configured"].map(status => ({ name: "Example", status }))
  } }));
  await tab("services");
  await page.waitForFunction(() => document.querySelector("#services-grid").textContent.includes("unreachable"));
  assert.equal(await page.locator("#services-grid .badge-mint").count(), 0);
  await visibleText(page, "#services-grid", "not configured");
  assert.ok(await page.isHidden("#connection-error"));
  await page.route("**/api/files/list?*", fixtureFailure(500, "Directory unavailable"));
  await tab("files");
  await page.waitForFunction(() => document.querySelector("#connection-message").textContent.includes("Directory unavailable"));
  await page.locator("#files-list").getByText("Directory unavailable").waitFor();
  await page.unroute("**/api/files/list?*");
  await tab("files");
  await page.waitForSelector("#connection-error", { state: "hidden" });
  await page.waitForSelector("#files-list .file-row");
  await page.route("**/api/screen/info?*", route => route.fulfill({ json: { snapshot_enabled: false } }));
  let snapshots = 0;
  page.on("request", req => { if (new URL(req.url()).pathname === "/api/screen/snapshot") snapshots++; });
  await tab("screen");
  assert.match(await page.textContent("#screen-unavailable"), /NODEHQ_ENABLE_SCREEN_CONTROL=1/);
  assert.ok(await page.locator("#screen-refresh-btn").isDisabled());
  assert.equal(snapshots, 0);
  const socketPromise = page.waitForEvent("websocket");
  await tab("terminal");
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
  await page.routeWebSocket("**/ws/terminal?*", ws => {
    ws.send(JSON.stringify({ type: "attached", session: "example", mode: "tmux", host: "localhost" }));
    for (const lines of [["immediate"], ["immediate", "late-output-marker"]]) {
      ws.send(JSON.stringify({ type: "snapshot", session: "example", lines }));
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
  await tab("screen");
  await page.clock.runFor(3100);
  assert.equal(snapshots, 0);
  assert.ok(await page.locator("#connection-error").isHidden());
  // A running tab can outlive a host configuration change.
  await page.unroute("**/api/screen/info?*");
  await page.route("**/api/screen/info?*", route => route.fulfill({ json: { snapshot_enabled: true } }));
  await page.route("**/api/screen/snapshot?*", route => route.fulfill({
    status: 403, headers: { "X-Screen-Status": "disabled", "X-Fixture-Failure": "expected" }, json: { detail: "Disabled by configuration" }
  }));
  const disabledSnapshot = page.waitForResponse(res => new URL(res.url()).pathname === "/api/screen/snapshot");
  await tab("screen");
  await disabledSnapshot;
  await page.waitForFunction(() => document.querySelector("#screen-refresh-btn").disabled);
  await page.clock.runFor(4000);
  assert.equal(snapshots, 1);
  assert.ok(await page.locator("#connection-error").isHidden());
  await page.unroute("**/api/screen/snapshot?*");
  await page.route("**/api/screen/snapshot?*", fixtureFailure(403, "Forbidden identity"));
  await tab("screen");
  await page.waitForFunction(() => document.querySelector("#connection-message").textContent.includes("Forbidden identity"));
  await tab("terminal");
  await page.waitForSelector("#panel-terminal.active");
  await visibleText(page, "#connection-error", /403.*Forbidden identity/);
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
}

export async function screenshot(page, filename, dir) {
  const options = { path: path.join(dir, filename) };
  try {
    await page.screenshot(options);
  } catch (error) {
    if (!error.message.includes("Page.captureScreenshot") || !error.message.includes("Unable to capture screenshot")) throw error;
    await page.screenshot(options);
  }
}

export async function assertNoHorizontalOverflow(page, label) {
  const metrics = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  assert.ok(
    metrics.scrollWidth <= metrics.clientWidth + 1,
    `Horizontal overflow on ${label}: scrollWidth=${metrics.scrollWidth} > clientWidth=${metrics.clientWidth}`
  );
}

export async function verifyConstellationLayout(page, label) {
  await page.waitForSelector("#constellation-svg .const-node");
  const issues = await page.evaluate((ctxLabel) => {
    const svg = document.getElementById("constellation-svg");
    const vb = svg.viewBox.baseVal;
    const box = (el) => {
      const b = el.getBBox();
      return { x: b.x, y: b.y, w: b.width, h: b.height };
    };
    const overlap = (a, b, pad = 0) =>
      !(a.x + a.w + pad <= b.x || b.x + b.w + pad <= a.x || a.y + a.h + pad <= b.y || b.y + b.h + pad <= a.y);
    const circleHit = (c, rc, pad = 0) => {
      const nx = Math.max(rc.x, Math.min(c.x, rc.x + rc.w));
      const ny = Math.max(rc.y, Math.min(c.y, rc.y + rc.h));
      const dx = c.x - nx;
      const dy = c.y - ny;
      return dx * dx + dy * dy < (c.r + pad) * (c.r + pad);
    };
    const nodes = [...svg.querySelectorAll(".const-node")].map((g) => {
      const d = g.querySelector(".const-node-disc");
      return {
        id: g.dataset.nodeId,
        circle: { x: +d.getAttribute("cx"), y: +d.getAttribute("cy"), r: +d.getAttribute("r") },
        title: box(g.querySelector(".const-node-title")),
        sub: box(g.querySelector(".const-node-sub")),
      };
    });
    const pills = [...svg.querySelectorAll(".const-pill")].map((g) => ({
      to: g.dataset.linkTo,
      text: g.querySelector(".const-pill-text").textContent,
      bg: box(g.querySelector(".const-pill-bg")),
      txt: box(g.querySelector(".const-pill-text")),
    }));
    const found = [];
    for (const node of svg.querySelectorAll(".const-node")) {
      if (node.textContent.trim() !== node.getAttribute("aria-label")) {
        found.push(ctxLabel + ": map button text does not match accessible name for " + node.dataset.nodeId);
      }
    }
    for (const p of pills) {
      if (p.bg.x < 0 || p.bg.y < 0 || p.bg.x + p.bg.w > vb.width || p.bg.y + p.bg.h > vb.height) {
        found.push(`${ctxLabel}: pill ${p.to} (${p.text}) clipped outside viewBox`);
      }
      if (p.txt.w > p.bg.w - 4) {
        found.push(`${ctxLabel}: pill ${p.to} (${p.text}) text overflows pill box`);
      }
      for (const n of nodes) {
        if (circleHit(n.circle, p.bg, 2)) found.push(`${ctxLabel}: pill ${p.to} hits circle ${n.id}`);
        if (overlap(p.bg, n.title, 4)) found.push(`${ctxLabel}: pill ${p.to} hits title ${n.id}`);
        if (overlap(p.bg, n.sub, 4)) found.push(`${ctxLabel}: pill ${p.to} hits sub ${n.id}`);
      }
    }
    for (let i = 0; i < pills.length; i++) {
      for (let j = i + 1; j < pills.length; j++) {
        if (overlap(pills[i].bg, pills[j].bg, 2)) {
          found.push(`${ctxLabel}: pill ${pills[i].to} hits pill ${pills[j].to}`);
        }
      }
    }
    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const a = nodes[i], b = nodes[j];
        if (
          overlap(a.title, b.title, 2) ||
          overlap(a.title, b.sub, 2) ||
          overlap(a.sub, b.title, 2) ||
          overlap(a.sub, b.sub, 2)
        ) {
          found.push(`${ctxLabel}: device labels ${a.id} and ${b.id} overlap`);
        }
        if (
          circleHit(a.circle, b.title, 1) ||
          circleHit(a.circle, b.sub, 1) ||
          circleHit(b.circle, a.title, 1) ||
          circleHit(b.circle, a.sub, 1)
        ) {
          found.push(`${ctxLabel}: device label hits circle (${a.id}/${b.id})`);
        }
      }
    }
    const hub = nodes.find((n) => n.id === "workstation");
    const ipadPill = pills.find((p) => p.to === "ipad");
    if (hub && ipadPill) {
      const gap = ipadPill.bg.y - (hub.sub.y + hub.sub.h);
      if (gap < 16) {
        found.push(`${ctxLabel}: Direct · 25ms pill only ${gap.toFixed(1)}px below Mac Studio label`);
      }
    }
    return found;
  }, label);
  assert.deepEqual(issues, [], issues.join("; "));
}

export async function verifyMobileLandscape(browser, BASE_URL) {
  const configs = [
    { name: "568x320", width: 568, height: 320, insets: { top: 0, bottom: 0, left: 0, right: 0 } },
    { name: "844x390", width: 844, height: 390, insets: { top: 0, bottom: 21, left: 59, right: 59 } },
    { name: "430x932", width: 430, height: 932, insets: { top: 59, bottom: 34, left: 0, right: 0 } },
  ];
  for (const cfg of configs) {
    const ctx = await browser.newContext({
      viewport: { width: cfg.width, height: cfg.height },
      deviceScaleFactor: 2,
      hasTouch: true,
      isMobile: true,
      permissions: ["clipboard-read", "clipboard-write"],
    });
    const page = await ctx.newPage();
    const cdp = await ctx.newCDPSession(page);
    await cdp.send("Emulation.setSafeAreaInsetsOverride", { insets: cfg.insets });
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

    await page.goto(`${BASE_URL}/`, { waitUntil: "networkidle" });
    await page.waitForSelector(".hw-card");
    for (const tab of ["connections", "local-ai", "constellation", "terminal", "files", "screen", "services"]) {
      await page.click(`.mobile-bottom-nav [data-tab="${tab}"]`);
      await page.waitForSelector(`#panel-${tab}.active`);
      if (tab === "constellation") {
        await verifyConstellationLayout(page, `demo-${cfg.name}`);
        await page.tap("#wol-device-btn");
        await page.waitForSelector("#wol-toast:visible");
        const toast = await page.locator("#wol-toast").boundingBox();
        const nav = await page.locator(".mobile-bottom-nav").boundingBox();
        assert.ok(toast.y >= 0 && toast.y + toast.height <= nav.y, "Wake notice covered by navigation");
      }
      await assertNoHorizontalOverflow(page, `${tab}-${cfg.name}`);
      const issues = await page.evaluate(({ insets, tab }) => {
        const out = [];
        const vw = window.innerWidth, vh = window.innerHeight;
        const rail = document.querySelector(".left-rail");
        if (rail && getComputedStyle(rail).display !== "none") out.push("left-rail visible in mobile shell");
        const nav = document.querySelector(".mobile-bottom-nav");
        const nb = nav.getBoundingClientRect();
        if (nb.height <= 0) out.push("mobile-bottom-nav hidden");
        if (insets.bottom && nb.bottom > vh - insets.bottom + 1) out.push("bottom-nav enters home bar");
        if (insets.left && nb.left < insets.left - 1) out.push("bottom-nav enters left notch");
        if (insets.right && nb.right > vw - insets.right + 1) out.push("bottom-nav enters right notch");
        const brand = document.querySelector(".topbar .brand-logo").getBoundingClientRect();
        const right = document.querySelector(".topbar-right").getBoundingClientRect();
        if (insets.top && brand.top < insets.top - 1) out.push("topbar enters top notch");
        if (insets.left && brand.left < insets.left - 1) out.push("topbar enters left notch");
        if (insets.right && right.right > vw - insets.right + 1) out.push("topbar enters right notch");
        const body = document.querySelector(".deck-body");
        const panel = document.querySelector(`#panel-${tab}.active`);
        if (tab === "terminal") {
          const cta = document.getElementById("term-demo-install-link");
          const cr = cta?.getBoundingClientRect();
          if (!cr || cr.height < 43.5 || cr.top < 0 || cr.bottom > Math.min(body.getBoundingClientRect().bottom, nb.top) + 1) {
            out.push(`terminal demo CTA clipped or below nav (${cr?.top?.toFixed(0)}..${cr?.bottom?.toFixed(0)} vs nav ${nb.top.toFixed(0)})`);
          }
        }
        const prev = body.scrollTop;
        body.scrollTop = body.scrollHeight;
        if (panel.getBoundingClientRect().bottom > Math.min(body.getBoundingClientRect().bottom, nb.top) + 2) {
          out.push(`${tab} covered by bottom nav`);
        }
        body.scrollTop = prev;
        for (const el of document.querySelectorAll('button, a[href], select, textarea, input:not([type="checkbox"]):not([type="radio"]):not(.tx-file-input), [role="button"]')) {
          if (!el.getClientRects().length || !el.checkVisibility?.({ opacityProperty: true, visibilityProperty: true })) continue;
          const dlg = el.closest("dialog");
          if (dlg && !dlg.open) continue;
          const r = el.classList.contains("const-node") ? el.querySelector(".const-hit")?.getBoundingClientRect() : el.getBoundingClientRect();
          if (!r || r.width < 43.5 || r.height < 43.5) {
            out.push(`tap target <44px: ${el.id || el.className} (${r?.width?.toFixed(0)}x${r?.height?.toFixed(0)})`);
          }
        }
        return out;
      }, { insets: cfg.insets, tab });
      assert.deepEqual(issues, [], `${cfg.name} ${tab}: ${issues.join("; ")}`);
    }
    assert.deepEqual(errors, [], `${cfg.name} console/page errors: ${errors.join("; ")}`);
    await ctx.close();
  }
  console.log("Mobile landscape 568x320, 844x390 and portrait 430x932 checks passed.");
}

export async function verifyMobileModals(browser, BASE_URL) {
  const ctx = await browser.newContext({
    viewport: { width: 844, height: 390 },
    deviceScaleFactor: 2,
    hasTouch: true,
    isMobile: true,
    permissions: ["clipboard-read", "clipboard-write"],
  });
  const page = await ctx.newPage();
  const cdp = await ctx.newCDPSession(page);
  const insets = { top: 0, bottom: 21, left: 59, right: 59 };
  await cdp.send("Emulation.setSafeAreaInsetsOverride", { insets });
  await page.goto(`${BASE_URL}/`, { waitUntil: "networkidle" });
  await page.waitForSelector(".hw-card");

  // 1. QR share modal fits inside 844x390 without clipping its heading or QR code and closes cleanly.
  await page.locator("#fleet-grid .hw-qr").first().click();
  const qr = page.locator(".qr-sheet:modal");
  await qr.waitFor();
  await qr.evaluate((el) => Promise.all(el.getAnimations().map((a) => a.finished)));
  const qrCheck = await qr.evaluate((el, insets) => {
    const r = el.getBoundingClientRect();
    const h = el.querySelector("h1").getBoundingClientRect();
    const tile = el.querySelector(".qr-tile").getBoundingClientRect();
    const btn = el.querySelector(".qr-copy").getBoundingClientRect();
    return {
      fitsX: r.left >= insets.left - 1 && r.right <= window.innerWidth - insets.right + 1,
      fitsY: r.top >= 0 && r.bottom <= window.innerHeight + 1,
      headingVisible: h.top >= r.top - 1 && h.top >= 0,
      tileVisible: tile.top >= r.top - 1 && tile.bottom <= r.bottom + 1,
      btnVisible: btn.bottom <= r.bottom + 1 && btn.height >= 44,
    };
  }, insets);
  assert.deepEqual(qrCheck, { fitsX: true, fitsY: true, headingVisible: true, tileVisible: true, btnVisible: true });
  await qr.getByRole("button", { name: "Close" }).click();
  await qr.waitFor({ state: "hidden" });

  // 2. Quick Actions sheet scrolls inside safe-area bounds and closes cleanly.
  await page.click("#mob-bottom-search-btn");
  const cmd = page.locator("#cmd-modal:modal");
  await cmd.waitFor();
  const cmdCheck = await cmd.evaluate((dlg, insets) => {
    const sheet = dlg.querySelector(".cmd-sheet");
    const list = dlg.querySelector("#cmd-list");
    const sr = sheet.getBoundingClientRect();
    return {
      fitsX: sr.left >= insets.left - 1 && sr.right <= window.innerWidth - insets.right + 1,
      fitsY: sr.top >= 0 && sr.bottom <= window.innerHeight + 1,
      scrollable: list.scrollHeight > list.clientHeight && ["auto", "scroll"].includes(getComputedStyle(list).overflowY),
    };
  }, insets);
  assert.deepEqual(cmdCheck, { fitsX: true, fitsY: true, scrollable: true });
  await page.click("#cmd-close-btn");
  await cmd.waitFor({ state: "hidden" });

  // 3. Clipboard editor modal has viewport scroll bounds and closes cleanly.
  await page.click('.mobile-bottom-nav [data-tab="files"]');
  await page.waitForSelector("#panel-files.active");
  // The first render reconciles any open editor against the pinned clips.
  await page.waitForSelector("#clipboard-history > :not(.clip-status)", {state: "attached"});
  await page.evaluate(() => document.getElementById("clipboard-editor").showModal());
  const editor = page.locator("#clipboard-editor:modal");
  await editor.waitFor();
  const edCheck = await editor.evaluate((el, insets) => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return {
      fitsX: r.left >= insets.left - 1 && r.right <= window.innerWidth - insets.right + 1,
      fitsY: r.top >= 0 && r.bottom <= window.innerHeight + 1,
      scrollable: ["auto", "scroll"].includes(cs.overflowY),
      contained: cs.overscrollBehaviorY === "contain",
    };
  }, insets);
  assert.deepEqual(edCheck, { fitsX: true, fitsY: true, scrollable: true, contained: true });
  await page.click("#clip-cancel");
  await editor.waitFor({ state: "hidden" });
  await ctx.close();
  console.log("Mobile landscape modal scroll, safe-area and close checks passed.");
}

// Hold individual responses so the older action finishes last, without sleeps.
export async function verifyMobileActions(browser, url) {
  const page = await browser.newPage({ viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const tab = name => page.tap('.mob-nav-btn[data-tab="' + name + '"]');
  async function hold(pattern, method, response) {
    let release, taken = false;
    const waiting = new Promise(resolve => { release = resolve; });
    const pending = page.waitForRequest(r => r.method() === method && pattern.test(r.url()));
    const handler = async route => {
      if (taken || route.request().method() !== method) return route.fallback();
      taken = true;
      await waiting;
      await route.fulfill(response);
    };
    await page.route(pattern, handler);
    return {pending, async finish() {
      const request = await pending;
      const done = page.waitForResponse(r => r.request() === request);
      release();
      await (await done).finished();
      await page.unroute(pattern, handler);
    }};
  }
  try {
    await page.goto(url, {waitUntil: "networkidle"});
    const fleet = await page.evaluate(async () => (await fetch("/api/fleet?demo=1")).json());
    for (const device of fleet.devices) device.wol_eligible = false;
    const refresh = await hold(/\/api\/fleet\?/, "GET", {json: fleet});
    await page.tap("#refresh-btn");
    await refresh.pending;
    await page.tap('[data-menu-device="windows-pc"]');
    await page.focus("#cmd-filter-input");
    await page.keyboard.press("ArrowDown");
    const map = "View on Tailnet Constellation";
    assert.equal(await page.textContent(".cmd-item.selected .cmd-item-title"), map);
    await refresh.finish();
    await page.waitForFunction(() => !document.querySelector("#cmd-list").textContent.includes("Wake "));
    assert.equal(await page.textContent("#cmd-selection"), map + ", 1 of " + await page.locator(".cmd-item").count());
    await page.keyboard.press("Escape");
    await page.reload({waitUntil: "networkidle"});

    await page.tap("#mob-bottom-search-btn");
    await page.fill("#cmd-filter-input", "terminal");
    await page.evaluate(() => { document.querySelector(".cmd-item").checkVisibility = undefined; });
    await page.keyboard.press("Enter");
    assert.deepEqual(errors, []);
    await page.waitForSelector("#term-demo-notice:visible");

    await tab("services");
    const action = await hold(/\/api\/services\/[^/]+\/action\?/, "POST", {status: 500, json: {detail: "Busy"}});
    await page.locator("#services-grid [data-act=health]").first().tap();
    await action.pending;
    await tab("terminal");
    const followup = /\/api\/services\?/;
    await page.route(followup, fixtureFailure(500, "Background refresh failed"));
    const refreshed = page.waitForResponse(followup);
    await action.finish();
    await (await refreshed).finished();
    await page.unroute(followup);
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.ok(await page.isHidden("#connection-error"), "Background Services error covered Terminal");

    await tab("constellation");
    const wake = /\/api\/fleet\/wol\?/;
    const denied = await hold(wake, "POST", {status: 403, json: {detail: "Earlier denial"}});
    await page.tap("#wol-device-btn");
    await denied.pending;
    await page.route(wake, route => route.fulfill({json: {message: "New success"}}), {times: 1});
    await page.tap("#wol-device-btn");
    await visibleText(page, "#wol-toast", "New success");
    await denied.finish();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(await page.textContent("#mode-label"), "Demo");
    assert.ok(await page.isHidden("#connection-error"));

    await tab("files");
    await page.waitForSelector("#clipboard-history > *");
    const api = /\/api\/clipboard\?/;
    const sent = await hold(api, "POST", {json: {ok: true}});
    await page.fill("#clipboard-input", "Sent item");
    await page.tap("#clipboard-push-btn");
    await sent.pending;
    const pulled = await hold(api, "GET", {json: {history: [], latest: {text: "New pull"}}});
    await page.tap("#clipboard-pull-btn");
    await pulled.pending;
    await sent.finish();
    await page.waitForSelector("#clipboard-push-btn:enabled");
    await pulled.finish();
    await page.waitForFunction(() => document.querySelector("#clipboard-input").value === "New pull");
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
}
