"""Exercise the container entrypoint with synthetic 1.2 files and a temporary volume."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import stat

import pytest

from docker import entrypoint


def test_compose_legacy_import(tmp_path, monkeypatch):
    compose = Path("docker-compose.yml").read_text()
    assert "source: ./devices.local.json" in compose
    assert "target: /app/devices.local.json" in compose
    assert "read_only: true" in compose and "create_host_path: false" in compose

    legacy = tmp_path / "devices.local.json"
    config = tmp_path / "config"
    config.mkdir()
    target = config / legacy.name
    monkeypatch.setattr(entrypoint, "LEGACY_DEVICES", legacy)
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(target))
    monkeypatch.setenv("NODEHQ_DOCKER_FORWARD", "0")
    monkeypatch.setattr(entrypoint.sys, "argv", ["entrypoint", "nodehq"])
    starts = []
    monkeypatch.setattr(entrypoint.os, "execvp", lambda *args: starts.append(target.exists()))

    entrypoint.main()
    assert starts == [False]
    original = b'{"aliases":{"lab":"Lab PC"},"lan_devices":[]}\n'
    legacy.write_bytes(original)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: entrypoint.main(), range(2)))
    assert starts == [False, True, True]
    assert target.read_bytes() == original
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    target.write_bytes(b'{"aliases":{"lab":"Edited"}}')
    entrypoint.main()
    assert target.read_bytes() == b'{"aliases":{"lab":"Edited"}}'
    assert legacy.read_bytes() == original
    assert list(config.iterdir()) == [target]


def test_invalid_legacy_file_blocks_start(tmp_path, monkeypatch):
    legacy = tmp_path / "devices.local.json"
    target = tmp_path / "config" / legacy.name
    target.parent.mkdir()
    monkeypatch.setattr(entrypoint, "LEGACY_DEVICES", legacy)
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(target))
    monkeypatch.setattr(entrypoint.sys, "argv", ["entrypoint", "nodehq"])
    for data in (b"", b"[]", b"{", "{}".encode("utf-16")):
        legacy.write_bytes(data)
        with pytest.raises(SystemExit, match="Cannot import"):
            entrypoint.main()
        assert not list(target.parent.iterdir())


def test_stdin_import_is_atomic(tmp_path, monkeypatch):
    target = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(target))
    monkeypatch.setattr(entrypoint.sys, "argv", ["entrypoint", "import-devices"])

    def run(data):
        monkeypatch.setattr(entrypoint.sys, "stdin", SimpleNamespace(buffer=BytesIO(data)))
        entrypoint.main()

    with pytest.raises(SystemExit, match="Cannot import"):
        run(b'{"aliases":')
    assert not target.exists()
    original = b'{"aliases":{"lab":"Desk"}}'
    run(original)
    with pytest.raises(SystemExit, match="already exists"):
        run(b"{}")
    assert target.read_bytes() == original
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert list(tmp_path.iterdir()) == [target]


def test_forwarder_only_accepts_bridge_gateway(monkeypatch):
    from unittest.mock import Mock

    gateway = "192.0.2.1"
    sibling, host = Mock(), Mock()
    listener, worker = Mock(), Mock()
    listener.accept.side_effect = [(sibling, ("192.0.2.3", 40000)), (host, (gateway, 40001)), StopIteration]
    monkeypatch.setattr(entrypoint.threading, "Thread", worker)
    with pytest.raises(StopIteration):
        entrypoint._forward(listener, gateway)
    sibling.close.assert_called_once_with()
    worker.assert_called_once_with(target=entrypoint._handle, args=(host,), daemon=True)
    worker.return_value.start.assert_called_once_with()


def test_forwarder_requires_bridge_route():
    routes = "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
    routes += "eth0 000200C0 00000000 0001 0 0 0 00FFFFFF 0 0 0\n"
    with pytest.raises(SystemExit, match="gateway"):
        entrypoint._gateway(routes)
    assert entrypoint._gateway(routes + "eth0 00000000 010200C0 0003 0 0 0 00000000 0 0 0\n") == "192.0.2.1"
