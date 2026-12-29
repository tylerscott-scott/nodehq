# NodeHQ bug ledger

Read the lessons first. Search by symptom and cause before starting a fix or reviewing one.
Dates are the fixing PR's merge date in America/Denver, including fixes made during review.
See [Contributing](../CONTRIBUTING.md#pull-requests) for the entry format.

## Lessons learned

- **Test isolation.** Never replace `os.environ` wholesale. Change individual variables with `monkeypatch` and work in `tmp_path`. In #14, clearing the environment dropped `FILE_BROWSER_ROOT` and created `data/shared` in the checkout.
- **Startup.** Test the launcher with a minimal PATH and explicit shell overrides. A service may have neither shell markers nor the interactive user's search path.
- **Failures and retries.** Test a failure after success. Clear stale links and measurements, keep drafts and transfer IDs, then verify the retry succeeds.
- **Stale state.** Tie credentials to an origin and readings to a model or configuration. Label reused measurements and leave unknown values blank.
- **Access boundaries.** Exercise every write in hosted demo, local demo and unauthenticated live mode. Reconcile the route list after parallel features land.
- **Public examples.** Use synthetic fixtures. Scan screenshots, logs and PR text as well as tracked files. Check that links, setup commands and documentation agree on the port.
- **Browser behavior.** Test focus after refresh, restricted browser APIs and screen-reader announcements. A happy-path response alone misses these failures.

## Fixed bugs

Each row names a regression guard by file and function. Browser scenarios run through the end-to-end suite. The companion uses Swift Testing. The wheel smoke test runs through its script entry point.

| ID | Date | Symptom | Root cause | Fix | Regression test |
|---|---|---|---|---|---|
| BUG-001 | 2026-12-27 | The browser tab showed the old logo. | The favicon route served an inline layers icon. | #1 | `tests/test_assets_and_routes.py::test_assets_and_routes` |
| BUG-002 | 2026-12-27 | The hosted demo failed to start on read-only storage. | Startup opened a disk audit log even in the hosted demo. | #2 | `tests/test_hosted_demo.py::test_hosted_demo_imports_on_read_only_filesystem` |
| BUG-003 | 2026-12-27 | The dashboard header still showed the old logo. | The header embedded a separate layers drawing instead of loading the app icon. | #5 | `tests/e2e/verify.mjs::verifyDemo` |
| BUG-004 | 2026-12-27 | Blank numeric settings stopped startup. | The parser tried to convert an empty string to a number. | #5 | `tests/test_audit_edge_cases.py::test_blank_numeric_env_falls_back_to_default` |
| BUG-005 | 2026-12-27 | Launch settings with a byte order mark, export prefix or inline comment were ignored or rejected. | The file reader kept those markers in the variable name or value. | #5 | `tests/test_audit_edge_cases.py::test_dotenv_export_inline_comment_and_bom` |
| BUG-006 | 2026-12-27 | A shell request for demo mode lost to the default in the settings file. | Alias resolution checked the long name first without tracking which values came from the shell. | #5 | `tests/test_audit_edge_cases.py::test_shell_demo_alias_wins_over_dotenv_default_off` |
| BUG-007 | 2026-12-27 | The short demo flag could still trigger a no-auth startup error. | Bind validation checked only the long demo flag. | #5 | `tests/test_audit_edge_cases.py::test_demo_alias_allows_no_auth_preview` |
| BUG-008 | 2026-12-27 | A service could miss an installed Tailscale CLI. | Discovery skipped standard package locations outside PATH. | #5 | `tests/test_audit_edge_cases.py::test_tailscale_cli_finds_homebrew_outside_path` |
| BUG-009 | 2026-12-27 | Devices appeared offline despite a running desktop client. | Status lookup stopped when the first CLI could not reach its own daemon. | #5 | `tests/test_audit_edge_cases.py::test_read_status_falls_back_to_mac_app_when_path_cli_daemon_is_down` |
| BUG-010 | 2026-12-27 | Background status checks could open the desktop app. | The status subprocess lacked the flags that select command-line mode. | #5 | `tests/test_tailscale_cli_env.py::test_read_status_passes_cli_environment` |
| BUG-011 | 2026-12-27 | Background ping could launch the app instead of returning latency. | Ping also omitted the CLI environment when starting the subprocess. | #5 | `tests/test_tailscale_cli_env.py::test_ping_uses_cli_environment` |
| BUG-012 | 2026-12-27 | Terminal sessions failed under a service account with a short PATH. | Terminal commands assumed the shell could locate tmux. | #5 | `tests/test_audit_edge_cases.py::test_tmux_bin_falls_back_when_not_on_path` |
| BUG-013 | 2026-12-27 | The terminal check failed even when the command returned the correct result. | The test required a line containing only the result, but a shell prompt can share it. | #5 | `tests/test_terminal_and_screen.py::test_real_tmux_immediate_and_delayed_output` |
| BUG-014 | 2026-12-27 | A hosted demo visitor could create sessions visible to other visitors. | Attaching to an unknown session name created it in shared state. | #5 | `tests/test_hosted_demo.py::test_hosted_demo_attach_does_not_create_shared_sessions` |
| BUG-015 | 2026-12-27 | Throughput samples missed the final tokens and peak speed. | The stream reader skipped the final token count when the stop event had no text. | #5 | `tests/test_local_ai_and_telemetry.py::test_llamacpp_speedtest_counts_final_empty_stop_event` |
| BUG-016 | 2026-12-27 | Throughput results showed a file digest as the model name. | The benchmark used a raw file name without resolving model metadata. | #5 | `tests/test_audit_edge_cases.py::test_llamacpp_speedtest_uses_friendly_model_name` |
| BUG-017 | 2026-12-27 | A running throughput test looked idle. | Starting a request left the buttons and prior results unchanged. | #5 | `tests/e2e/regressions.mjs::verifyFeedback` |
| BUG-018 | 2026-12-27 | A failed test left stale bars or a misleading connection alert. | The error path skipped result cleanup and treated model unavailability as a dashboard outage. | #5 | `tests/e2e/regressions.mjs::verifyFeedback` |
| BUG-019 | 2026-12-27 | Both selectors could show a model that failed to load. | A rejected switch neither restored the active selection nor explained the rejection. | #5 | `tests/e2e/regressions.mjs::verifyFeedback` |
| BUG-020 | 2026-12-27 | A lost wake request gave no feedback. | The click handler had no recovery path for a rejected network request. | #5 | `tests/e2e/regressions.mjs::verifyFeedback` |
| BUG-021 | 2026-12-27 | A failed service action gave no useful explanation. | The action handler did not surface the server error in the panel. | #5 | `tests/e2e/regressions.mjs::verifyFeedback` |
| BUG-022 | 2026-12-27 | Opening an unavailable folder left the previous listing in view. | The listing handler returned on HTTP errors without replacing the rows. | #5 | `tests/e2e/verify.mjs::verifyDemo` |
| BUG-023 | 2026-12-27 | A rejected file preview left the last download available. | The HTTP error branch returned before clearing the previous link. | #5 | `tests/e2e/regressions.mjs::verifyPreview` |
| BUG-024 | 2026-12-27 | An upload could stall without an explanation on a server error. | Both setup and completion parsed JSON before handling a non-JSON failure. | #5 | `tests/test_bug_ledger.py::test_upload_handles_non_json_errors` |
| BUG-025 | 2026-12-27 | Disabled demo actions gave no reason and Pull remained active. | Read-only initialization disabled only some controls and supplied no explanation. | #5 | `tests/e2e/regressions.mjs::verifyReadOnly` |
| BUG-026 | 2026-12-27 | A rejected clipboard send appeared to do nothing. | The sender handled successful responses only. | #5 | `tests/e2e/regressions.mjs::verifyClipboard` |
| BUG-027 | 2026-12-27 | Pull gave no feedback for empty history or a failed request. | The handler updated the draft only when the response contained a latest item. | #5 | `tests/e2e/regressions.mjs::verifyClipboard` |
| BUG-028 | 2026-12-28 | Generation speed and draft acceptance disappeared after a run. | An idle poll replaced measured values with blanks. | #6 | `tests/test_local_ai_idle_display.py::test_api_idle_after_speedtest_reports_last_test` |
| BUG-029 | 2026-12-28 | The model menu was empty on a single-model server. | Only switcher entries populated the list. | #6 | `tests/test_local_ai_idle_display.py::test_single_model_server_without_switcher_lists_active_model` |
| BUG-030 | 2026-12-28 | The generation subtitle showed a dash even with a known peak or model. | The subtitle depended solely on prompt speed. | #6 | `tests/test_bug_ledger.py::test_generation_subtitle_fallbacks` |
| BUG-031 | 2026-12-28 | Idle statistics could follow the wrong model after a switch. | The fallback reused measurements without checking model identity. | #6 | `tests/test_bug_ledger.py::test_idle_readings_stop_at_model_change` |
| BUG-032 | 2026-12-28 | A partial live update could erase earlier draft measurements. | The cache replaced the entire measurement even when a poll lacked some fields. | #6 | `tests/test_bug_ledger.py::test_partial_poll_preserves_measurements` |
| BUG-033 | 2026-12-28 | An average could appear as a measured peak. | The fallback treated average speed as peak speed without a peak sample. | #6 | `tests/test_bug_ledger.py::test_average_is_not_a_peak` |
| BUG-034 | 2026-12-28 | The model menu could retain an unloaded model. | The active-name lookup reused a cached name after the server stopped reporting it. | #6 | `tests/test_bug_ledger.py::test_active_name_requires_current_model` |
| BUG-035 | 2026-12-28 | The menu could offer a placeholder as a loaded model. | The single-model fallback accepted the server's generic label. | #6 | `tests/test_bug_ledger.py::test_placeholder_is_not_a_model` |
| BUG-036 | 2026-12-28 | An idle reading could mask a busy slot when another slot lacked state. | The fallback relied on an aggregate count that can be unknown for mixed slot data. | #6 | `tests/test_bug_ledger.py::test_busy_slot_blocks_fallback` |
| BUG-037 | 2026-12-28 | The sidebar gave the wrong source for measured values. | Tooltips did not distinguish fields filled from a previous run from live readings. | #6 | `tests/e2e/regressions.mjs::verifyIdle` |
| BUG-038 | 2026-12-28 | The companion sent credentials to a newly selected server. | Settings retained the launch token across changes of origin. | #7 | `companion/macos-notch/Tests/NodeHQNotchCoreTests/ReviewFixTests.swift::tokenNotSentToChangedOrigin` |
| BUG-039 | 2026-12-28 | The companion followed redirects to other origins. | The HTTP client used the default redirect policy. | #7 | `companion/macos-notch/Tests/NodeHQNotchCoreTests/ReviewFixTests.swift::liveCrossOriginRedirectBlocked` |
| BUG-040 | 2026-12-28 | Sending credentials over remote plain HTTP gave no warning. | Settings did not distinguish remote cleartext connections from local ones. | #7 | `companion/macos-notch/Tests/NodeHQNotchCoreTests/ReviewFixTests.swift::cleartextWarning` |
| BUG-041 | 2026-12-28 | Saved or displayed addresses could include private URL components. | The companion retained user information, queries and fragments. | #7 | `companion/macos-notch/Tests/NodeHQNotchCoreTests/ReviewFixTests.swift::stripsUserinfoQueryAndFragment` |
| BUG-042 | 2026-12-28 | Endpoint paths could be joined incorrectly. | The client concatenated URL strings instead of resolving path components. | #7 | `companion/macos-notch/Tests/NodeHQNotchCoreTests/ReviewFixTests.swift::endpointURLBuilding` |
| BUG-043 | 2026-12-28 | A large response could exhaust companion memory. | The client buffered the entire body without a size limit. | #7 | `companion/macos-notch/Tests/NodeHQNotchCoreTests/ReviewFixTests.swift::responseBodyCap` |
| BUG-044 | 2026-12-28 | Saving settings overrode values supplied at launch. | The save path ignored environment precedence. | #7 | `companion/macos-notch/Tests/NodeHQNotchCoreTests/ReviewFixTests.swift::envPrecedenceOverSettings` |
| BUG-045 | 2026-12-28 | Old server readings could appear after a settings change. | In-flight refreshes published results without checking the configuration generation. | #7 | `companion/macos-notch/Tests/NodeHQNotchCoreTests/ReviewFixTests.swift::refreshGateDropsStaleResults` |
| BUG-046 | 2026-12-28 | The panel could move to the wrong display. | Placement followed the active screen even when another display had a notch. | #7 | `companion/macos-notch/Tests/NodeHQNotchCoreTests/ReviewFixTests.swift::preferredScreenSelection` |
| BUG-047 | 2026-12-28 | The pill or panel could extend beyond its frame. | Drawing used fixed widths after geometry had clamped the frame. | #7 | `companion/macos-notch/Tests/NodeHQNotchCoreTests/ReviewFixTests.swift::drawnWidthsFollowGeometry` |
| BUG-048 | 2026-12-28 | Clicks in the transparent shadow failed to reach other windows. | Hit testing included the full shadow margin. | #7 | `companion/macos-notch/Tests/NodeHQNotchCoreTests/ReviewFixTests.swift::shadowMarginPassesClicksThrough` |
| BUG-049 | 2026-12-28 | Long device rows clipped the status label. | The name competed for width with the status and a scrollbar could cover it. | #7 | `tests/test_bug_ledger.py::test_companion_reserves_status_width` |
| BUG-050 | 2026-12-28 | The poll slider stopped at half the supported interval. | The slider imposed a separate 30-second limit. | #7 | `tests/test_bug_ledger.py::test_poll_slider_uses_config_range` |
| BUG-051 | 2026-12-28 | Long clips were cut off even after reveal. | The card rendered the shortened preview instead of the unmasked body. | #8 | `tests/e2e/regressions.mjs::verifyClipboard` |
| BUG-052 | 2026-12-28 | Copy failed outside secure browser contexts. | The button depended entirely on the secure clipboard API. | #8 | `tests/e2e/regressions.mjs::verifyClipboard` |
| BUG-053 | 2026-12-28 | Clipboard history could look current during an outage. | Initial and background load failures left no inline status. | #8 | `tests/e2e/regressions.mjs::verifyClipboard` |
| BUG-054 | 2026-12-28 | Demo clipboard handlers could reach live state if called directly. | Only middleware enforced read-only access for the new write operations. | #8 | `tests/test_clipboard_sync.py::test_demo_handler_does_not_touch_live_store` |
| BUG-055 | 2026-12-28 | The next push could destroy a damaged clipboard file. | Loading treated unreadable state as empty without preserving the original. | #8 | `tests/test_clipboard_sync.py::test_corrupt_state_is_moved_aside` |
| BUG-056 | 2026-12-28 | The clipboard stayed light in dark themes. | The base sheet hard-coded the light palette. | #8 | `tests/test_bug_ledger.py::test_clipboard_respects_dark_themes` |
| BUG-057 | 2026-12-28 | Pinned history could grow without limit. | The size cap applied only to recent clips. | #8 | `tests/test_clipboard_sync.py::test_pinned_limit` |
| BUG-058 | 2026-12-28 | Sensitive clips sent directly to the API could persist indefinitely. | Only the browser supplied a default expiry. | #8 | `tests/test_clipboard_sync.py::test_sensitive_default_ttl` |
| BUG-059 | 2026-12-28 | Clipboard events lacked the time and responsible actor. | The audit writer recorded only the event and clip ID. | #8 | `tests/test_clipboard_sync.py::test_expiry_and_reload` |
| BUG-060 | 2026-12-28 | A failed cancellation disappeared and could not be retried. | The client removed the row even when the server rejected deletion. | #9 | `tests/e2e/regressions.mjs::verifyTransfers` |
| BUG-061 | 2026-12-28 | Uploads on plain HTTP reported a lost connection. | Chunk hashing required a browser API unavailable in insecure contexts. | #9 | `tests/e2e/regressions.mjs::verifyTransfers` |
| BUG-062 | 2026-12-28 | Keyboard users encountered two controls for picking a file. | A focusable button wrapper contained the actual button. | #9 | `tests/e2e/regressions.mjs::verifyTransfers` |
| BUG-063 | 2026-12-28 | Screen readers announced every chunk of a transfer. | The frequently updated progress list was itself a live region. | #9 | `tests/e2e/regressions.mjs::verifyTransfers` |
| BUG-064 | 2026-12-28 | Demo QR scans opened a missing page. | The encoder used a path the hosted demo did not serve. | #10 | `tests/e2e/verify.mjs::verifyQR` |
| BUG-065 | 2026-12-28 | The mutation contract missed clipboard and transfer writes. | The route registry fell behind the write endpoints added on parallel branches. | #10 | `tests/test_route_contract.py::test_all_mutations_registered` |
| BUG-066 | 2026-12-28 | The route check expected successful demo writes for read-only operations. | Its demo expectations lacked the clipboard and transfer exceptions. | #10 | `tests/test_route_contract.py::test_mutation_boundaries` |
| BUG-067 | 2026-12-28 | The asset check reported a nonexistent script. | The import scanner treated ordinary text after the word from as a module path. | #10 | `tests/test_assets_and_routes.py::test_assets_and_routes` |
| BUG-068 | 2026-12-28 | Link previews could miss the dashboard image. | The social image tag used a relative URL. | #10 | `tests/test_pwa.py::test_pwa_manifest_icons_and_head_tags` |
| BUG-069 | 2026-12-28 | Live QR scans lost the dashboard port or opened the peer directly. | Links used a device address instead of the current dashboard origin and a device fragment. | #12 | `tests/test_qr_live_deeplink.py::test_live_qr_keeps_serve_port_and_uses_nodehq_device_fragment` |
| BUG-070 | 2026-12-28 | Refreshing the fleet stole focus from the current control. | Every render reapplied the same device fragment. | #12 | `tests/e2e/regressions.mjs::verifyLive` |
| BUG-071 | 2026-12-28 | A new local installation opened an access-denied dashboard. | The root route served the authenticated interface before the visitor had a Serve identity. | #12 | `tests/test_fresh_clone_loopback.py::test_direct_loopback_live_root_is_setup_guide` |
| BUG-072 | 2026-12-28 | The printed Serve command did not open the advertised port. | The setup page and wizard omitted the HTTPS port argument. | #12 | `tests/test_fresh_clone_loopback.py::test_direct_loopback_live_root_is_setup_guide` |
| BUG-073 | 2026-12-28 | Loading the setup page could stall other requests. | The async route ran a blocking status lookup on the event loop. | #12 | `tests/test_bug_ledger.py::test_setup_lookup_runs_off_event_loop` |
| BUG-074 | 2026-12-28 | Public QR fixtures exposed private network details. | The superseded test in #11 used real inventory values instead of synthetic data. | #12 | `tests/test_no_private_data.py::test_no_private_data` |
| BUG-075 | 2026-12-28 | Following the README could still expose a different port from the setup guide. | The Docker and manual examples omitted the HTTPS port after the wizard changed. | #13 | `tests/test_bug_ledger.py::test_readme_serve_ports_match` |
| BUG-076 | 2026-12-28 | A quoted port or label followed by a comment could fail to load. | The parser recognized quotes only at the ends of the entire line. | #14 | `tests/test_audit_edge_cases.py::test_dotenv_quoted_values_with_trailing_comments` |
| BUG-077 | 2026-12-28 | A comment ending with a matching quote became part of the setting. | Greedy matching extended the value to the last quote in the comment. | #14 | `tests/test_audit_edge_cases.py::test_dotenv_comment_ending_in_value_quote` |
| BUG-078 | 2026-12-28 | A configuration test created a shared directory in the checkout. | Replacing the environment dropped the temporary file root while the working directory still pointed at the checkout. | #14 | `tests/test_audit_edge_cases.py::test_dotenv_comment_ending_in_value_quote` |
| BUG-079 | 2026-12-28 | Demo terminal paths disagreed between session creation, attachment and the working directory command. | The session metadata used different workspace roots from the sandbox. | #14 | `tests/test_terminal_and_screen.py::test_demo_session_paths_match_attach_and_pwd` |
| BUG-080 | 2026-12-28 | Losing the connection during preview left a stale download link. | The handler cleared the link on HTTP errors only. A rejected fetch bypassed that branch. | #14 | `tests/e2e/regressions.mjs::verifyPreview` |
| BUG-081 | 2026-12-28 | A disconnected clipboard send showed a generic browser error. | The send handler displayed the raw network exception without explaining how to recover. | #14 | `tests/e2e/regressions.mjs::verifyClipboard` |
| BUG-082 | 2026-12-28 | The disabled transfer picker gave no explanation in the read-only demo. | The transfer panel disabled its own picker without applying the read-only message. | #14 | `tests/e2e/regressions.mjs::verifyReadOnly` |
| BUG-083 | 2026-12-28 | QR decoding failed on macOS even with valid results. | The test parsed all of standard output as JSON, including platform diagnostics. | #14 | `tests/test_qr_encoder.py::test_vision_ignores_stdout_diagnostics` |
| BUG-084 | 2026-12-28 | A clean checkout could stop before running tests. | The runner required an existing pytest executable and could use a different interpreter from the browser server. | #14 | `tests/test_gate.py::test_gate_bootstraps_local_dependencies_and_propagates_failure` |
| BUG-085 | 2026-12-28 | The installed-wheel check could fail to import the package after an apparently successful install. | Checkout metadata on the import path made the installer treat the package as already installed. | #14 | `scripts/smoke-wheel.py::main` |
