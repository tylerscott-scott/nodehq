# CC-390 · Update tracking

Added cached, read-only OS, Tailscale, container and reboot readings to the helper and dashboard. Device options show Updates & Uptime in all three fleet views. Demo data stays independent of local devices and services.

Review fixes on base `33952d7` bound daemon I/O, isolate demo Windows telemetry, validate uptime and client advice, and keep only current badges on unique cards. The device sheet respects reduced transparency and increased contrast. See the [regression ledger](docs/BUG_LEDGER.md).

Round 2 rebased the branch onto `a2f1292`. Helper stats and update badges share request ordering and expiry rules. Detail responses identify the pairing, fleet reloads retain newer counts, and repeated samples keep the earliest deadline. Tailscale advice now skips records for other installed versions.

Round 3 rebased onto `f6254d9` with discovery retries and Round 2 badge expiry intact. Pending responses preserve timestamped readings in the same pairing. Earlier polls no longer block replacement or recovery details. The dashboard harness now binds the badge renderer.

The Mac handoff allows lightweight syntax checks only. Next, run `bash scripts/test.sh` on Linux, including the ledger, privacy, update tracking and new badge regressions, then review desktop and 390px browser proof. Native macOS and Windows collectors and real daemon responses remain unverified.

## CC-382 · Live stats helper

Round 6 keeps last readings offline through config timeouts and Tailscale outages. The dashboard retries incomplete fleet reads. Pairing starts a series before the first poll, and a current sample can restart it after a clock rollback. Superseded fleet requests cannot change connection errors. See the [regression ledger](docs/BUG_LEDGER.md).

Targeted verification passed 204 Python cases and 14 Node cases. The tests used temporary pairings, loopback helpers, simulated Tailscale status and a simulated DOM. The helper held admission slots through handler completion and redacted invalid subcommand arguments. No standalone helper changes were needed.

Next, run the full gate with desktop and phone browser checks, wheel and fresh-clone checks on the box. Verify assistive technology, native Windows and a disposable tailnet before release. No push, PR or deployment in this round.
