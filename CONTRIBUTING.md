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

For browser tests, install `playwright-core` locally with `npm install --no-save --package-lock=false playwright-core` and install Chrome or Chromium. Set `CHROME_PATH` if the executable is outside the usual locations. Run `REQUIRE_E2E=1 ./scripts/test.sh` to require the browser checks. Screenshots go in the ignored `proof/` directory.

Run the local preview with `NODEHQ_DEMO=1 NODEHQ_ALLOW_NO_AUTH=1 python -m nodehq` from your virtual environment. CI also builds a wheel and runs `scripts/smoke-wheel.py` against an installation outside the source tree.

## Pull requests

Keep changes focused. Describe the user-visible behavior and list the checks you ran. For changes to Live or Demo behavior, cover both modes and verify that Demo uses simulated adapters. Include desktop and mobile screenshots for visible UI changes. Use fixture hostnames and addresses in tests and screenshots. Keep personal device inventories, credentials, databases and generated proof files out of commits.

Submit security findings privately using the [security policy](SECURITY.md).
