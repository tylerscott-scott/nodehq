import assert from "node:assert/strict";

// Run against the existing simulated fleet at each verification viewport.
export async function verifyHistory(page, screenshot) {
  const {width} = page.viewportSize();
  const trigger = page.locator('[data-device-id="windows-pc"] [data-history]');
  const sheet = page.getByRole("dialog", {name: "History", exact: true});
  const cpu = sheet.getByRole("slider", {name: "CPU usage over time"});
  await trigger.click();
  await cpu.waitFor();
  assert.equal(await sheet.locator("svg").count(), 4);
  assert.equal(await sheet.locator(".history-summary strong").count(), 12);
  assert.equal(await sheet.locator('[aria-pressed="true"]').innerText(), "1h");
  assert.equal(await cpu.getAttribute("aria-valuemax"), "60");
  for (const [window, last] of [["6h", 360], ["15m", 15]]) {
    await sheet.locator(`[data-window="${window}"]`).click();
    await sheet.locator(`[data-metric="cpu"] [aria-valuemax="${last}"]`).waitFor();
    assert.ok(await sheet.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
  }
  if (width === 390) await cpu.tap();
  else await cpu.hover();
  const tip = cpu.locator(".history-tip");
  await tip.waitFor();
  assert.match(await tip.innerText(), /\d+:\d+:\d+.*\d+%/);
  await screenshot(page, "stats-history-" + width + ".png");
  await cpu.focus();
  await page.keyboard.press("Home");
  assert.equal(await cpu.getAttribute("aria-valuenow"), "0");
  await page.keyboard.press("ArrowRight");
  assert.equal(await cpu.getAttribute("aria-valuenow"), "1");
  assert.equal(await cpu.getAttribute("aria-valuetext"), await tip.textContent());
  await page.keyboard.press("Escape");
  await sheet.waitFor({state: "hidden"});
  assert.ok(await trigger.evaluate(el => el === document.activeElement));

  const host = page.locator('[data-device-id="workstation"] [data-history]');
  const path = "**/api/fleet/workstation/history?*";
  await page.route(path, route => route.fulfill({json: {
    device_id: "workstation", window: "1h", points: [], summary: {},
  }}), {times: 1});
  await host.click();
  await sheet.getByText("No readings in this window yet.").waitFor();
  await page.route(path, route => route.abort(), {times: 1});
  await sheet.locator('[data-window="15m"]').click();
  await sheet.getByText(/History unavailable/).waitFor();
  await sheet.locator('[data-window="1h"]').click();
  await cpu.waitFor();
  await sheet.getByRole("button", {name: "Done"}).click();
  await sheet.waitFor({state: "hidden"});
}

export async function verifyHistoryRefresh(browser, url) {
  const page = await browser.newPage({
    extraHTTPHeaders: {"Tailscale-User-Login": "operator@example.test"}, reducedMotion: "reduce",
  });
  try {
    // The host-only grid must bind both paths even on older WebKit.
    await page.addInitScript(() => {
      Object.defineProperty(AbortSignal, "any", {value: undefined});
    });
    const point = {ts: Date.now() / 1000, cpu_percent: 24, memory_percent: 50, disk_percent: 60, gpu_percent: null};
    const stats = value => ({min: value, max: value, avg: value});
    let count = 0;
    await page.route("**/api/telemetry/host", route => route.fulfill({json: {...point, ts: Date.now() / 1000}}));
    await page.route("**/api/fleet/lab/history?*", route => {
      const points = Array.from({length: ++count}, (_, i) => ({...point, ts: point.ts + 5 * i}));
      return route.fulfill({json: {
        device_id: "lab", window: "1h", points,
        summary: {cpu: stats(24), memory: stats(50), disk: stats(60)},
      }});
    });
    await page.goto(url);
    await page.waitForSelector(".hw-card");
    await page.click('.view-switch-btn[data-view="live"]');
    const host = page.locator('.hw-live[data-device-id="lab"]');
    assert.equal(await host.locator(".helper-stats").count(), 0);
    await host.locator(".spark-cpu b").getByText("24%", {exact: true}).waitFor();
    await page.clock.install();
    await host.locator("[data-history]").click();
    const plot = page.locator('[data-metric="cpu"] .history-plot');
    await plot.click();
    assert.equal(await page.locator('[data-metric="gpu"]').count(), 0);
    assert.equal(await plot.getAttribute("aria-valuemax"), "0");
    await page.mouse.move(1, 1);
    await plot.locator(".history-tip").waitFor({state: "hidden"});
    await page.clock.fastForward(10100);
    await page.waitForSelector('[data-metric="cpu"] [aria-valuemax="1"]', {timeout: 3000});
    // A hovering stylus can leave without a press, focus change or blur.
    const tip = plot.locator(".history-tip");
    await plot.dispatchEvent("pointermove", {pointerType: "pen", clientX: 100});
    await tip.waitFor();
    await plot.dispatchEvent("pointerleave", {pointerType: "pen"});
    await tip.waitFor({state: "hidden"});
    await page.clock.fastForward(10100);
    await page.waitForSelector('[data-metric="cpu"] [aria-valuemax="2"]', {timeout: 3000});
    await page.keyboard.press("Escape");
    await page.clock.fastForward(11000);
    assert.equal(count, 3);
  } finally {
    await page.close();
  }
}
