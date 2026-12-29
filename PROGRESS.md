# CC-382 · Live stats helper

Round 4 added connected socket validation, header limits, safer device file handling and expiry checks. Its gate passed 467 cases with one tmux skip. Desktop and phone checks passed at that revision.

Round 5 checks Tailscale ownership and config freshness before connecting and again before writing. A timed-out attachment preserves the last good readings. Live cards reject older observations, account for sleep, work without relational selectors and announce device status changes. Static assets stream from the verified descriptor. Only explicit pairing provisions the key. See the [regression ledger](docs/BUG_LEDGER.md).

Round 6 keeps last readings offline through config timeouts and Tailscale outages. The dashboard retries incomplete fleet reads. Pairing starts a series before the first poll, and a current sample can restart it after a clock rollback. Superseded fleet requests cannot change connection errors. See the [regression ledger](docs/BUG_LEDGER.md).

Targeted verification passed 204 Python cases and 14 Node cases. The tests used temporary pairings, loopback helpers, simulated Tailscale status and a simulated DOM. The helper held admission slots through handler completion and redacted invalid subcommand arguments. No standalone helper changes were needed.

Next, run the full gate with desktop and phone browser checks, wheel and fresh-clone checks on the box. Verify assistive technology, native Windows and a disposable tailnet before release. No push, PR or deployment in this round.

## CC-390 · Live Stats history

Added in-memory host and helper history, authenticated reads and a History sheet in Connections → Live. The series and summaries use percentage readings only. Demo series are simulated.

The first CC-390 review used `33952d7`. Accepted helper samples now feed history after socket verification. Failed configuration reads pause polling without clearing history. The host combines partial readings in five-second intervals, and the series evict by timestamp. Invalid or missing identities detach host history. The dashboard retains helper expiry tracking, dismisses pen hover, and applies opaque Live cards when requested. The palette and Alienware PC demo labels are consistent across views.

### Review round 2

Rebased onto `a2f1292`. Retained the CC-382 socket checks, observation ordering and freshness deadlines. Pairing generations protect against late responses. An uncertain configuration suspends dispatch and the Live view retries. A fleet outage hides retained readings until reconciliation. Provisional host readings stay private. Charts and host counters share a timeout fallback, and the dashboard and Swift theme use blues and neutrals.

Mac verification was limited to syntax and whitespace checks. The CC-382 counts above cover the base only. Next, run `REQUIRE_E2E=1 ./scripts/test.sh` on Linux, including the helper Node cases, and inspect the 390px and 1440px captures. No push, merge or deployment.

### Review round 3

Rebased onto `f6254d9` and kept both sets of Live regressions. Confirmed identity and pairing changes clear old readings even when discovery or configuration fails. The server checks discovery at most once every five seconds on behalf of polling tabs. Dashboard retries back off to 30 seconds. History stays open across refreshes for the same host.

Only syntax, Git ancestry and whitespace checks ran on the Mac. Runtime and visual verification remain pending on Linux with `REQUIRE_E2E=1 ./scripts/test.sh`. No push or merge.

## CC-390 · Device card sparklines

Library and Live cards now share compact CPU, RAM and network trends from the fleet response. Host and helper polls update the charts in place. The optional psutil counters use elapsed monotonic time. Demo series are isolated from live history. Compact rows stay unchanged.

### Review fixes

Replayed only the sparkline feature onto `cc390-stats-history-charts` (`8e08168`, superseding `5748af2`), preserving the verified h11 connected-socket helper transport, `history_available` checks, timestamp-ordered five-second host buckets, suspended configuration handling, request-start freshness expiry, non-touch pen pointer-leave handling and the Apple blue-and-neutral palette. Added `X-NodeHQ-Network: 1` to the verified h11 request, fixed demo Windows telemetry to always use the generic `Windows-PC` hostname, suppressed sparklines after entirely unavailable measurements, unified server-normalized helper timestamps across `/api/fleet` and `/api/fleet/helpers`, cleared browser sparklines on pairing-generation (`series`) changes and applied opaque reduced-transparency surfaces (with both `backdrop-filter` variants disabled) to Library and Live cards containing sparklines.

Mac verification was limited to `python3 -m py_compile`, `node --check`, static palette/ledger verification and git diff checks (pytest and browser tests are deferred to the Linux runner). Next, run `REQUIRE_E2E=1 ./scripts/test.sh` on Linux (including `pytest`, `node --test tests/helper-stats.test.mjs`, and desktop 1440px + mobile 390px Playwright captures with reduced transparency). No push or merge.
