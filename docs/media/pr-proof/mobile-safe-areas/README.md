# Phone and tablet layouts

Playwright captured the same fixture screens in Chromium on the 1.3 release and on this branch. Live uses simulated devices, readings and services. The 320 px view uses a classic scrollbar to reproduce the clipped MAC option. The portrait and landscape captures simulate safe areas.

| View | Before | After | What to check |
| --- | --- | --- | --- |
| Demo map, 320 × 568 | [Before](map-320-before.png) | [After](map-320-after.png) | All five label options fit in one row. |
| Demo map, 390 × 844 | [Before](map-390-before.png) | [After](map-390-after.png) | The last device caption clears the tab bar. |
| Live Activity, 844 × 390 | [Before](activity-844-before.png) | [After](activity-844-after.png) | Done and the filters clear the landscape cutout. |

Compare [Live on a 1024 × 1366 touch tablet](live-tablet.png) with [Demo at 1440 × 900 on desktop](demo-desktop.png). The tablet keeps the rail and gives its controls at least 44 × 44 CSS pixels.

[Demo at 1366 × 1024](demo-wide-tablet.jpg) shows the wide touch layout with the Library view selected. The sweep checks both tablet orientations across all seven tabs.
