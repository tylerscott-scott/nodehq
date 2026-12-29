# CC-382 · Live stats helper

Round 10 fixes all eight reported issues on draft PR #30. Fleet requests share a private device snapshot. Polls bound the lock wait and config check, discard late work and verify pairings independently before connecting and writing. Transient refresh failures preserve the last readings offline and retry. Access failures clear the fleet. Linked LAN cards keep one pairing, menus reflect the current inventory and keyboard focus follows the device across grouping changes and QR dismissal. See the [regression ledger](docs/BUG_LEDGER.md).

Targeted checks passed 202 Python cases and 48 Node cases. A 15-device inventory with a 300 ms metadata delay took 0.301 seconds. Isolated Chrome with synthetic devices passed at 390, 768, 1024, 1280 and 1440 px. Axe-core found no fleet-grid violations. The helper and browser ast-grep checks passed.

The change stays local. The next checks are independent review, the full gate and Playwright on the box. Native Safari, assistive technology, Windows and a disposable tailnet remain unverified. A timed-out filesystem call may occupy its worker until the OS returns. The polling lock and shared batch can move on without its result.
