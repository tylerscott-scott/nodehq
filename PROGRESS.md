# NodeHQ v1.3 job controls

The branch adds confirmed single-session Stop, private audit events and activity badges for tmux, Blender and active Local AI jobs. Demo includes both badge states and disables Stop.

Python compilation and Node syntax checks passed on the Mac. Runtime behavior and visual quality remain unverified. No live session was touched.

The Linux handoff is `REQUIRE_E2E=1 bash scripts/test.sh`. The new browser checks mock tmux and capture the session list and confirmation sheet at 390 and 1440 pixels. Review those screenshots in `proof/` for wrapping, focus and contrast. Check reduced transparency and accessibility separately.
