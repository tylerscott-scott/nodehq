# Bug ledger

## 2026-12-28 · cc390-key-expiry-and-last-seen

| Symptom | Cause and fix | Regression coverage |
| --- | --- | --- |
| An expired host disappeared from Connections. | The CLI reader required a running daemon. The fleet can now show a confirmed expired host offline while discarding cached peers. | `tests/test_key_expiry_and_last_seen.py` · `test_cli_expired_host_is_offline_without_cached_peers` |
| Refresh stopped working after a stalled request. | The pending fetch held the loading flag indefinitely. Abort it after 10 seconds and release the flag. | `tests/e2e/regressions.mjs` · `verifyFleetRefresh` |
| Enter could wake a device after the menu changed. | A poll reused a list position. Match the command and wake target by ID, clearing the selection if absent. | `tests/e2e/regressions.mjs` · `verifyFleetRefresh` |
| Closing a QR dialog could lose keyboard focus. | A failed poll or timed-out manual refresh removed the QR button. Preserve the grid while the dialog is open, whether the refresh succeeds or fails. | `tests/e2e/regressions.mjs` · `verifyFleetRefresh` |
| Status, chart and transfer colors varied outside the blue palette. | Hardcoded colors bypassed theme tokens. Use blue accents and emphasize transfer errors with bold text. | `tests/e2e/verify.mjs` · `verifyPalette` and `tests/test_assets_and_routes.py` · `test_dashboard_color_literals_are_blue_or_neutral` |

## Lessons learned

- Check the CLI boundary as well as the normalized device records.
- Exercise both successful and failed polls while menus and dialogs are open.
- Check theme colors in rendered controls and in less frequent UI states.
