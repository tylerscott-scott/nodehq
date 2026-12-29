# CC-382 · Live stats helper

Round 2 addresses tunnel and device verification, pairing changes, bounded refreshes, handler admission, file privacy and unpaired Live layout. See [the regression ledger](docs/BUG_LEDGER.md).

Native Windows named-pipe and real Tailscale Serve checks remain unverified. Socketless Macs use the documented loopback forwarder. Remote configurations must use exact stable device IDs.

Next, review the local commit and test on a disposable tailnet before release. Nothing has been published.
