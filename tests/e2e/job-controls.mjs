import assert from "node:assert/strict";

// Run only against the test suite's isolated demo server. Simulate live tmux in
// the browser, including the attached socket and the entire mutation boundary.
export async function verifyJobControls(browser, baseUrl, screenshot, checkWidth) {
  await verifyPolling(browser, baseUrl);
  await verifySessionRaces(browser, baseUrl);
  for (const width of [390, 1440]) {
    await verifyOpaqueSurfaces(browser, baseUrl, screenshot, checkWidth, width);
    const phone = width === 390;
    const page = await browser.newPage({
      viewport: { width, height: phone ? 844 : 900 }, hasTouch: phone, isMobile: phone,
      reducedMotion: phone ? "reduce" : "no-preference",
    });
    await page.clock.install();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    let sessions = ["build", "build-next"].map((name, i) => ({
      name, session_id: "$" + i, generation: "42-90-100", mode: "tmux", windows: 1, can_stop: true,
      progress_state: i ? "working" : "stalled", idle_seconds: i ? 12 : 1080,
      last_progress_at: new Date(Date.now() - (i ? 12000 : 1080000)).toISOString(),
    }));
    let sockets = 0;
    const stops = [];
    let finish;
    const pending = new Promise(resolve => { finish = resolve; });
    await page.route("**/api/meta", route => route.fulfill({ json: {
      demo_mode: false, terminal_mode: "tmux", local_ai_configured: false,
    } }));
    let acknowledge, secondSocketReady;
    const secondSocket = new Promise(resolve => { secondSocketReady = resolve; });
    await page.routeWebSocket("**/ws/terminal?*", ws => {
      sockets++;
      const params = new URL(ws.url()).searchParams;
      const session = params.get("session");
      const session_id = params.get("session_id");
      acknowledge = () => ws.send(JSON.stringify({ type: "attached", session, session_id,
        generation: params.get("generation"), pane_id: "%3",
        mode: "tmux", host: "localhost", lines: ["Building " + session], sessions }));
      if (sockets === 1) acknowledge();
      else secondSocketReady();
    });
    let failListing = false;
    let completeCreate;
    const creating = new Promise(resolve => { completeCreate = resolve; });
    await page.route("**/api/terminal/sessions?*", async route => {
      if (route.request().method() === "POST") {
        await creating;
        const session = { ...sessions[0], name: "slow", session_id: "$8" };
        return route.fulfill({ json: { session, sessions: [...sessions, session] } });
      }
      if (failListing) return route.fulfill({ status: 503, json: { detail: "Listing unavailable" } });
      return route.fulfill({ json: { mode: "tmux", sessions } });
    });
    const keys = [];
    await page.route("**/api/terminal/key?*", route => {
      keys.push(route.request().postDataJSON());
      return route.fulfill({ json: { ok: true } });
    });
    await page.route("**/api/terminal/sessions/*/stop?*", async route => {
      const request = route.request();
      const url = new URL(request.url());
      stops.push([request.method(), url.pathname, url.searchParams.get("session_id"), url.searchParams.get("generation")]);
      if (stops.length === 1) return route.fulfill({ status: 503, json: { detail: "Unavailable" } });
      if (stops.length === 3) {
        // The server completed Stop. Exercise network loss with an empty
        // listing and timeout with immediate reuse of the same name.
        sessions = phone ? [] : [{ ...sessions[0], generation: "43-90-100", windows: 3 }];
        if (phone) return route.abort();
        return; // deliberately leave fetch pending until its abort deadline
      }
      await pending;
      sessions = sessions.slice(1);
      await route.fulfill({ json: { ok: true, session: "build", stopped: true } });
    });
    await page.goto(baseUrl);
    await page.waitForSelector('#job-coding [data-state="stalled"]');
    await page.click("#job-coding");
    await page.waitForFunction(() => document.querySelector("#term-active-label").textContent.endsWith("· build"));
    const stop = page.getByRole("button", { name: "Stop session build", exact: true });
    const press = locator => phone ? locator.tap() : locator.click();
    await stop.scrollIntoViewIfNeeded();
    await checkWidth(page, "job list " + width);
    assert.match(await page.textContent("#term-session-list"), /Still working · Active 12s ago/);
    assert.match(await page.textContent("#term-session-list"), /Stalled · 18m/);
    await screenshot(page, "job-sessions-" + width + ".png");
    await press(stop);
    assert.equal(await page.textContent("#stop-name"), "build");
    assert.ok(await page.locator("#stop-cancel:focus").count());
    await checkWidth(page, "stop confirmation " + width);
    await screenshot(page, "job-confirm-" + width + ".png");
    await press(page.locator("#stop-cancel"));
    await press(stop);
    await page.keyboard.press("Escape");
    assert.deepEqual(stops, []);
    await press(stop);
    await press(page.locator("#stop-confirm"));
    await page.waitForSelector("#stop-sheet", { state: "hidden" });
    assert.match(await page.textContent("#deck-toast"), /confirm the stop/);
    assert.ok(await stop.isEnabled());
    assert.ok(await page.isEnabled("#term-input"));
    assert.ok(await page.isHidden("#connection-error"));
    for (const [status, text] of [[403, "permission to stop"], [404, "no longer available"]]) {
      await page.route("**/api/terminal/sessions/*/stop?*", r => r.fulfill({status, body: "Error"}), {times: 1});
      await press(stop);
      await press(page.locator("#stop-confirm"));
      await page.locator("#deck-toast").filter({hasText: text}).waitFor();
      await stop.waitFor();
    }
    await press(stop);
    const request = page.waitForRequest(req => req.url().includes("/build/stop?"));
    await press(page.locator("#stop-confirm"));
    await request;
    assert.ok(await page.isDisabled("#stop-confirm"));
    assert.equal(await page.textContent("#stop-confirm"), "Stopping…");
    finish();
    await page.waitForSelector("#stop-sheet", { state: "hidden" });
    await stop.waitFor({ state: "detached" });
    const expected = ["POST", "/api/terminal/sessions/build/stop", "$0", "42-90-100"];
    assert.deepEqual(stops, [expected, expected]);
    assert.equal(await page.locator(".session-name").textContent(), "build-next");
    assert.ok(await page.isDisabled("#term-input"));
    const tab = name => page.click(phone ? '.mob-nav-btn[data-tab="' + name + '"]' : "#tab-btn-" + name);
    await tab("connections");
    await tab("terminal");
    assert.equal(sockets, 1, "Reopening Terminal must not recreate a stopped session");
    // An old Create must not change either the acknowledged selection or
    // the session list after a different attachment wins.
    await page.fill("#new-session-name", "slow");
    const creatingRequest = page.waitForRequest(r => r.method() === "POST" &&
      new URL(r.url()).pathname === "/api/terminal/sessions");
    await page.click("#new-session-form button");
    await creatingRequest;
    const next = page.locator('.session-btn[data-session="build-next"]');
    await press(next);
    await secondSocket;
    assert.equal(await next.getAttribute("aria-pressed"), "false");
    assert.ok(await page.isDisabled('[data-tmux-key="C-c"]'));
    acknowledge();
    await page.waitForSelector('.session-btn.active[data-session="build-next"]');
    completeCreate();
    await page.waitForSelector("#new-session-form button:enabled");
    assert.equal(await page.locator(".session-name").textContent(), "build-next");
    const keySent = page.waitForResponse(r => r.url().includes("/api/terminal/key?"));
    await page.click('[data-tmux-key="C-c"]');
    await keySent;
    assert.deepEqual(keys, [{ session: "build-next", session_id: "$1", generation: "42-90-100", pane_id: "%3", key: "C-c" }]);

    // Proxy-generated errors may have no JSON body.
    await page.route("**/api/terminal/key?*", r => r.fulfill({status: 502, body: "<html>Unavailable</html>"}), {times: 1});
    await page.click('[data-tmux-key="C-c"]');
    await page.locator("#term-output").filter({hasText: "Key delivery failed (HTTP 502)"}).waitFor();
    assert.doesNotMatch(await page.textContent("#term-output"), /SyntaxError|Unexpected token/);
    await page.click('[data-tmux-key="Escape"]');
    await page.locator("#term-output").filter({hasText: "Sent Escape"}).waitFor();
    assert.ok(await page.isHidden("#connection-error"));

    failListing = true;
    await tab("terminal");
    await page.waitForFunction(() => document.querySelector("#connection-message").textContent.includes("Listing unavailable"));
    assert.equal(await next.getAttribute("aria-pressed"), "true");
    assert.ok(await page.isEnabled("#term-input"));
    failListing = false;

    await press(page.getByRole("button", { name: "Stop session build-next" }));
    const lost = page.waitForRequest(r => r.url().includes("/build-next/stop?"));
    await press(page.locator("#stop-confirm"));
    await lost;
    if (!phone) await page.clock.fastForward(10100);
    await page.waitForSelector("#stop-sheet", { state: "hidden" });
    assert.ok(await page.isEnabled("#stop-cancel") && await page.isEnabled("#stop-confirm"));
    if (phone) await next.waitFor({ state: "detached" });
    else {
      await page.waitForFunction(() => document.querySelector(".session-windows")?.textContent === "3w");
      assert.equal(await next.getAttribute("aria-pressed"), "false");
    }
    assert.ok(await page.isDisabled("#term-input"));
    assert.equal(await page.textContent("#term-output"), "");
    await tab("connections");
    await tab("terminal");
    assert.equal(sockets, 2, "A replacement must be explicitly selected");
    assert.deepEqual(errors, []);
    await page.close();
  }
}

async function verifyOpaqueSurfaces(browser, baseUrl, screenshot, checkWidth, width) {
  const phone = width === 390;
  const page = await browser.newPage({
    viewport: { width, height: phone ? 844 : 900 }, isMobile: phone, hasTouch: phone, reducedMotion: "reduce",
  });
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Emulation.setEmulatedMedia", { features: [
    { name: "prefers-reduced-transparency", value: "reduce" },
    { name: "prefers-reduced-motion", value: "reduce" },
  ] });
  await page.goto(baseUrl);
  assert.ok(await page.evaluate(() => matchMedia("(prefers-reduced-transparency: reduce)").matches));
  for (const [tab, selectors] of [
    ["services", ["#services-grid .glass-card", "#blender-hero-card", "#blender-hero-card .sub-box"]],
    ["local-ai", ["#slot-list .list-row", "#panel-local-ai .glass-card", ".chart-wrap", "#local-ai-chart"]],
  ]) {
    await page.click(phone ? '.mob-nav-btn[data-tab="' + tab + '"]' : "#tab-btn-" + tab);
    await page.waitForSelector(selectors[0]);
    await checkWidth(page, tab + " reduced transparency " + width);
    await page.locator(selectors[0]).first().evaluate(el => el.scrollIntoView({block: "center"}));
    await screenshot(page, "opaque-" + tab + "-" + width + ".png");
    for (const theme of ["glacier", "slate", "dusk"]) {
      assert.ok(await page.locator("body.theme-" + theme).count());
      assert.ok(await page.locator("#mode-dot").evaluate(dot => {
        const [r, g, b] = getComputedStyle(dot).backgroundColor.match(/\d+/g).map(Number);
        return b > g && g > r;
      }));
      assert.deepEqual(await page.evaluate(selectors => selectors.filter(selector => {
        const nodes = document.querySelectorAll(selector);
        return !nodes.length || Array.from(nodes).some(node => {
          const css = getComputedStyle(node);
          return !css.backgroundColor.startsWith("rgb(") || css.backgroundImage !== "none" ||
            css.backdropFilter !== "none" || css.opacity !== "1";
        });
      }), selectors), [], theme + " opaque surfaces " + width);
      // The desktop theme control is on Home. Invoke the same handler
      // without leaving the panel whose computed styles we are measuring.
      await page.locator(phone ? "#mob-theme-btn" : "#theme-cycle-btn").evaluate(btn => btn.click());
    }
  }
  await page.close();
}

// Control just the two periodic endpoints. Simulate a transport that resolves
// even after cancellation so an older service result cannot silently win.
async function verifyPolling(browser, baseUrl) {
  const page = await browser.newPage();
  await page.clock.install();
  await page.addInitScript(() => {
    const fetch = window.fetch.bind(window);
    window.polls = { sessions: [], services: [] };
    window.fetch = (url, options) => {
      const path = new URL(url, location.href).pathname;
      const queue = path === "/api/services" ? polls.services :
        path === "/api/terminal/sessions" ? polls.sessions : null;
      if (!queue) return fetch(url, options);
      return new Promise(resolve => queue.push({
        signal: options?.signal,
        finish: data => resolve(Response.json(data)),
      }));
    };
  });
  await page.goto(baseUrl);
  await page.waitForFunction(() => polls.services.length && polls.sessions.length);
  await page.clock.fastForward(15100);
  assert.deepEqual(await page.evaluate(() => [polls.sessions.length, polls.services.length]), [1, 1]);
  await page.evaluate(() => {
    const job = { progress_state: "working", idle_seconds: 1, last_progress_at: new Date().toISOString() };
    polls.sessions[0].finish({ sessions: [{ ...job, name: "slow-build", mode: "demo", windows: 1 }] });
    polls.services[0].finish({ blender: job });
  });
  await page.waitForFunction(() => document.querySelector("#job-coding-text").textContent === "slow-build" &&
    document.querySelector("#blender-status-badge").hasAttribute("title"));
  await page.clock.fastForward(15100);
  assert.deepEqual(await page.evaluate(() => [polls.sessions.length, polls.services.length]), [2, 2]);
  await page.clock.fastForward(20100);
  assert.ok(await page.evaluate(() => polls.services[1].signal.aborted && polls.sessions[1].signal.aborted));
  await page.click("#tab-btn-services");
  await page.waitForFunction(() => polls.services.length >= 3);
  await page.evaluate(() => polls.services.at(-1).finish({ blender: { status: "complete" } }));
  const badge = page.locator("#blender-status-badge");
  await page.waitForFunction(() => document.querySelector("#blender-status-badge").textContent === "COMPLETE");
  await page.evaluate(() => polls.services[1].finish({ blender: { status: "rendering" } }));
  assert.equal(await badge.textContent(), "COMPLETE");
  assert.equal(await badge.getAttribute("title"), null);
  assert.equal(await badge.getAttribute("data-state"), null);
  await page.close();
}

// Keep the old socket list in flight until a different session is stopped.
// Exercise a lost Create and a confirmed Create with no follow-up listing.
async function verifySessionRaces(browser, baseUrl) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.clock.install();
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const one = { name: "one", mode: "tmux", session_id: "$0", generation: "42-90-100",
    can_stop: true, windows: 1 };
  const featured = { ...one, name: "build prod", session_id: "$1", can_stop: false,
    progress_state: "stalled", idle_seconds: 900, last_progress_at: new Date().toISOString() };
  let sessions = [one, featured];
  let onSocket;
  const delayed = new Promise(resolve => { onSocket = resolve; });
  const keys = [];
  await page.route("**/api/meta", route => route.fulfill({ json: {
    demo_mode: false, terminal_mode: "tmux", local_ai_configured: false,
  } }));
  await page.routeWebSocket("**/ws/terminal?*", ws => {
    const params = new URL(ws.url()).searchParams;
    const session = params.get("session");
    const payload = JSON.stringify({ type: "attached", host: "localhost", mode: "tmux", session,
      session_id: params.get("session_id"), generation: params.get("generation"), sessions,
      pane_id: session === "one" ? "%1" : "%9", lines: [session] });
    if (session === "one") ws.send(payload);
    else onSocket(() => ws.send(payload));
  });
  await page.route("**/api/terminal/key?*", route => {
    keys.push(route.request().postDataJSON());
    return route.fulfill({ json: { ok: true } });
  });
  await page.route("**/api/terminal/sessions?*", route => {
    if (route.request().method() === "GET") return route.fulfill({ json: { sessions } });
    const { name } = route.request().postDataJSON();
    const session = { ...one, name, session_id: "$" + (sessions.length + 4) };
    sessions = [...sessions, session];
    if (name === "timeout") return;
    return route.fulfill({ json: { session, sessions: null } });
  });
  await page.route("**/api/terminal/sessions/one/stop?*", route => {
    sessions = [{ ...featured, windows: 2 }];
    return route.fulfill({ json: { ok: true, stopped: true, session: "one" } });
  });
  await page.goto(baseUrl);
  await page.waitForSelector('#job-coding [data-state="stalled"]');
  await page.click("#tab-btn-terminal");
  await page.click('[data-session="one"]');
  await page.waitForSelector("#term-input:enabled");
  await page.click("#tab-btn-connections");
  await page.click("#job-coding");
  await page.waitForSelector("#term-input:disabled");
  const acknowledge = await delayed;
  assert.ok(await page.isDisabled('[data-tmux-key="C-c"]'));
  assert.ok(await page.isDisabled("#term-input-form button"));
  assert.ok(await page.getByRole("button", { name: "Stop session build prod" }).isDisabled());
  await page.getByRole("button", { name: "Stop session one" }).click();
  await page.click("#stop-confirm");
  await page.waitForFunction(() => document.querySelector(".session-windows")?.textContent === "2w");
  acknowledge();
  await page.waitForSelector('.session-btn.active[data-session="build prod"]');
  assert.deepEqual(await page.locator(".session-name").allTextContents(), ["build prod"]);
  assert.equal(await page.textContent(".session-windows"), "2w");
  const sent = page.waitForResponse(r => r.url().includes("/api/terminal/key?"));
  await page.click('[data-tmux-key="C-c"]');
  await sent;
  assert.deepEqual(keys, [{ session: "build prod", session_id: "$1", generation: "42-90-100",
    pane_id: "%9", key: "C-c" }]);

  for (const name of ["timeout", "confirmed"]) {
    await page.fill("#new-session-name", name);
    const post = page.waitForRequest(r => r.method() === "POST" &&
      new URL(r.url()).pathname === "/api/terminal/sessions");
    await page.click("#new-session-form button");
    await post;
    if (name === "timeout") await page.clock.fastForward(10100);
    await page.waitForSelector("#new-session-form button:enabled");
    await page.waitForSelector('.session-btn[data-session="' + name + '"]');
    assert.match(await page.textContent("#deck-toast"), name === "timeout" ? /confirm creation/ : /Session created/);
  }

  // A poll started during Create can still return the pre-creation list
  // after the new row appears but before the socket acknowledges it.
  const freshSocket = new Promise(resolve => { onSocket = resolve; });
  const fresh = { ...one, name: "fresh", session_id: "$9" };
  await page.evaluate(({ before, session }) => {
    const fetch = window.fetch.bind(window);
    window.fetch = (url, options = {}) => {
      if (new URL(url, location.href).pathname !== "/api/terminal/sessions") return fetch(url, options);
      // Only hold the first GET during Create, even if another timer fires.
      if (options.method !== "POST" && (!window.finishCreate || window.finishList)) return fetch(url, options);
      return new Promise(resolve => {
        if (options.method === "POST") {
          window.finishCreate = () => resolve(Response.json({ session, sessions: [...before, session] }));
        } else {
          window.listSignal = options.signal;
          window.finishList = () => resolve(Response.json({ sessions: before }));
        }
      });
    };
  }, { before: sessions, session: fresh });
  sessions = [...sessions, fresh];
  await page.fill("#new-session-name", fresh.name);
  await page.click("#new-session-form button");
  await page.click("#tab-btn-terminal");
  await page.waitForFunction(() => !!window.finishList);
  await page.evaluate(() => window.finishCreate());
  await page.waitForSelector('[data-session="fresh"]');
  const attachFresh = await freshSocket;
  assert.ok(await page.evaluate(() => window.listSignal.aborted));
  await page.evaluate(() => window.finishList());
  assert.equal(await page.textContent("#term-active-label"), "Connecting…");
  attachFresh();
  await page.waitForSelector('.session-btn.active[data-session="fresh"]');
  assert.ok(await page.isEnabled("#term-input"));
  assert.deepEqual(errors, []);
  await page.close();
}
