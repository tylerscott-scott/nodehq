# CC-382 · Live stats helper

Round 8 fixes seven issues from draft PR #30. The dashboard retries discovery while remote cards poll, orders pairing changes and keeps slow file validation separate from dispatch authorization. Failed device reads leave the inventory pending. Live shares recovery requests, bounds the whole response and preserves deep-link focus. Explicit key provisioning and read-only serving are unchanged. See the [regression ledger](docs/BUG_LEDGER.md).

Targeted checks passed 224 Python cases and 24 Node cases. Isolated headless Chrome with synthetic data verified deep-link recovery at 390, 768, 1024, 1280 and 1440 px. Axe-core found no fleet-grid violations. A 6.1-second unpair reload completed after one poll and one inventory request.

This commit is local. The full gate and Playwright remain for the box. Native Safari, assistive technology, Windows and a disposable tailnet remain unverified.
