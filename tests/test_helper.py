"""Standalone CLI and wire contract. Never start a real adapter in the tests."""

from __future__ import annotations

import ast
import http.client
import json
import os
import secrets
import stat
import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from nodehq.helper import __main__ as cli, gpu, metrics
from nodehq.services.remote_helper import validate


@pytest.fixture
def token() -> str:
    return secrets.token_urlsafe(32)


@pytest.fixture
def server(token):
    with cli.MetricsServer("127.0.0.1", 0, token) as listener:
        thread = threading.Thread(target=listener.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield listener.server_address
        finally:
            listener.shutdown()
            thread.join(timeout=2)


def request(server, method="GET", token="", path="/metrics"):
    conn = http.client.HTTPConnection(*server, timeout=3)
    try:
        conn.request(method, path, headers={"Authorization": f"Bearer {token}"} if token else {})
        response = conn.getresponse()
        return response.status, response.headers, response.read()
    finally:
        conn.close()


def test_auth_path_and_no_logging(server, token, monkeypatch, capsys):
    collect = Mock(return_value={})
    monkeypatch.setattr(cli, "collect", collect)
    assert request(server)[0] == 401
    assert request(server, token=secrets.token_urlsafe(32))[0] == 401
    assert request(server, path="/metrics?token=" + token)[0] == 404
    assert request(server, token=token, path="/")[0] == 404
    collect.assert_not_called()
    assert request(server, token=token)[0] == 200
    collect.assert_called_once()
    assert not any(capsys.readouterr())


@pytest.mark.parametrize("method", ["POST", "PUT", "HEAD", "DELETE", "PATCH", "OPTIONS", "TRACE", "CONNECT"])
def test_get_only(server, token, method):
    status, headers, body = request(server, method, token)
    assert status == 405 and headers["Allow"] == "GET" and not body


def test_no_process_or_shell_even_on_real_read(server, token, monkeypatch):
    forbidden = Mock(side_effect=AssertionError)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    monkeypatch.setattr(os, "popen", forbidden)
    status, headers, body = request(server, token=token)
    forbidden.assert_not_called()
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert headers.get_content_type() == "application/json" and len(body) < 4096
    assert token.encode() not in body
    result = validate(json.loads(body))
    assert abs(result["timestamp"] - time.time()) < 3
    assert result["disk"] is not None
    for path in Path(cli.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                assert all(part.name != "subprocess" for part in node.names)
            if isinstance(node, ast.ImportFrom):
                assert node.module != "subprocess"
            if isinstance(node, ast.Attribute):
                assert not node.attr.startswith(("popen", "system", "spawn", "exec", "fork"))


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.0.2.1", "2001:db8::1", "example.tailnet.ts.net"])
def test_refuse_non_tailnet(host, token, capsys):
    with pytest.raises(ValueError):
        cli.MetricsServer(host, 0, token)
    with pytest.raises(SystemExit) as error:
        cli.main(["serve", "--dry-run", "--bind", host])
    assert error.value.code and "Example" in capsys.readouterr().err


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "100.64.10.3", "fd7a:115c:a1e0::3"])
def test_dry_run_safe_bind(host, capsys):
    cli.main(["serve", "--dry-run", "--bind", host])
    assert "Would serve" in capsys.readouterr().out


def test_opt_in_warning_and_bad_port(capsys):
    with pytest.raises(SystemExit):
        cli.main(["serve", "--bind", "0.0.0.0", "--allow", "--dry-run"])
    assert "Invalid arguments" in capsys.readouterr().err
    cli.main(["serve", "--bind", "0.0.0.0", "--allow-public", "--dry-run"])
    assert "Warning" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["serve", "--port", "65536", "--dry-run"])
    assert "Example" in capsys.readouterr().err


@pytest.mark.parametrize("prefix", [[], ["serve"], ["pair"]])
def test_examples_and_errors(prefix, capsys, token):
    with pytest.raises(SystemExit) as result:
        cli.main([*prefix, "--help"])
    assert result.value.code == 0 and "Examples" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main([*prefix, "--unknown", token])
    error = capsys.readouterr().err
    assert "Example" in error and token not in error


def test_pair_private_idempotent_and_env_override(tmp_path, capsys, monkeypatch, token):
    monkeypatch.delenv("NODEHQ_HELPER_TOKEN", raising=False)
    path = tmp_path / "nodehq" / "helper.key"
    monkeypatch.setattr(cli, "token_path", lambda: path)
    cli.main(["pair", "--dry-run"])
    assert not path.exists()
    capsys.readouterr()
    cli.main(["pair"])
    first = capsys.readouterr().out.strip()
    assert len(first) >= 32
    cli.main(["pair"])
    assert capsys.readouterr().out.strip() == first == cli.load_token()
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        path.chmod(0o644)
        with pytest.raises(ValueError):
            cli.load_token()
    monkeypatch.setenv("NODEHQ_HELPER_TOKEN", token)
    assert cli.load_token() == token
    cli.main(["serve", "--dry-run"])
    assert token not in capsys.readouterr().out


def test_unavailable_is_per_metric():
    providers = metrics.Providers(lambda: 0, lambda: (8, 16), lambda: None, lambda: (0, 32))
    result = metrics.collect(providers)
    assert result["reasons"] == {"gpu_pct": "unavailable"}
    assert validate(result)["gpu_pct"] is None
    assert result["cpu_pct"] == 0 and result["disk"]["used"] == 0
    broken = metrics.Providers(lambda: float("nan"), lambda: (30, 1), lambda: 101, Mock(side_effect=OSError))
    sample = metrics.collect(broken)
    assert len(sample["reasons"]) == 4
    validate(sample)


def test_linux_proc_and_gpu(monkeypatch, tmp_path):
    (tmp_path / "meminfo").write_text("MemTotal: 8000 kB\nMemAvailable: 3000 kB\n")
    (tmp_path / "stat").write_text("cpu 50 10 5 30 5 0 0 0 40 2\n")
    gpu_path = tmp_path / "card0/device/gpu_busy_percent"
    gpu_path.parent.mkdir(parents=True)
    gpu_path.write_text("48\n")
    monkeypatch.setattr(metrics.sys, "platform", "linux")
    monkeypatch.setattr(metrics, "Path", lambda path: tmp_path / Path(path).name if path.startswith("/proc") else tmp_path)
    monkeypatch.setattr(gpu, "Path", lambda path: tmp_path)
    assert metrics._cpu_ticks() == (100, 35)
    assert metrics._memory() == (5000 * 1024, 8000 * 1024)
    assert gpu.gpu_percent() == 48
    gpu_path.write_text("unavailable")
    assert gpu.gpu_percent() is None
