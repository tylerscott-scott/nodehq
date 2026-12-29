# CC-382 · Live stats helper

Round 3 fixes dispatch revalidation, fleet loading, file containment, asset ranges, Windows key permissions, stalled counters, mixed card layout and reading expiry. See [the regression ledger](docs/BUG_LEDGER.md).

Native Windows ACL, junction and named-pipe behavior and real Tailscale Serve remain unverified. Windows keys with inherited permissions need re-pairing. Socketless Macs use the documented loopback forwarder.

Next, independently review the local commit and verify Windows and a disposable tailnet before release. No PR or deployment.
