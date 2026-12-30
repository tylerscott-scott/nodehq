"""Fixed, read-only diagnostic commands shared by the host and standalone helper."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import IO

MAX_OUTPUT_BYTES = 512 * 1024

DISK_NAME = re.compile(r"(?:sd[a-z]{1,3}|hd[a-z]|nvme[0-9]{1,3}n[0-9]{1,3}|mmcblk[0-9]{1,3})")
_COMMANDS = {
    "chip": ("sysctl", "-n", "machdep.cpu.brand_string"),
    "pressure": ("sysctl", "-n", "kern.memorystatus_vm_pressure_level"),
    "memory": ("memory_pressure",),
    "vm": ("vm_stat",),
    "swap": ("sysctl", "-n", "vm.swapusage"),
    "thermal": ("pmset", "-g", "therm"),
    "state": ("osascript", "-l", "JavaScript", "-e",
              "ObjC.import('Foundation'); $.NSProcessInfo.processInfo.thermalState"),
    "nvidia": ("nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu",
               "--format=csv,noheader,nounits"),
    "disk": ("diskutil", "info", "-all"),
    "predict": ("powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                r"Get-CimInstance -Namespace root\wmi -ClassName MSStorageDriver_FailurePredictStatus "
                r"-ErrorAction Stop | Select-Object -ExpandProperty PredictFailure"),
}


# A descendant can keep stdout open after the command has been reaped.
# Permit one reader per fixed diagnostic, including across timeouts.
_reader_slots = {name: threading.Lock() for name in (*_COMMANDS, "temperature", "smart")}


def _read_output(pipe: IO[bytes], result: Future[bytes], deadline: float) -> None:
    # Anonymous pipes cannot be selected on Windows. The reader owns the
    # unbuffered pipe so an inherited write handle cannot block cleanup.
    try:
        with pipe:
            data = bytearray()
            while len(data) <= MAX_OUTPUT_BYTES:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                chunk = pipe.read(min(65536, MAX_OUTPUT_BYTES + 1 - len(data)))
                if not chunk:
                    result.set_result(bytes(data))
                    return
                data.extend(chunk)
            result.set_exception(ValueError("Diagnostic output exceeds the byte limit"))
    except (OSError, ValueError) as error:
        if not result.done():
            result.set_exception(error)


def _bounded_output(process: subprocess.Popen[bytes], deadline: float, name: str) -> bytes:
    pipe = process.stdout
    assert pipe is not None
    result: Future[bytes] = Future()
    # Reserve part of the same budget for killing and reaping a slow child.
    cutoff = deadline - min(0.05, max(0, deadline - time.monotonic()) / 10)

    def read() -> None:
        try:
            _read_output(pipe, result, cutoff)
        finally:
            _reader_slots[name].release()

    reader = threading.Thread(target=read, daemon=True)
    try:
        reader.start()
        output = result.result(timeout=max(0, cutoff - time.monotonic()))
        process.wait(timeout=max(0, cutoff - time.monotonic()))
        return output
    finally:
        if process.returncode is None:
            process.kill()
            try:
                process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                # Even an OS-delayed exit must be reaped, without holding the worker.
                threading.Thread(target=process.wait, daemon=True).start()
        if reader.ident is None:
            _reader_slots[name].release()
            pipe.close()
        else:
            reader.join(timeout=max(0, deadline - time.monotonic()))


def _windows_system_directory() -> Path | None:
    # Ask Windows directly. SystemRoot in the parent environment can be overridden.
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
    return Path(buffer.value) if 0 < size < len(buffer) else None


def diagnostic(name: str, *, disk: str | None = None, timeout: float = 0.2) -> str:
    """No request-supplied switches, search path, stdin, profiles or inherited secrets."""
    if name == "temperature" and disk is None:
        if sys.platform != "darwin" or getattr(sys, "frozen", False) or not os.path.isabs(sys.executable):
            return ""
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mac_temperature.py")
        args = (sys.executable, "-I", "-B", "-S", script)
    elif name == "smart" and disk and DISK_NAME.fullmatch(disk):
        args = ("smartctl", "-H", "-j", "-n", "standby", "/dev/" + disk)
    elif name in _COMMANDS and disk is None:
        args = _COMMANDS[name]
    else:
        return ""
    if not 0 < timeout <= 2:
        return ""
    env = {"PATH": "/usr/bin:/usr/sbin:/bin:/sbin", "LC_ALL": "C"}
    if os.name == "nt":
        if name not in ("predict", "nvidia"):
            return ""
        try:
            system = _windows_system_directory()
            if not system or not system.is_absolute():
                return ""
            system = system.resolve(strict=True)
            relative = "WindowsPowerShell/v1.0/powershell.exe" if name == "predict" else "nvidia-smi.exe"
            executable = system / relative
            if executable.resolve(strict=True) != executable or not executable.is_file():
                return ""
        except (OSError, RuntimeError, ValueError):
            return ""
        binary = str(executable)
        env = {"SystemRoot": str(system.parent), "PATH": str(system)}
    elif name == "temperature":
        binary = args[0]
    else:
        binary = shutil.which(args[0], path=env["PATH"])
    if not binary or not _reader_slots[name].acquire(blocking=False):
        return ""
    try:
        deadline = time.monotonic() + timeout
        process = subprocess.Popen(
            [binary, *args[1:]], shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=env, cwd=os.path.dirname(binary),
            bufsize=0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        _reader_slots[name].release()
        return ""
    try:
        output = _bounded_output(process, deadline, name)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return ""
    # smartctl sets bit 3 when the drive explicitly reports failure.
    if process.returncode and not (name == "smart" and process.returncode > 0 and process.returncode & 8):
        return ""
    return output.decode("utf-8", errors="replace").strip()
