# CC-390 · Hardware health

Rebased the hardware feature onto `33952d7` and retained the verified helper socket and freshness checks. The review fixes cover sensor parsing, bounded diagnostics, GPU selection and history, Windows disk warnings, demo isolation, host expiry and theme colors. See the [regression ledger](docs/BUG_LEDGER.md).

Mac verification covers Python and JavaScript syntax and static checks only. Next, run `REQUIRE_E2E=1 bash scripts/test.sh` on Linux and inspect the desktop and 390 px screenshots. Native Apple Silicon, Windows and GPU readings still need hardware verification.

## CC-382 · Live stats helper

Round 5 checks Tailscale ownership and config freshness before connecting and again before writing. A timed-out attachment preserves the last good readings. Live cards reject older observations, account for sleep, work without relational selectors and announce device status changes. Static assets stream from the verified descriptor. Only explicit pairing provisions the key. See the [regression ledger](docs/BUG_LEDGER.md).

Targeted verification passed 189 Python cases and seven Node cases. The Node tests use simulated clocks, network responses and DOM events. Tailscale ownership and route changes used fixtures. Browser rendering, assistive technology and real tailnet routing remain unverified at this revision.

Next, run the full gate with desktop and phone browser checks, wheel and fresh-clone checks on the box. Verify native Windows and a disposable tailnet before release. No push, PR or deployment in this round.
