import json
import os
import stat
import subprocess
from unittest.mock import Mock, patch

import pytest

from nodehq import init_wizard
from nodehq.__main__ import main
from nodehq.config import load_settings
from nodehq.services import tailscale


@pytest.fixture
def online(monkeypatch):
    status = {"BackendState": "Running", "Self": {"HostName": "desk", "UserID": 42},
              "User": {"42": {"LoginName": "operator@example.test"}},
              "Peer": {"peer-id": {"HostName": "build"}}}
    run = Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(status)))
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(tailscale.shutil, "which", lambda _: "/bin/tailscale")
    _real_isfile = tailscale.os.path.isfile
    monkeypatch.setattr(tailscale.os.path, "isfile", lambda path: path == "/bin/tailscale" or _real_isfile(path))
    _real_access = tailscale.os.access
    monkeypatch.setattr(tailscale.os, "access", lambda path, mode: path == "/bin/tailscale" or _real_access(path, mode))
    monkeypatch.setattr(init_wizard, "detect_llm", lambda: "http://127.0.0.1:11435")
    return run


def parsed(directory):
    with patch.dict(os.environ, {}, clear=True):
        return load_settings(directory / ".env")


def test_noninteractive_discovery(tmp_path, online, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    main(["init", "--non-interactive"])
    online.assert_called_once()
    args, kwargs = online.call_args
    assert args == (["/bin/tailscale", "status", "--json"],)
    assert kwargs["capture_output"] is True
    assert kwargs["text"] is True
    assert kwargs["timeout"] == 3
    assert kwargs["check"] is True
    assert isinstance(kwargs["env"], dict)
    settings = parsed(tmp_path)
    assert not settings.demo_mode and not settings.allow_no_auth
    assert settings.tailscale_allowed_users == ("operator@example.test",)
    assert settings.llama_server_url == "http://127.0.0.1:11435"
    assert settings.port == 8840 and settings.file_browser_root == tmp_path / "data/shared"
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600
    devices = json.loads((tmp_path / "devices.local.json").read_text())
    assert devices["aliases"] == {"desk": "desk", "build": "build"}
    output = capsys.readouterr().out
    assert "\nnodehq\n" in output
    assert "tailscale serve --bg --https=8840 http://127.0.0.1:8840" in output


@pytest.mark.parametrize("failure", [FileNotFoundError(), subprocess.TimeoutExpired("tailscale", 3),
                                     '{"BackendState":"Stopped","Self":{}}', "malformed json"])
def test_offline_preview(failure, tmp_path, monkeypatch, capsys):
    def status(*args, **kwargs):
        if isinstance(failure, Exception):
            raise failure
        return subprocess.CompletedProcess([], 0, failure)
    monkeypatch.setattr(subprocess, "run", status)
    main(["init", "--yes", "--dir", str(tmp_path)])
    settings = parsed(tmp_path)
    assert settings.demo_mode and settings.allow_no_auth and settings.host == "127.0.0.1"
    assert not json.loads((tmp_path / "devices.local.json").read_text())["lan_devices"]
    assert "NODEHQ_DEMO=1 NODEHQ_ALLOW_NO_AUTH=1 nodehq" in capsys.readouterr().out


def test_existing_files_require_consent(tmp_path, online, monkeypatch):
    env = tmp_path / ".env"
    devices = tmp_path / "devices.local.json"
    env.write_text("CUSTOM=1")
    devices.write_text('{"custom":true}')
    args = ["init", "--dir", str(tmp_path)]
    with pytest.raises(SystemExit) as rejected:
        main([*args, "--yes"])
    assert rejected.value.code != 0
    monkeypatch.setattr("builtins.input", lambda _: "")
    with pytest.raises(SystemExit):
        main(args)
    assert env.read_text() == "CUSTOM=1" and devices.read_text() == '{"custom":true}'
    answers = iter(["yes", "", "", "", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    main(args)
    assert devices.read_text() == '{"custom":true}' and "NODEHQ_HOST" in env.read_text()
    main([*args, "--force", "--yes"])
    assert "aliases" in json.loads(devices.read_text())
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_interactive_values_round_trip(tmp_path, online, monkeypatch, capsys):
    folder = """Operator's "Shared Files" $HOME"""
    answers = iter(["9012", "a@example.test, b@example.test", "-", folder])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.chdir(tmp_path)
    main(["init"])
    settings = parsed(tmp_path)
    assert settings.file_browser_root == tmp_path / folder
    assert settings.file_browser_root.is_dir()
    assert settings.tailscale_allowed_users == ("a@example.test", "b@example.test")
    assert settings.llama_server_url == ""
    assert "tailscale serve --bg --https=9012 http://127.0.0.1:9012" in capsys.readouterr().out


def test_invalid_input_leaves_directory_clean(tmp_path, online, monkeypatch):
    for values in (["99999"], ["8840", "a\nNODEHQ_TESTING=1", "-", "data/shared"]):
        answers = iter(values)
        monkeypatch.setattr("builtins.input", lambda _: next(answers))
        with pytest.raises(SystemExit):
            main(["init", "--dir", str(tmp_path)])
        assert list(tmp_path.iterdir()) == []


def test_macos_cli_fallback(monkeypatch):
    monkeypatch.setattr(tailscale.shutil, "which", lambda _: None)
    monkeypatch.setattr(tailscale.os, "access", lambda path, mode: path == tailscale.MAC_APP_CLI)
    monkeypatch.setattr(tailscale.os.path, "isfile", lambda path: path == tailscale.MAC_APP_CLI)
    assert tailscale.tailscale_cli() == tailscale.MAC_APP_CLI


def test_ai_probe_requires_model_list(monkeypatch):
    seen = []
    class Connection:
        def __init__(self, host, port, timeout):
            assert host == "127.0.0.1" and timeout < 1
            self.port = port

        def request(self, method, path):
            self.path = path
            seen.append((self.port, path))

        def getresponse(self):
            body = b'{"data":[]}' if (self.port, self.path) == (8080, "/v1/models") else b"Another web app"
            return Mock(status=200, read=lambda _: body)

        def close(self):
            pass

    monkeypatch.setattr(init_wizard.http.client, "HTTPConnection", Connection)
    assert init_wizard.detect_llm() == "http://127.0.0.1:8080"
    assert {port for port, _ in seen} == {8080, 11434, 11435}


def test_invalid_destination_preserves_other_file(tmp_path, online):
    (tmp_path / ".env").mkdir()
    devices = tmp_path / "devices.local.json"
    devices.write_text("{}")
    with pytest.raises(SystemExit):
        main(["init", "--yes", "--force", "--dir", str(tmp_path)])
    assert devices.read_text() == "{}"
