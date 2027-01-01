import assert from "node:assert/strict";

export async function verifyAIFleet(browser, url, screenshot, assertNoHorizontalOverflow) {
  for (const [width, height] of [[1440, 900], [390, 844], [844, 390]]) {
    const page = await browser.newPage({ viewport: {width, height}, hasTouch: width < 1000 });
    const requests = [];
    page.on("request", request => {
      if (new URL(request.url()).pathname.startsWith("/api/local-ai/")) requests.push(request.method());
    });
    try {
      await page.goto(url);
      const open = page.locator("#ai-open");
      if (width < 1000) {
        await open.waitFor();
        assert.ok(await page.locator(".connections-views button").evaluateAll(buttons => buttons.every(button => {
          const box = button.getBoundingClientRect();
          return box.width >= 44 && box.height >= 44;
        })));
      }
      await open.click();
      const panel = page.locator("#panel-ai-fleet.active");
      const cards = panel.locator(".ai-machine");
      await cards.first().waitFor();
      assert.equal(await cards.count(), 5);
      assert.equal(await panel.locator("#ai-summary").isVisible(), true, "Show status even on phones");
      assert.match(await panel.innerText(), /Simulated readings/);
      assert.doesNotMatch(await panel.innerText(), /speedtest|throughput test|cost|savings|stop|start/i);
      assert.equal(await panel.locator("button,select,input").count(), 1);
      assert.match(await cards.first().innerText(), /Unified memory/);
      assert.match(await cards.first().innerText(), /2 running · 1 queued/);
      assert.match(await cards.nth(1).innerText(), /Head for Mini 1/);
      assert.match(await cards.nth(2).innerText(), /Worker for Studio 2/);
      assert.deepEqual(await panel.locator(".status-dot").evaluateAll(dots =>
        dots.map(dot => getComputedStyle(dot).backgroundColor)), [
        ...Array(3).fill("rgb(16, 185, 129)"), "rgb(245, 158, 11)", "rgb(100, 116, 139)",
      ]);
      await assertNoHorizontalOverflow(page, "ai-fleet-" + width);
      await screenshot(page, "ai-fleet-" + width + ".png");
      await cards.last().scrollIntoViewIfNeeded();
      assert.ok(await cards.last().evaluate(el => {
        const nav = document.querySelector(".mobile-bottom-nav").getBoundingClientRect();
        return el.getBoundingClientRect().bottom <= (nav.height ? nav.top : innerHeight) + 1;
      }));
      await page.click("#ai-back");
      assert.equal(await open.evaluate(el => document.activeElement === el), true);
      assert.deepEqual([...new Set(requests)], ["GET"]);
      if (width === 844) {
        const sample = await page.request.get(new URL("/api/local-ai/fleet?demo=1", url).href);
        const {machines} = await sample.json();
        await page.route("**/api/local-ai/fleet?*", r => r.fulfill({
          json: {mode: "demo", machines: [{...machines[0], status: "unknown",
            running: null, queued: null, decode: null, prefill: null}]},
        }), {times: 1});
        await open.click();
        await cards.first().waitFor();
        assert.equal(await cards.first().locator(".ai-state").innerText(), "Unknown");
        const nav = await page.locator(".mobile-bottom-nav").boundingBox();
        for (const selector of [".ai-legend", ".ai-chips", ".ai-rates + .ai-row"]) {
          const box = await cards.first().locator(selector).boundingBox();
          assert.ok(box.y + box.height <= nav.y, selector + " below the fold on a landscape phone");
        }
        await page.click("#ai-back");
      }
      if (width === 390) {
        const route = "**/api/local-ai/fleet?*";
        await page.route(route, r => r.fulfill({json: {mode: "demo", machines: []}}), {times: 1});
        await open.click();
        await panel.getByText("Local AI is not configured").waitFor();
        assert.equal(await cards.count(), 0);
        await page.click("#ai-back");
        await page.route(route, r => r.fulfill({body: "malformed"}), {times: 1});
        await open.click();
        await panel.getByText(/Machine stats unavailable/).waitFor({timeout: 2000});
        await cards.first().waitFor({timeout: 6000});
        await page.route(route, r => r.fulfill({status: 403, body: "Forbidden"}));
        await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
        await panel.getByText(/not available for view-only access/).waitFor();
        assert.equal(await cards.count(), 0);
        const deniedCount = requests.length;
        await page.evaluate(() => window.dispatchEvent(new Event("pageshow")));
        assert.match(await panel.innerText(), /not available for view-only access/);
        assert.ok(await page.isHidden("#connection-error"));
        await page.click("#ai-back");
        assert.equal(requests.length, deniedCount);
      }
    } finally {
      await page.close();
    }
  }
}
