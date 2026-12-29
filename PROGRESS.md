# Alerts and timeline

The review fixes cover delivery order, render recovery, wake and transfer history, demo isolation, token retention and dashboard accessibility. See the [regression index](docs/BUG_LEDGER.md).

Round 3 adds active render checkpoints, links dotted LAN aliases even when the fleet ID is preferred, and keeps delivered transfers visible after a late cancellation.

Only syntax and diff checks were run on the Mac. The next step is the Linux gate with `REQUIRE_E2E=1 ./scripts/test.sh`, including the palette assertion, notification tests and mobile and desktop browser checks.
