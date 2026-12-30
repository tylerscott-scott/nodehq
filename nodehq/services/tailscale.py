"""Locate the host CLI and read Tailscale status."""

import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime

from nodehq.services.device_times import tailscale_time

MAC_APP_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
# Standard install locations that are often missing from a minimal service PATH
# (launchd, uvx, systemd): Homebrew on Apple silicon and Intel, and Linux packages.
FALLBACK_CLIS = ("/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale", "/usr/bin/tailscale")


def _executable(path: str | None) -> bool:
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def tailscale_candidates() -> list[str]:
    """Executable Tailscale CLIs in preference order, without duplicates."""
    found: list[str] = []
    for path in (shutil.which("tailscale"), MAC_APP_CLI, *FALLBACK_CLIS):
        if path and path not in found and _executable(path):
            found.append(path)
    return found


def tailscale_cli() -> str:
    candidates = tailscale_candidates()
    return candidates[0] if candidates else "tailscale"


def tailscale_env() -> dict[str, str]:
    """Environment for the Tailscale CLI.

    The macOS app binary starts its GUI instead of the CLI when the environment
    has neither TERM nor SHLVL (LaunchAgent, clean service env). Give it TERM so
    status and ping keep working for those launches.
    """
    env = os.environ.copy()
    # TAILSCALE_BE_CLI is checked before the launchd-parent rule, so it keeps
    # the macOS app binary in CLI mode even when NodeHQ itself was started by
    # launchd. TERM covers older builds that only look for shell markers.
    env["TAILSCALE_BE_CLI"] = "1"
    if not env.get("TERM"):
        env["TERM"] = "dumb"
    return env


def _read_status_with(cli: str) -> dict | None:
    try:
        result = subprocess.run([cli, "status", "--json"], capture_output=True,
                                text=True, timeout=3, check=True, env=tailscale_env())
        status = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if not isinstance(status, dict) or not isinstance(status.get("Self"), dict):
        return None
    return status


def _status_candidates() -> Iterator[dict]:
    primary = tailscale_cli()
    status = _read_status_with(primary)
    if status is not None:
        yield status
    # A Homebrew CLI on PATH can talk to a different (unstarted) daemon than the
    # running Mac App Store app. Try the app binary before reporting offline.
    if primary != MAC_APP_CLI and _executable(MAC_APP_CLI):
        status = _read_status_with(MAC_APP_CLI)
        if status is not None:
            yield status


def read_status() -> dict | None:
    """Setup, identity and connectivity checks require a running daemon."""
    return next((s for s in _status_candidates() if s.get("BackendState") == "Running"), None)


def read_fleet_status() -> dict | None:
    """Prefer any running daemon over an expired host awaiting sign-in."""
    fallback = None
    for status in _status_candidates():
        if status.get("BackendState") == "Running":
            return status
        if status.get("BackendState") != "NeedsLogin" or fallback is not None:
            continue
        host = status["Self"]
        expiry = tailscale_time(host.get("KeyExpiry"))
        if host.get("Expired") is True or (expiry is not None and expiry <= datetime.now(UTC)):
            # The last network map can still contain online peers after expiry.
            fallback = {"BackendState": "NeedsLogin", "Self": {**host, "Online": False, "Expired": True}}
    return fallback
