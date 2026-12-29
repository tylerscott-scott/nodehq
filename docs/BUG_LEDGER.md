# Bug ledger

## 2026-12-28 · CC-390 · Card mini-sparklines review

Local fixes on `cc390-card-mini-sparklines` after replaying `0a34346` and `37323c4` onto `cc390-stats-history-charts` (`965ce35`). No pull request merged.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| Sparklines branched off an older base and conflicted with target `965ce35`, dropping identity, discovery-retry, rollback, pending-series, dialog and request-order fixes | Replay only the sparkline commits onto `965ce35`, preserving exact `_stable_id` ownership and `history_identity`, outage reconciliation, shared discovery retry, clock rollback recovery, pending pairing `series`, independent History dialog controller and `apiFetch` current-request guard. | `tests/test_stats_history.py::test_fleet_outage_hides_and_reconciles_history`, `tests/test_stats_history.py::test_identity_loss_while_config_unreadable`, `tests/test_stats_history.py::test_live_polls_retry_suspended_discovery`, `tests/test_stats_history.py::test_clock_rollback_restarts_helper_history`, `tests/helper-stats.test.mjs::historyRetry`, `tests/helper-stats.test.mjs::fleetRequestOrder`, `tests/helper-stats.test.mjs::delayedPending` |
| An unavailable measurement arriving before any valid reading was discarded, letting an older valid reading render a current sparkline | Retain `latest_unavailable` even when the device ring is initially empty so older valid points stay suppressed until a newer valid reading arrives. | `tests/test_card_mini_sparklines.py::test_initial_unavailable_measurement_suppresses_older_valid_sparkline` |
| Unpaired host sparklines bypassed freshness tracking so delayed fleet responses and sleeping tabs rendered expired host charts | Supply server-calculated `sparklines_fresh_ms` from `MetricsHistory.attach_sparklines` and enforce request-start deadlines, repeat expiry and visibility/pageshow expiry for unpaired host sparklines. | `tests/test_card_mini_sparklines.py::test_host_sparklines_include_server_remaining_freshness`, `tests/helper-stats.test.mjs::hostSparklineFreshness` |
| New sparkline Node tests left the initial helper fetch unresolved, ring test exhausted a 4-item clock iterator during `MetricsHistory()` init, and E2E history waited on a CPU counter hidden by sparklines | Queue initial helper responses in Node fixtures, construct `MetricsHistory` before scoping the clock mock to `metrics_history`, and wait for `.spark-cpu b` in `verifyHistoryRefresh`. | `tests/helper-stats.test.mjs::sparklinePairingReset`, `tests/helper-stats.test.mjs::sparklineExpiryNoRevive`, `tests/helper-stats.test.mjs::sparklineNormalizedTimestamps`, `tests/test_card_mini_sparklines.py::test_ring_keeps_network_only_samples_and_drops_invalid_values`, `tests/e2e/history.mjs::verifyHistoryRefresh` |
| Sparklines branched off the older HTTPX helper transport and conflicted with connected-socket checks | Replay the sparkline commit onto `cc390-stats-history-charts`, preserve `HelperStats._request()` h11 route verification and add `X-NodeHQ-Network: 1` to the verified request. | `tests/test_card_mini_sparklines.py::test_dashboard_requests_rates_but_accepts_old_helpers`, `tests/test_remote_helper.py::test_connected_route_must_match_self_and_peer` |
| Demo Windows telemetry returned the configured hostname in `hostname` and `source_host` | Supply the fixed generic `DEFAULT_HOSTNAME` whenever demo mode is active in both `main.py` and `windows_telemetry.py`. | `tests/test_hosted_demo.py::test_demo_windows_telemetry_never_exposes_configured_hostname` |
| Invalid or missing host identities kept stale history associations and could render sparklines | Preserve `history_available` checks, detach missing host IDs and omit sparklines when `history_available` is false or history is suspended. | `tests/test_card_mini_sparklines.py::test_invalid_host_identity_and_suspension_omit_sparklines`, `tests/test_stats_history.py::test_fleet_identity_loss_detaches_live_host` |
| Appending every host sample shortened six-hour retention and arrival-order eviction dropped newer points | Preserve timestamp-ordered five-second host buckets with per-metric timestamps extended for `net_rx_bps` and `net_tx_bps`. | `tests/test_card_mini_sparklines.py::test_host_buckets_preserve_six_hours_with_network_fields`, `tests/test_card_mini_sparklines.py::test_fleet_batches_host_and_helper_without_repolling` |
| Entirely unavailable samples were discarded so sparklines showed the preceding reading as current | Track the latest unavailable measurement timestamp per series and suppress sparklines on both server and client until a newer valid reading arrives. | `tests/test_card_mini_sparklines.py::test_entirely_unavailable_sample_suppresses_sparkline`, `tests/helper-stats.test.mjs::sparklineNormalizedTimestamps` |
| Configuration timeouts erased paired helper history | Retain suspended-polling behavior and forget readings only on confirmed removal, replacement or role change. | `tests/test_stats_history.py::test_config_uncertainty_suspends_polling_without_forgetting` |
| Future-skewed helper timestamps caused browser duplicates and rejected post-correction readings | Normalize helper timestamps once on the server for both `/api/fleet` and `/api/fleet/helpers`, deduplicating repeated raw timestamps and accepting corrected readings. | `tests/test_card_mini_sparklines.py::test_future_helper_timestamp_is_server_normalized_and_recovers_after_clock_fix`, `tests/helper-stats.test.mjs::sparklineNormalizedTimestamps` |
| Replacing a pairing under the same device ID appended new readings to the old browser sparkline series | Track the nonsecret pairing-generation `series` identifier per sparkline buffer and clear cached points whenever it changes. | `tests/test_card_mini_sparklines.py::test_pairing_replacement_rotates_series_and_clears_sparklines`, `tests/helper-stats.test.mjs::sparklinePairingReset` |
| Post-parse freshness keyed by object identity let delayed or repeated responses revive expired charts | Retain request-start monotonic/wall timing and earliest-expiry tracking across Library and Live sparkline cards. | `tests/helper-stats.test.mjs::sparklineExpiryNoRevive`, `tests/e2e/regressions.mjs::verifyHelperCards` |
| Pen hover could leave chart tooltips open and memory traces used non-blue teal | Preserve non-touch `pointerleave` handling, stylus test, Apple blue `#0369a1` memory trace and blue status dots. | `tests/e2e/history.mjs::verifyHistoryRefresh`, `tests/test_assets_and_routes.py::test_dashboard_palette_only_blues_and_neutrals` |
| Reduced transparency kept Library and unpaired host sparkline cards translucent | Apply `background: var(--sheet-bg)` and disable both `backdrop-filter` and `-webkit-backdrop-filter` on cards containing sparklines. | `tests/test_card_mini_sparklines.py::test_reduced_transparency_covers_sparkline_cards`, `tests/e2e/verify.mjs::verifyCardSparklines`, `tests/e2e/regressions.mjs::verifyOpaqueLiveCards` |

## 2026-12-28 · CC-390 · History chart review round 3

Local fixes on `cc390-stats-history-charts` rebased onto `f6254d9`.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| The history branch lost base discovery and request ordering fixes | Retain offline samples, pairing and socket checks, guarded errors, capped retries and the Live fixture. | `tests/test_remote_helper.py::test_discovery_loss_during_poll`, `tests/test_remote_helper.py::test_recheck_after_delayed_connect`, `tests/helper-stats.test.mjs::fleetRequestOrder`, `tests/helper-stats.test.mjs::retryFleet`, `tests/helper-stats.test.mjs::delayedPending` |
| Pending assertions omitted the pairing series | Check that each replacement starts a fresh series and its first successful poll keeps it. | `tests/test_stats_history.py::test_helper_replay_and_identical_repair`, `tests/test_stats_history.py::test_config_uncertainty_suspends_polling_without_forgetting` |
| Clock rollback froze the last reading | Only a fresh sample can restart a series whose previous timestamp is too far in the future. Clear the old chart when it does. | `tests/test_stats_history.py::test_clock_rollback_restarts_helper_history` |
| Restoring credentials after removal during an outage revived old readings | Apply confirmed config changes against retained devices while dispatch stays suspended. | `tests/test_stats_history.py::test_fleet_outage_hides_and_reconciles_history` |
| A missing peer kept its chart while config was unreadable | Reconcile confirmed fleet changes before suspending on config failure. | `tests/test_stats_history.py::test_identity_loss_while_config_unreadable` |
| Case-only changes transferred host and peer history | Compare exact owners on the server and use opaque identifiers to distinguish reused cards. | `tests/test_stats_history.py::test_fleet_outage_hides_and_reconciles_history`, `tests/helper-stats.test.mjs::changedIdentity` |
| Live tabs stalled after another client detected an outage | Host and helper polls share a rate-limited discovery retry. | `tests/test_stats_history.py::test_live_polls_retry_suspended_discovery` |
| Attachment retries closed History | Separate the dialog from card polling and close it on device or view changes. | `tests/helper-stats.test.mjs::historyRetry` |

## 2026-12-28 · CC-390 · History chart review round 2

Local fixes on `cc390-stats-history-charts` after rebasing onto `a2f1292`. No pull request opened.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| A timeout could erase targets or let an earlier config read authorize dispatch | Keep confirmed pairs separate from dispatch permission. Require a new successful read and retain both socket checks. | `tests/test_stats_history.py::test_older_config_read_cannot_lift_timeout`, `tests/test_stats_history.py::test_config_uncertainty_suspends_polling_without_forgetting`, `tests/test_remote_helper.py::test_recheck_after_delayed_connect` |
| The Live grid lost ordering and its test fixture lacked a view | Retain the base request clocks, restore newer readings, and give the grid fixture the Live view. Bind History on host-only grids. | `tests/helper-stats.test.mjs::newestObservation`, `tests/helper-stats.test.mjs::overlappingExpiry`, `tests/e2e/history.mjs::verifyHistoryRefresh` |
| Old samples could roll back the current value or reappear after identical re-pairing | Reject older timestamps and require the pairing generation to match from dispatch through acceptance. | `tests/test_stats_history.py::test_helper_replay_and_identical_repair` |
| A Tailscale outage emptied both histories | Pause access, sampling and dispatch until the fleet and configuration recover. Discard changed identities before restoring access. | `tests/test_stats_history.py::test_fleet_outage_hides_and_reconciles_history` |
| A failed configuration read removed the helper cards and stopped polling | Return HTTP 503 for temporary failure. Retry missing attachments and refresh the fleet on confirmed removal. | `tests/test_stats_history.py::test_config_outage_and_removal_have_distinct_responses`, `tests/helper-stats.test.mjs::retryHelpers`, `tests/helper-stats.test.mjs::retryAttachment` |
| An arbitrary host ID exposed early local readings | Keep provisional readings outside the public ID lookup until identification. | `tests/test_stats_history.py::test_provisional_host_is_private_until_identified` |
| Older browsers lost charts and host counters | Fall back to a cancellable controller and clean up timers and listeners after body parsing. | `tests/helper-stats.test.mjs::legacyDeadline`, `tests/e2e/history.mjs::verifyHistoryRefresh` |
| The palette check missed teal, green and red | Check blue and neutral values across CSS, JS, SVG and the Swift theme. | `tests/test_assets_and_routes.py::test_dashboard_palette_only_blues_and_neutrals` |

## 2026-12-28 · CC-390 · History chart review

Local fixes on `cc390-stats-history-charts`. No pull request opened.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| Helper history used a removed update path and tests could open real sockets | Record only accepted, fresh samples in the poll loop. Mock the request before connection setup and exercise polling, including in-flight removal. | `tests/test_stats_history.py::test_stale_failed_repeated_and_replaced_helper_results`, `tests/test_stats_history.py::test_helper_poll_records_once_and_removal_forgets_history` |
| A helper-only guard could disable host history or a delayed response could extend freshness | Bind history before the guard and preserve the earliest expiry measured from the start of each request. | `tests/e2e/history.mjs::verifyHistoryRefresh`, `tests/e2e/regressions.mjs::verifyHelperCards` |
| A configuration timeout erased history | Pause polling and compare recovered settings with the last confirmed pairings. | `tests/test_stats_history.py::test_config_uncertainty_suspends_polling_without_forgetting` |
| Host readings could follow an invalid or missing fleet ID | Detach the previous ID and prevent hostname fallbacks from collecting history. | `tests/test_stats_history.py::test_invalid_host_identity_clears_association`, `tests/test_stats_history.py::test_fleet_identity_loss_detaches_live_host`, `tests/test_stats_history.py::test_paired_hostname_cannot_substitute_for_missing_host_id` |
| A late reading could displace a newer sample | Order points by sample time before eviction. | `tests/test_stats_history.py::test_late_samples_evict_by_timestamp` |
| Concurrent host polls filled six hours of storage in about 2.4 hours | Keep the latest available value per counter in each five-second interval. | `tests/test_stats_history.py::test_six_hours_of_overlapping_host_polls`, `tests/test_stats_history.py::test_host_bucket_keeps_latest_available_value_per_metric` |
| Pen hover blocked subsequent chart updates | Dismiss non-touch hover selections on exit while retaining keyboard focus and touch selection. | `tests/e2e/history.mjs::verifyHistoryRefresh` |
| Unpaired host counters stayed translucent | Apply opaque surfaces and disable backdrop filters on Live cards with counters. | `tests/e2e/regressions.mjs::verifyOpaqueLiveCards` |
| Gradients, charts and indicators used colors outside the dashboard palette | Use blues and neutrals for the affected surfaces and status indicators. | `tests/test_assets_and_routes.py::test_dashboard_palette_only_blues_and_neutrals` |
| Demo screens and notes used a model-specific name | Use Alienware PC in fleet cards, topology and hosted demo files. | `tests/test_fleet.py::test_demo_fleet_ignores_local_device_config`, `tests/test_hosted_demo.py::test_hosted_demo_is_public_read_only_and_sanitized` |
| Removing a helper paired to the host could leave old samples visible | Store readings under the fleet ID once known so pairing changes clear the correct ring. | `tests/test_stats_history.py::test_self_pairing_removal_and_host_identity_changes` |
| Charts could stop updating after a mouse click | Release pointer focus on exit and pause redraw only for a visible selection. | `tests/e2e/history.mjs::verifyHistoryRefresh` |
| History changed the set of actions measured in mixed Live rows | Give History its own control and exclude helper-only controls from the original row measurement. | `tests/e2e/regressions.mjs::verifyHelperCards` |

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
- Recheck authorization after connection setup, on the socket that will carry the credentials.
- Apply one filename policy when accepting, publishing and reading files on each platform.
- Test every route to a private file, including aliases and collision names.
- Compare mixed rows with different action counts against the original unpaired layout.
- Bound the operation holding a slot as well as the socket using it.
