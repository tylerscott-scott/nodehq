# CC-382 · Live stats helper

Round 9 addresses six issues on draft PR #30. Overlapping inventory and polling now reconcile additions, rotations and removals by device series. Incomplete configuration preserves offline LAN cards. Retained cards lose obsolete readings and keep keyboard focus when actions disappear. Leaving Connections cancels unresolved device navigation. The server checks deferred results against the inventory's file generation. Dispatch still reads independently. See the [regression ledger](docs/BUG_LEDGER.md).

Targeted checks passed 228 Python cases and 35 Node cases. Isolated Chrome with synthetic data confirmed recovery, navigation and visible keyboard focus at 390, 768, 1024, 1280 and 1440 px. Axe-core reported no fleet-grid violations. The helper and browser ast-grep checks passed.

The commit stays local. The next verification step is the full gate and Playwright on the box. Native Safari, assistive technology, Windows and a disposable tailnet remain unverified.
