"""Fixed, read-only diagnostic commands shared by the host and standalone helper."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys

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
        root = os.environ.get("SystemRoot", r"C:\Windows")
        system = os.path.join(root, "System32")
        directory = os.path.join(system, "WindowsPowerShell", "v1.0") if name == "predict" else system
        binary = os.path.join(directory, args[0] if name == "predict" else "nvidia-smi.exe")
        if name not in ("predict", "nvidia") or not os.path.isabs(binary):
            return ""
        env = {"SystemRoot": root, "PATH": system}
    elif name == "temperature":
        binary = args[0]
    else:
        binary = shutil.which(args[0], path=env["PATH"])
    if not binary:
        return ""
    try:
        result = subprocess.run(
            [binary, *args[1:]], shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=env, cwd=os.path.dirname(binary),
            timeout=timeout, check=False, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    # smartctl sets bit 3 when the drive explicitly reports failure.
    if result.returncode and not (name == "smart" and result.returncode > 0 and result.returncode & 8):
        return ""
    return result.stdout.strip() if len(result.stdout) <= 512 * 1024 else ""
