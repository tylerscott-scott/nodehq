#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ -x .venv/bin/pytest ]]; then
  .venv/bin/pytest -q
elif command -v pytest >/dev/null; then
  pytest -q
else
  echo "pytest is missing. Install requirements-dev.txt in your virtual environment." >&2
  exit 1
fi
node --check nodehq/static/app.js
node --check nodehq/static/clipboard.js
node --check nodehq/static/transfers.js
node --check nodehq/static/sha256.js
node --check nodehq/static/qr.js

if node tests/e2e/verify.mjs --check; then
  exec node tests/e2e/verify.mjs
elif [[ $? != 77 ]]; then
  exit 1
elif [[ ${REQUIRE_E2E:-0} == 1 ]]; then
  echo "Browser tests are required and the browser preflight failed." >&2
  exit 1
fi
echo "Skipping optional browser tests after the preflight reported an unavailable browser."
