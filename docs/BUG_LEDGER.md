# Bug ledger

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

- Recheck authorization after waiting for work to start.
- Test every route to a private file, including aliases and collision names.
- Compare unpaired layouts with the helper stylesheet disabled.
