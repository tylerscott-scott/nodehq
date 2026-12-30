# NodeHQ 1.3.0 release candidate

The release branch combines #20, #21, #22, #23, #24, #25, #27, #28 and #29 on main after #33 and #34.

The release excludes the device allowlist and access-control changes in #26.

See the [release notes](docs/RELEASE_NOTES_1.3.0.md) for the upgrade path and the [Playwright gallery](docs/media/pr-proof/v1.3-rc/README.md) for all seven tabs plus six additional views at both viewport sizes. The phone captures use Chromium touch emulation. Hardware, network events and update counts in the gallery are simulated.

PR #35 addresses the 19 findings from the independent release review. The regression guards cover dark themes, status colors, update and history outages, demo restrictions and older browsers. A fresh review and merge decision are pending.

Run the full browser gate with `REQUIRE_E2E=1 ./scripts/test.sh`. Keep tmux on PATH to exercise the two disposable terminal servers. The ledger tracks the two known expected failures under BUG-091 and BUG-111. Native phone testing and live alert delivery remain outside this review.
