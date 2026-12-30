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


def request(server, method="GET", token="", path="/metrics", extensions=None):
    conn = http.client.HTTPConnection(*server, timeout=3)
    try:
        conn.request(method, path, headers={"Authorization": f"Bearer {token}", **(extensions or {})} if token else {})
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


def test_helper_negotiates_extensions(server, token, monkeypatch):
    keys = {"cpu_pct", "gpu_pct", "ram", "disk", "version", "timestamp", "reasons"}
    collect_updates = Mock(return_value={})
    monkeypatch.setattr(metrics, "collect_updates", collect_updates)
    assert json.loads(request(server, token=token)[2]).keys() == keys
    collect_updates.assert_not_called()
    headers = {"X-NodeHQ-" + key: "1" for key in ("Updates", "Hardware", "Network")}
    extended = json.loads(request(server, token=token, extensions=headers)[2])
    assert extended.keys() >= keys | {"updates", "net_rx_bps", "smart_status"}
    collect_updates.assert_called_once()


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
def test_dry_run_safe_bind(host, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_local_status", lambda: {
        "BackendState": "Running", "TUN": True,
        "Self": {"ID": "self", "InNetworkMap": True, "TailscaleIPs": ["100.64.10.3", "fd7a:115c:a1e0::3"]},
    })
    cli.main(["serve", "--dry-run", "--bind", host])
    assert "Would serve" in capsys.readouterr().out


def test_opt_in_warning_and_bad_port(capsys):
    with pytest.raises(SystemExit):
        cli.main(["serve", "--bind", "0.0.0.0", "--allow", "--dry-run"])
    assert "Invalid arguments" in capsys.readouterr().err
    with pytest.raises(SystemExit) as result:
        cli.main(["serve", "--bind", "0.0.0.0", "--allow-public", "--dry-run"])
    assert result.value.code != 0
    assert "Warning" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["serve", "--port", "65536", "--dry-run"])
    assert "Example" in capsys.readouterr().err


@pytest.mark.parametrize("prefix", [[], ["serve"], ["pair"]])
def test_examples_and_errors(prefix, capsys):
    # A random positional value can start with -h and request help.
    token = "synthetic-private-argument"
    with pytest.raises(SystemExit) as result:
        cli.main([*prefix, "--help"])
    assert result.value.code == 0 and "Examples" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main([*prefix, "--unknown", token])
    error = capsys.readouterr().err
    assert "Example" in error and token not in error


def test_unknown_argument_with_help_prefix_is_redacted(capsys):
    value = "-h" + "x" * 41
    with pytest.raises(SystemExit) as result:
        cli.main(["serve", f"--unknown={value}"])
    output = capsys.readouterr()
    assert result.value.code == 2 and "Example" in output.err
    assert value not in output.err + output.out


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


def test_bounds_workers_and_expires_slow_headers(token, monkeypatch):
    import socket

    monkeypatch.setattr(cli.MetricsServer, "max_handlers", 1, raising=False)
    monkeypatch.setattr(cli.MetricsHandler, "timeout", 0.4)
    started = threading.Event()
    handle = cli.MetricsHandler.handle

    def track(self):
        started.set()
        handle(self)

    monkeypatch.setattr(cli.MetricsHandler, "handle", track)
    with cli.MetricsServer("127.0.0.1", 0, token) as listener:
        address = listener.server_address
        worker = threading.Thread(target=listener.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        try:
            with socket.create_connection(address, timeout=2) as slow:
                slow.sendall(b"GET /metrics HTTP/1.1\r\nX-Slow: ")
                assert started.wait(1)
                with socket.create_connection(address, timeout=1) as extra:
                    try:
                        extra.sendall(b"GET /metrics HTTP/1.0\r\n\r\n")
                        assert extra.recv(1) == b""
                    except ConnectionResetError:
                        pass
                # Make steady progress within the inactivity timeout.
                for _ in range(15):
                    time.sleep(0.05)
                    try:
                        slow.sendall(b"x")
                    except (BrokenPipeError, ConnectionResetError):
                        break
                else:
                    pytest.fail("Trickled request headers exceeded the absolute deadline")
            assert request(address)[0] == 401
        finally:
            listener.shutdown()
            worker.join(timeout=2)


@pytest.mark.parametrize("status", [
    None,
    {"BackendState": "Stopped", "TUN": True,
     "Self": {"ID": "self", "InNetworkMap": True, "TailscaleIPs": ["100.64.10.12"]}},
    {"BackendState": "Running", "TUN": True,
     "Self": {"ID": "self", "InNetworkMap": True, "TailscaleIPs": ["100.64.10.11"]},
     "Peer": {"p": {"TailscaleIPs": ["100.64.10.12"]}}},
])
def test_remote_bind_requires_local_ownership(monkeypatch, token, status):
    monkeypatch.setattr(cli, "_local_status", lambda: status, raising=False)
    bind = Mock()
    monkeypatch.setattr(cli.MetricsServer, "server_bind", bind)
    monkeypatch.setattr(cli.MetricsServer, "server_activate", Mock())
    with pytest.raises(ValueError):
        with cli.MetricsServer("100.64.10.12", 0, token):
            pass
    bind.assert_not_called()


def test_local_daemon_can_verify_bind_without_commands(monkeypatch, tmp_path, token):
    import socket
    import socketserver

    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("Unix socket unavailable")

    class Daemon(socketserver.StreamRequestHandler):
        def handle(self):
            assert self.rfile.readline().startswith(b"GET /localapi/v0/status?peers=false ")
            while self.rfile.readline().strip():
                pass
            body = json.dumps({"BackendState": "Running", "TUN": True, "Self": {
                "ID": "self", "InNetworkMap": True,
                "TailscaleIPs": ["fd7a:115c:a1e0::3"]}}).encode()
            self.wfile.write(b"HTTP/1.0 200 OK\r\n\r\n" + body)

    # Keep the Unix socket pathname below the macOS limit.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "DAEMON_SOCKET", "daemon.sock", raising=False)
    bind = Mock()
    monkeypatch.setattr(cli.MetricsServer, "server_bind", bind)
    monkeypatch.setattr(cli.MetricsServer, "server_activate", Mock())
    with socketserver.UnixStreamServer("daemon.sock", Daemon) as daemon:
        daemon.timeout = 1
        worker = threading.Thread(target=daemon.handle_request, daemon=True)
        worker.start()
        with cli.MetricsServer("fd7a:115c:a1e0::3", 0, token):
            pass
        worker.join(timeout=2)
        bind.assert_called_once()
        assert not worker.is_alive()
    assert cli._local_status() is None


def test_windows_multi_group_cpu_unavailable(monkeypatch):
    kernel = Mock()
    kernel.GetActiveProcessorGroupCount.return_value = 2
    monkeypatch.setattr(metrics.sys, "platform", "win32")
    monkeypatch.setattr(metrics.ct, "windll", Mock(kernel32=kernel), raising=False)
    result = metrics.collect(metrics.Providers(ram=lambda: (8, 16), gpu_pct=lambda: 0, disk=lambda: (0, 32)))
    assert result["cpu_pct"] is None
    assert result["reasons"] == {"cpu_pct": "unavailable"}
    kernel.GetSystemTimes.assert_not_called()
    kernel.GetActiveProcessorGroupCount.return_value = 1
    assert metrics._cpu_ticks() == (0, 0)
    kernel.GetSystemTimes.assert_called_once()


def test_linux_docker_permissions_documented():
    readme = Path("README.md").read_text()
    assert "--uid 10001" in Path("Dockerfile").read_text()
    assert "nodehq-config:/app/config" in Path("docker-compose.yml").read_text()
    docker = next(line for line in readme.splitlines() if line.startswith("- **Linux Docker**"))
    assert "nodehq-config" in docker and "test -w /app/config" in docker
    assert "test -r /app/config/devices.local.json" in docker
    assert "/app/devices.local.json" not in readme and "setfacl" not in docker
    assert "chmod 600 devices.local.json" in readme


@pytest.mark.parametrize("fields", [{}, {"TUN": False}, {"TUN": 1}, {"TUN": "true"}])
def test_remote_bind_requires_kernel_tunnel(monkeypatch, token, fields):
    status = {"BackendState": "Running", "Self": {"ID": "self", "InNetworkMap": True,
              "TailscaleIPs": ["100.64.10.12"]}, **fields}
    monkeypatch.setattr(cli, "_local_status", lambda: status)
    bind = Mock()
    monkeypatch.setattr(cli.MetricsServer, "server_bind", bind)
    monkeypatch.setattr(cli.MetricsServer, "server_activate", Mock())
    for override in (False, True):
        with pytest.raises(ValueError):
            with cli.MetricsServer("100.64.10.12", 0, token, allow_public=override):
                pass
    bind.assert_not_called()


def test_windows_protected_pipe_status(monkeypatch, windows_pipe):
    body = json.dumps({"BackendState": "Running", "TUN": True, "Self": {
        "ID": "self", "InNetworkMap": True, "TailscaleIPs": ["100.64.10.12"]}}).encode()
    windows_pipe.response = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body
    monkeypatch.setattr(cli.sys, "platform", "win32")
    cli._check_bind("100.64.10.12")
    assert windows_pipe.CreateFile.call_args.args[0] == r"\\.\pipe\ProtectedPrefix\Administrators\Tailscale\tailscaled"
    windows_pipe.CloseHandle.assert_called_once_with(42)
    sent = windows_pipe.WriteFile.call_args.args[1]
    assert sent.startswith(b"GET /localapi/v0/status?peers=false HTTP/1.1\r\n")
    assert b"Authorization" not in sent
    for response in (b"HTTP/1.0 403 Forbidden\r\n\r\n" + body, b"invalid"):
        windows_pipe.response = response
        with pytest.raises(ValueError):
            cli._check_bind("100.64.10.12")
    windows_pipe.CreateFile.side_effect = PermissionError
    with pytest.raises(ValueError):
        cli._check_bind("100.64.10.12")


def test_socketless_mac_uses_loopback_without_discovering_credentials(monkeypatch, tmp_path):
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(cli, "DAEMON_SOCKET", str(tmp_path / "absent.sock"))
    read = Mock(side_effect=AssertionError)
    monkeypatch.setattr("builtins.open", read)
    with pytest.raises(ValueError):
        cli._check_bind("100.64.10.12")
    cli._check_bind("127.0.0.1")
    read.assert_not_called()
    assert "tailscale serve --bg --tcp=8841 tcp://127.0.0.1:8841" in Path("README.md").read_text()


def test_source_limit_leaves_room_and_releases_on_error(token, monkeypatch):
    import socketserver

    admitted = []
    refused = []
    monkeypatch.setattr(socketserver.ThreadingMixIn, "process_request",
                        lambda self, sock, addr: admitted.append((sock, addr)))
    with cli.MetricsServer("127.0.0.1", 0, token) as listener:
        monkeypatch.setattr(listener, "shutdown_request", refused.append)
        for port in range(listener.max_handlers):
            listener.process_request(object(), ("192.0.2.1", port))
        assert 0 < len(admitted) < listener.max_handlers
        assert len(admitted) + len(refused) == listener.max_handlers
        other = object()
        listener.process_request(other, ("192.0.2.2", 1))
        assert admitted[-1][0] is other
        monkeypatch.setattr(listener, "finish_request", Mock(side_effect=OSError))
        for args in admitted:
            listener.process_request_thread(*args)
        recovered = object()
        listener.process_request(recovered, ("192.0.2.1", 99))
        assert admitted[-1][0] is recovered


def test_loopback_tcp_forward_preserves_helper_auth(server, token, monkeypatch):
    """Model Serve's raw TCP forwarding without starting or changing Tailscale."""
    import socket
    import socketserver

    class Forward(socketserver.StreamRequestHandler):
        def handle(self):
            with socket.create_connection(server, timeout=2) as local:
                while line := self.rfile.readline():
                    local.sendall(line)
                    if line == b"\r\n":
                        break
                while data := local.recv(4096):
                    self.wfile.write(data)

    monkeypatch.setattr(cli, "collect", lambda **kwargs: {})
    with socketserver.TCPServer(("127.0.0.1", 0), Forward) as forward:
        worker = threading.Thread(target=forward.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        try:
            assert request(forward.server_address)[0] == 401
            assert request(forward.server_address, token=token)[0] == 200
        finally:
            forward.shutdown()
            worker.join(timeout=2)


def test_source_rate_limit_and_worker_start_failure(monkeypatch, token):
    import socketserver

    with cli.MetricsServer("127.0.0.1", 0, token) as listener:
        monkeypatch.setattr(listener, "starts_per_second", 2)
        monkeypatch.setattr(listener, "max_per_source", 1)
        monkeypatch.setattr(listener, "shutdown_request", Mock())
        start = Mock(side_effect=OSError)
        monkeypatch.setattr(socketserver.ThreadingMixIn, "process_request", start)
        clock = Mock()
        clock.monotonic.return_value = 0
        monkeypatch.setattr(cli, "time", clock)
        source = ("192.0.2.1", 1)
        for _ in range(2):
            with pytest.raises(OSError):
                listener.process_request(object(), source)
        listener.process_request(object(), source)
        listener.shutdown_request.assert_called_once()
        with pytest.raises(OSError):
            listener.process_request(object(), ("192.0.2.2", 1))
        clock.monotonic.return_value = 2
        with pytest.raises(OSError):
            listener.process_request(object(), source)


def test_stalled_provider_releases_slots_and_reuses_workers(token, monkeypatch):
    release = threading.Event()
    started = threading.Event()
    gpu_threads = []
    cpu_threads = []

    def gpu_read():
        gpu_threads.append(threading.current_thread())
        started.set()
        release.wait(3)
        return 45

    def cpu_read():
        cpu_threads.append(threading.current_thread())
        return 30

    providers = metrics.Providers(cpu_read, lambda: (8, 16), gpu_read, lambda: (1, 2))
    monkeypatch.setattr(cli, "collect", lambda **kw: metrics.collect(providers, **kw))
    monkeypatch.setattr(metrics, "PROVIDER_TIMEOUT", 0.08, raising=False)
    monkeypatch.setattr(cli.MetricsHandler, "timeout", 0.4)
    with cli.MetricsServer("127.0.0.1", 0, token) as listener:
        worker = threading.Thread(target=listener.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        try:
            for _ in range(5):
                status, _, body = request(listener.server_address, token=token)
                data = json.loads(body)
                assert status == 200 and validate(data)["cpu_pct"] == 30
                assert data["gpu_pct"] is None and data["reasons"] == {"gpu_pct": "unavailable"}
            assert started.is_set() and len(gpu_threads) == 1
            assert len(set(cpu_threads)) == 1 and cpu_threads[0] is not gpu_threads[0]
            assert request(listener.server_address)[0] == 401
            release.set()
            for _ in range(3):
                recovered = json.loads(request(listener.server_address, token=token)[2])
                if recovered["gpu_pct"] is not None:
                    break
            assert recovered["gpu_pct"] == 45 and len(set(gpu_threads)) == 1
        finally:
            release.set()
            listener.shutdown()
            worker.join(timeout=2)


@pytest.mark.parametrize("component", ["helper.key", "nodehq"])
def test_windows_token_rejects_reparse_points(monkeypatch, tmp_path, token, component):
    from types import SimpleNamespace

    path = tmp_path / "nodehq" / "helper.key"
    path.parent.mkdir()
    path.write_text(token)
    path.chmod(0o600)
    monkeypatch.delenv("NODEHQ_HELPER_TOKEN", raising=False)
    monkeypatch.setattr(cli, "token_path", lambda: path)
    monkeypatch.setattr(cli.sys, "platform", "win32")
    original = os.lstat

    def reparse(name, *args, **kwargs):
        info = original(name, *args, **kwargs)
        if Path(name).name == component:
            return SimpleNamespace(st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT, st_mode=info.st_mode)
        return info

    monkeypatch.setattr(os, "lstat", reparse)
    for create in (False, True):
        with pytest.raises(ValueError, match="reparse"):
            cli.load_token(create=create)


def test_windows_key_owner_acl_checked_before_use(monkeypatch, tmp_path):
    """Simulate Win32 output parameters and verify creation and refusal paths."""
    import ctypes as ct
    import sys
    from contextlib import ExitStack
    from nodehq.helper import windows_key as key

    kernel, security = Mock(), Mock()
    crt = Mock()
    monkeypatch.setitem(sys.modules, "msvcrt", crt)
    monkeypatch.setattr(ct, "WinDLL", lambda name, **kwargs: kernel if name == "kernel32" else security,
                        raising=False)
    monkeypatch.setattr(os, "O_BINARY", 0, raising=False)
    kernel.CreateFileW.return_value = 100
    crt.open_osfhandle.return_value = 42
    user = "S-1-5-21-1-2-3-1000"
    expected = f"O:{user}D:P(A;;FA;;;{user})"

    def token_info(token, kind, buffer, length, required):
        required._obj.value = 64
        return bool(buffer)

    def sid_string(sid, out):
        out._obj.value = user
        return True

    def make_descriptor(text, revision, out, length):
        assert text == expected
        out._obj.value = 123
        return True

    def read_acl(handle, kind, mask, *args):
        assert handle == 100 and mask == 5
        args[-1]._obj.value = 456
        return 0

    def describe(sd, revision, mask, out, size):
        out._obj.value = expected if sd.value == 123 else actual
        return True

    security.GetTokenInformation.side_effect = token_info
    security.ConvertSidToStringSidW.side_effect = sid_string
    security.ConvertStringSecurityDescriptorToSecurityDescriptorW.side_effect = make_descriptor
    security.GetSecurityInfo.side_effect = read_acl
    security.ConvertSecurityDescriptorToStringSecurityDescriptorW.side_effect = describe
    path = tmp_path / "helper.key"
    actual = expected
    with ExitStack() as stack:
        assert key._private_file(path, True, stack) == 42
        args = kernel.CreateFileW.call_args.args
        assert args[3]._obj.descriptor == 123 and args[4] == 1 and args[5] & 0x00200000
    for actual in (expected + "(A;;FR;;;WD)", expected.replace("D:P", "D:"), "O:SY" + expected[expected.index("D:"):]):
        with pytest.raises(ValueError), ExitStack() as stack:
            key._private_file(path, False, stack)
    assert crt.open_osfhandle.call_count == 1
    assert kernel.CreateFileW.call_args.args[4] == 3


def test_windows_key_rejects_non_regular_file(tmp_path):
    from nodehq.helper.windows_key import open_key

    key = tmp_path / "helper.key"
    key.mkdir()
    with pytest.raises(ValueError, match="regular"):
        open_key(key, False)


@pytest.mark.parametrize("lines", [1, 20])
def test_header_budget_before_auth(server, token, monkeypatch, lines):
    import socket

    collect = Mock(return_value={})
    monkeypatch.setattr(cli, "collect", collect)
    with socket.create_connection(server, timeout=2) as sock:
        sock.sendall(b"GET /metrics HTTP/1.1\r\nAuthorization: Bearer " + token.encode() + b"\r\n"
                     + (b"X-Pad: " + b"a" * (16384 // lines) + b"\r\n") * lines + b"\r\n")
        response = http.client.HTTPResponse(sock)
        response.begin()
        assert response.status == 431 and response.read() == b""
    collect.assert_not_called()
    assert request(server, token=token)[0] == 200


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory permissions")
@pytest.mark.parametrize("mode", [0o770, 0o707])
def test_token_directory_permissions(tmp_path, monkeypatch, mode):
    path = tmp_path / "nodehq" / "helper.key"
    monkeypatch.delenv("NODEHQ_HELPER_TOKEN", raising=False)
    monkeypatch.setattr(cli, "token_path", lambda: path)
    path.parent.mkdir()
    path.parent.chmod(mode)
    with pytest.raises(ValueError):
        cli.load_token(create=True)
    assert not path.exists()
    path.parent.chmod(0o700)
    key = cli.load_token(create=True)
    path.parent.chmod(mode)
    with pytest.raises(ValueError):
        cli.load_token()
    path.parent.chmod(mode | stat.S_ISVTX)
    assert cli.load_token() == key


def test_token_rejects_truncated_prefix(tmp_path, monkeypatch):
    path = tmp_path / "nodehq" / "helper.key"
    monkeypatch.delenv("NODEHQ_HELPER_TOKEN", raising=False)
    monkeypatch.setattr(cli, "token_path", lambda: path)
    cli.load_token(create=True)
    maximum = secrets.token_hex(128).encode()
    path.write_bytes(maximum + b"\r\n")
    assert cli.load_token().encode() == maximum
    path.write_bytes(maximum + b"\n\nextra")
    with pytest.raises(ValueError):
        cli.load_token()


def test_stalled_network_does_not_starve_hardware(monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(metrics, "_network_worker", metrics._Worker())
    monkeypatch.setattr(metrics, "_network", lambda: release.wait(3))
    monkeypatch.setattr(metrics, "_details", lambda: {"gpu": lambda: {"gpu_pct": 42.0}})
    providers = metrics.Providers(lambda: 20, lambda: (1, 2), lambda: None, lambda: (1, 3))
    try:
        result = metrics.collect(providers, hardware=True)
        assert result["gpu_pct"] == 42 and result["cpu_pct"] == 20
        assert result["net_rx_bps"] is None
    finally:
        release.set()
