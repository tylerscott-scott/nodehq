"""Read-only Tailscale timestamps for fleet cards."""

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from nodehq.config import numeric_env

DEFAULT_WARN_DAYS = 7
_RFC3339 = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def warning_days() -> int:
    try:
        return numeric_env("NODEHQ_KEY_EXPIRY_WARN_DAYS", DEFAULT_WARN_DAYS, 0)
    except ValueError:
        return DEFAULT_WARN_DAYS


def tailscale_time(value: object) -> datetime | None:
    """Require a timezone and discard Go's zero time, including offset variants."""
    if not isinstance(value, str) or not _RFC3339.fullmatch(value):
        return None
    try:
        stamp = datetime.fromisoformat(value.upper()).astimezone(UTC)
    except (ValueError, OverflowError):
        return None
    return None if stamp == datetime.min.replace(tzinfo=UTC) else stamp


def device_times(
    now: datetime, *, expiry: datetime | None = None, seen: datetime | None = None,
    warn_days: int = DEFAULT_WARN_DAYS, expired: bool = False,
) -> dict[str, Any]:
    # A scheduled expiry in the future cannot tell us when an already
    # expired key stopped working. Don't publish a contradictory countdown.
    if expired and expiry and expiry > now:
        expiry = None
    days = (expiry - now) / timedelta(days=1) if expiry else None
    return {
        "key_expiry": expiry.isoformat() if expiry else None,
        "key_expires_in_days": days,
        "key_expired": expired or (expiry is not None and expiry <= now),
        "key_expiry_warning": expired or (days is not None and days <= warn_days),
        "last_seen": seen.isoformat() if seen else None,
    }
