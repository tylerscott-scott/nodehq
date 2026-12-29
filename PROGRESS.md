# CC-382 · Live stats helper

Round 4 rechecks authorization and both socket endpoints after connecting, bounds headers, protects key storage, rejects FIFO configs, separates missing and ambiguous config paths, aligns filename policy across file routes and prevents delayed readings from becoming live again. See the [regression ledger](docs/BUG_LEDGER.md).

The required gate passed with 467 tests passing and one skipped because tmux was unavailable. Desktop and phone browser checks passed. Windows paths and remote socket changes used simulations. Native Windows ACLs, junctions, named pipes and real Tailscale routing remain unverified.

Next, independently review the local commit and verify Windows and a disposable tailnet before release. No push, PR or deployment in this round.
