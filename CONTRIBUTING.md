# Contributing to NodeHQ

Use Python 3.11 or newer and Node.js 20 or newer. From the repository root, install the development dependencies in a virtual environment.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
pytest -q
node --check nodehq/static/app.js
node --check nodehq/static/sha256.js
```

Run `./scripts/test.sh` for the full suite. It uses `.venv/bin/python` when available and `python3` otherwise. If that interpreter lacks pytest, the script creates `.venv` if needed and installs `requirements-dev.txt` there.

For a faster local run, install the optional test workers with `python -m pip install -e '.[dev,parallel]'`. Run `pytest -q -n 2 --dist=loadfile` for Python or `NODEHQ_TEST_WORKERS=2 REQUIRE_E2E=1 ./scripts/test.sh` for the full gate. The script defaults to one worker and accepts at most two. Each test file stays on one worker. The script clears inherited `PYTEST_ADDOPTS` to enforce that limit and keep the ledger's nested collection serial.

For browser tests, install `playwright-core` locally with `npm install --no-save --package-lock=false playwright-core` and install Chrome or Chromium. Set `CHROME_PATH` if the executable is outside the usual locations. Run `REQUIRE_E2E=1 ./scripts/test.sh` to require the browser checks. Screenshots go in the ignored `proof/` directory.

Run the local preview with `NODEHQ_DEMO=1 NODEHQ_ALLOW_NO_AUTH=1 python -m nodehq` from your virtual environment. CI also builds a wheel and runs `scripts/smoke-wheel.py` against an installation outside the source tree.

## Pull requests

Keep changes focused. Describe the user-visible behavior and list the checks you ran. For changes to Live or Demo behavior, cover both modes and verify that Demo uses simulated adapters. Include desktop and mobile screenshots for visible UI changes. Use fixture hostnames and addresses in tests and screenshots. Keep personal device inventories, credentials, databases and generated proof files out of commits.

Read [the bug ledger](docs/BUG_LEDGER.md) first. Reviewers must check its lessons learned, search for repeat patterns and verify that the named test would catch the bug.

Every bug fix needs a new regression test and a new or updated ledger row. Reuse the row for the same bug. If a later PR completes or repeats the fix, add its number to the Fix column, for example `#5, #18`. For a distinct bug, add one to the highest ID and keep at least three digits after `BUG-`. Copy the table format and include the date in America/Denver (`YYYY-MM-DD`), the visible symptom, the root cause, the fixing PR and an exact `path/to/file::test_name` in backticks. Use the function name without parameters. Open the PR to get its number, then replace the draft placeholder with `#` and the number before merging. Use the fix date until the merge date is known.

Run both checks. Put `tmux` on PATH to exercise the real terminal session. Without it, pytest still collects the regression and checks the ledger, then skips the session at setup. The Ubuntu Python 3.12 CI job installs tmux and fails if it is missing.

1. `pytest -q tests/test_bug_ledger.py tests/test_no_private_data.py`
2. `REQUIRE_E2E=1 ./scripts/test.sh`

New rows must point to tests in the checkout. If a pattern recurs, update the lesson that would have caught it. Check the PR description and proof for private data before posting. Run `python tests/test_no_private_data.py < draft.md` on the draft and review screenshots by hand.

Separate multiple test references with a comma and a space. Put unresolved bugs in the open table with the reporting PR and a runnable, strict pytest expected failure. When fixed, move the same ID to the fixed table, record the fixing PR and remove the expected-failure marker.

Submit security findings privately using the [security policy](SECURITY.md).
