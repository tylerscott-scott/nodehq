# CC-382 · Live stats helper

Round 6 keeps last readings offline through config timeouts and Tailscale outages. The dashboard retries incomplete fleet reads. Pairing starts a series before the first poll, and a current sample can restart it after a clock rollback. Superseded fleet requests cannot change connection errors. See the [regression ledger](docs/BUG_LEDGER.md).

Targeted verification passed 204 Python cases and 14 Node cases. The tests used temporary pairings, loopback helpers, simulated Tailscale status and a simulated DOM. The helper held admission slots through handler completion and redacted invalid subcommand arguments. No standalone helper changes were needed.

Next, run the full gate with desktop and phone browser checks, wheel and fresh-clone checks on the box. Verify assistive technology, native Windows and a disposable tailnet before release. No push, PR or deployment in this round.

## CC-390 · Live Stats history

Added in-memory host and helper history, authenticated reads and a History sheet in Connections → Live. The series and summaries use percentage readings only. Demo series are simulated.

Rebased CC-390 onto `33952d7`. Accepted helper samples now feed history after socket verification. Failed configuration reads pause polling without clearing history. The host combines partial readings in five-second intervals, and the series evict by timestamp. Invalid or missing identities detach host history. The dashboard retains helper expiry tracking, dismisses pen hover, and applies opaque Live cards when requested. The palette and Alienware PC demo labels are consistent across views.

Python, JavaScript and Swift syntax checks and `git diff --check` passed on the Mac. Runtime and visual verification remain pending. Next, run `REQUIRE_E2E=1 ./scripts/test.sh` on Linux and inspect the 390px and 1440px captures. The earlier CC-382 results above cover only the base.
