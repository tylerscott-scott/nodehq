# CC-390 · Hardware health

Added v1.4 host and paired hardware readings, cached disk health, demo examples and regression coverage. Verification on the Mac is limited to Python and JavaScript syntax.

Next, run the Python suite and desktop and 390 px browser checks on Linux. Native Apple Silicon, Windows and GPU readings need hardware verification. The tracked base advanced to `33952d7` during implementation. Preserve the hardware request header when integrating the updated helper transport.

## CC-382 · Live stats helper

Round 5 checks Tailscale ownership and config freshness before connecting and again before writing. A timed-out attachment preserves the last good readings. Live cards reject older observations, account for sleep, work without relational selectors and announce device status changes. Static assets stream from the verified descriptor. Only explicit pairing provisions the key. See the [regression ledger](docs/BUG_LEDGER.md).

Targeted verification passed 189 Python cases and seven Node cases. The Node tests use simulated clocks, network responses and DOM events. Tailscale ownership and route changes used fixtures. Browser rendering, assistive technology and real tailnet routing remain unverified at this revision.

Next, run the full gate with desktop and phone browser checks, wheel and fresh-clone checks on the box. Verify native Windows and a disposable tailnet before release. No push, PR or deployment in this round.
