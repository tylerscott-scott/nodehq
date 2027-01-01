#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

# Inherited worker flags could escape the cap or start workers in ledger collection.
unset PYTEST_ADDOPTS

# Use the same interpreter as the browser test server.
python=python3
if [[ -x .venv/bin/python ]]; then
  python=.venv/bin/python
fi
if ! "$python" -c 'import pytest' 2>/dev/null; then
  if [[ ! -x .venv/bin/python ]]; then
    python3 -m venv .venv
    python=.venv/bin/python
  fi
  "$python" -m pip --require-virtualenv install -r requirements-dev.txt
fi
case "${NODEHQ_TEST_WORKERS:-1}" in
  1) "$python" -m pytest -q ;;
  2) "$python" -m pytest -q -n 2 --dist=loadfile ;;
  *) echo "NODEHQ_TEST_WORKERS must be 1 or 2" >&2; exit 2 ;;
esac

node --check nodehq/static/app.js
node --check nodehq/static/ai-fleet.js
node --check tests/e2e/ai-fleet.mjs
node --check nodehq/static/card-sparklines.js
node --check nodehq/static/device-times.js
node --check nodehq/static/job-controls.js
node --check nodehq/static/alerts-timeline.js
node --check nodehq/static/alert-worker.js
node --test tests/alert-ui.test.mjs
node --check nodehq/static/settings-sheet.js
node --check tests/e2e/settings.mjs
node --check nodehq/static/map-overlays.js
node --check nodehq/static/viewer.js
node --check nodehq/static/clipboard.js
node --check nodehq/static/helper-stats.js
node --check nodehq/static/history-charts.js
node --check nodehq/static/hardware-health.js
node --check nodehq/static/stats-observation.js
node --check nodehq/static/stats-request.js
node --check nodehq/static/updates-panel.js
node --check nodehq/static/transfers.js
node --check nodehq/static/sha256.js
node --check nodehq/static/qr.js
node --test tests/helper-stats.test.mjs
node --test tests/updates-panel.test.mjs
node --test tests/screen-refresh.test.mjs
node --test tests/constellation-layout.test.mjs
node --test tests/demo-terminal.test.mjs

if node tests/e2e/verify.mjs --check; then
  exec node tests/e2e/verify.mjs
elif [[ $? != 77 ]]; then
  exit 1
elif [[ ${REQUIRE_E2E:-0} == 1 ]]; then
  echo "Browser tests are required and the browser preflight failed." >&2
  exit 1
fi
echo "Skipping optional browser tests after the preflight reported an unavailable browser."
