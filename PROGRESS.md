# CC-382 · Live stats helper

Round 7 fixes eight issues from draft PR #30. Only the current discovery request can update the inventory. A completed config read can initialize cards after a timeout if the file generation still matches. Dispatch still reads the pairing independently. LAN placeholders cannot claim a retained pairing twice.

Live retries discovery even on first load, keeps previously paired cards offline without actions, rejects retired series and restores keyboard focus. The polling path supports browsers without `Object.hasOwn`. Provisioning and serving are unchanged. See the [regression ledger](docs/BUG_LEDGER.md).

Targeted checks passed 214 Python cases and 17 Node cases. Isolated headless Chrome checks with synthetic data covered focus, offline readings and axe-core on the fleet grid at five widths. The narrowest used a 390 px frame.

The commit is local. Next, run the full gate on the box, including the extended Playwright recovery test. Native Safari, assistive technology, Windows and a disposable tailnet remain unverified.
