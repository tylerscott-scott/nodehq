# CC-382 · Live stats helper

Round 6 keeps last readings offline through config timeouts and Tailscale outages. The dashboard retries incomplete fleet reads. Pairing starts a series before the first poll, and a current sample can restart it after a clock rollback. Superseded fleet requests cannot change connection errors. See the [regression ledger](docs/BUG_LEDGER.md).

Targeted verification passed 204 Python cases and 14 Node cases. The tests used temporary pairings, loopback helpers, simulated Tailscale status and a simulated DOM. The helper held admission slots through handler completion and redacted invalid subcommand arguments. No standalone helper changes were needed.

Next, run the full gate with desktop and phone browser checks, wheel and fresh-clone checks on the box. Verify assistive technology, native Windows and a disposable tailnet before release. No push, PR or deployment in this round.
