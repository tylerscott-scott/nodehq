import assert from "node:assert/strict";

// Run only against the test suite's isolated demo server. Simulate live tmux in
// the browser, including the attached socket and the entire mutation boundary.
export async function verifyJobControls(browser, baseUrl, screenshot, checkWidth) {
  for (const width of [390, 1440]) {
    const phone = width === 390;
    const page = await browser.newPage({
      viewport: { width, height: phone ? 844 : 900 }, hasTouch: phone, isMobile: phone,
      reducedMotion: phone ? "reduce" : "no-preference",
    });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    let sessions = ["build", "build-next"].map((name, i) => ({
      name, session_id: "$" + i, mode: "tmux", windows: 1, can_stop: true,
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
    await page.routeWebSocket("**/ws/terminal?*", ws => {
      sockets++;
      ws.send(JSON.stringify({ type: "attached", session: "build", mode: "tmux",
        host: "localhost", lines: ["Building…"], sessions }));
    });
    await page.route("**/api/terminal/sessions?*", route =>
      route.fulfill({ json: { mode: "tmux", sessions } }));
    await page.route("**/api/terminal/sessions/*/stop?*", async route => {
      const request = route.request();
      const url = new URL(request.url());
      stops.push([request.method(), url.pathname, url.searchParams.get("session_id")]);
      if (stops.length === 1) return route.fulfill({ status: 503, json: { detail: "Unavailable" } });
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
    await press(stop);
    const request = page.waitForRequest(req => req.url().includes("/build/stop?"));
    await press(page.locator("#stop-confirm"));
    await request;
    assert.ok(await page.isDisabled("#stop-confirm"));
    assert.equal(await page.textContent("#stop-confirm"), "Stopping…");
    finish();
    await page.waitForSelector("#stop-sheet", { state: "hidden" });
    await stop.waitFor({ state: "detached" });
    const expected = ["POST", "/api/terminal/sessions/build/stop", "$0"];
    assert.deepEqual(stops, [expected, expected]);
    assert.equal(await page.locator(".session-name").textContent(), "build-next");
    assert.ok(await page.isDisabled("#term-input"));
    const tab = name => page.click(phone ? '.mob-nav-btn[data-tab="' + name + '"]' : "#tab-btn-" + name);
    await tab("connections");
    await tab("terminal");
    assert.equal(sockets, 1, "Reopening Terminal must not recreate a stopped session");
    assert.deepEqual(errors, []);
    await page.close();
  }
}
