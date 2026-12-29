"""macOS Tailscale app binary must run as the CLI even without TERM/SHLVL."""

import json
import subprocess

from nodehq.services import tailscale


def test_tailscale_env_sets_term_when_terminal_markers_are_missing(monkeypatch):
    monkeypatch.delenv("TERM", raising=False)
    monkeypatch.delenv("SHLVL", raising=False)
    env = tailscale.tailscale_env()
    assert env["TERM"] == "dumb"
    assert env["TAILSCALE_BE_CLI"] == "1"


def test_tailscale_env_keeps_existing_term(monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("SHLVL", raising=False)
    assert tailscale.tailscale_env()["TERM"] == "xterm-256color"


def test_read_status_passes_cli_environment(monkeypatch):
    monkeypatch.delenv("TERM", raising=False)
    monkeypatch.delenv("SHLVL", raising=False)
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["env"] = kwargs.get("env")
        payload = {"BackendState": "Running", "Self": {"HostName": "mac"}}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(tailscale.subprocess, "run", fake_run)
    monkeypatch.setattr(tailscale, "tailscale_cli", lambda: tailscale.MAC_APP_CLI)
    status = tailscale.read_status()
    assert status["BackendState"] == "Running"
    assert seen["env"]["TERM"] == "dumb"
    assert seen["env"]["TAILSCALE_BE_CLI"] == "1"


def test_macos_app_fallback_when_tailscale_not_on_path(monkeypatch):
    monkeypatch.setattr(tailscale.shutil, "which", lambda _: None)
    monkeypatch.setattr(tailscale.os, "access", lambda path, mode: path == tailscale.MAC_APP_CLI)
    monkeypatch.setattr(tailscale.os.path, "isfile", lambda path: path == tailscale.MAC_APP_CLI)
    assert tailscale.tailscale_cli() == tailscale.MAC_APP_CLI


def test_ping_uses_cli_environment(settings, monkeypatch):
    from nodehq.services.v2_hub import NodeHQV2Manager

    monkeypatch.delenv("TERM", raising=False)
    monkeypatch.delenv("SHLVL", raising=False)

    def fake_run(cmd, **kwargs):
        assert cmd[1] == "ping"
        assert kwargs["env"]["TERM"] == "dumb"
        assert kwargs["env"]["TAILSCALE_BE_CLI"] == "1"
        return subprocess.CompletedProcess(cmd, 0, stdout="pong from lab via DERP(test) in 7ms", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert NodeHQV2Manager(settings)._ping_once("lab") == (7.0, "derp")
