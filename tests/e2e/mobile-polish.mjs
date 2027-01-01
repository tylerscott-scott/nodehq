import assert from "node:assert/strict";

export async function verifyMobilePolish(browser, url) {
  const page = await browser.newPage({
    viewport: {width: 320, height: 568}, hasTouch: true, isMobile: true, reducedMotion: "reduce",
  });
  try {
    const cdp = await page.context().newCDPSession(page);
    await page.goto(url);
    await page.waitForSelector(".hw-card");
    await verifyNarrowMap(page);
    await verifyMapSafeArea(page, cdp);
    await verifyTouchNavigation(page);
    await verifyReducedMotion(page);
    await verifyTouchSelects(page);
    await verifySheetInsets(page, cdp);
    await verifyTabletControls(page, cdp, {width: 1024, height: 1366});
    await verifyTabletControls(page, cdp, {width: 1366, height: 1024});
    await verifyKeyboardSpace(page, cdp);
  } finally {
    await page.close();
  }
}

async function verifyNarrowMap(page) {
  await page.tap('.mob-nav-btn[data-tab="constellation"]');
  await page.waitForSelector(".const-node");
  // Reserve a classic scrollbar even on machines that use overlay scrollbars.
  const gutter = await page.addStyleTag({content: ".deck-body { padding-right: 27px }"});
  const group = page.locator("#map-overlays");
  assert.deepEqual(await group.evaluate(el => {
    const bounds = el.getBoundingClientRect();
    const labels = [...el.querySelectorAll("label")];
    return {
      overflow: el.scrollWidth - el.clientWidth,
      rows: new Set(labels.map(label => label.offsetTop)).size,
      visible: labels.filter(label => {
        const box = label.getBoundingClientRect();
        return box.left >= bounds.left && box.right <= bounds.right && box.width >= 44 && box.height >= 44;
      }).map(label => label.textContent),
    };
  }), {overflow: 0, rows: 1, visible: ["Host", "IP", "Wi-Fi", "Latency", "MAC"]});
  for (const radio of await group.getByRole("radio").all()) {
    await radio.tap();
    assert.ok(await radio.isChecked());
    assert.equal(await group.evaluate(el => el.scrollLeft), 0);
  }
  await gutter.evaluate(el => el.remove());
}

async function verifyMapSafeArea(page, cdp) {
  await page.tap('#map-overlays input[value="host"]');
  await cdp.send("Emulation.setSafeAreaInsetsOverride", {insets: {top: 59, bottom: 34}});
  for (const [width, height] of [[390, 844], [430, 932]]) {
    await page.setViewportSize({width, height});
    const visible = await page.evaluate(() => {
      const deck = document.querySelector(".deck-body").getBoundingClientRect();
      return [...document.querySelectorAll(".const-node")].filter(node => {
        const box = node.getBoundingClientRect();
        const hit = node.querySelector(".const-hit").getBoundingClientRect();
        return box.top >= deck.top && box.bottom <= deck.bottom && hit.width >= 44 && hit.height >= 44;
      }).length;
    });
    assert.equal(visible, 6, width + "px map captions and touch targets");
  }
  await cdp.send("Emulation.setSafeAreaInsetsOverride", {insets: {top: 0, bottom: 0}});
  await page.setViewportSize({width: 320, height: 568});
}

async function verifyTouchNavigation(page) {
  await page.tap('.mob-nav-btn[data-tab="connections"]');
  await page.focus('[data-view="library"]');
  for (const [key, view] of [["ArrowRight", "live"], ["End", "library"], ["Home", "live"], ["ArrowLeft", "library"]]) {
    await page.keyboard.press(key);
    assert.deepEqual(await page.locator('.view-switch-btn[tabindex="0"]:focus[aria-selected="true"]')
      .evaluateAll(buttons => buttons.map(b => b.dataset.view)), [view]);
  }
  assert.equal(await page.locator('.mob-nav-btn[aria-current="page"]').getAttribute("data-tab"), "connections");
}

async function verifyReducedMotion(page) {
  await page.evaluate(() => {
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function(options) {
      if (this.matches(".device-deeplink")) {
        window.linkScroll = options.behavior;
        Element.prototype.scrollIntoView = original;
      }
      return original.call(this, options);
    };
    location.hash = "device=ipad";
  });
  await page.waitForSelector(".device-deeplink:focus");
  assert.notEqual(await page.evaluate(() => window.linkScroll), "smooth");
  assert.ok(await page.evaluate(() => {
    const box = document.activeElement.getBoundingClientRect();
    const deck = document.querySelector(".deck-body").getBoundingClientRect();
    return box.bottom > deck.top && box.top < deck.bottom;
  }), "Reduced motion should reveal the linked device immediately");
}

export async function verifyTouchSelects(page) {
  for (const [trigger, selector] of [
    ["#activity-open", "#activity-sheet select"],
    ['.mob-nav-btn[data-tab="local-ai"]', "#local-ai-model-select"],
    ['.mob-nav-btn[data-tab="files"]', "#clipboard-ttl"],
  ]) {
    await page.tap(trigger);
    await page.waitForSelector(selector);
    assert.ok(await page.locator(selector).evaluateAll(controls => controls.every(control =>
      control.getBoundingClientRect().height >= 44 && parseFloat(getComputedStyle(control).fontSize) >= 16
    )), selector + " touch size");
    if (trigger === "#activity-open") await page.tap("#activity-close");
  }
  await page.tap('.mob-nav-btn[data-tab="connections"]');
}

async function verifySheetInsets(page, cdp) {
  await page.setViewportSize({width: 844, height: 390});
  const insets = {left: 59, right: 59, bottom: 21};
  await cdp.send("Emulation.setSafeAreaInsetsOverride", {insets});
  await page.tap('[data-view="live"]');
  for (const trigger of ["#activity-open", "#settings-open-btn", "[data-history]"]) {
    await page.locator(trigger).first().tap();
    const dialog = page.locator("dialog[open]");
    await dialog.waitFor();
    const box = await dialog.boundingBox();
    assert.ok(box.x >= insets.left && box.x + box.width <= 844 - insets.right &&
      box.y >= 0 && box.y + box.height <= 390 - insets.bottom, trigger + " in unsafe area");
    await page.keyboard.press("Escape");
    await dialog.waitFor({state: "hidden"});
  }
}

async function verifyTabletControls(page, cdp, viewport) {
  await cdp.send("Emulation.setSafeAreaInsetsOverride", {insets: {top: 24, bottom: 20, left: 0, right: 0}});
  await page.setViewportSize(viewport);
  await page.tap("#tab-btn-connections");
  await page.tap('[data-view="library"]');
  assert.ok((await page.locator(".brand-logo").boundingBox()).y >= 24);
  const checkControls = async () => {
    const issues = await page.evaluate(() => {
      const root = document.querySelector("dialog[open]") || document;
      return [...root.querySelectorAll('button, a[href], select, textarea, input[type=text], label:has(input)')]
        .filter(el => {
          const r = el.getBoundingClientRect();
          return r.width && r.height && (r.width < 44 || r.height < 44 ||
            (el.matches("select, textarea, input") && parseFloat(getComputedStyle(el).fontSize) < 16));
        }).map(el => el.id || el.className);
    });
    assert.deepEqual(issues, []);
  };
  await checkControls();
  await page.tap("#settings-open-btn");
  await page.waitForSelector(".stg-input");
  await checkControls();
  await page.tap("#settings-close-btn");
  for (const [tab, ready] of [
    ["files", ".file-row"], ["local-ai", "#run-speedtest-btn"], ["screen", "#screen-refresh-btn"],
    ["services", "[data-svc]"], ["constellation", ".const-node"], ["terminal", "#term-demo-notice"],
  ]) {
    await page.evaluate(() => document.querySelector(".deck-body").scrollTop = 1000);
    await page.tap("#tab-btn-" + tab);
    assert.equal(await page.locator('.rail-btn[aria-current="page"]').getAttribute("data-tab"), tab);
    await page.waitForSelector("#panel-" + tab + ".active " + ready);
    assert.equal(await page.evaluate(() => scrollY + document.querySelector(".deck-body").scrollTop), 0);
    await checkControls();
  }
}

async function verifyKeyboardSpace(page, cdp) {
  await page.setViewportSize({width: 320, height: 568});
  await cdp.send("Emulation.setSafeAreaInsetsOverride", {insets: {top: 24, bottom: 0}});
  await page.tap('.mob-nav-btn[data-tab="connections"]');
  for (const trigger of ["#mob-bottom-search-btn", '[data-menu-device="workstation"]']) {
    await page.tap(trigger);
    if (trigger !== "#mob-bottom-search-btn") await page.waitForSelector("#updates-body dl");
    await verifyFilterSpace(page);
    assert.ok(await page.locator(trigger + ":focus").count());
  }
}

async function verifyFilterSpace(page) {
  await page.focus("#cmd-filter-input");
  // A software keyboard can reduce the visual viewport without resizing the layout viewport.
  await page.evaluate(() => {
    Object.defineProperty(visualViewport, "height", {configurable: true, value: 265});
    Object.defineProperty(visualViewport, "offsetTop", {configurable: true, value: 35});
    visualViewport.dispatchEvent(new Event("resize"));
  });
  await page.fill("#cmd-filter-input", "terminal");
  const action = page.locator(".cmd-item").first();
  await action.waitFor();
  for (const selector of ["#cmd-filter-input", "#cmd-close-btn", ".cmd-item"]) {
    const rect = await page.locator(selector).first().boundingBox();
    assert.ok(rect.y >= 35 + 24 && rect.y + rect.height <= 35 + 265, selector + " behind inset or keyboard");
  }
  await page.evaluate(() => {
    delete visualViewport.height;
    delete visualViewport.offsetTop;
    visualViewport.dispatchEvent(new Event("resize"));
  });
  await page.keyboard.press("Escape");
}
