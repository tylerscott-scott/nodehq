"""Synthetic host and wire fixtures. No physical disk, GPU or platform tools needed."""

import ctypes
from dataclasses import replace
from io import BytesIO
import json
import os
import secrets
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from nodehq import hardware_commands as commands
from nodehq.helper import gpu, metrics, readings, sensors, smart
from nodehq.main import create_app
from nodehq.mac_temperature import cpu_sensor
from nodehq.services import remote_helper, telemetry


@pytest.mark.parametrize("raw,level", [
    ("System-wide memory free percentage: 44%", "normal"),
    ("System-wide memory free percentage: 9.2%", "warn"),
    ("System-wide memory free percentage: 2%", "critical"),
    ("Memory pressure level: Warning", "warn"),
    ("Memory pressure: Critical\nSystem-wide memory free percentage: 50%", "critical"),
    ("System-wide memory free percentage: 101%", None),
    ("no warnings recorded", None), ("", None),
])
def test_pressure_parser(raw, level):
    assert sensors.parse_memory_pressure(raw)["level"] == level


def test_pressure_precedence_and_vm_fallback(monkeypatch):
    outputs = {"pressure": "2", "memory": "System-wide memory free percentage: 66%",
               "vm": """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free: 65536.
Pages active: 393216.
Pages inactive: 65536.
Pages wired down: 131072.
Pages occupied by compressor: 0."""}
    monkeypatch.setattr(sensors, "diagnostic", outputs.get)
    assert sensors.mac_memory() == {"memory_pressure_level": "warn", "memory_pressure_free_pct": 66}
    outputs["pressure"] = "4"
    assert sensors.mac_memory()["memory_pressure_level"] == "critical"
    outputs.update(pressure="", memory="")
    assert sensors.mac_memory() == {"memory_pressure_level": "normal", "memory_pressure_free_pct": 20}
    outputs["vm"] = ""
    assert sensors.mac_memory()["memory_pressure_level"] is None


@pytest.mark.parametrize("label", ["free", "inactive", "active", "wired down", "occupied by compressor"])
def test_vm_pressure_needs_parsed_counts(monkeypatch, label):
    pages = {"free": 65536, "inactive": 0, "active": 131072, "wired down": 65536, "occupied by compressor": 0}
    pages[label] = "invalid"
    vm = "\n".join(f"Pages {key}: {value}." for key, value in pages.items())
    monkeypatch.setattr(sensors, "diagnostic", {"vm": vm, "pressure": "", "memory": ""}.get)
    assert sensors.mac_memory() == {"memory_pressure_level": None, "memory_pressure_free_pct": None}


@pytest.mark.parametrize("free,level,display", [
    (499, "critical", 5.0), (500, "warn", 5.0), (1499, "warn", 15.0), (1500, "normal", 15.0),
])
def test_vm_pressure_before_rounding(monkeypatch, free, level, display):
    vm = (f"Pages free: {free}.\nPages inactive: 0.\nPages active: {9000 - free}.\n"
          "Pages wired down: 500.\nPages occupied by compressor: 500.")
    monkeypatch.setattr(sensors, "diagnostic", {"vm": vm, "pressure": "", "memory": ""}.get)
    assert sensors.mac_memory() == {"memory_pressure_level": level, "memory_pressure_free_pct": display}


@pytest.mark.parametrize("label", ["PMU tdie1", "PMU tdie10", "pACC MTR Temp Sensor0", "eACC MTR Temp Sensor0"])
def test_apple_silicon_cpu_labels(label):
    assert cpu_sensor(label)
    for other in ("PMU tdev1", "GPU MTR Temp Sensor0", "PMU tdie", "pACC MTR Temp SensorX"):
        assert not cpu_sensor(other)


def test_mac_swap_and_chip(monkeypatch):
    outputs = {"swap": "vm.swapusage: total = 2.00G  used = 262144K free = 1792.00M (encrypted)",
               "chip": "Apple M1 Ultra", "temperature": "52.5 °C"}
    monkeypatch.setattr(sensors, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(sensors, "diagnostic", lambda name, **kw: outputs[name])
    monkeypatch.setitem(sys.modules, "psutil", None)
    assert sensors.swap() == {"swap_used_gb": 0.25, "swap_total_gb": 2, "swap_percent": 12.5}
    assert sensors.mac_chip() == {"chip": "Apple M1 Ultra", "gpu_memory_type": "unified"}
    assert sensors.temperatures() == {"cpu_temp_c": 52.5}
    assert cpu_sensor("tdie1") and cpu_sensor("pACC MTR Temp Sensor0 Die")
    assert not cpu_sensor("tdev2") and not cpu_sensor("GPU Die") and not cpu_sensor("Battery")
    outputs.update(swap="total = 0M used = 0M free = 0M", chip="Apple M1 Max private-id")
    assert sensors.swap()["swap_percent"] == 0
    assert sensors.mac_chip() == {}
    for value in ("", "total = 1M used = 2M free = 0M", "total = ...G used = 1G free = 1G"):
        outputs["swap"] = value
        assert sensors.swap() == {}


@pytest.mark.parametrize("raw,state", [
    ("Thermal State: Nominal", "nominal"), ("Thermal pressure: Fair", "fair"),
    ("Thermal_Level = 2", "serious"), ("3", "critical"), ("9", None),
    ("Note: No thermal warning level has been recorded\nCPU_Speed_Limit = 100", None),
])
def test_thermal_state(monkeypatch, raw, state):
    assert sensors.parse_thermal_state(raw) == state
    monkeypatch.setattr(sensors, "diagnostic", {"thermal": raw, "state": "1"}.get)
    assert sensors.mac_thermal()["thermal_state"] == (state or "fair")


def test_linux_temperatures_and_swap(monkeypatch):
    def sensor(current, label=""):
        return SimpleNamespace(current=current, label=label)

    fake = SimpleNamespace(sensors_temperatures=lambda: {
        "coretemp": [sensor(42), sensor(55.23, "Package id 0"), sensor(float("nan"))],
        "k10temp": [sensor(-5), sensor(151), sensor(float("inf"))],
        "acpitz": [sensor(38)], "nvme": [sensor(80)], "amdgpu": [sensor(91, "CPU")],
    }, swap_memory=lambda: SimpleNamespace(used=2**30, total=2**32))
    monkeypatch.setitem(sys.modules, "psutil", fake)
    monkeypatch.setattr(sensors, "sys", SimpleNamespace(platform="linux"))
    assert sensors.temperatures() == {"cpu_temp_c": 55.2, "system_temp_c": 38}
    assert sensors.swap()["swap_percent"] == 25
    fake.sensors_temperatures = Mock(side_effect=OSError("private machine name"))
    assert sensors.temperatures() == {}
    monkeypatch.setitem(sys.modules, "psutil", None)
    assert sensors.temperatures() == {}


def test_nvidia_partial_and_multiple_adapters():
    data = gpu.parse_nvidia_smi("N/A, N/A, N/A, N/A\n0, 1024, 8192, 56\n95, 14, 32, 90")
    assert data == {"gpu_pct": 0, "vram_used_mb": 1024, "vram_total_mb": 8192,
                    "gpu_temp_c": 56, "gpu_memory_type": "dedicated"}
    assert gpu.parse_nvidia_smi("101, 2, 1, NaN") == {}
    assert gpu.parse_nvidia_smi("NaN, 0, 0, inf") == {}
    assert gpu.parse_nvidia_smi("25, [Not Supported], [N/A], -30")["gpu_pct"] == 25
    assert gpu.parse_nvidia_smi("25, 1, 2, 39, hostname") == {}


def test_partial_nvidia_prefers_measured_adapter_or_native_load(monkeypatch):
    partial = "N/A, 1024, 8192, 44"
    monkeypatch.setattr(gpu, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(gpu, "diagnostic", Mock(return_value=partial + "\n0, 300, 4096, 34"))
    native = Mock(return_value=73)
    monkeypatch.setattr(gpu, "_windows_gpu", native)
    assert gpu.gpu_details() == {"gpu_pct": 0, "vram_used_mb": 300, "vram_total_mb": 4096,
                                 "gpu_temp_c": 34, "gpu_memory_type": "dedicated"}
    native.assert_not_called()
    gpu.diagnostic.return_value = partial
    assert gpu.gpu_details() == {"gpu_pct": 73}
    native.return_value = 0
    assert gpu.gpu_details() == {"gpu_pct": 0}
    native.return_value = None
    assert gpu.gpu_details() == gpu.parse_nvidia_smi(partial)


def test_amd_sysfs_fallback(monkeypatch, tmp_path):
    device = tmp_path / "card2/device"
    hwmon = device / "hwmon/hwmon7"
    hwmon.mkdir(parents=True)
    (device / "gpu_busy_percent").write_text("71")
    (device / "mem_info_vram_used").write_text(str(2**30))
    (device / "mem_info_vram_total").write_text(str(8 * 2**30))
    (hwmon / "temp1_input").write_text("61500")
    monkeypatch.setattr(gpu, "Path", lambda _: tmp_path)
    monkeypatch.setattr(gpu, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(gpu, "diagnostic", Mock(return_value=""))
    data = gpu.gpu_details()
    assert data["gpu_pct"] == 71 and data["gpu_temp_c"] == 61.5
    assert (data["vram_used_mb"], data["vram_total_mb"]) == (1024, 8192)
    (device / "gpu_busy_percent").write_text("101")
    (hwmon / "temp1_input").write_text("999999")
    assert gpu.gpu_details()["gpu_pct"] is None
    assert gpu.gpu_details()["gpu_temp_c"] is None


@pytest.mark.parametrize("label,expected", [
    ("Verified", "healthy"), ("Failing", "failing"), ("Not Supported", "unknown"),
    ("Warning", "warning"), ("not verified", "unknown"), ("", "unknown"),
])
def test_diskutil(label, expected):
    data = smart.parse_diskutil(f"Device Identifier: disk0\nVolume Name: private\n   SMART Status:   {label}")
    assert data["smart_status"] == expected
    assert "private" not in str(data)
    if expected in ("warning", "failing"):
        assert data["smart_warnings"] == ["disk0 " + expected]


def test_diskutil_multiple_no_raw_identifier():
    data = smart.parse_diskutil("SMART Status: Verified\nDevice Identifier: hidden\nSMART Status: Failing")
    assert data == {"smart_status": "failing", "smart_warnings": ["Unidentified disk failing"]}


def test_diskutil_partition_mapping():
    records = """
    Device Identifier: disk7
    SMART Status: Verified
    Device Identifier: disk7s1
    Part of Whole: disk7
    SMART Status: Failing
    Device Identifier: disk7s2
    S.M.A.R.T. Status: Warning
    Part of Whole: disk7
    Device Identifier: disk7s3
    Part of Whole: disk7
    SMART Status: Failing
    Device Identifier: disk8s1
    SMART Status: Warning
    Part of Whole: disk8
    """
    assert smart.parse_diskutil(records) == {
        "smart_status": "failing", "smart_warnings": ["disk7 failing", "disk8 warning"],
    }
    for mapping in ("", "Part of Whole: private", "Part of Whole: disk9s1"):
        for state in ("warning", "failing"):
            raw = f"Device Identifier: disk7s1\n{mapping}\nSMART Status: {state}"
            data = smart.parse_diskutil(raw)
            assert data == {"smart_status": state, "smart_warnings": [f"Unidentified disk {state}"]}
            readings.validate_health(readings.empty_health() | data)


@pytest.mark.parametrize("value,state", [(True, "healthy"), (False, "failing"), (1, "unknown"), ("false", "unknown")])
def test_smartctl(value, state):
    assert smart.parse_smartctl(json.dumps({"smart_status": {"passed": value}})) == state
    assert smart.parse_smartctl("not json") == smart.parse_smartctl("{}") == "unknown"


def test_linux_block_state_is_not_a_smart_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(smart, "BLOCK", tmp_path)
    monkeypatch.setattr(smart, "os", SimpleNamespace(access=lambda *_: False, R_OK=4))
    read = Mock(return_value='{"smart_status":{"passed":false}}')
    monkeypatch.setattr(smart, "diagnostic", read)
    for name in ("sda", "sda1", "loop0", "private"):
        (tmp_path / name / "device").mkdir(parents=True)
        (tmp_path / name / "device/state").write_text("running" if name == "sda" else "offline")
    assert smart._linux()["smart_status"] == "unknown"
    (tmp_path / "sda/device/state").write_text("blocked")
    assert smart._linux() == {"smart_status": "warning", "smart_warnings": ["sda blocked"]}
    read.assert_not_called()
    smart.os.access = lambda *_: True
    assert smart._linux()["smart_status"] == "failing"
    read.assert_called_once()
    assert read.call_args.kwargs["disk"] == "sda"


def test_windows_predict_failure(monkeypatch):
    monkeypatch.setattr(smart, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(smart, "diagnostic", Mock(return_value="False\r\nTrue\r\n"))
    failure = {"smart_status": "failing", "smart_warnings": ["Unidentified disk failing"]}
    assert smart._probe() == failure
    smart.diagnostic.return_value = "True\nFalse\nTrue"
    assert smart._probe() == failure
    validated = remote_helper.validate(legacy_sample() | readings.empty_health() | failure)
    assert validated["smart_warnings"] == failure["smart_warnings"]
    smart.diagnostic.return_value = "False"
    assert smart._probe()["smart_status"] == "healthy"
    smart.diagnostic.return_value = "Access denied"
    assert smart._probe()["smart_status"] == "unknown"


@pytest.mark.parametrize("name,relative", [
    ("predict", "WindowsPowerShell/v1.0/powershell.exe"),
    ("nvidia", "nvidia-smi.exe"),
])
def test_windows_diagnostics_trust_system_directory_only(monkeypatch, tmp_path, name, relative):
    system = tmp_path / "Windows" / "System32"
    binary = system / relative
    binary.parent.mkdir(parents=True)
    fake_root = tmp_path / "other"
    fake = fake_root / "System32" / relative
    fake.parent.mkdir(parents=True)
    fake.touch()
    monkeypatch.setattr(commands, "os", SimpleNamespace(
        name="nt", path=os.path, environ={"SystemRoot": str(fake_root)}))

    def system_directory(buffer, capacity):
        buffer.value = str(system)
        return len(buffer.value)

    kernel = SimpleNamespace(GetSystemDirectoryW=system_directory)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
    launch = Mock(side_effect=OSError)
    monkeypatch.setattr(subprocess, "Popen", launch)
    assert commands.diagnostic(name) == ""
    launch.assert_not_called()
    binary.symlink_to(fake)
    assert commands.diagnostic(name) == ""
    launch.assert_not_called()
    binary.unlink()
    binary.touch()
    commands.diagnostic(name)
    assert launch.call_count == 1
    args, kwargs = launch.call_args
    assert args[0][0] == str(binary)
    assert kwargs["env"] == {"SystemRoot": str(system.parent), "PATH": str(system)}
    assert kwargs["cwd"] == str(binary.parent)
    assert not kwargs["shell"]
    kernel.GetSystemDirectoryW = lambda buffer, capacity: 0
    assert commands.diagnostic(name) == ""
    assert launch.call_count == 1


def test_diagnostics_allowlist_timeout_and_missing_binary(monkeypatch):
    monkeypatch.setattr(commands, "os", SimpleNamespace(name="posix", path=commands.os.path))
    monkeypatch.setattr(commands.shutil, "which", Mock(return_value=None))
    launch = Mock()
    monkeypatch.setattr(subprocess, "Popen", launch)
    assert commands.diagnostic("disk") == ""
    commands.shutil.which.return_value = "/usr/sbin/smartctl"
    for name, disk in [("unknown", None), ("disk", "sda"), ("smart", "../../file"), ("smart", "-t")]:
        assert commands.diagnostic(name, disk=disk) == ""
    assert commands.diagnostic("disk", timeout=2.1) == ""
    launch.assert_not_called()
    monkeypatch.setenv("NODEHQ_HELPER_TOKEN", "private-fixture")
    child = Mock(stdout=BytesIO(b"partial"), returncode=None)
    child.wait.side_effect = [subprocess.TimeoutExpired("private", 1), -9]
    launch.return_value = child
    assert commands.diagnostic("smart", disk="sda") == ""
    argv = launch.call_args.args[0]
    opts = launch.call_args.kwargs
    assert argv == ["/usr/sbin/smartctl", "-H", "-j", "-n", "standby", "/dev/sda"]
    assert opts["shell"] is False and opts["stdout"] == subprocess.PIPE
    assert "NODEHQ_HELPER_TOKEN" not in opts["env"]
    child.kill.assert_called_once()
    assert child.wait.call_count == 2
    assert all(0 <= call.kwargs["timeout"] <= 0.2 for call in child.wait.call_args_list)
    launch.return_value = Mock(stdout=BytesIO(b'{"smart_status":{"passed":false}}'), returncode=8)
    assert smart.parse_smartctl(commands.diagnostic("smart", disk="sda")) == "failing"
    launch.return_value = Mock(stdout=BytesIO(b"private"), returncode=2)
    assert commands.diagnostic("smart", disk="sda") == ""


def test_diagnostic_byte_limit_stops_and_reaps_writer(monkeypatch):
    monkeypatch.setattr(commands, "os", SimpleNamespace(name="posix", path=commands.os.path))
    monkeypatch.setattr(commands.shutil, "which", Mock(return_value="/usr/bin/sysctl"))
    limit = 512 * 1024
    exact = "é" * (limit // 2)
    child = Mock(stdout=BytesIO(exact.encode()), returncode=0)
    launch = Mock(return_value=child)
    monkeypatch.setattr(subprocess, "Popen", launch)
    assert commands.diagnostic("chip") == exact
    child.kill.assert_not_called()

    class Writer(BytesIO):
        consumed = 0

        def read(self, size=-1):
            if size <= 0 or size > limit + 1 - self.consumed:
                raise ValueError("unbounded read")
            data = super().read(min(size, 4095))
            self.consumed += len(data)
            return data

    stream = Writer(exact.encode() + b"more bytes")
    child = Mock(stdout=stream, returncode=None)
    launch.return_value = child
    assert commands.diagnostic("chip") == ""
    assert stream.consumed == limit + 1 and stream.closed
    child.kill.assert_called_once()
    child.wait.assert_called_once()
    assert 0 < child.wait.call_args.kwargs["timeout"] <= 0.2


@pytest.mark.parametrize("delay_eof", [False, True])
def test_diagnostic_stalled_pipe_uses_same_deadline(monkeypatch, delay_eof):
    monkeypatch.setattr(commands, "os", SimpleNamespace(name="posix", path=commands.os.path))
    monkeypatch.setattr(commands.shutil, "which", Mock(return_value="/usr/bin/sysctl"))
    stopped = threading.Event()
    eof = threading.Event()
    slot = commands._reader_slots["chip"]

    class StalledPipe(BytesIO):
        def read(self, size=-1):
            stopped.wait(2)
            if delay_eof:
                eof.wait(3)
            return b""

    child = Mock(stdout=StalledPipe(), returncode=None)
    child.kill.side_effect = stopped.set
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=child))
    try:
        assert commands.diagnostic("chip", timeout=0.1) == ""
        child.kill.assert_called_once()
        child.wait.assert_called_once()
        assert 0 <= child.wait.call_args.kwargs["timeout"] <= 0.1
        if delay_eof:
            assert slot.locked()
            assert not child.stdout.closed
    finally:
        # A bounded join may return before the reader finishes, even after kill.
        # Finish that reader before another test tries the same diagnostic.
        stopped.set()
        eof.set()
        assert slot.acquire(timeout=2)
        slot.release()
    assert child.stdout.closed


def test_inherited_stdout_blocks_replacement_until_eof(monkeypatch):
    monkeypatch.setattr(commands, "os", SimpleNamespace(name="posix", path=os.path))
    monkeypatch.setattr(commands.shutil, "which", Mock(return_value="/usr/bin/sysctl"))
    read_fd, write_fd = os.pipe()
    descendant = os.dup(write_fd)
    stream = os.fdopen(read_fd, "rb", buffering=0)
    child = Mock(stdout=stream, returncode=None)
    child.kill.side_effect = lambda: os.close(write_fd)
    launch = Mock(return_value=child)
    monkeypatch.setattr(subprocess, "Popen", launch)
    try:
        assert commands.diagnostic("chip", timeout=0.2) == ""
        launch.assert_called_once()
        child.kill.assert_called_once()
        child.wait.assert_called_once()
        for _ in range(5):
            assert commands.diagnostic("chip") == ""
        launch.assert_called_once()
    finally:
        os.close(descendant)
    slot = commands._reader_slots["chip"]
    assert slot.acquire(timeout=2)
    slot.release()
    assert stream.closed
    launch.return_value = Mock(stdout=BytesIO(b"recovered"), returncode=0)
    assert commands.diagnostic("chip") == "recovered"


@pytest.mark.parametrize("elapsed", ["monotonic", "time"])
def test_smart_cache_including_errors(monkeypatch, elapsed):
    clock = SimpleNamespace(monotonic=Mock(return_value=100), time=Mock(return_value=100))
    monkeypatch.setattr(smart, "time", clock)
    monkeypatch.setattr(smart, "_expires", 0)
    monkeypatch.setattr(smart, "_wall_expires", 0)
    monkeypatch.setattr(smart, "_cached", {})
    probe = Mock(side_effect=[smart.parse_diskutil("SMART Status: Failing"), OSError("private")])
    monkeypatch.setattr(smart, "_probe", probe)
    smart.collect_smart()["smart_warnings"].clear()
    getattr(clock, elapsed).return_value = 699
    assert smart.collect_smart()["smart_warnings"] == ["Unidentified disk failing"]
    probe.assert_called_once()
    getattr(clock, elapsed).return_value = 700
    assert smart.collect_smart() == {"smart_status": "unknown", "smart_warnings": []}
    assert smart.collect_smart()["smart_status"] == "unknown"
    assert probe.call_count == 2


def legacy_sample():
    return {"version": 1, "timestamp": 1700000000, "cpu_pct": 12, "ram": {"used": 3, "total": 4},
            "gpu_pct": None, "disk": {"used": 50, "total": 100}, "reasons": {"gpu_pct": "unavailable"}}


@pytest.mark.parametrize("bad", [
    {"gpu_temp_c": float("nan")}, {"cpu_temp_c": 151}, {"system_temp_c": -1},
    {"memory_pressure_free_pct": 101}, {"swap_percent": True}, {"swap_total_gb": "2"},
    {"swap_used_gb": 3, "swap_total_gb": 2}, {"vram_used_mb": 9, "vram_total_mb": 8},
    {"vram_total_mb": float("inf")}, {"gpu_memory_type": "external"},
    {"chip": "Apple M1\nprivate"}, {"thermal_state": "overheated"}, {"memory_pressure_level": []},
    {"smart_status": "ok"}, {"smart_status": "warning", "smart_warnings": ["<img>"]},
    {"smart_status": "healthy", "smart_warnings": ["Disk 1 warning"]},
    {"smart_status": "warning", "smart_warnings": ["Disk 1 warning"] * 9},
    {"smart_status": "failing", "smart_warnings": ["Disk 1 warning"]}, {"serial_number": "private"},
])
def test_remote_rejects_invalid_readings(bad):
    with pytest.raises(ValueError):
        remote_helper.validate(legacy_sample() | readings.empty_health() | bad)


def test_extended_and_original_contracts(monkeypatch):
    providers = metrics.Providers(lambda: 45, lambda: (50, 100), lambda: None, lambda: (0, 100))
    details = Mock(return_value={
        "gpu": lambda: gpu.parse_nvidia_smi("65, 3500, 8192, 55"),
        "smart": lambda: smart.parse_diskutil("Device Identifier: disk0\nSMART Status: Failing"),
        "temps": Mock(side_effect=OSError("private-id")),
        "swap": lambda: {"swap_used_gb": 0.25, "swap_total_gb": 1, "swap_percent": 25},
    })
    monkeypatch.setattr(metrics, "_details", details)
    monkeypatch.setattr(metrics, "_health_workers", {key: metrics._Worker() for key in metrics._health_workers})
    old = metrics.collect(providers, network=False)
    assert old.keys() == legacy_sample().keys()
    assert remote_helper.validate(old)["gpu_pct"] is None
    details.assert_not_called()
    sample = metrics.collect(providers, hardware=True)
    wire = json.dumps(sample, allow_nan=False)
    assert len(wire) < remote_helper.MAX_BYTES and "private-id" not in wire
    assert sample["reasons"] == {}
    live = remote_helper.validate(json.loads(wire))
    assert live["gpu_pct"] == 65 and live["gpu_temp_c"] == 55 and live["cpu_temp_c"] is None
    assert live["smart_warnings"] == ["disk0 failing"]
    monkeypatch.setattr(metrics, "collect", lambda **kw: sample)
    host = telemetry.collect_host_telemetry()
    assert host["gpu_load_pct"] == live["gpu_pct"]
    assert all(host[key] == live[key] for key in readings.FIELDS)
    assert host["unified_mem_pct"] == 50


def test_stalled_sensor_has_one_worker(monkeypatch):
    started, release = threading.Event(), threading.Event()

    def stuck():
        started.set()
        release.wait(3)
        return {"cpu_temp_c": 40}

    sensor = Mock(side_effect=stuck)
    monkeypatch.setattr(metrics, "_health_workers", {key: metrics._Worker() for key in metrics._health_workers})
    monkeypatch.setattr(metrics, "_details", lambda: {"temps": sensor})
    monkeypatch.setattr(metrics, "PROVIDER_TIMEOUT", 0.1)
    providers = metrics.Providers(lambda: 45, lambda: (50, 100), lambda: None, lambda: (0, 100))
    try:
        sample = metrics.collect(providers, hardware=True)
        assert started.is_set() and sample["cpu_temp_c"] is None
        assert sample["cpu_pct"] == 45 and sample["smart_status"] == "unknown"
        metrics.collect(providers, hardware=True)
        sensor.assert_called_once()
    finally:
        release.set()


def test_fleet_does_not_wait_for_host(client, monkeypatch):
    release, started = threading.Event(), threading.Event()

    def blocked():
        started.set()
        release.wait(3)
        return {"source": "live", "smart_status": "healthy"}

    probe = Mock(side_effect=blocked)
    monkeypatch.setattr(telemetry, "collect_host_telemetry", probe)
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {"Peer": {}})
    try:
        pending = client.get("/api/fleet").json()["hardware"]
        assert pending["pending"]
        assert started.wait(1)
        assert client.get("/api/fleet").json()["hardware"]["pending"]
        probe.assert_called_once()
    finally:
        release.set()
    direct = client.get("/api/telemetry/hardware").json()
    fleet = client.get("/api/fleet").json()["hardware"]
    assert fleet["smart_status"] == direct["smart_status"] == "healthy"
    assert 0 < fleet["generation"] == direct["generation"] < 2**53
    assert pending["instance_id"] == fleet["instance_id"] == direct["instance_id"]


@pytest.mark.parametrize("forced", [True, False])
def test_demo_isolated(settings, monkeypatch, forced):
    forbidden = Mock(side_effect=AssertionError("live probe"))
    monkeypatch.setattr(metrics, "collect", forbidden)
    monkeypatch.setattr(telemetry.HostReadings, "snapshot", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    cfg = replace(settings, demo_mode=forced)
    params = {"demo": int(not forced)}
    with TestClient(create_app(cfg), base_url="http://localhost", headers={"X-API-Token": cfg.api_token}) as client:
        if forced:
            assert not cfg.fleet_db_path.exists()
        fleet = client.get("/api/fleet", params=params).json()
        local = client.get("/api/local-ai", params=params).json()
        host = client.get("/api/telemetry/hardware", params=params).json()
        for sample in (fleet["hardware"], local["hardware"], host):
            assert "instance_id" not in sample
            assert sample["source"] == "demo" and sample["chip"] == "Apple M2 Max"
            assert sample["smart_status"] == "healthy" and sample["memory_pressure_level"] == "normal"
            assert sample["swap_percent"] == 12.5 and sample["thermal_state"] == "nominal"
            readings.validate_health(sample)
        peer = next(d["helper"] for d in fleet["devices"] if "helper" in d)
        assert peer["smart_status"] == "warning" and peer["state"] == "simulated"
        assert peer["smart_warnings"] == ["Disk 2 warning"]
        assert client.get("/api/fleet/helpers", params=params).json() == {}
        assert client.get("/api/local-ai/tokens-24h", params=params).json() == local["token_usage_24h"]
        if forced:
            assert not cfg.fleet_db_path.exists()
    forbidden.assert_not_called()


def test_host_endpoint_requires_auth(settings, monkeypatch):
    forbidden = Mock(side_effect=AssertionError("unauthorized probe"))
    monkeypatch.setattr(telemetry.HostReadings, "snapshot", forbidden)
    cfg = replace(settings, api_token=secrets.token_urlsafe(32))
    client = TestClient(create_app(cfg), base_url="http://localhost")
    assert client.get("/api/telemetry/hardware").status_code in (401, 403)
    forbidden.assert_not_called()


@pytest.mark.parametrize("elapsed", ["monotonic", "time"])
def test_cached_host_freshness_runs_down(monkeypatch, elapsed):
    clock = SimpleNamespace(monotonic=Mock(return_value=100), time=Mock(return_value=100))
    monkeypatch.setattr(telemetry, "time", clock)
    readings = telemetry.HostReadings()
    readings._updated = readings._wall_updated = 100
    readings._sample = {"source": "live", "smart_status": "healthy"}
    readings._pending = threading.Event()  # A refresh is still running.
    first = readings.snapshot()
    assert first["fresh_ms"] == 30000
    getattr(clock, elapsed).return_value = 129.5
    assert readings.snapshot()["fresh_ms"] == 500
    assert first["fresh_ms"] == 30000 and "fresh_ms" not in readings._sample
    getattr(clock, elapsed).return_value = 130
    expired = readings.snapshot()
    assert expired["pending"] and expired["smart_status"] == "unknown"


def test_host_generation_survives_clock_correction(monkeypatch):
    clock = SimpleNamespace(monotonic=Mock(return_value=10), time=Mock(return_value=100))
    monkeypatch.setattr(telemetry, "time", clock)
    probe = Mock(side_effect=[{"smart_status": "healthy"}, {"smart_status": "failing"}])
    monkeypatch.setattr(telemetry, "collect_host_telemetry", probe)
    cache = telemetry.HostReadings()
    first = cache.snapshot(wait=True)
    assert cache.snapshot()["generation"] == first["generation"]
    clock.time.return_value -= 80
    clock.monotonic.return_value += 3
    second = cache.snapshot(wait=True)
    assert second["generation"] > first["generation"]
    assert second["smart_status"] == "failing"
    assert second["instance_id"] == first["instance_id"]


def test_host_restart_after_clock_rollback(monkeypatch):
    clock = SimpleNamespace(monotonic=Mock(return_value=10), time=Mock(return_value=100))
    monkeypatch.setattr(telemetry, "time", clock)
    probe = Mock(side_effect=[{"smart_status": "healthy"}, {"smart_status": "failing"}])
    monkeypatch.setattr(telemetry, "collect_host_telemetry", probe)
    before = telemetry.HostReadings().snapshot(wait=True)
    clock.time.return_value -= 80
    after = telemetry.HostReadings().snapshot(wait=True)
    assert before["instance_id"] != after["instance_id"]
    assert after["smart_status"] == "failing"


def test_demo_routes_share_hardware_sample(client, monkeypatch):
    from nodehq.services import fleet, local_ai

    clock = SimpleNamespace(time=Mock())
    for module in (fleet, local_ai, telemetry):
        monkeypatch.setattr(module, "time", clock)
    samples = []
    for tick in (100, 110):
        clock.time.return_value = tick
        devices = client.get("/api/fleet?demo=1").json()
        clock.time.return_value += 0.5
        host = client.get("/api/telemetry/hardware?demo=1").json()
        ai = client.get("/api/local-ai?demo=1").json()
        assert devices["hardware"] == host == ai["hardware"]
        card = next(d for d in devices["devices"] if d.get("is_self"))
        assert card["cpu_pct"] == host["cpu_load_pct"]
        assert card["gpu_pct"] == host["gpu_load_pct"] == ai["history"][-1]["gpu_pct"]
        assert card["ram_used_gb"] == host["unified_mem_used_gb"] == ai["history"][-1]["mem_used_gb"]
        samples.append(host["cpu_load_pct"])
    assert samples[0] != samples[1]


def test_demo_uptime_follows_hardware_sample_clock(monkeypatch):
    from nodehq.services import updates

    tick = (updates._DEMO_START + 10) // 2 * 2
    # Requests can cross a wall-clock second while projecting the same sample.
    monkeypatch.setattr(updates, "time", SimpleNamespace(time=Mock(side_effect=[tick, tick + 1, tick + 2])))
    first = telemetry.demo_hardware(tick)["updates"]
    assert telemetry.demo_hardware(tick + 1.99)["updates"] == first
    assert telemetry.demo_hardware(tick + 2)["updates"]["uptime_seconds"] == first["uptime_seconds"] + 2
