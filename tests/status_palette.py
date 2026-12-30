"""The only non-blue hues permitted for online and idle/stalled indicators."""

STATUS_RGB = frozenset(tuple(bytes.fromhex(code)) for code in ("10b981", "4ade80", "a65a00", "fbbf24"))
