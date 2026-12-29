from __future__ import annotations

import os
import re
import shutil
import threading
from functools import wraps
import shlex
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any

from nodehq.services.job_progress import progress

MAX_SANDBOX_SESSIONS = 12
STOP_NAME = re.compile(r"\w[\w-]{0,31}")
TMUX_ID = re.compile(r"\$[0-9]+")
TMUX_KEYS = frozenset({"C-c", "C-l", "Escape", "Tab", "Up", "Down"})
TMUX_FALLBACKS = ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux", "/usr/bin/tmux")


class TmuxListingError(RuntimeError):
    """No reliable session list is available."""


def _pane_target(session: str) -> str:
    return f"{session}:" if TMUX_ID.fullmatch(session) else f"={session}:"


def _no_session(stderr: str | None) -> bool:
    message = (stderr or "").lower()
    return (message.startswith(("can't find session", "no server running", "no sessions"))
            or (message.startswith("error connecting to ") and "no such file or directory" in message))


def tmux_bin() -> str:
    """Resolve tmux even when a service PATH omits Homebrew or /usr/local/bin."""
    found = shutil.which("tmux")
    if found:
        return found
    for path in TMUX_FALLBACKS:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return "tmux"


@dataclass
class TerminalSession:
    name: str
    mode: str
    created_at: float
    cwd: str = "/demo"
    windows: int = 1
    attached: bool = False
    history: list[str] = field(default_factory=list)


def synchronized(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return call


class TerminalManager:
    """Manages tmux sessions on host (opt-in, requires allowlist, shell=False) or safe sandbox sessions."""

    def __init__(self, mode: str = "sandbox", allowlist_configured: bool = False,
                 local_ai_configured: bool = False, job_stall_seconds: int = 600) -> None:
        requested = mode if mode in {"sandbox", "tmux"} else "sandbox"
        if requested == "tmux" and not allowlist_configured:
            raise ValueError("TERMINAL_MODE=tmux requires TAILSCALE_ALLOWED_USERS to be configured")
        self._lock = threading.RLock()
        self.mode = requested
        self.job_stall_seconds = job_stall_seconds
        now = time.time()
        self._demo_stalled_at = now - max(18 * 60, job_stall_seconds)
        self.local_ai_configured = local_ai_configured
        self._demo_sessions = {
            "local-ai": TerminalSession(
                name="local-ai",
                mode="sandbox",
                created_at=now - 3600,
                cwd="/demo/models",
                windows=2,
                history=[
                    "Local model sandbox ready. Type 'help' for available commands.",
                    "Demo review · streaming suggestions for the latest changes",
                ],
            ),
            "dev": TerminalSession(
                name="dev",
                mode="sandbox",
                created_at=now - 1420,
                cwd="/demo/app",
                windows=1,
                history=[
                    "[tmux: dev] Ready · type 'help', 'ls', 'llama-status', or 'uptime'",
                    "Demo build · 37 of 48 checks complete. Waiting for a test worker…",
                ],
            ),
        }

        self._sandbox_sessions = {"host": TerminalSession("host", "sandbox", now, cwd=os.getcwd())}

    def default_session(self, demo: bool) -> str:
        return "local-ai" if demo or self.mode == "tmux" else "host"

    def _tmux_sessions(self) -> list[dict[str, Any]]:
        # One read for every window, including detached jobs. No pane text.
        fmt = ("#{session_name}|#{session_windows}|#{session_attached}|"
               "#{session_id}|#{session_created}|#{session_activity} #{W:#{window_activity} }")
        proc = subprocess.run([tmux_bin(), "list-sessions", "-F", fmt], shell=False,
                              capture_output=True, text=True, errors="replace", timeout=2, check=False)
        if proc.returncode:
            if _no_session(proc.stderr):
                return []
            raise TmuxListingError("Could not list tmux sessions")
        now = time.time()
        out = []
        for line in proc.stdout.splitlines():
            parts = line.rsplit("|", 5)
            if len(parts) not in (3, 6) or not all(v.isdecimal() for v in parts[1:3]):
                raise TmuxListingError("Invalid tmux session listing")
            name, windows, attached, *metadata = parts
            row = {"name": name, "windows": int(windows), "attached": int(attached) > 0,
                   "mode": "tmux", "can_stop": False}
            if metadata:
                session_id, created, activity = metadata
                if TMUX_ID.fullmatch(session_id):
                    row["session_id"] = session_id
                    row["can_stop"] = bool(STOP_NAME.fullmatch(name))
                timestamps = [int(v) for v in [created, *activity.split()] if v.isdecimal()]
                if timestamps:
                    row.update(progress(max(timestamps), now, self.job_stall_seconds))
            out.append(row)
        return out

    @synchronized
    def stop_session(self, name: str, expected_id: str | None = None) -> None:
        if self.mode != "tmux":
            raise PermissionError("Live tmux required")
        if not STOP_NAME.fullmatch(name):
            raise ValueError("Invalid session name")
        if not TMUX_ID.fullmatch(expected_id or ""):
            raise ValueError("Invalid session ID")
        try:
            target = next((s for s in self._tmux_sessions() if s["name"] == name), None)
            if target is None or target.get("session_id") != expected_id:
                raise LookupError("Session not found")
            # A name can be reused between these calls. Pin the listed tmux ID.
            proc = subprocess.run([tmux_bin(), "kill-session", "-t", expected_id], shell=False,
                                  capture_output=True, text=True, errors="replace", timeout=2, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("tmux unavailable") from exc
        if proc.returncode:
            if _no_session(proc.stderr):
                raise LookupError("Session not found")
            raise RuntimeError("Could not stop session")

    @synchronized
    def list_sessions(self, demo: bool = False) -> list[dict[str, Any]]:
        sessions = self._demo_sessions if demo else self._sandbox_sessions
        if not demo and self.mode == "tmux":
            try:
                return self._tmux_sessions()
            except (OSError, subprocess.SubprocessError) as exc:
                raise TmuxListingError("Could not list tmux sessions") from exc

        now = time.time()
        recent = now - min(12, self.job_stall_seconds - 1)
        return [
            {
                "name": s.name,
                "windows": s.windows,
                "attached": s.attached,
                "mode": "demo" if demo else "sandbox",
                "cwd": s.cwd,
                "can_stop": False,
                **(progress(self._demo_stalled_at if s.name == "dev" else recent,
                            now, self.job_stall_seconds) if demo else {}),
            }
            for s in sessions.values()
        ]

    @synchronized
    def create_session(self, name: str, demo: bool = False) -> dict[str, Any]:
        sessions = self._demo_sessions if demo else self._sandbox_sessions
        clean = "".join(ch for ch in name.strip() if ch.isalnum() or ch in {"-", "_"})[:32]
        if not clean:
            clean = f"session-{len(sessions) + 1}"

        if not demo and self.mode == "tmux":
            try:
                proc = subprocess.run(
                    [tmux_bin(), "new-session", "-d", "-P", "-F", "#{session_id}", "-s", clean],
                    shell=False,
                    capture_output=True,
                    text=True,
                    timeout=2,
                    check=False,
                )
                if proc.returncode != 0:
                    raise ValueError("tmux could not create the session")
                session_id = proc.stdout.strip()
                if not TMUX_ID.fullmatch(session_id):
                    raise ValueError("tmux did not confirm the session ID")
                return {"name": clean, "session_id": session_id, "windows": 1, "attached": False, "mode": "tmux"}
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ValueError("tmux unavailable") from exc

        if clean not in sessions:
            if len(sessions) >= MAX_SANDBOX_SESSIONS:
                # Evict oldest non-default session to stay strictly bounded
                defaults = {"local-ai", "dev"} if demo else {"host"}
                oldest_key = next(
                    (k for k in sessions if k not in defaults),
                    next(iter(sessions)),
                )
                sessions.pop(oldest_key, None)
            sessions[clean] = TerminalSession(
                name=clean,
                mode="sandbox",
                created_at=time.time(),
                cwd="/demo" if demo else os.getcwd(),
                history=[f"[tmux: {clean}] New sandbox session created. Type 'help' for commands."],
            )
        s = sessions[clean]
        return {"name": s.name, "windows": s.windows, "attached": s.attached, "mode": "demo" if demo else "sandbox", "cwd": s.cwd}

    def _live_session_id(self, name: str, expected_id: str | None) -> str:
        target = next((s for s in self.list_sessions() if s["name"] == name), None)
        if (not target or not target.get("session_id") or
                (expected_id is not None and target["session_id"] != expected_id)):
            raise ValueError("Session no longer available. Select or create a session.")
        return target["session_id"]

    @synchronized
    def attach(self, name: str, demo: bool = True, expected_id: str | None = None) -> dict[str, Any]:
        sessions = self._demo_sessions if demo else self._sandbox_sessions
        clean = "".join(ch for ch in name.strip() if ch.isalnum() or ch in {"-", "_"})[:32] or self.default_session(demo)
        if not demo and self.mode == "tmux":
            session_id = self._live_session_id(name, expected_id)
            return {"session": name, "session_id": session_id, "mode": "tmux", "cwd": None,
                    "banner": self.capture_pane(session_id)}
        if clean not in sessions:
            self.create_session(clean, demo=demo)
        s = sessions[clean]
        s.attached = True
        banner = list(s.history[-12:])
        mode = "demo" if demo else self.mode
        if not demo and self.mode != "tmux":
            mode = "sandbox"
            banner = [
                "[sandbox: " + s.name + "] Safe allowlisted sandbox — not a live tmux shell.",
                "Commands run read-only checks on this host: uptime, date, uname, whoami, tmux ls.",
                "Real tmux needs TERMINAL_MODE=tmux with TAILSCALE_ALLOWED_USERS. Type 'help'.",
            ]
        return {
            "session": s.name,
            "mode": mode,
            "cwd": s.cwd,
            "banner": banner,
        }


    def _live_sandbox_command(self, verb: str, args: list[str]) -> list[str] | None:
        """Real read-only host checks for Live mode sandbox. Returns None to fall through."""
        def run(argv: list[str]) -> list[str]:
            try:
                proc = subprocess.run(argv, shell=False, capture_output=True, text=True, timeout=3, check=False)
            except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
                return [f"{argv[0]} unavailable ({exc.__class__.__name__})"]
            out = (proc.stdout or proc.stderr or "").strip()
            return out.splitlines() or [f"{argv[0]} exited {proc.returncode} with no output"]

        if verb == "uptime":
            return run(["uptime"])
        if verb == "date":
            return [time.strftime("%Y-%m-%d %H:%M:%S %Z")]
        if verb == "uname":
            return run(["uname", "-srm"])
        if verb == "whoami":
            return run(["whoami"])
        if verb == "ls":
            return run(["ls", "-1", os.getcwd()])
        if verb == "pwd":
            return [os.getcwd()]
        if verb == "tmux" and args and args[0] == "ls":
            return ["tmux is not used in sandbox mode. Set TERMINAL_MODE=tmux for host sessions."]
        if verb == "llama-status":
            if not self.local_ai_configured:
                return ["Local AI is not configured."]
            return ["llama-status: see the Live Local AI tab for real llama-server telemetry"]
        if verb == "help":
            return [
                "Sandbox commands (Live): help, ls, pwd, whoami, uname, uptime, date, echo <text>, tmux ls, clear",
                "This is a safe allowlisted sandbox, not a live tmux shell. Real tmux needs TERMINAL_MODE=tmux.",
            ]
        return None

    @synchronized
    def send_key(self, session: str, key: str, session_id: str | None = None) -> None:
        if self.mode != "tmux" or key not in TMUX_KEYS:
            raise ValueError("Unsupported terminal key")
        if not re.fullmatch(r"[\w-]{1,32}", session):
            raise ValueError("Invalid session name")
        if session_id is not None:
            session = self._live_session_id(session, session_id)
        target = _pane_target(session)
        try:
            subprocess.run([tmux_bin(), "send-keys", "-t", target, key],
                           capture_output=True, timeout=2, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("tmux could not send the key") from exc

    def capture_pane(self, session: str) -> list[str]:
        target = _pane_target(session)
        try:
            pane = subprocess.run([tmux_bin(), "capture-pane", "-t", target, "-p", "-S", "-20"],
                                  capture_output=True, text=True, errors="replace", timeout=2, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("tmux could not read the pane") from exc
        lines = pane.stdout.splitlines()
        while lines and not lines[-1].strip():
            lines.pop()
        return lines

    @synchronized
    def execute_command(self, session_name: str, raw_cmd: str, demo: bool = True) -> list[str]:
        sessions = self._demo_sessions if demo else self._sandbox_sessions
        cmd = raw_cmd.strip()
        clean = "".join(ch for ch in session_name.strip() if ch.isalnum() or ch in {"-", "_"})[:32] or self.default_session(demo)

        if not cmd:
            return []

        if not demo and self.mode == "tmux":
            if TMUX_ID.fullmatch(session_name):
                clean = session_name
            target = _pane_target(clean)
            try:
                for keys in (["-l", "--", cmd], ["C-m"]):
                    subprocess.run([tmux_bin(), "send-keys", "-t", target, *keys],
                                   capture_output=True, timeout=2, check=True)
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError("tmux command failed") from exc
            lines = self.capture_pane(clean)
            changed_at = time.monotonic()
            deadline = changed_at + 1.5
            while time.monotonic() < deadline:
                time.sleep(0.05)
                current = self.capture_pane(clean)
                if current != lines:
                    lines = current
                    changed_at = time.monotonic()
                elif time.monotonic() - changed_at >= 0.2:
                    break
            return lines

        if clean not in sessions:
            self.create_session(clean, demo=demo)
        session = sessions[clean]
        try:
            parts = shlex.split(cmd)
        except ValueError:
            parts = cmd.split()

        verb = parts[0].lower()
        args = parts[1:]

        if not demo and self.mode != "tmux":
            live_out = self._live_sandbox_command(verb, args)
            if live_out is not None:
                session.history.append(f"$ {cmd}")
                session.history.extend(live_out)
                del session.history[:-80]
                return live_out

        if verb == "help":
            out = [
                "Sandbox commands: help, ls, pwd, whoami, uname, uptime, date, echo <text>, llama-status, tmux ls, clear",
                "Host tmux execution is opt-in via TERMINAL_MODE=tmux with TAILSCALE_ALLOWED_USERS.",
            ]
        elif verb == "pwd":
            out = [session.cwd]
        elif verb == "whoami":
            out = ["nodehq-operator (sandbox)"]
        elif verb == "ls":
            out = ["README.md   nodehq/   scripts/   tests/"]
        elif verb == "uname":
            out = ["Demo Mac Studio"]
        elif verb == "uptime":
            out = ["up 14 days, 6:42, 2 users, load averages: 1.48 1.62 1.54"]
        elif verb == "date":
            out = [time.strftime("%Y-%m-%d %H:%M:%S %Z")]
        elif verb == "echo":
            out = [" ".join(args)]
        elif verb == "llama-status":
            out = [
                "llama-server :8080 · demo-model-a-Q4_K_M.gguf",
                "gen: 40.4 tok/s | prompt: 486.2 tok/s | draft accept: 75% | ctx: 11,840 / 32,768",
            ]
        elif verb == "tmux" and args and args[0] == "ls":
            out = [
                f"{s.name}: {s.windows} windows (sandbox){' (attached)' if s.attached else ''}"
                for s in sessions.values()
            ]
        elif verb == "clear":
            session.history.clear()
            return ["__CLEAR__"]
        else:
            out = [f"sandbox: command '{verb}' not enabled (run 'help' for safe commands)"]

        session.history.append(f"$ {cmd}")
        session.history.extend(out)
        if len(session.history) > 80:
            session.history = session.history[-80:]
        return out
