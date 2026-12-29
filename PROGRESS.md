# CC-382 · Live stats helper

Round 6 keeps last readings offline through config timeouts and Tailscale outages. The dashboard retries incomplete fleet reads. Pairing starts a series before the first poll, and a current sample can restart it after a clock rollback. Superseded fleet requests cannot change connection errors. See the [regression ledger](docs/BUG_LEDGER.md).

Targeted verification passed 204 Python cases and 14 Node cases. The tests used temporary pairings, loopback helpers, simulated Tailscale status and a simulated DOM. The helper held admission slots through handler completion and redacted invalid subcommand arguments. No standalone helper changes were needed.

Next, run the full gate with desktop and phone browser checks, wheel and fresh-clone checks on the box. Verify assistive technology, native Windows and a disposable tailnet before release. No push, PR or deployment in this round.

## CC-390 · Live Stats history

Added in-memory host and helper history, authenticated reads and a History sheet in Connections → Live. The series and summaries use percentage readings only. Demo series are simulated.

Static review covered sampling, pairing changes, focus, and responsive layout rules. Python and JavaScript syntax checks passed. The Mac was reserved for editing and syntax checks, so runtime behavior and visual quality remain unverified. Next, run the Python suite and browser verification on Linux, including the new 390px and 1440px captures. The history integration now uses the socket verification and freshness tracking from `33952d7`.
