"""Launch NodeHQ with the transport peer preserved for access checks."""

import argparse
import logging
from pathlib import Path
from dataclasses import replace

import uvicorn

from nodehq.config import load_settings, validate_bind


import os


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            os.environ.setdefault(key, val)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Serve NodeHQ")
    parser.add_argument("--host", help="Override NODEHQ_HOST")
    commands = parser.add_subparsers(dest="command")
    setup = commands.add_parser("init", help="Create a local NodeHQ configuration")
    setup.add_argument("--non-interactive", "--yes", action="store_true", help="Accept detected defaults")
    setup.add_argument("--force", action="store_true", help="Replace existing configuration files")
    setup.add_argument("--dir", type=Path, default=Path.cwd(), help="Configuration directory")
    args = parser.parse_args(argv)
    if args.command == "init":
        from nodehq.init_wizard import initialize
        try:
            initialize(args.dir, args.non_interactive, args.force)
        except (ValueError, OSError, EOFError) as exc:
            setup.exit(1, f"Setup stopped: {exc}\n")
        return
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    if argv is None and not os.environ.get("PYTEST_CURRENT_TEST"):
        _load_dotenv(Path.cwd() / ".env")
    settings = load_settings()
    host = settings.host if args.host is None else args.host
    validate_bind(host, settings.allow_no_auth, settings.allow_non_loopback, hosted_demo=settings.hosted_demo)
    from nodehq.main import create_app, TERMINAL_MAX_BYTES

    uvicorn.run(create_app(replace(settings, host=host)), host=host, port=settings.port,
                proxy_headers=False, ws_max_size=TERMINAL_MAX_BYTES)


if __name__ == "__main__":
    main()
