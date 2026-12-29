# CC-390 · Hardware health

Round 3 shares host readings and expiry between Live and Local AI, scopes generations to a server instance, and clears stale AI status and metrics on request failure. Backend probes share a 1.8-second deadline. The new regressions await the Linux gate.

Rebased PR #25 onto `a2f1292`. Preserved helper socket verification and accessible status updates. Added sleep-aware expiry, host sample ordering, Local AI timeouts, physical disk mapping, bounded diagnostic readers, rolling demo accounting and a shared hardware simulation. The icon palette check now covers shipped SVGs. See the [regression ledger](docs/BUG_LEDGER.md).

Mac verification is limited to syntax and Git diff checks. The Linux gate is `REQUIRE_E2E=1 bash scripts/test.sh`. Desktop and 390 px browser results and native Apple Silicon, Windows and GPU readings remain unverified. No push or merge.

## CC-382 · Live stats helper

Round 5 checks Tailscale ownership and config freshness before connecting and again before writing. A timed-out attachment preserves the last good readings. Live cards reject older observations, account for sleep, work without relational selectors and announce device status changes. Static assets stream from the verified descriptor. Only explicit pairing provisions the key. See the [regression ledger](docs/BUG_LEDGER.md).

Targeted verification passed 189 Python cases and seven Node cases. The Node tests use simulated clocks, network responses and DOM events. Tailscale ownership and route changes used fixtures. Browser rendering, assistive technology and real tailnet routing remain unverified at this revision.

Next, run the full gate with desktop and phone browser checks, wheel and fresh-clone checks on the box. Verify native Windows and a disposable tailnet before release. No push, PR or deployment in this round.
