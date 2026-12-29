# Bug ledger

## 2026-12-28 · CC-390 · Update tracking review round 3

Local fixes on `cc390-update-tracking` against `f6254d9`.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| A pending response erased a live reading and badge | Treat a missing timestamp as zero when ordering samples within a pairing. | `tests/helper-stats.test.mjs::delayedPending`, `tests/updates-panel.test.mjs::pendingBadge` |
| An older poll blocked details for a replacement or recovered helper | Compare request start order before rejecting a conflicting pairing or state. | `tests/updates-panel.test.mjs::earlierPollBadge`, `tests/updates-panel.test.mjs::badgePairing` |
| Dashboard retry tests failed during rendering | The harness removed the badge import. Supply the real renderer in the dashboard context. | `tests/helper-stats.test.mjs::retryFleet`, `tests/helper-stats.test.mjs::retryDiscovery` |

## 2026-12-28 · CC-390 · Update tracking review round 2

Local fixes on `cc390-update-tracking` against `a2f1292`.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| Helper tracking and update badges conflicted, and badge timers could fire immediately | Keep both imports, refresh paths and ledger histories. Use the request's monotonic and wall clocks to compute remaining time. | `tests/updates-panel.test.mjs::badgeClocks`, `tests/e2e/regressions.mjs::verifyUpdateBadges`, `tests/test_bug_ledger.py::test_bug_ledger_references` |
| An older fleet response displaced a newer detail count | Replacing the card discarded its timestamp. Keep the accepted observation and timer when rebinding the card. | `tests/updates-panel.test.mjs::delayedFleetBadge` |
| A replacement helper inherited the previous helper's count | Detail metadata omitted the pairing series. Return it and start a new observation when the pairing changes. | `tests/test_update_tracking.py::test_live_peer_ownership_badges_and_unpairing`, `tests/updates-panel.test.mjs::badgePairing` |
| A shortened deadline left expired updates visible | An early return left the old timer running. Cancel it and restore the fleet count immediately. | `tests/updates-panel.test.mjs::expiredDetailBadge` |
| Details appeared unavailable when a concurrent poll returned the same sample | Equal timestamps were rejected. Accept a fresh repeat in the same series and keep the earlier deadline. | `tests/updates-panel.test.mjs::matchingDetailBadge` |
| A current Tailscale client showed an older client's update warning | Version and advice were selected separately. Skip advice from records that identify a different installed version. | `tests/test_update_tracking.py::test_tailscale_advice` |

## 2026-12-28 · CC-390 · Update tracking review

Local fixes on `cc390-update-tracking` against `33952d7`.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| Fleet rendering and the ledger conflicted with the helper changes | Keep both ledger entries and draw badges before passing the fleet request start time to helper tracking. | `tests/e2e/regressions.mjs::verifyHelperCards`, `tests/test_bug_ledger.py::test_bug_ledger_references` |
| The peer test required a listening helper | Mock connection setup with the shared in-memory transport and parse a real metrics response. | `tests/test_update_tracking.py::test_live_peer_ownership_badges_and_unpairing` |
| Stalled Tailscale reads could accumulate workers and handles | Run cancellable pipe operations inside the existing probe worker. | `tests/test_update_tracking.py::test_cancel_stalled_pipe`, `tests/test_update_tracking.py::test_stalled_probe_single_flight_discards_late_result` |
| Docker could exceed its time budget | Share one deadline across pipe writes, reads, socket operations and version retries. | `tests/test_update_tracking.py::test_docker_trickle_cannot_reset_deadline`, `tests/test_update_tracking.py::test_cancel_stalled_pipe`, `tests/test_update_tracking.py::test_docker_age_uses_running_images_and_one_deadline` |
| Library and Compact kept expired counts | Schedule badge expiry independently of the Live meters and keep only fleet advice after expiry. | `tests/e2e/regressions.mjs::verifyUpdateBadges` |
| A delayed detail response could overwrite a newer poll | Include helper freshness and compare timestamps and deadlines before replacing counts. | `tests/test_update_tracking.py::test_live_peer_ownership_badges_and_unpairing`, `tests/e2e/regressions.mjs::verifyUpdateBadges` |
| Duplicate IDs shared a badge | Only unique IDs can own a badge. | `tests/test_update_tracking.py::test_ambiguous_fleet_id_is_not_resolved`, `tests/e2e/regressions.mjs::verifyUpdateBadges` |
| Tailscale advice could describe a different installed version | Reuse advice for a known version only on an exact match. | `tests/test_update_tracking.py::test_advice_requires_matching_versions`, `tests/e2e/regressions.mjs::verifyUpdateBadges` |
| Invalid reboot data reached the dashboard | Require canonical UTC and compare uptime with the helper timestamp. | `tests/test_update_tracking.py::test_helper_boot_matches_sample` |
| Demo Windows telemetry included a configured hostname | Use a synthetic name for both identity fields in every demo mode. | `tests/test_update_tracking.py::test_synthetic_windows_identity_and_uptime` |
| Demo uptime values drifted apart | Use the same simulated boot for both values. | `tests/test_update_tracking.py::test_synthetic_windows_identity_and_uptime` |
| Orange and purple appeared in themes and charts | Use blues and neutrals for glass, status and chart colors. | `tests/test_update_tracking.py::test_dashboard_palette_excludes_orange_and_purple` |
| The device sheet stayed translucent under accessibility preferences | Use the opaque theme surface and turn off both blur properties. | `tests/e2e/verify.mjs::verifyUpdates` |

## 2026-12-28 · CC-390 · Demo desktop label

Local change on `cc390-update-tracking`. No pull request opened.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| Demo devices used a model-specific desktop name instead of the requested generic label | The fleet, map and sample notes each supplied their own text. Use Alienware PC throughout. | `tests/test_update_tracking.py::test_demo_isolation`, `tests/test_fleet.py::test_demo_fleet_ignores_local_device_config` |

## 2026-12-28 · CC-382 · Live stats review round 6

Local fixes on `cc7-nodehq-live-stats-helper`. No pull request opened.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| A config timeout stopped Live updates until reload | Missing helper fields looked like unpairing. Flag an inconclusive read, show previous values offline and retry the fleet with a delay capped at 30 seconds. | `tests/test_remote_helper.py::test_fleet_flags_inconclusive_config_until_confirmed`, `tests/helper-stats.test.mjs::retryFleet` |
| A Tailscale outage erased readings for paired peers | The fallback fleet replaced the whole inventory. Retain missing pairings through discovery outages, apply config changes and suspend remote requests until discovery recovers. | `tests/test_remote_helper.py::test_discovery_outage_preserves_only_unchanged_pairings`, `tests/test_remote_helper.py::test_discovery_loss_during_poll`, `tests/helper-stats.test.mjs::retryDiscovery` |
| A delayed pending card erased a successful reading | The series began too late. Assign it on pairing and keep timestamped values ahead of pending responses in the same series. | `tests/test_remote_helper.py::test_series_starts_before_first_success`, `tests/helper-stats.test.mjs::delayedPending` |
| Late fleet requests reversed the connection indicator | Shared errors changed before the render guard. Check request order when setting or clearing errors too. | `tests/helper-stats.test.mjs::fleetRequestOrder` |
| A backward clock correction froze readings | The cached timestamp stayed ahead of current samples. Start a new series when a current sample replaces a reading more than 30 seconds in the future. | `tests/test_remote_helper.py::test_current_sample_resets_series_after_clock_rollback` |

## 2026-12-28 · CC-382 · Live stats review round 5

Local fixes on `cc7-nodehq-live-stats-helper`. No pull request opened.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| NodeHQ could start a connection after the tunnel or address owner changed | A slow config read separated lookup from connect. Check both identities, the tunnel, file generation and freshness just before connecting. Repeat the checks on the connected socket before writing. | `tests/test_remote_helper.py::test_tunnel_change_during_final_config_read`, `tests/test_remote_helper.py::test_final_status_is_bounded_and_checks_config_generation`, `tests/test_remote_helper.py::test_slow_final_metadata_check_discards_ownership` |
| One slow fleet request erased every last good reading | A timeout looked like an empty pairing list. Omit helper data from that response, preserve the cache and require an independent config check before polling. | `tests/test_remote_helper.py::test_attachment_timeout_preserves_paired_readings`, `tests/test_remote_helper.py::test_config_read_timeout_neither_unpairs_nor_authorizes` |
| Late responses replaced newer readings | Arrival order determined which values survived. Sequence fleet requests and compare sample times within one pairing, resetting the series on replacement. | `tests/helper-stats.test.mjs::newestObservation`, `tests/test_remote_helper.py::test_observation_order_resets_on_repair` |
| A sleeping device showed expired readings as live | The monotonic clock could pause. Count elapsed wall time too, keep the earlier deadline and check again on visibility changes and page restoration. | `tests/helper-stats.test.mjs::sleepExpiry`, `tests/helper-stats.test.mjs::monotonicExpiry`, `tests/helper-stats.test.mjs::overlappingExpiry` |
| Live cards failed to initialize on older browsers | A JavaScript selector required `:has()`. Find Live cards first and check each for helper content. | `tests/helper-stats.test.mjs::legacySelector` |
| Large public assets and multipart ranges consumed memory proportional to the response | The handler buffered file bytes and joined the parts. Stream at most 64 KiB per read from the verified descriptor and close it even on cancellation. | `tests/test_files.py::test_public_asset_streams_bounded_reads`, `tests/test_files.py::test_cancelled_asset_closes_verified_descriptor` |
| Screen readers lost device context and missed recovery | The status region repeated a generic warning and cleared on recovery. Announce the device and state together, keeping metric updates outside that region. | `tests/helper-stats.test.mjs::statusTransitions`, `tests/e2e/regressions.mjs::verifyHelperCards` |

## 2026-12-28 · CC-382 · Live stats review round 4

Local fixes on `cc7-nodehq-live-stats-helper`. No pull request opened.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| A slow connection outlived authorization | Connection setup followed the last check. Recheck the pairing, file generation, owner and tunnel on the connected socket before the first write. | `tests/test_remote_helper.py::test_recheck_after_delayed_connect`, `tests/test_remote_helper.py::test_chunked_response_size_limit` |
| A conflicting route could receive credentials | Daemon status alone did not identify the connection. Require the local Tailscale address and the exact paired peer and port. | `tests/test_remote_helper.py::test_connected_route_must_match_self_and_peer` |
| Windows upload names could leave the share or select a stream | Both upload flows accepted reserved names. Validate before joining, recheck stored names and verify the final collision destination. | `tests/test_files.py::test_windows_upload_names_rejected_before_join`, `tests/test_files.py::test_transfer_rechecks_manifest_before_windows_publication`, `tests/test_files.py::test_upload_publication_stays_inside_share` |
| Delayed responses revived stale readings | A new response object restarted the countdown. Time both fleet requests and helper polls from their monotonic start and retain the earliest deadline per device and timestamp. | `tests/e2e/regressions.mjs::verifyHelperCards` |
| Some successful POSIX uploads disappeared | Read paths applied Windows rules everywhere. Use the same platform-aware restrictions for uploads, listing, preview and download. | `tests/test_files.py::test_posix_upload_names_round_trip` |
| A malformed optional config path disabled unrelated files | Treat a non-directory parent as missing. If the identity is uncertain, permit only assets matching the installed wheel digest. | `tests/test_files.py::test_non_directory_config_parent_is_absent`, `tests/test_files.py::test_ambiguous_config_requires_verified_asset` |
| A FIFO could stall the fleet before helper attachment | The shared config reader used a blocking open. Open nonblocking on POSIX and check the descriptor type before parsing. | `tests/test_remote_helper.py::test_fleet_ignores_fifo_config` |
| Unauthenticated headers could consume megabytes per handler | The parser limited individual lines only by size and count. Limit their combined size to 16 KiB and return 431 on overflow. | `tests/test_helper.py::test_header_budget_before_auth` |
| A writable config directory allowed key replacement | Creating an existing directory left its permissions unchecked. Check ownership and write permissions on the directory descriptor used to open the key. | `tests/test_helper.py::test_token_directory_permissions` |
| Extra key file data could be ignored | Reading a fixed prefix and stripping whitespace hid trailing data. Read one byte beyond the maximum key with CRLF and validate the entire result. | `tests/test_helper.py::test_token_rejects_truncated_prefix` |

## 2026-12-28 · CC-382 · Live stats review round 3

Local fixes on `cc7-nodehq-live-stats-helper`. No pull request opened.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| A pairing read could outlive the tunnel or IP owner | Recheck status after configuration work, compare identities and reject late results or changed file generations. | `tests/test_remote_helper.py::test_tunnel_change_during_final_config_read`, `tests/test_remote_helper.py::test_final_status_is_bounded_and_checks_config_generation`, `tests/test_remote_helper.py::test_slow_final_metadata_check_discards_ownership` |
| Remote polling worked with a missing or expired local identity | Require a current, unique Self record and valid local Tailscale addresses. | `tests/test_remote_helper.py::test_remote_poll_requires_current_self` |
| Ordinary fleets waited for shared storage | Ignore non-file configuration paths, skip share resolution for empty pairings and bound the wait for a single in-flight config read. | `tests/test_remote_helper.py::test_fleet_without_helpers_skips_share`, `tests/test_remote_helper.py::test_stalled_attachment_returns_plain_fleet`, `tests/test_remote_helper.py::test_attachment_skips_non_file_config` |
| A hard-linked installation returned 404 for its dashboard | Separate package and share link rules, check wheel hashes where available and protect the opened config identity in both paths. | `tests/test_files.py::test_hardlinked_package_keeps_dashboard_and_protects_config`, `tests/test_files.py::test_hardlinked_asset_must_match_wheel_record` |
| Windows paths could escape the asset or download root | Reject embedded drives, streams and reparse points. Compare the final opened handle path to the validated destination. | `tests/test_files.py::test_windows_component_syntax_denied_before_join`, `tests/test_files.py::test_reparse_parent_rejected_on_both_routes`, `tests/test_files.py::test_opened_windows_handle_must_stay_under_root` |
| Valid multiple asset ranges returned 416 | Merge overlapping intervals and serve multipart GET and HEAD from the verified descriptor. | `tests/test_files.py::test_public_multipart_ranges_and_head` |
| Oversized byte offsets caused HTTP 500 | Bound ASCII decimal fields before converting either endpoint. | `tests/test_files.py::test_oversized_range_fields_rejected_for_assets_and_downloads` |
| A paired neighbor shrank the host and moved its controls | Measure the original grid with each device’s own metrics and action rows, then preserve unpaired heights. | `tests/e2e/regressions.mjs::verifyHelperCards` |
| A browser clock offset changed when readings expired | Supply remaining milliseconds from the server and use a monotonic browser deadline. | `tests/test_remote_helper.py::test_server_freshness_counts_down_without_mutating_cache`, `tests/e2e/regressions.mjs::verifyHelperCards` |
| A stalled counter held request slots after disconnect | Give each provider one reusable worker with a deadline. Return null while that worker is blocked. | `tests/test_helper.py::test_stalled_provider_releases_slots_and_reuses_workers` |
| Windows accepted redirected or broadly readable helper keys | Refuse reparse points and non-regular files. Create with a protected owner-only DACL and verify it before use. | `tests/test_helper.py::test_windows_token_rejects_reparse_points`, `tests/test_helper.py::test_windows_key_rejects_non_regular_file`, `tests/test_helper.py::test_windows_key_owner_acl_checked_before_use` |

## 2026-12-28 · CC-382 · Live stats review round 2

Local fixes on `cc7-nodehq-live-stats-helper`. No pull request opened.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| Direct helper traffic could leave the tunnel | Require an explicit kernel tunnel for polling and binding. | `tests/test_helper.py::test_remote_bind_requires_kernel_tunnel` |
| Windows remote binds failed and socketless Macs lacked setup instructions | Query the protected Windows pipe. Use loopback and Serve if the daemon cannot be verified. | `tests/test_helper.py::test_windows_protected_pipe_status`, `tests/test_helper.py::test_loopback_tcp_forward_preserves_helper_auth` |
| Ambiguous devices could receive credentials | Match the exact stable ID and check current, exclusive IP ownership. | `tests/test_remote_helper.py::test_reject_unverified_remote_identity` |
| Queued requests could use old credentials | Read the pairing again after waiting for a slot and device status. | `tests/test_remote_helper.py::test_pair_change_prevents_dispatch` |
| Slow helpers hid healthy readings | Bound response time separately from the shared background refresh. | `tests/test_remote_helper.py::test_mixed_fleet_deadline_and_single_flight` |
| Unpaired cards shrank | Scope grid alignment to cards with helper stats. | `tests/e2e/regressions.mjs::verifyHelperCards` |
| An external config name blocked unrelated files | Check the destination path and file identity in both upload flows. | `tests/test_files.py::test_custom_config_basename_does_not_reserve_share` |
| Public assets could disclose the devices file | Check the opened descriptor on every asset route. | `tests/test_files.py::test_public_assets_never_serve_device_config` |
| One source could exhaust worker slots | Limit admissions per source before starting handlers. | `tests/test_helper.py::test_source_limit_leaves_room_and_releases_on_error` |
| Config reads could stall the dashboard | Move filesystem work to worker threads and apply results on the event loop. | `tests/test_remote_helper.py::test_config_checks_off_event_loop` |

## Lessons learned

- Check request order at every shared state change, including error banners and connection indicators.
- Cover the entire observation series in race tests, from the first pending response through recovery and replacement.
- Count connection attempts separately from credential writes in authorization tests.
- Treat a failed config read as inconclusive. Only a confirmed pairing change invalidates its readings.
- Track sample identity and expiry across every view and response that can change a count.
- Recheck authorization after connection setup, on the socket that will carry the credentials.
- Apply one filename policy when accepting, publishing and reading files on each platform.
- Test every route to a private file, including aliases and collision names.
- Compare mixed rows with different action counts against the original unpaired layout.
- Bound the operation holding a slot as well as the socket using it.
