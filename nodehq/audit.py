"""JSON-lines audit trail for privileged device operations."""

import json
import logging
import os
import stat
from datetime import datetime, timezone
from pathlib import Path

from starlette.requests import HTTPConnection

from nodehq.config import Settings


class _PrivateLogFile(logging.FileHandler):
    def _open(self):
        flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self.baseFilename, flags, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("NODEHQ_AUDIT_LOG requires a single-link regular file")
            os.fchmod(fd, 0o600)
            return os.fdopen(fd, "a", encoding="utf-8")
        except BaseException:
            os.close(fd)
            raise


def configure_audit(settings: Settings) -> logging.Logger:
    # Each application owns its handlers, including when several apps share a process.
    logger = logging.Logger("nodehq.audit", level=logging.INFO)
    logger.propagate = False
    logger.addHandler(logging.StreamHandler())
    if settings.demo_mode or settings.hosted_demo:
        return logger
    data_dir = Path("data") if str(settings.fleet_db_path) == ":memory:" else settings.fleet_db_path.parent
    path = settings.audit_log or data_dir / "audit.jsonl"
    if path.resolve().is_relative_to(settings.file_browser_root.resolve()):
        raise ValueError("NODEHQ_AUDIT_LOG must be outside FILE_BROWSER_ROOT")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        logger.addHandler(_PrivateLogFile(path))
    except OSError:
        # Hosted filesystems can be read-only; keep the process alive and log to stderr.
        pass
    return logger


def record(conn: HTTPConnection | logging.Logger, event: str, result: str, actor: str | None = None) -> None:
    # Clipboard operations carry time and actor, never clip content. Background expiry has no actor.
    if isinstance(conn, logging.Logger):
        conn.info(json.dumps({
            "time": datetime.now(timezone.utc).isoformat(),
            "actor": actor,
            "event": event,
            "clip_id": result,
        }, separators=(",", ":")))
        return
    conn.app.state.audit.info(json.dumps({
        "time": datetime.now(timezone.utc).isoformat(),
        "actor": conn.state.actor,
        "peer": conn.client.host if conn.client else None,
        "event": event,
        "result": result,
    }, separators=(",", ":")))
