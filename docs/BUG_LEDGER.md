# Alerts and timeline regressions

## 2026-12-28 · cc390-alerts-and-timeline

The checks use synthetic devices and temporary storage.

| Symptom | Cause | Regression check |
| --- | --- | --- |
| A recovery arrived before an outage | The monitor waited for render inspection before handing off fleet events | `tests/test_alerts_and_timeline.py::test_fleet_delivery_precedes_recovery_during_slow_render` |
| Demo pages requested live activity | The dashboard read only the first value and recognized only 1 | `tests/e2e/regressions.mjs::verifyLive` |
| Purple dashboard panels | Two translucent fills used purple RGB values | `tests/test_assets_and_routes.py::test_dashboard_palette_excludes_orange_and_purple` |
| Browser notifications ran backwards | The browser dispatched a newest-first list concurrently | `tests/alert-ui.test.mjs::notifications wait for the preceding alert and keep observation order across polls` |
| Deleting a finished frame triggered a stall | Completion erased the last write time | `tests/test_alerts_and_timeline.py::test_completed_render_requires_new_writes_after_deletion` |
| Restarting mid-render repeated starts, missed completions or reported a false stall | The checkpoint omitted progress while the render was active | `tests/test_alerts_and_timeline.py::test_active_render_survives_restart_and_frame_deletion` |
| One project inherited another's stall | The checkpoint and cooldown lacked a directory and target identifier | `tests/test_alerts_and_timeline.py::test_render_checkpoint_and_cooldown_belong_to_project` |
| Dotted wake aliases appeared as the host | History rejected the alias before resolving its fleet link | `tests/test_alerts_and_timeline.py::test_live_adapter_links_wake_and_fleet_but_has_no_peer_disk` |
| Wake history split when both IDs were allowlisted | Choosing the fleet ID for wake left the dotted LAN alias unlinked | `tests/test_alerts_and_timeline.py::test_live_adapter_links_wake_and_fleet_but_has_no_peer_disk` |
| Delivered files appeared canceled | Delete logged cancellation without reading the manifest | `tests/test_alerts_and_timeline.py::test_cancel_only_records_incomplete_transfers` |
| Cancel removed a delivered file from the transfer list | DELETE omitted the completed state and published name | `tests/test_alerts_and_timeline.py::test_cancel_only_records_incomplete_transfers` and `tests/e2e/regressions.mjs::verifyTransfers` |
| Demo screen metadata included the configured label | Both modes shared the label | `tests/test_alerts_and_timeline.py::test_synthetic_windows_and_memory_only_tokens` |
| Demo telemetry included host settings | Demo pricing and the hosted configuration flag used live values | `tests/test_alerts_and_timeline.py::test_synthetic_windows_and_memory_only_tokens` |
| Demo token storage kept growing | Queries filtered expired events without removing them | `tests/test_token_store.py::test_demo_ingestion_prunes_expired_rows_and_reseeds_after_inactivity` |
| Keyboard focus faded on white | The activity sheet inherited the dark theme's focus color | `tests/e2e/verify.mjs::verifyDemo` |
| Mobile device states looked alike | The layout hid text and relied on dot color | `tests/e2e/verify.mjs::verifyDemo` |
| Transfer errors, device art and previews used other colors | Palette checks missed red, green, SVGs and generated pixels | `tests/test_assets_and_routes.py::test_dashboard_palette_excludes_orange_and_purple` and `tests/test_assets_and_routes.py::test_generated_preview_uses_dashboard_palette` |

## Lessons learned

Queue transitions at observation time. Scope saved state to the configuration that produced it. Check demo responses with deliberately distinct host settings and inspect generated assets alongside stylesheet colors.
