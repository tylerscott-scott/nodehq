# Regression ledger

## 2026-12-28 · cc390-job-controls-and-stalled-badge

| Symptom and cause | Regression |
| --- | --- |
| A new tmux server could reuse the session ID between validation and Stop. | `tests/test_terminal_and_screen.py::test_stop_checks_generation_inside_disposable_tmux_server` |
| A featured job without Stop permission left input attached to the old session. | `tests/e2e/job-controls.mjs::verifySessionRaces` |
| Switching the active pane redirected commands that used the session target. | `tests/test_terminal_and_screen.py::test_real_tmux_immediate_and_delayed_output` |
| Toolbar keys applied Stop name limits to valid listed sessions. | `tests/test_job_controls_and_stalled.py::test_toolbar_accepts_exact_listed_names_without_stop_permission` |
| Late attachments could replace the post-Stop list with an older copy. | `tests/e2e/job-controls.mjs::verifySessionRaces` |
| Create could hang indefinitely or lose a confirmed result when listing failed. | `tests/e2e/job-controls.mjs::verifySessionRaces`, `tests/test_job_controls_and_stalled.py::test_confirmed_creation_survives_listing_failure` |
| Nested decode counters were ignored while the context count stayed flat. | `tests/test_local_ai_and_telemetry.py::test_decoded_growth_refreshes_slot_and_aggregate` |
| Metrics-only jobs stalled because the generation counter alias was missing. | `tests/test_job_controls_and_stalled.py::test_inference_without_slots_uses_token_counters` |
| Timing started after the slots request, so an older response could overwrite progress. | `tests/test_local_ai_and_telemetry.py::test_delayed_slots_cannot_roll_back_newer_reading` |
| Missing model properties reset the activity clock. | `tests/test_local_ai_and_telemetry.py::test_unavailable_props_preserve_clocks_until_model_change` |
| Slot reuse passed a stalled clock to a new task. | `tests/test_local_ai_and_telemetry.py::test_new_task_resets_only_its_slot_and_aggregate` |
| Demo summaries used live pricing settings. | `tests/test_job_controls_and_stalled.py::test_demo_progress_and_stop_are_isolated` |
| The palette check allowed red, pink, green and mint. | `tests/test_job_controls_and_stalled.py::test_dashboard_palette_only_blue_and_neutrals` |
| The real tmux test used a different HTTP origin for toolbar keys and never reached the synchronized pane check. | `tests/test_terminal_and_screen.py::test_real_tmux_immediate_and_delayed_output` |
| A poll started during Create could remove the new session before attachment. | `tests/e2e/job-controls.mjs::verifySessionRaces` |
| Hex expansion pushed long commands past the tmux message limit. | `tests/test_terminal_and_screen.py::test_long_tmux_input_guards_each_chunk_before_enter` |
| Prefill showed Stalled while the prompt counter advanced and decoding had yet to start. | `tests/test_local_ai_and_telemetry.py::test_prefill_growth_refreshes_only_processing_slot_and_aggregate` |
| Rejected telemetry responses returned stale counters and dropped both progress badges. | `tests/test_local_ai_and_telemetry.py::test_delayed_slots_cannot_roll_back_newer_reading` |

### Lessons learned

- Recheck the identity of the selected resource where an action executes.
- Order observations from request start and keep missing readings separate from measured inactivity.
- Test demo isolation with distinctive live settings.
