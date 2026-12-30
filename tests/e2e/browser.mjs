// Both runners and their --check probes use exactly the same browser.
import { accessSync, constants } from "node:fs";
import path from "node:path";

function findChrome() {
  const names = ["chromium", "google-chrome", "chromium-browser"];
  const dirs = (process.env.PATH || "").split(path.delimiter);
  const candidates = process.env.CHROME_PATH ? [process.env.CHROME_PATH] : [
    ...dirs.flatMap(dir => names.map(name => path.join(dir, name))),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
  ];
  return candidates.find(candidate => {
    try { accessSync(candidate, constants.X_OK); return true; }
    catch { return false; }
  });
}

const executablePath = findChrome();
const { chromium } = await import("playwright-core").catch(() => ({}));
if (!chromium || !executablePath) {
  console.error(!chromium ? "playwright-core is unavailable." : "Chrome/Chromium is unavailable. Check CHROME_PATH.");
  process.exit(process.argv.includes("--check") ? 77 : 1);
}
const launchOptions = {
  executablePath,
  headless: true,
  args: ["--no-sandbox", "--disable-dev-shm-usage"],
};
if (process.argv.includes("--check")) {
  try {
    const probe = await chromium.launch(launchOptions);
    await probe.close();
  } catch (error) {
    console.error("Chrome/Chromium could not start: " + error.message.split("\n")[0]);
    process.exit(77);
  }
  process.exit(0);
}

export { chromium, launchOptions };
