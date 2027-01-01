import assert from "node:assert/strict";

const endpoint = "**/api/settings/devices?*";
const open = "#settings-open-btn";
const dialog = "#settings-dialog";
const save = "#settings-save-btn";
const reset = "#settings-reset-btn";
const cancel = "#settings-cancel-btn";
const row = '[data-device-key="lab"]';
const name = row + ' input[aria-label="Display name for lab"]';
const group = row + ' input[aria-label="Custom group label for lab"]';

async function checkContrast(control) {
  const contrast = await control.evaluate(el => {
    function lightness(color) {
      const [r, g, b] = color.match(/\d+/g).map(Number).map(value => {
        const channel = value / 255;
        return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    }
    const style = getComputedStyle(el);
    return (lightness(style.color) + 0.05) / (lightness(style.backgroundColor) + 0.05);
  });
  assert.ok(contrast >= 4.5, "White button text contrast " + contrast);
}

async function checkLayout(page, width, screenshot, checkWidth) {
  await checkWidth(page, "Settings " + width);
  const sheet = page.locator(dialog);
  assert.ok(await sheet.evaluate(el => el.matches(":modal") &&
    [el, ...el.querySelectorAll(".settings-body, .stg-row, .stg-controls-grid, .settings-foot")]
      .every(node => node.scrollWidth <= node.clientWidth + 1)));
  const box = await sheet.boundingBox();
  assert.ok(box.x >= -1 && box.x + box.width <= width + 1);
  const alias = await page.locator(name).boundingBox();
  const custom = await page.locator(group).boundingBox();
  if (width === 390) {
    assert.ok(custom.y >= alias.y + alias.height && alias.height >= 44);
    assert.equal(await sheet.evaluate(el => getComputedStyle(el).animationName), "none");
  } else {
    assert.ok(custom.x >= alias.x + alias.width);
  }
  await sheet.evaluate(el => Promise.all(el.getAnimations().map(a => a.finished)));
  await screenshot(page, "settings-" + width + ".png");
}

async function checkSave(page, width) {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route(endpoint, async route => {
    await pending;
    await route.continue();
  }, {times: 1});
  const response = page.waitForResponse(res => res.request().method() === "PUT" &&
    new URL(res.url()).pathname === "/api/settings/devices");
  try {
    await page.click(save);
    assert.ok(await page.isDisabled(name));
    assert.ok(await page.isDisabled(group));
    assert.ok(await page.isDisabled(row + " .stg-icon-toggle"));
    for (const button of [save, reset, cancel, "#settings-close-btn", "#settings-add-btn"]) {
      assert.ok(await page.isDisabled(button));
    }
    await page.keyboard.press("Escape");
    assert.ok(await page.isVisible(dialog));
  } finally {
    release();
  }
  const result = await response;
  assert.equal(result.status(), 200);
  await page.locator(dialog).waitFor({state: "hidden"});
  const payload = result.request().postDataJSON();
  assert.ok(payload.revision);
  assert.deepEqual(payload.aliases, {lab: "Test lab " + width});
  assert.deepEqual(payload.primary, []);
  assert.deepEqual(payload.groups, {lab: "<b>Studio & lab</b>"});
  assert.deepEqual(payload.icons, width === 1440 ? {lab: "mac"} : {});
  await page.locator("#fleet-grid .hw-name").filter({hasText: "Test lab " + width}).waitFor();
  for (const view of ["live", "compact", "library"]) {
    await page.click('.view-switch-btn[data-view="' + view + '"]');
    const label = page.locator('#fleet-grid[data-view="' + view + '"] .hw-group');
    await label.waitFor();
    assert.equal(await label.textContent(), "<b>Studio & lab</b>");
    assert.equal(await label.locator("b").count(), 0);
  }
}

async function checkStaleGet(page) {
  // Hold decoded data past cancellation, even if the transport already finished.
  await page.evaluate(() => {
    const original = window.fetch;
    window.fetch = async (url, options) => {
      if (!String(url).includes("/api/settings/devices")) return original(url, options);
      window.fetch = original;
      const res = await original(url, options);
      const data = await res.json();
      res.json = () => new Promise(resolve => {
        window.releaseOld = () => resolve(data);
        window.oldSignal = options.signal;
      });
      return res;
    };
  });
  await page.click(open);
  await page.waitForFunction(() => Boolean(window.releaseOld));
  await page.click(cancel);
  assert.ok(await page.evaluate(() => window.oldSignal.aborted));
  await page.click(open);
  await page.fill(name, "Newer draft");
  await page.evaluate(() => window.releaseOld());
  assert.equal(await page.inputValue(name), "Newer draft");
  assert.ok(await page.isHidden("#connection-error"));
  await page.route(endpoint, route => route.fulfill({
    status: 409, json: {detail: "Settings changed. Reopen Device Settings before saving again."},
  }), {times: 1});
  await page.click(save);
  await page.locator("#settings-error-banner").filter({hasText: "Settings changed"}).waitFor();
  assert.equal(await page.inputValue(name), "Newer draft");
  assert.ok(await page.isEnabled(name));
  await page.route(endpoint, route => route.fulfill({status: 502, body: "<html>Unavailable</html>"}), {times: 1});
  await page.click(save);
  await page.locator("#settings-error-banner").filter({hasText: "Device settings request failed (HTTP 502)"}).waitFor();
  assert.equal(await page.inputValue(name), "Newer draft");
  await page.click(cancel);
}

async function checkLargeFleet(page) {
  await page.route(endpoint, async route => {
    const response = await route.fetch();
    const data = await response.json();
    const managed = data.devices.find(device => device.key === "managed");
    managed.override_keys.push("managed-id");
    for (let i = 0; i < 201; i++) {
      const key = i ? "peer-" + i : "constructor";
      data.devices.push({
        key, name: key, primary: false, status: "online", automatic_icon: "linux",
        automatic_image: "/static/devices/mini-pc.png",
      });
    }
    await route.fulfill({response, json: data});
  }, {times: 1});
  await page.click(open);
  const peer = page.getByLabel("Display name for constructor", {exact: true});
  await peer.fill("Builder");
  await page.fill("#settings-add-key", "managed-id");
  await page.click("#settings-add-btn");
  assert.ok(await page.isVisible("#settings-add-error"));
  await page.fill("#settings-add-key", "");
  const [response] = await Promise.all([
    page.waitForResponse(res => res.request().method() === "PUT"),
    page.click(save),
  ]);
  assert.equal(response.status(), 200);
  const payload = response.request().postDataJSON();
  assert.equal(payload.aliases.constructor, "Builder");
  assert.deepEqual(payload.primary, []);
  assert.deepEqual(payload.groups, {lab: "<b>Studio & lab</b>"});
  await page.locator(dialog).waitFor({state: "hidden"});

  await page.click(open);
  await page.locator('[data-device-key="constructor"] button').filter({hasText: "Secondary"}).waitFor();
  const saved = page.locator('[data-device-key="constructor"]');
  // Explicitly clicking an already-inferred Secondary tier must mark dirty and persist.
  await saved.getByRole("button", {name: "Secondary", exact: true}).click();
  assert.ok(await page.isEnabled(save));
  const [pinnedSecondary] = await Promise.all([
    page.waitForResponse(res => res.request().method() === "PUT"),
    page.click(save),
  ]);
  assert.equal(pinnedSecondary.status(), 200);
  assert.equal(pinnedSecondary.request().postDataJSON().groups.constructor, "Secondary");
  await page.locator(dialog).waitFor({state: "hidden"});

  await page.click(open);
  await page.locator('[data-device-key="constructor"] button').filter({hasText: "Primary"}).waitFor();
  await saved.getByRole("button", {name: "Primary", exact: true}).click();
  const [promotion] = await Promise.all([
    page.waitForResponse(res => res.request().method() === "PUT"),
    page.click(save),
  ]);
  assert.equal(promotion.status(), 200);
  assert.deepEqual(promotion.request().postDataJSON().primary, ["constructor"]);
  await page.locator(dialog).waitFor({state: "hidden"});
}

async function checkLongAliasAndStaleFleet(page, checkWidth) {
  const longAlias = "SuperLongUnbrokenDeviceAliasNameForThreeNinetyPixelViewportCheck";
  assert.equal(longAlias.length, 64);

  // Hold an older Fleet fetch across Save and verify stale data cannot overwrite post-save state.
  await page.evaluate(() => {
    const original = window.fetch;
    window.fetch = async (url, options) => {
      if (!String(url).includes("/api/fleet")) return original(url, options);
      window.fetch = original;
      const res = await original(url, options);
      const data = await res.json();
      data.devices.forEach(d => { d.name = "STALE_PRE_SAVE_NAME"; });
      return {
        ok: true,
        status: 200,
        headers: res.headers,
        clone() { return this; },
        json: () => new Promise(resolve => { window.releaseStaleFleet = () => resolve(data); }),
      };
    };
  });
  await page.click("#refresh-btn");
  await page.waitForFunction(() => Boolean(window.releaseStaleFleet));

  await page.click(open);
  await page.waitForSelector(name);
  await page.fill(name, longAlias);
  const [savedRes] = await Promise.all([
    page.waitForResponse(res => res.request().method() === "PUT" && new URL(res.url()).pathname === "/api/settings/devices"),
    page.click(save),
  ]);
  assert.equal(savedRes.status(), 200);
  await page.locator(dialog).waitFor({state: "hidden"});
  await page.locator("#fleet-grid .hw-name").filter({hasText: longAlias}).waitFor();

  // Release the older Fleet response now; it must NOT overwrite the post-save name.
  await page.evaluate(async () => {
    window.releaseStaleFleet();
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.equal(await page.locator("#fleet-grid .hw-name").filter({hasText: "STALE_PRE_SAVE_NAME"}).count(), 0);
  assert.equal(await page.locator("#fleet-grid .hw-name").filter({hasText: longAlias}).count(), 1);
  assert.ok(await page.isHidden("#connection-error"));

  // Also verify a stale Fleet error path cannot overwrite a newer successful refresh.
  await page.evaluate(() => {
    const original = window.fetch;
    window.fetch = async (url, options) => {
      if (!String(url).includes("/api/fleet")) return original(url, options);
      window.fetch = original;
      return new Promise((_, reject) => {
        window.rejectStaleFleet = () => reject(new Error("stale network failure"));
      });
    };
  });
  await page.click("#refresh-btn");
  await page.waitForFunction(() => Boolean(window.rejectStaleFleet));
  await Promise.all([
    page.waitForResponse(res => new URL(res.url()).pathname === "/api/fleet"),
    page.click("#refresh-btn"),
  ]);
  await page.evaluate(async () => {
    window.rejectStaleFleet();
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.equal(await page.locator("#fleet-grid .hw-name").filter({hasText: longAlias}).count(), 1);
  assert.ok(await page.isHidden("#connection-error"));

  // Verify zero horizontal overflow at 390px across Library, Live, and Compact views for a 64-char unbroken alias.
  for (const view of ["library", "live", "compact"]) {
    await page.click('.view-switch-btn[data-view="' + view + '"]');
    await page.locator('#fleet-grid[data-view="' + view + '"] .hw-name').filter({hasText: longAlias}).waitFor();
    await checkWidth(page, "long-alias-390-" + view);
    const fits = await page.evaluate(() => {
      const vw = document.documentElement.clientWidth;
      return [...document.querySelectorAll("#fleet-grid .hw-card, #fleet-grid .hw-row, #fleet-grid .hw-name")]
        .every(node => node.scrollWidth <= node.clientWidth + 1 && node.getBoundingClientRect().right <= vw + 1);
    });
    assert.ok(fits, "64-char alias overflowed in " + view + " view at 390px");
  }
}

async function checkAliasHardwareClassification(page) {
  // Desktop check: a Linux peer aliased to "iOS Builder" must still keep Copy SSH.
  await page.route("**/api/fleet?*", route => route.fulfill({
    json: {
      mode: "live",
      tailnet: "example.tailnet.ts.net",
      devices: [{
        id: "peer-linux",
        name: "iOS Builder",
        hostname: "mini-pc.tailnet.ts.net",
        ip: "100.64.0.40",
        role: "Tailnet Peer",
        os: "linux",
        status: "online",
        status_label: "Direct",
        image: "/static/devices/mini-pc.png",
        tier: "primary",
        group: "Primary",
        is_self: false,
        wol_eligible: false,
      }],
    },
  }), {times: 1});
  await page.click("#refresh-btn");
  await page.locator('[data-device-id="peer-linux"]').click();
  await page.locator("#cmd-list").getByText("Copy SSH", {exact: true}).waitFor();
  await page.keyboard.press("Escape");
  await page.waitForSelector("#cmd-modal", {state: "hidden"});
}

async function checkTimeout(page) {
  // Advance the browser clock while a real fetch waits for a response.
  let release;
  const hold = new Promise(resolve => { release = resolve; });
  await page.route(endpoint, async route => {
    await hold;
    await route.abort();
  }, {times: 1});
  try {
    await Promise.all([page.waitForRequest(endpoint), page.click(open)]);
    await page.clock.fastForward(16000);
    await page.locator("#settings-error-banner").filter({hasText: "timed out"}).waitFor();
    assert.ok(await page.isDisabled(save));
    assert.ok(await page.isEnabled(cancel));
    assert.ok(await page.isHidden("#connection-error"));
  } finally { release(); }
}

async function verifySettingsKeyboard(page) {
  await page.setViewportSize({width: 320, height: 568});
  await page.focus(name);
  await page.evaluate(() => {
    Object.defineProperty(visualViewport, "height", {configurable: true, value: 265});
    visualViewport.dispatchEvent(new Event("resize"));
  });
  for (const field of [name, "#settings-add-key"]) {
    await page.focus(field);
    assert.ok(await page.locator(field).evaluate(input => {
      const r = input.getBoundingClientRect();
      return r.top >= 0 && r.bottom <= visualViewport.height &&
        [r.top + 2, r.bottom - 2].every(y => document.elementFromPoint(r.x + r.width / 2, y) === input);
    }), field + " obscured by keyboard or footer");
  }
  await page.evaluate(() => {
    delete visualViewport.height;
    visualViewport.dispatchEvent(new Event("resize"));
  });
  await page.setViewportSize({width: 390, height: 844});
}

export async function verifySettings(browser, url, screenshot, checkWidth) {
  for (const width of [1440, 390]) {
    const mobile = width === 390;
    const page = await browser.newPage({
      viewport: {width, height: mobile ? 844 : 900}, isMobile: mobile, hasTouch: mobile,
      extraHTTPHeaders: {"Tailscale-User-Login": "operator@example.test"},
      reducedMotion: mobile ? "reduce" : "no-preference",
    });
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    if (mobile) await page.clock.install();
    await page.goto(url);
    await page.waitForSelector(".hw-card");
    if (!mobile) await checkStaleGet(page);
    if (mobile) await page.click("#mob-theme-btn");
    await page.click(open);
    await page.waitForSelector(name);
    if (mobile) {
      await verifySettingsKeyboard(page);
    }
    const baseline = await page.inputValue(name);
    assert.equal(baseline, mobile ? "Test lab 1440" : "");
    assert.ok(await page.getByLabel("Display name for managed", {exact: true}).evaluate(el => el.readOnly));
    await page.fill(name, "Unsaved");
    for (const invalid of ["Secondary", " primary ", "OTHER"]) {
      await page.fill(group, invalid);
      assert.ok(await page.isDisabled(save));
      assert.equal(await page.getAttribute(group, "aria-invalid"), "true");
    }
    await page.click(reset);
    assert.equal(await page.inputValue(name), baseline);
    assert.ok(await page.isDisabled(save));
    await page.fill(name, "Test lab " + width);
    await page.fill(group, "<b>Studio & lab</b>");
    await page.locator(row + " .stg-icon-toggle").press("Enter");
    const checked = page.locator(row + ' input[type="radio"]:checked');
    assert.equal(await checked.inputValue(), mobile ? "mac" : "");
    await page.keyboard.press(mobile ? "ArrowLeft" : "ArrowRight");
    assert.equal(await checked.inputValue(), mobile ? "" : "mac");
    assert.ok(await checked.evaluate(el => el === document.activeElement));
    assert.match(await page.getAttribute(row + " .stg-thumb-img", "src"),
      mobile ? /mini-pc\.png$/ : /mac-studio\.png$/);
    if (mobile) assert.match(await page.textContent(".stg-icon-picker-head"), /Auto · Mini PC/);
    await checkLayout(page, width, screenshot, checkWidth);
    await checkContrast(page.locator(row + ' .stg-seg-btn[aria-pressed="true"]'));
    await checkContrast(page.locator(save));
    await page.hover(save);
    await checkContrast(page.locator(save));
    await checkSave(page, width);
    if (!mobile) {
      await checkAliasHardwareClassification(page);
    }
    if (mobile) {
      await checkLargeFleet(page);
      await checkLongAliasAndStaleFleet(page, checkWidth);
      await checkTimeout(page);
    }
    assert.deepEqual(errors, []);
    await page.close();
  }
}

export async function verifySettingsDemo(page) {
  const writes = [];
  const observe = req => {
    if (req.method() === "PUT" && req.url().includes("/api/settings/devices")) writes.push(req.url());
  };
  page.on("request", observe);
  await page.click(open);
  await page.waitForSelector("#settings-demo-banner");
  await page.waitForSelector(".stg-row");
  assert.equal(await page.locator(".stg-row").count(), 6);
  assert.equal(await page.locator(".stg-row :is(input,button):enabled").count(), 0);
  assert.ok(await page.isDisabled(save) && await page.isDisabled(reset));
  assert.ok(await page.isHidden("#settings-add-box"));
  await page.keyboard.press("Escape");
  await page.locator(dialog).waitFor({state: "hidden"});
  assert.deepEqual(writes, []);
  page.off("request", observe);
}
