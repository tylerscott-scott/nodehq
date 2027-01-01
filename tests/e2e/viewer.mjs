import assert from "node:assert/strict";

export async function verifyViewer(browser, url, screenshot, checkWidth) {
  for (const width of [1440, 390]) {
    const mobile = width === 390;
    const page = await browser.newPage({
      viewport: { width, height: mobile ? 844 : 900 }, hasTouch: mobile, isMobile: mobile,
      reducedMotion: mobile ? "reduce" : "no-preference",
      extraHTTPHeaders: { "Tailscale-User-Login": "observer@example.test" },
    });
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    page.on("websocket", () => errors.push("Unexpected socket"));
    page.on("request", req => {
      const path = new URL(req.url()).pathname;
      if (path === "/api/local-ai/fleet") errors.push("Viewer requested restricted fleet readings");
      if (req.method() !== "GET" || /^\/api\/(clipboard|files|screen|terminal|transfers)/.test(path)) {
        errors.push(req.method() + " " + path);
      }
    });
    page.on("response", res => {
      if (res.status() >= 400) errors.push(res.status() + " " + new URL(res.url()).pathname);
    });
    const tab = name => page.locator(`[data-tab="${name}"]:visible`).click();
    // Chromium exposes reduced transparency through CDP, outside Playwright's emulateMedia options.
    const cdp = await page.context().newCDPSession(page);
    const setTransparency = value => cdp.send("Emulation.setEmulatedMedia", { features: [
      { name: "prefers-reduced-transparency", value },
      { name: "prefers-reduced-motion", value: mobile ? "reduce" : "no-preference" },
    ] });
    const checkView = async (name, sheet = false) => {
      const label = `viewer-${name}-${width}`;
      const container = sheet ? "#cmd-sheet" : ".tab-panel.active";
      const surfaces = sheet ? "#cmd-sheet, #cmd-modal" : ".tab-panel.active .glass-card:visible";
      const checkLayout = async suffix => {
        await checkWidth(page, label + suffix);
        // The phone panel scrolls independently of the document.
        const overflow = await page.locator(container + (sheet ? ", #cmd-list" : ", .deck-body")).evaluateAll(
          nodes => nodes.filter(node => {
            const rect = node.getBoundingClientRect();
            return rect.left < -1 || rect.right > innerWidth + 1 || node.scrollWidth > node.clientWidth + 1;
          }).map(node => node.id || node.className)
        );
        assert.deepEqual(overflow, [], label + suffix);
      };
      await checkLayout("");
      await screenshot(page, label + ".png");
      await setTransparency("reduce");
      assert.ok(await page.evaluate(() => matchMedia("(prefers-reduced-transparency: reduce)").matches), label);
      await checkLayout("-opaque");
      const cards = page.locator(surfaces);
      assert.ok(await cards.count(), label);
      const translucent = await page.locator(surfaces + ", #viewer-pill").evaluateAll(nodes =>
        nodes.filter(node => {
          const style = getComputedStyle(node);
          return style.backdropFilter !== "none" || style.backgroundImage !== "none" ||
            !style.backgroundColor.startsWith("rgb(");
        }).map(node => node.id || node.className)
      );
      assert.deepEqual(translucent, [], label);
      await screenshot(page, label + "-opaque.png");
      await setTransparency("no-preference");
    };
    const checkActions = async name => {
      await page.waitForSelector("#cmd-list .cmd-item");
      assert.doesNotMatch(await page.innerText("#cmd-list"), /terminal|screen|files|clipboard|wake|throughput|ssh/i);
      await checkView(name, true);
      await page.keyboard.press("Escape");
      await page.locator("#cmd-modal").waitFor({ state: "hidden" });
    };
    // A tab left by a previous admin must never reopen with viewer permissions.
    await page.addInitScript(() => history.replaceState({ tab: "terminal" }, ""));
    await page.goto(url);
    await page.waitForSelector(".hw-card");
    assert.equal((await page.innerText("#viewer-pill")).trim(), "View only");
    assert.equal(await page.innerText("#mode-label"), "Live");
    for (const selector of ['[data-tab="terminal"]', '[data-tab="screen"]', '[data-tab="files"]',
                            "#quick-upload-btn", "#job-coding", "#side-speedtest-btn", "#activity-open", "#settings-open-btn"]) {
      assert.equal(await page.locator(selector + ":visible").count(), 0, selector);
    }
    await checkView("live");
    await page.click("#ai-open");
    await page.locator("#ai-summary").filter({hasText: "not available for view-only access"}).waitFor();
    assert.equal(await page.locator(".ai-machine").count(), 0);
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    assert.ok(await page.isHidden("#connection-error"));
    await page.click("#ai-back");
    assert.ok(await page.locator("#ai-open:focus").count());
    await page.keyboard.press("Control+k");
    await checkActions("commands");
    await page.locator(".hw-dots-btn").first().click();
    await checkActions("device-commands");
    // Simulated data exercises the optional AI panel and wakeable devices.
    await page.goto(url + "/?demo=1");
    await page.waitForSelector('[data-device-id="windows-pc"]');
    assert.equal(await page.innerText("#mode-label"), "Demo");
    for (const view of ["compact", "live", "library"]) {
      await page.click(`[data-view="${view}"].view-switch-btn`);
      assert.equal(await page.locator("#fleet-grid :is([data-wol], [data-jump], [data-copy-ssh], [data-history])").count(), 0);
    }
    await page.waitForFunction(() => /\d tok\/s/.test(document.querySelector("#side-gen-tps").textContent));
    assert.ok(await page.isHidden("#side-local-ai-savings"));
    await checkView("fleet");
    await tab("local-ai");
    await page.waitForSelector("#local-ai-chart polyline");
    await checkView("local-ai");
    assert.equal(await page.locator("#slot-list .thin-bar").count(), 0);
    assert.equal(await page.locator("#panel-local-ai .kpi-card:visible").count(), 4);
    for (const id of ["run-speedtest-btn", "local-ai-model-select", "speedtest-card",
                      "local-ai-economics", "savings-card", "kpi-draft-counts", "kpi-ctx-tokens"]) {
      assert.ok(await page.isHidden("#" + id));
    }
    await tab("constellation");
    await page.waitForSelector(".const-node");
    await checkView("constellation");
    assert.ok(await page.isHidden("#wol-device-btn"));
    await tab("services");
    await page.waitForSelector("#services-grid article");
    await checkView("services");
    assert.equal(await page.locator(".svc-act-btn").count(), 0);
    assert.ok(await page.isHidden("#connection-error"));
    assert.deepEqual(errors, []);
    await page.close();

    const admin = await browser.newPage({
      viewport: { width, height: mobile ? 844 : 900 }, hasTouch: mobile, isMobile: mobile,
      extraHTTPHeaders: { "Tailscale-User-Login": "operator@example.test" },
    });
    await admin.goto(url);
    await admin.waitForSelector('#demo-toggle[aria-pressed="false"]');
    const adminCdp = await admin.context().newCDPSession(admin);
    for (const [name, value] of [["prefers-reduced-transparency", "reduce"], ["prefers-contrast", "more"]]) {
      await adminCdp.send("Emulation.setEmulatedMedia", { features: [{name, value}] });
      const background = await admin.locator("#demo-toggle").evaluate(el => getComputedStyle(el).backgroundColor);
      assert.match(background, /^rgb\(/, name);
    }
    await adminCdp.send("Emulation.setEmulatedMedia", { features: [] });
    await adminCdp.detach();
    await admin.goto(url + "/?demo=1");
    await admin.waitForFunction(() => document.querySelector("#side-saved-usd").textContent.startsWith("$"));
    if (!mobile) assert.ok(await admin.isVisible("#side-local-ai-savings"));
    await admin.locator('[data-tab="local-ai"]:visible').click();
    await admin.waitForSelector("#savings-card");
    assert.match(await admin.innerText("#savings-usd"), /^\$[0-9]/);
    assert.match(await admin.innerText("#savings-total-tokens"), /[0-9]/);
    assert.match(await admin.innerText("#kpi-draft-counts"), /draft tokens/);
    assert.match(await admin.innerText("#kpi-ctx-tokens"), /[0-9] tokens/);
    await screenshot(admin, `admin-local-ai-${width}.png`);
    await admin.close();
  }
}
