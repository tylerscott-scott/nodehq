# Device allowlist and viewer access

The draft now includes the 1.3 release changes and keeps Docker gateway isolation. Device checks normalize mapped addresses. Viewer responses project approved monitoring fields and the client skips admin-only polls. See [the upgrade notes](docs/RELEASE_NOTES_UNRELEASED.md) and BUG-295 through BUG-303.

Owner review is pending. Before rollout, check the chosen device list against the Docker probe and a disposable Serve client. No live configuration was changed.

# NodeHQ 1.3.0 release candidate

The release branch combines #20, #21, #22, #23, #24, #25, #27, #28 and #29 with main through #19 (`0c56447`), including #33 and #34.

The release excludes the device allowlist and access-control changes in #26.

See the [release notes](docs/RELEASE_NOTES_1.3.0.md) for the upgrade path and the [Playwright gallery](docs/media/pr-proof/v1.3-rc/README.md) for all seven tabs plus six additional views on desktop and phone, plus tablet and landscape examples. The touch captures use Chromium emulation. Hardware, network events and update counts in the gallery are simulated.

PR #35 addresses the 19 findings from the independent release review. The regression guards cover dark themes, status colors, update and history outages, demo restrictions and older browsers. The mobile checks now exercise the release controls, session identities and map overlays. The timeout regressions cover delayed pipe cleanup and one or two queued helpers. The four P3 follow-ups cover landscape Device Options, helper pairing recovery, Windows diagnostic paths and the Docker 1.2 import. Docker upgrades need the temporary read-only bind or the stdin import before first startup. A fresh review and merge decision are pending.

Run the full browser gate with `REQUIRE_E2E=1 ./scripts/test.sh`. Keep tmux on PATH to exercise the two disposable terminal servers. The ledger tracks the two known expected failures under BUG-091 and BUG-111. Native phone testing and live alert delivery remain outside this review.

## v1.4 Local AI preview

Draft #38 adds a read-only [Local AI fleet](docs/LOCAL_AI.md) for admins. Viewers see a notice without polling. Tabs share one live scrape for 2.5 seconds. Older servers without activity readings show Unknown. The [gallery](docs/media/pr-proof/v1.4-local-ai/README.md) uses Demo only.

The first adapter supports one configured llama.cpp server. Remote discovery and additional live backends remain future work. Review the fixture results and the additive disk field before release.

## December 31 release rehearsal

A delayed inventory read reproduced the macOS Python 3.11 history failure. Confirmed inventory tests now control the display deadline. The real timeout case checks the first successful poll and history point after recovery. See BUG-286.

The isolated browser walkthrough used a sample fleet and local service fixtures. The Docker rehearsal imported a read-only 1.2 file, retained a later edit across restarts and verified the volume after unmounting the old file. BUG-294 limits forwarding to the IPv4 bridge gateway. With forwarding enabled, the host reached Device Settings using a test identity. Both the default bridge and a second container on the dedicated bridge timed out. Keep the host mapping on loopback. Tyler still needs to review the Compose change and current CI before deciding whether to merge.

## December 31 mobile polish

Draft #40 covers the narrow map, safe areas, touch sizing, navigation focus, reduced motion and software keyboards in Live and Demo. The [phone and tablet comparisons](docs/media/pr-proof/mobile-safe-areas/README.md) use fixtures. See BUG-241, BUG-282 and BUG-304 through BUG-310 for the regression checks.

Chromium and WebKit ran at seven phone and tablet sizes. Keyboard and cutout checks used emulation. Physical iPhone and iPad checks and review of the draft remain open.

The required Chromium sweep also checks 1366 × 1024. BUG-311 covers the two Wake requests. Delaying route dispatch reproduced the Ubuntu timeout. The first handler now claims its request before the retry. Review the wide tablet capture with the other comparisons.
