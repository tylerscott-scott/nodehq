"""JSON-lines audit trail for privileged device operations."""

import json
import logging
import os
import stat
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from starlette.requests import HTTPConnection

from nodehq.config import Settings


AUDIT_MAX_BYTES = 5 * 1024 * 1024
AUDIT_BACKUPS = 3


class _PrivateLogFile(RotatingFileHandler):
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
        handler = _PrivateLogFile(path, maxBytes=AUDIT_MAX_BYTES, backupCount=AUDIT_BACKUPS)
        handler.addFilter(lambda entry: not getattr(entry, "simulated", False))
        logger.addHandler(handler)
    except OSError:
        # Hosted filesystems can be read-only; keep the process alive and log to stderr.
        pass
    return logger


def record(conn: HTTPConnection | logging.Logger, event: str, result: str, actor: str | None = None,
           *, client_ip: str | None = None, simulated: bool = False) -> None:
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
        # Device restrictions run before any credential is trusted.
        "actor": getattr(conn.state, "actor", None),
        "peer": conn.client.host if conn.client else None,
        **({"client_ip": client_ip} if event == "auth.device" else {}),
        "event": event,
        "result": result,
    }, separators=(",", ":")), extra={"simulated": simulated})
