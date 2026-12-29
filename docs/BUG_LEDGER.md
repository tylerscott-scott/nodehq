# Bug ledger

## 2026-12-29 · CC-382 · Live stats configuration worker tracking

Fixes for draft PR #30 on `cc7-nodehq-live-stats-helper`.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| After repeated configuration timeouts, new reads still queued behind stalled workers | Cancelling a timed-out caller marked its asyncio future done while the thread kept running. Track the executor's own future so new reads are rejected immediately until a worker is actually free. | `tests/test_remote_helper.py::test_cancelled_config_calls_keep_slots_until_threads_finish` |

## 2026-12-29 · CC-382 · Live stats CI on Python 3.11 and 3.12

Fixes for draft PR #30 on `cc7-nodehq-live-stats-helper`.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| Folder listings on Python 3.11 and 3.12 still checked the private configuration for every file | The cached identity avoided explicit stats, but each file still resolved the configuration path, which calls stat on those Python versions. Resolve the configuration once per listing and verify the resolved path before returning. | `tests/test_files.py::test_directory_listing_resolves_config_once`, `tests/test_files.py::test_directory_listing_retries_when_config_symlink_changes` |

## 2026-12-29 · CC-382 · Live stats final review

Fixes for draft PR #30 on `cc7-nodehq-live-stats-helper`.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| Repeated stalled configuration reads could block uploads and terminal work | Timed-out reads kept running on the shared default executor. Run configuration reads on a small dedicated pool and refuse new reads while both slots are still occupied. | `tests/test_remote_helper.py::test_repeated_config_stalls_do_not_block_other_dashboard_work` |
| An automatic refresh could move the Options selection onto Wake | The menu kept its numeric index when the action list changed. Keep the previously selected action, and select nothing if that action disappeared. | `tests/helper-stats.test.mjs::menuSelection` |
| Listing a folder rechecked the private config identity for every file | Each path check stated the config again. Reuse one config identity for the listing and repeat the listing if that identity changed before it returned. | `tests/test_files.py::test_directory_listing_reads_config_identity_once` |

## 2026-12-29 · CC-382 · Live stats review round 10

Local fixes for draft PR #30 on `cc7-nodehq-live-stats-helper`.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| One stalled configuration read stopped every later poll | The response deadline left the shared batch holding the lock. Bound the read and lock wait, discard late work and require fresh checks before connecting and writing. | `tests/test_remote_helper.py::test_poll_recovers_while_old_config_read_is_still_blocked` |
| Slow storage delayed the whole fleet | Alias, icon and tier lookups checked file metadata per card. Use one private inventory snapshot for display, LAN matching, Wake targets and helper attachment. | `tests/test_fleet.py::test_one_config_snapshot_for_entire_fleet` |
| An ordinary refresh failure erased the grid and stopped polling | Only recovery requests retried. Mark the latest readings offline in place and retry with a delay capped at 30 seconds. Access denials on either endpoint clear the fleet. | `tests/helper-stats.test.mjs::ordinaryRefresh`, `tests/helper-stats.test.mjs::deniedRefresh`, `tests/helper-stats.test.mjs::deniedPoll` |
| Discovery loss showed two cards for one linked computer | The LAN placeholder and retained pairing had different IDs. Match the previous LAN ID and keep the stable pairing on the current LAN card. | `tests/helper-stats.test.mjs::linkedLan` |
| Options still offered old actions on a read-only device | The menu outlived the inventory it used. Refresh its header and actions or close it when the device disappears or becomes read-only. | `tests/helper-stats.test.mjs::currentMenu` |
| A focused Linux device disappeared into the collapsed Other group | An uncertain read replaced its configured tier. Keep the previous tier and reveal the focused card after a confirmed move. | `tests/helper-stats.test.mjs::visibleTier` |
| Closing QR lost focus after an automatic redraw | The original button had been detached. Use the invoking device ID to focus its current button, card or the Refresh control. | `tests/helper-stats.test.mjs::qrReturn` |
| A single unreadable file produced dozens of warnings | Each lookup retried the same failed read. Share the failure for the request and try the file again on the next inventory. | `tests/test_fleet.py::test_unreadable_config_warns_once_per_request` |

## 2026-12-28 · CC-382 · Live stats review round 9

Local fixes for draft PR #30 on `cc7-nodehq-live-stats-helper`.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| A late inventory erased a new pairing and stopped polling | The overlap check tracked removals only. Compare changes confirmed by the poll with both current and retained series. Fetch one fresh inventory on conflict, including for a newly paired plain card. | `tests/helper-stats.test.mjs::pairingRace`, `tests/helper-stats.test.mjs::firstPairing` |
| A slow validation hid a config edit and reported a complete inventory | The read and its validation could both finish before the edit. Compare their generation with the current inventory's private file identity. A mismatch leaves helpers pending for retry. | `tests/test_remote_helper.py::test_completed_validation_must_match_current_inventory` |
| A temporary config failure hid paired LAN devices | Retention depended on Tailscale being down. Keep missing paired cards offline without actions while config is inconclusive, then honor confirmed removal. | `tests/helper-stats.test.mjs::pendingLan` |
| Keyboard focus disappeared with the Options button | The redraw only looked for the old action. If it is gone, focus the same card with `tabIndex = -1`. | `tests/helper-stats.test.mjs::retainedFocus` |
| An offline card showed a removed or replaced helper's readings | Polls skipped retained cards before checking identity. Clear superseded values immediately and refresh inventory while ignoring ordinary metrics on retained cards. | `tests/helper-stats.test.mjs::retainedChange` |
| Recovery switched Services back to Connections | An unresolved device link outlived the user's tab choice. Leaving Connections consumes the pending link. A new hash can still navigate and focus a device. | `tests/helper-stats.test.mjs::leaveConnections` |

## 2026-12-28 · CC-382 · Live stats review round 8

Local fixes for draft PR #30 on `cc7-nodehq-live-stats-helper`.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| One browser could leave every other browser offline after it closed | Only the browser that saw the outage retried discovery. The server now retries for paired remote targets during the shared poll, at most once every five seconds. A newer inventory supersedes a late lookup. | `tests/test_remote_helper.py::test_poll_recovers_discovery_after_other_browser_closes`, `tests/test_remote_helper.py::test_late_poll_discovery_cannot_restore_removed_peer` |
| Removed helpers stayed on screen when inventory took longer than a poll interval | A new poll started before the previous reload finished. Apply all changes in the poll, clear removed readings and await a shared reload. If an older inventory still lists a removed helper, fetch a fresh snapshot after the first finishes. | `tests/helper-stats.test.mjs::slowRemoval`, `tests/helper-stats.test.mjs::joinRecovery` |
| A replacement could display the previous pairing's readings | Request start time overruled a later pairing decision. The server numbers series within each server lifetime. Only compare timestamps and request order within the same series. | `tests/test_remote_helper.py::test_series_order_survives_replacement_during_outage`, `tests/helper-stats.test.mjs::replacementOrder` |
| Cards never initialized when file metadata took 300 ms | Each 250 ms timeout lost the validation step. Keep that step until it completes. Dispatch reads independently and invalidates obsolete display work. | `tests/test_remote_helper.py::test_attachment_retains_slow_metadata_validation`, `tests/test_remote_helper.py::test_completed_validation_cannot_reverse_poll_removal` |
| One failed read hid LAN helpers until the file changed | The cache saved the fallback empty inventory. Cache successful reads only and mark incomplete inventories for retry even when Tailscale is available. | `tests/test_remote_helper.py::test_lan_inventory_retries_same_file_after_read_failure` |
| Recovery collapsed Other Tailnet Nodes and hid the focused card | The redraw used the saved preference and retained cards lost their group. Keep the group, temporary expansion, keyboard focus and visible outline without changing that preference. | `tests/helper-stats.test.mjs::retryDeepLink` |
| A stalled fleet response stopped retries | No deadline covered the whole request. Abort after 12 seconds, including body consumption, then continue the capped backoff. | `tests/helper-stats.test.mjs::stalledRetry` |

## 2026-12-28 · CC-382 · Live stats review round 7

Local fixes for draft PR #30 on `cc7-nodehq-live-stats-helper`.

| Symptom | Cause and fix | Regression |
| --- | --- | --- |
| A late outage or empty inventory stopped remote polling | Discovery results took effect in completion order. Reserve each live request before lookup and check it again after reading config. | `tests/test_remote_helper.py::test_superseded_discovery_cannot_suspend_or_unpair`, `tests/test_remote_helper.py::test_discovery_superseded_during_config_read` |
| Config reads over 250 ms never initialized Live | Each retry discarded completed work. Use an unchanged file generation for attachment only and read again for dispatch. | `tests/test_remote_helper.py::test_slow_attachment_consumes_only_current_generation`, `tests/test_remote_helper.py::test_completed_background_read_cannot_authorize_dispatch` |
| Live stayed empty when first opened during discovery loss | Retries depended on a previous card. Signal unresolved helpers from the server and retry after 5, 10, 20 and then 30 seconds. | `tests/test_remote_helper.py::test_initial_outage_signals_only_configured_helpers`, `tests/helper-stats.test.mjs::initialDiscovery` |
| Discovery loss hid paired readings | The client treated the fallback list as complete. Keep still-paired devices visible offline without actions and clear old values on replacement or removal. | `tests/test_remote_helper.py::test_discovery_outage_preserves_only_unchanged_pairings`, `tests/helper-stats.test.mjs::retryDiscovery` |
| One loopback pairing triggered two polls | Retained devices and LAN placeholders claimed the same key independently. Reserve the established owner's aliases before matching placeholders. | `tests/test_remote_helper.py::test_fallback_and_retained_device_share_one_pairing` |
| A delayed fleet restored another pairing's readings | Request order could overrule a replacement. Reject retired series while the device stays paired. | `tests/helper-stats.test.mjs::retiredSeries` |
| Automatic fleet retries dropped keyboard focus | Replacing the grid removed the focused element. Restore the same device action or group toggle if still present. | `tests/helper-stats.test.mjs::retryFocus`, `tests/e2e/regressions.mjs::verifyHelperCards` |
| Older Safari stalled on the first successful poll | The poll used `Object.hasOwn`. Call `Object.prototype.hasOwnProperty` with the response as receiver. | `tests/helper-stats.test.mjs::legacySelector` |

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

- Cache both a file's metadata and its resolved path, and check the count on every supported Python version.

- Verify recovery while the old worker is still blocked. Check that releasing it cannot overwrite the newer result.
- Count reads and warnings across the whole request. A cache hit may still perform filesystem work.
- Resolve focus and actions from the current inventory, including controls outside the grid.
- Test additions and removals in both response orders, including cards with no active metrics or actions.
- Validate deferred work against the current request and respect navigation that happened while it waited.
- Exercise shared recovery after the browser that saw the failure closes. Also test a second failure while recovery is in progress.
- Order replacements at the server. A request's start time cannot establish which pairing it observed.
- Test incomplete inventories on first load, during the outage and after recovery. Verify which device owns each pairing at every step.
- Separate reuse for display from authorization. Check that both slow reads and obsolete results have a defined outcome.
- Check request order at every shared state change, including error banners and connection indicators.
- Cover the entire observation series in race tests, from the first pending response through recovery and replacement.
- Count connection attempts separately from credential writes in authorization tests.
- Treat a failed config read as inconclusive. Only a confirmed pairing change invalidates its readings.
- Recheck authorization after connection setup, on the socket that will carry the credentials.
- Apply one filename policy when accepting, publishing and reading files on each platform.
- Test every route to a private file, including aliases and collision names.
- Compare mixed rows with different action counts against the original unpaired layout.
- Bound the operation holding a slot as well as the socket using it.
- Keep blocking configuration reads off the shared executor, and bound how many stalled reads can be outstanding.
- When a menu is rebuilt, keep the selected action by identity, not by position.
