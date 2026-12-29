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
  await visibleText(page, "#service-toast", "Action complete");
  await page.unroute(action, holdAction);
  assert.equal(requests, 1);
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

export async function verifyIdle(page) {
  const performance = {gen_tps: 4.2, draft_accept_pct: 23.3, metrics_source: "speedtest",
    metrics_filled: ["gen_tps", "draft_accept_pct"]};
  await page.route("**/api/local-ai?*", route => route.fulfill({json: {
    mode: "live", configured: true, reachable: true, model: {name: "Lab model"}, performance,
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
  const subtitle = page.locator("#side-prompt-tps");
  assert.equal(await subtitle.textContent(), "Lab model");
  assert.equal(await subtitle.getAttribute("title"), "");

  async function checkReading(fields, text, fromTest, fromRun = [], cached = []) {
    Object.assign(performance, fields);
    await page.click("#tab-btn-local-ai");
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
  await page.click("#tab-btn-connections");
  const summary = page.locator("#side-reading-sources summary");
  await summary.press("Enter");
  await visibleText(page, "#side-prompt-tps-source", "Prefill from an earlier reading");
  await visibleText(page, "#side-draft-pct-source", "Draft acceptance from an earlier reading");
  await visibleText(page, "#side-gen-tps-source", "Speed from the last generation");
  await summary.click();
  assert.ok(await page.isHidden("#side-gen-tps-source"));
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
  await page.click("#tab-btn-local-ai");
  for (const field of fields) {
    await visibleText(page, "#kpi-" + field + "-source", "From server totals");
    assert.equal(await page.getAttribute("#side-" + field, "title"), "From server totals");
  }
  await page.click("#tab-btn-connections");
  await summary.click();
  for (const field of fields) await visibleText(page, "#side-" + field + "-source", "from server totals");
  await summary.click();

  // A reachable server can lose model metadata after a valid selection.
  await page.route("**/api/local-ai?*", route => route.fulfill({json: {
    mode: "live", configured: true, reachable: true, model: {name: "llama-server model"},
    models: {models: [], switch_supported: false},
  }}));
  await page.click("#tab-btn-local-ai");
  await visibleText(page, "#kpi-gen-tps", "—");
  for (const field of fields) assert.ok(await page.isHidden("#kpi-" + field + "-source"));
  for (const id of ["#side-model-select", "#local-ai-model-select"]) {
    assert.equal(await page.locator(id + " option").count(), 0);
    assert.equal(await page.inputValue(id), "");
    assert.ok(await page.isDisabled(id));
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

async function verifyClipboard(page, completed) {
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
  await page.route(api, route => route.fulfill({status: 400, body: "Unavailable"}));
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
  await page.route(api, route => route.fulfill({status: 400, json: {detail: "Unavailable"}}));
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
  assert.equal(await page.locator('#transfer-dropzone[role=button]').count(), 0);
  assert.ok(await page.locator("#transfer-dropzone").evaluate(el => el.tabIndex < 0));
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
  completed.add(verifyTransfers);
}

async function verifyPreview(page, completed) {
  const row = page.locator(".file-row").getByText("sample.txt");
  for (const failure of ["http", "unreadable", "network"]) {
    await row.click();
    await page.waitForSelector("#preview-download:visible");
    await page.route("**/api/files/preview?*", route => {
      if (failure === "network") return route.abort();
      if (failure === "unreadable") return route.fulfill({status: 404, body: "Unavailable"});
      return route.fulfill({status: 404, json: {detail: "File gone"}});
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
  completed.add(verifyPreview);
}

export async function verifyLive(browser, url, screenshot, checkWidth) {
  const completed = new Set();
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
      await verifyClipboard(page, completed);
      await verifyTransfers(page, completed);
      await verifyPreview(page, completed);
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
  assert.deepEqual(completed, new Set([verifyClipboard, verifyTransfers, verifyPreview]));
}
