# Bug ledger

## 2026-12-28 · CC-390 · Hardware readings

PR #25 on `cc390-apple-silicon-temps-gpu-smart`.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| Local AI showed a healthy disk after Live reported failure | Share one sample and its earliest expiry across panels. Clear a failed request only when that panel recovers. | `tests/helper-stats.test.mjs::hostPanels` |
| Local AI kept its Healthy badge and speeds through timeouts | Give all backend probes one budget, skip redundant model probes and clear status and metrics when the request fails. | `tests/test_local_ai_and_telemetry.py::test_local_ai_fallback_shares_poll_deadline`, `tests/test_local_ai_and_telemetry.py::test_local_ai_snapshot_does_not_reprobe_unknown_model`, `tests/e2e/regressions.mjs::verifyLocalHardware` |
| A restart after a clock rollback hid new disk failures | Scope generations to a random server instance and reject replies from retired instances. | `tests/test_hardware_health_and_apple_silicon.py::test_host_restart_after_clock_rollback`, `tests/helper-stats.test.mjs::hostRestart` |
| The hardware branch conflicted with the latest helper changes | Rebased onto `a2f1292`, preserving verified connections, request sequencing, device announcements and the hardware block in the helper fixture. | `tests/test_remote_helper.py::test_tunnel_change_during_final_config_read`, `tests/helper-stats.test.mjs::newestObservation`, `tests/helper-stats.test.mjs::statusTransitions` |
| Host readings stayed healthy across sleep | Compare both client clocks on expiry, page restoration and visibility changes. Keep the earlier deadline on repeats. | `tests/helper-stats.test.mjs::hostSleep`, `tests/helper-stats.test.mjs::hostRepeat` |
| Server caches could outlive their time limits during sleep | Count elapsed wall and monotonic time from the start of the host and SMART probes. | `tests/test_hardware_health_and_apple_silicon.py::test_cached_host_freshness_runs_down`, `tests/test_hardware_health_and_apple_silicon.py::test_smart_cache_including_errors` |
| A delayed fleet reply hid a newer disk failure | Compare host sample generations across both endpoints. | `tests/helper-stats.test.mjs::hostOrder`, `tests/test_hardware_health_and_apple_silicon.py::test_host_generation_survives_clock_correction` |
| Local AI retained old readings on failed or stalled refreshes | Share the Live expiry and request deadline through JSON decoding. | `tests/e2e/regressions.mjs::verifyLocalHardware`, `tests/helper-stats.test.mjs::hostTimeout` |
| macOS partitions showed invented disk numbers | Use the whole disk identifier and highest severity per disk, or report an unidentified failure. | `tests/test_hardware_health_and_apple_silicon.py::test_diskutil_partition_mapping` |
| Inherited stdout writers left blocked readers accumulating | Reserve one reader per diagnostic until the pipe closes. | `tests/test_hardware_health_and_apple_silicon.py::test_inherited_stdout_blocks_replacement_until_eof` |
| Demo usage grew indefinitely and each poll counted all events | Prune expired demo events and update running totals within one in-memory transaction. | `tests/test_token_store.py::test_demo_window_prunes_on_snapshots_and_summary_reads`, `tests/test_token_store.py::test_demo_polls_do_not_rescan_events`, `tests/test_token_store.py::test_demo_simulation_refuses_persistent_storage` |
| Demo CPU, GPU and memory varied between routes | Use the same time-based sample for Fleet, the host endpoint and Local AI. | `tests/test_hardware_health_and_apple_silicon.py::test_demo_routes_share_hardware_sample` |
| The selectable AI icon used off-palette colors | Use blue highlights and include all shipped SVGs in the palette guard. | `tests/test_assets_and_routes.py::test_dashboard_and_charts_use_blue_or_neutral_colors` |
| Missing macOS pressure data could appear normal | The parser defaulted to normal even on unrecognized output. Require a valid label, percentage or usable page counts. | `tests/test_hardware_health_and_apple_silicon.py::test_pressure_parser`, `tests/test_hardware_health_and_apple_silicon.py::test_pressure_precedence_and_vm_fallback` |
| Host GPU always appeared unavailable | Host telemetry hardcoded a missing value and the UI only accepted demo utilization. Use the validated helper counters and render measured loads. | `tests/test_hardware_health_and_apple_silicon.py::test_extended_and_original_contracts`, `tests/test_local_ai_and_telemetry.py::test_macos_non_root_telemetry_parsers` |
| Apple Silicon die temperatures were missing | Recognize PMU tdie and performance and efficiency core MTR sensor labels. | `tests/test_hardware_health_and_apple_silicon.py::test_apple_silicon_cpu_labels` |
| The hardware request conflicted with the verified helper transport | Negotiate hardware on the verified h11 socket and retain request start times for freshness checks. | `tests/test_remote_helper.py::test_only_current_device_addresses_receive_auth`, `tests/test_remote_helper.py::test_connected_route_must_match_self_and_peer`, `tests/e2e/regressions.mjs::verifyHelperCards` |
| Simulated Local AI activity wrote to the host database | Route demo events and both summary reads through the same in-memory store. | `tests/test_token_store.py::test_demo_accounting_never_writes_live_database`, `tests/test_hardware_health_and_apple_silicon.py::test_demo_isolated` |
| A diagnostic could buffer unlimited output | Cap the pipe read in bytes before decoding and stop and reap the writer on overflow or timeout. | `tests/test_hardware_health_and_apple_silicon.py::test_diagnostic_byte_limit_stops_and_reaps_writer`, `tests/test_hardware_health_and_apple_silicon.py::test_diagnostic_stalled_pipe_uses_same_deadline` |
| Invalid page counts or rounding could change the pressure level | Require parsed counters and classify the raw page ratio before rounding. | `tests/test_hardware_health_and_apple_silicon.py::test_vm_pressure_needs_parsed_counts`, `tests/test_hardware_health_and_apple_silicon.py::test_vm_pressure_before_rounding` |
| Partial NVIDIA data hid GPU utilization | Prefer an adapter with a measured load and keep native fallback readings separate. | `tests/test_hardware_health_and_apple_silicon.py::test_partial_nvidia_prefers_measured_adapter_or_native_load` |
| Windows could name the wrong failing drive | WMI prediction order is unreliable. Report an unidentified disk failure. | `tests/test_hardware_health_and_apple_silicon.py::test_windows_predict_failure` |
| Reopening Live could show an obsolete healthy host | Invalidate failed refreshes and count server cache age and request time toward the host deadline. | `tests/test_hardware_health_and_apple_silicon.py::test_cached_host_freshness_runs_down`, `tests/e2e/regressions.mjs::verifyHostExpiry` |
| Measured GPU utilization disappeared from Local AI history | Save the hardware load in llama.cpp and Ollama samples, including measured zero. | `tests/test_local_ai_and_telemetry.py::test_measured_gpu_history_on_both_backends` |
| The demo host and its device card disagreed | Read CPU, GPU and memory from the same simulated sample. | `tests/test_fleet.py::test_demo_host_and_card_share_one_sample` |
| Status dots, touch surfaces and charts used inconsistent colors | Use blue and neutral theme colors with a hollow idle indicator. | `tests/test_assets_and_routes.py::test_dashboard_and_charts_use_blue_or_neutral_colors` |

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

- Count connection attempts separately from credential writes in authorization tests.
- Treat a failed config read as inconclusive. Only a confirmed pairing change invalidates its readings.
- Keep simulated data separate at the storage boundary.
- Check raw counters before rounding and expire cached readings even when a refresh stalls.
- Recheck authorization after connection setup, on the socket that will carry the credentials.
- Apply one filename policy when accepting, publishing and reading files on each platform.
- Test every route to a private file, including aliases and collision names.
- Compare mixed rows with different action counts against the original unpaired layout.
- Bound the operation holding a slot as well as the socket using it.
