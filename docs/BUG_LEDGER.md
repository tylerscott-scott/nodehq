# NodeHQ bug ledger

## 2026-12-28 · PR #19

The browser regressions run through `tests/test_mobile_e2e.py::test_mobile_live`. Function names below refer to `tests/e2e/mobile.mjs` unless a different file is named.

| Symptom | Cause and correction | Regression |
| --- | --- | --- |
| A hidden Wake could run from the keyboard | Enter had a visibility check, but Space could click on release. Check both keys, repeated presses and the final keyboard click. | `checkHiddenActivation` |
| Wake notices appeared below the links list | The notification belonged to a distant card. Anchor it in the visible viewport above navigation. | `checkNotice` |
| Late Wake or Services failures covered Terminal | Unscoped request errors and callbacks outlived navigation. Keep access errors global and ordinary failures with their originating action. | `checkDelayedFeedback` |
| A successful service retry still showed the prior failure | Two independent messages competed. A new action replaces the old notification. | `verify`, `checkNotice` |
| Removing a selected device selected its namesake | Label fallback overrode missing IDs. Resolve the exact ID or clear selection. | `checkDuplicateNames` |
| Crowded captions drifted and lines crossed labels | Unbounded placement displaced text. Bound movement, fall back to paired rows and mask measured captions. | `checkDenseMaps`, `checkMap` |
| Lost or duplicated latency went undetected | Row counts alone missed hidden text and repeated IDs. Match visible values and link IDs for each layout. | `checkMap` |
| Resize or a hidden snapshot lost the last line | Scroll position was inferred from post-layout sizes. Preserve the reader’s follow state across output changes and reflow. | `checkTerminalReflow` |
| Terminal labels disappeared, counts wrapped and banners displaced Run | Session text scrolled away, counts shrank and the banner was outside the height calculation. Anchor the session end, reserve count space and share the available height. | `checkTerminalLabels`, `checkTerminalReflow`, `checkPrompt` |
| Screen suggested permission changes during a healthy capture | Enabling capture immediately rendered an unavailable state. Show loading until the first response. | `verify` |
| Delivered text was too light | Glacier reused a bright accent for small text. Darken the transfer blue and check the composited contrast. | `checkTextContrast` |
| Desktop recovery and action checks were missing on touch | Diverging runners and optional controls concealed gaps. Share scenarios and exercise the complete conditional command list. | `checkQuickActions`, `checkQuickDestinations`, `regressions.mjs` functions `verifyLinkedRefresh`, `verifyLiveCommand`, `verifyLiveRecovery` |
| Map lost keyboard focus when long labels switched it to paired rows | The fallback render replaced the focused node and lost its ID. Pass the original focused ID to the fallback. | `checkMapFallbackFocus`, `checkMapFocusRedraw` |
| Completed actions lost their state when the user moved on | Notification tracking also controlled clipboard clearing, previews and data refreshes. Track each operation separately and use notification tracking only for messages. | `regressions.mjs` function `verifyDelayedCompletion` |
| Clipboard editing lost newer text, or delayed pull and paste results disappeared | Editor closure and input filling depended on notification state. Close only an unchanged editor and fill only input the user has not changed since starting. | `regressions.mjs` function `verifyClipboardEditorRaces` |
| Switching tabs during a clipboard pull lost the pulled text | Leaving the tab invalidated the whole clipboard response. Preserve an explicit pull in the input without rendering the outdated list or moving focus. | `regressions.mjs` function `verifyClipboardEditorRaces` |
| Idle and degraded status dots turned blue | The blue palette also recolored status indicators, and the default map already used blue for idle devices. Restore amber status colors and check cards and maps in every theme. | `checkStatusColors` |
| Desktop terminal test sometimes read the working directory before the session attached | The socket connects before the server sends session details. Wait for the attached terminal mode and keep the exact directory assertion. | `verifyDesktop` |
| Degraded map devices were gray while their device cards were amber | The map and cards classified degraded devices differently. Use amber for idle, degraded and stalled devices in both views, and remove unused amber variables that held blue values. | `checkStatusColors` |

## Lessons learned

- Test what is visible after scrolling, wrapping, switching tabs and receiving late responses.
- Match each device and link by stable identity, including when names coincide.
- Run one shared set of live scenarios on both navigation layouts.
- Suppressing an outdated notification must not discard the result of a completed action.
- Keep status colors independent of accent colors: green for online, gray for offline, amber for idle or degraded, and blue only for accents.
