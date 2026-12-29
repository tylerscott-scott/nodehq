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
TMUX_PANE = re.compile(r"%[0-9]+")
TMUX_GENERATION = re.compile(r"[0-9]+-[0-9]+-[0-9]+")
GENERATION_FORMAT = "#{pid}-#{start_time}-#{session_created}"
IDENTITY_FORMAT = "#{session_id}|" + GENERATION_FORMAT
TMUX_KEYS = frozenset({"C-c", "C-l", "Escape", "Tab", "Up", "Down"})
TMUX_INPUT_CHUNK_BYTES = 4096  # Hex triples leave room for the guard in a 16 KiB message.
TMUX_FALLBACKS = ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux", "/usr/bin/tmux")


class TmuxListingError(RuntimeError):
    """No reliable session list is available."""


@dataclass(frozen=True)
class LivePane:
    session_id: str
    generation: str
    pane_id: str

    def __post_init__(self) -> None:
        if not (TMUX_ID.fullmatch(self.session_id) and TMUX_GENERATION.fullmatch(self.generation)
                and TMUX_PANE.fullmatch(self.pane_id)):
            raise ValueError("Invalid tmux target")

    def run(self, command: str, *, sending: bool = False) -> str:
        # Qualify the pane within the session, even if a different pane is active.
        fields = IDENTITY_FORMAT + "|#{pane_id}"
        expected = f"{self.session_id}|{self.generation}|{self.pane_id}"
        if sending:
            # Even a pane-specific send can be broadcast by synchronize-panes.
            fields += "|#{pane_synchronized}"
            expected += "|0"
        try:
            return _guarded_tmux(f"{self.session_id}:.{self.pane_id}", fields, expected, command)
        except (LookupError, RuntimeError) as exc:
            raise ValueError("Pane unavailable. Select a session again.") from exc


def _guarded_tmux(target: str, fields: str, expected: str, command: str) -> str:
    # -F evaluates a tmux format without a shell. Check and act on one server
    # connection: a restart between list and action can reuse both $N and %N.
    try:
        proc = subprocess.run(
            [tmux_bin(), "if-shell", "-F", "-t", target, "#{==:" + fields + "," + expected + "}",
             "display-message -p nodehq-ok ; " + command],
            shell=False, capture_output=True, text=True, errors="replace", timeout=2, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("tmux unavailable") from exc
    if proc.returncode and not _no_session(proc.stderr):
        raise RuntimeError("tmux operation failed")
    marker, _, output = proc.stdout.partition("\n")
    if proc.returncode or marker != "nodehq-ok":
        raise LookupError("Session not found")
    return output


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
               + IDENTITY_FORMAT + "|#{pane_id}|#{session_activity} #{W:#{window_activity} }")
        proc = subprocess.run([tmux_bin(), "list-sessions", "-F", fmt], shell=False,
                              capture_output=True, text=True, errors="replace", timeout=2, check=False)
        if proc.returncode:
            if _no_session(proc.stderr):
                return []
            raise TmuxListingError("Could not list tmux sessions")
        now = time.time()
        out = []
        for line in proc.stdout.splitlines():
            parts = line.rsplit("|", 6)
            if len(parts) not in (3, 7) or not all(v.isdecimal() for v in parts[1:3]):
                raise TmuxListingError("Invalid tmux session listing")
            name, windows, attached, *metadata = parts
            row = {"name": name, "windows": int(windows), "attached": int(attached) > 0,
                   "mode": "tmux", "can_stop": False}
            if metadata:
                session_id, generation, pane_id, activity = metadata
                created = generation.rsplit("-", 1)[-1]
                if TMUX_ID.fullmatch(session_id) and TMUX_GENERATION.fullmatch(generation):
                    row.update(session_id=session_id, generation=generation, can_stop=bool(STOP_NAME.fullmatch(name)))
                    if TMUX_PANE.fullmatch(pane_id):
                        row["pane_id"] = pane_id
                timestamps = [int(v) for v in [created, *activity.split()] if v.isdecimal()]
                if timestamps:
                    row.update(progress(max(timestamps), now, self.job_stall_seconds))
            out.append(row)
        return out

    @synchronized
    def stop_session(self, name: str, expected_id: str | None, generation: str | None) -> None:
        if self.mode != "tmux":
            raise PermissionError("Live tmux required")
        if not STOP_NAME.fullmatch(name):
            raise ValueError("Invalid session name")
        if not TMUX_ID.fullmatch(expected_id or ""):
            raise ValueError("Invalid session ID")
        if not TMUX_GENERATION.fullmatch(generation or ""):
            raise ValueError("Invalid session generation")
        self._listed_session(name, expected_id, generation)
        # STOP_NAME excludes tmux format syntax. Never interpolate unrestricted names.
        _guarded_tmux(f"{expected_id}:", IDENTITY_FORMAT + "|#{session_name}",
                      f"{expected_id}|{generation}|{name}", f"kill-session -t '{expected_id}'")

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
                    [tmux_bin(), "new-session", "-d", "-P", "-F", IDENTITY_FORMAT, "-s", clean],
                    shell=False,
                    capture_output=True,
                    text=True,
                    timeout=2,
                    check=False,
                )
                if proc.returncode != 0:
                    raise ValueError("tmux could not create the session")
                session_id, _, generation = proc.stdout.strip().partition("|")
                if not TMUX_ID.fullmatch(session_id) or not TMUX_GENERATION.fullmatch(generation):
                    raise ValueError("tmux did not confirm the session ID")
                return {"name": clean, "session_id": session_id, "generation": generation,
                        "windows": 1, "attached": False, "mode": "tmux"}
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

    def _listed_session(self, name: str, expected_id: str | None, generation: str | None) -> dict[str, Any]:
        target = next((s for s in self.list_sessions() if s["name"] == name), None)
        if not target or not target.get("session_id"):
            raise LookupError("Session not found")
        if (expected_id, generation) != (None, None) and (
            target["session_id"] != expected_id or target["generation"] != generation
        ):
            raise LookupError("Session replaced")
        return target

    @synchronized
    def attach(self, name: str, demo: bool = True, expected_id: str | None = None,
               generation: str | None = None) -> dict[str, Any]:
        sessions = self._demo_sessions if demo else self._sandbox_sessions
        clean = "".join(ch for ch in name.strip() if ch.isalnum() or ch in {"-", "_"})[:32] or self.default_session(demo)
        if not demo and self.mode == "tmux":
            try:
                row = self._listed_session(name, expected_id, generation)
                pane = LivePane(row["session_id"], row["generation"], row["pane_id"])
            except LookupError as exc:
                raise ValueError("Session no longer available. Select or create a session.") from exc
            return {"session": name, "session_id": pane.session_id, "generation": pane.generation,
                    "pane_id": pane.pane_id, "mode": "tmux", "cwd": None, "banner": self.capture_pane(pane)}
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
    def send_key(self, session: str, key: str, session_id: str | None,
                 generation: str | None, pane_id: str | None) -> None:
        if self.mode != "tmux" or key not in TMUX_KEYS:
            raise ValueError("Unsupported terminal key")
        pane = LivePane(session_id or "", generation or "", pane_id or "")
        try:
            self._listed_session(session, session_id, generation)
        except LookupError as exc:
            raise ValueError("Session no longer available.") from exc
        pane.run(f"send-keys -t '{pane.pane_id}' {key}", sending=True)

    def capture_pane(self, pane: LivePane) -> list[str]:
        lines = pane.run(f"capture-pane -t '{pane.pane_id}' -p -S -20").splitlines()
        while lines and not lines[-1].strip():
            lines.pop()
        return lines

    @synchronized
    def execute_command(self, session_name: str, raw_cmd: str, demo: bool = True,
                        *, pane: LivePane | None = None) -> list[str]:
        sessions = self._demo_sessions if demo else self._sandbox_sessions
        cmd = raw_cmd.strip()
        clean = "".join(ch for ch in session_name.strip() if ch.isalnum() or ch in {"-", "_"})[:32] or self.default_session(demo)

        if not cmd:
            return []

        if not demo and self.mode == "tmux":
            if pane is None:
                raise ValueError("Attach to a pane before sending input.")
            # Hex keeps literal input out of tmux syntax. Recheck the pane for
            # every chunk and only submit the line after all sends succeed.
            data = cmd.encode()
            send = f"send-keys -t '{pane.pane_id}' -H "
            for offset in range(0, len(data), TMUX_INPUT_CHUNK_BYTES):
                chunk = data[offset:offset + TMUX_INPUT_CHUNK_BYTES]
                pane.run(send + chunk.hex(" "), sending=True)
            pane.run(send + "0d", sending=True)
            lines = self.capture_pane(pane)
            changed_at = time.monotonic()
            deadline = changed_at + 1.5
            while time.monotonic() < deadline:
                time.sleep(0.05)
                current = self.capture_pane(pane)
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
