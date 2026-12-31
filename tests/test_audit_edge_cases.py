"""Edge cases from the pre-launch audit: .env parsing, blank numbers, DEMO alias,
Tailscale and tmux discovery, and friendly speedtest model names."""

import json
import os
import subprocess

import httpx
import pytest

from nodehq.config import load_settings, numeric_env
from nodehq.services import tailscale, terminal


def _clear_nodehq_env(monkeypatch):
    # The parser writes directly to the environment. Register absent inputs
    # with monkeypatch too, so teardown removes values introduced by the file.
    for key in ("NODEHQ_PORT", "NODEHQ_DEMO", "LOCAL_LLM_LABEL", "WINDOWS_AGENT_HOSTNAME"):
        monkeypatch.setenv(key, "")
    for key in list(os.environ):
        if key.startswith("NODEHQ_") or key in {
            "DEMO", "PORT", "TERMINAL_MODE", "LLAMA_SERVER_URL", "LOCAL_LLM_URL", "LOCAL_LLM_LABEL",
            "TAILSCALE_ALLOWED_USERS", "WINDOWS_AGENT_HOSTNAME", "SCREEN_VNC_URL", "SCREEN_VNC_LABEL",
            "CLOUD_INPUT_USD_PER_1M", "CLOUD_OUTPUT_USD_PER_1M", "BLENDER_TOTAL_FRAMES",
            "BLENDER_RENDER_DIR", "BLENDER_LOG_PATH",
        }:
            monkeypatch.delenv(key)
    monkeypatch.setenv("NODEHQ_TESTING", "1")
    monkeypatch.setattr("nodehq.config.load_wol_allowlist", dict)


def test_blank_numeric_env_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("NODEHQ_PORT", "   ")
    assert numeric_env("NODEHQ_PORT", 8840, 1, 65535) == 8840
    monkeypatch.setenv("NODEHQ_PORT", "")
    assert numeric_env("NODEHQ_PORT", 8840, 1, 65535) == 8840
    monkeypatch.setenv("NODEHQ_PORT", "9000")
    assert numeric_env("NODEHQ_PORT", 8840, 1, 65535) == 9000
    monkeypatch.setenv("NODEHQ_PORT", "nope")
    with pytest.raises(ValueError, match="NODEHQ_PORT"):
        numeric_env("NODEHQ_PORT", 8840, 1, 65535)


def test_blank_port_in_settings_uses_default(monkeypatch, tmp_path):
    _clear_nodehq_env(monkeypatch)
    monkeypatch.setenv("NODEHQ_PORT", "")
    assert load_settings(tmp_path / "missing.env").port == 8840


def test_demo_alias_allows_no_auth_preview(monkeypatch, tmp_path):
    _clear_nodehq_env(monkeypatch)
    monkeypatch.setenv("DEMO", "1")
    monkeypatch.setenv("NODEHQ_ALLOW_NO_AUTH", "1")
    cfg = load_settings(tmp_path / "missing.env")
    assert cfg.demo_mode and cfg.allow_no_auth


def test_dotenv_export_inline_comment_and_bom(monkeypatch, tmp_path):
    _clear_nodehq_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_bytes(
        b"\xef\xbb\xbfexport NODEHQ_PORT=9123 # chosen port\n"
        b"NODEHQ_DEMO=1 # demo\n"
        b"LOCAL_LLM_LABEL=\"Keep # hash\"\n"
        b"WINDOWS_AGENT_HOSTNAME=Desk#1\n"
    )
    cfg = load_settings(env_file)
    assert cfg.port == 9123
    assert cfg.demo_mode
    assert cfg.local_llm_label == "Keep # hash"
    assert cfg.windows_agent_hostname == "Desk#1"
    assert "export NODEHQ_PORT" not in os.environ


def _mark_executable(monkeypatch, paths):
    monkeypatch.setattr(tailscale.os.path, "isfile", lambda path: path in paths)
    monkeypatch.setattr(tailscale.os, "access", lambda path, mode: path in paths)


def test_tailscale_cli_finds_homebrew_outside_path(monkeypatch):
    monkeypatch.setattr(tailscale.shutil, "which", lambda _: None)
    _mark_executable(monkeypatch, {"/opt/homebrew/bin/tailscale"})
    assert tailscale.tailscale_cli() == "/opt/homebrew/bin/tailscale"


def test_tailscale_cli_prefers_path_then_mac_app(monkeypatch):
    monkeypatch.setattr(tailscale.shutil, "which", lambda _: "/custom/bin/tailscale")
    _mark_executable(monkeypatch, {"/custom/bin/tailscale", tailscale.MAC_APP_CLI, "/usr/local/bin/tailscale"})
    assert tailscale.tailscale_cli() == "/custom/bin/tailscale"
    monkeypatch.setattr(tailscale.shutil, "which", lambda _: None)
    assert tailscale.tailscale_cli() == tailscale.MAC_APP_CLI
    _mark_executable(monkeypatch, {"/usr/bin/tailscale"})
    assert tailscale.tailscale_cli() == "/usr/bin/tailscale"
    _mark_executable(monkeypatch, set())
    assert tailscale.tailscale_cli() == "tailscale"


def test_read_status_falls_back_to_mac_app_when_path_cli_daemon_is_down(monkeypatch):
    monkeypatch.setattr(tailscale.shutil, "which", lambda _: "/opt/homebrew/bin/tailscale")
    _mark_executable(monkeypatch, {"/opt/homebrew/bin/tailscale", tailscale.MAC_APP_CLI})
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd[0])
        assert kwargs["env"]["TAILSCALE_BE_CLI"] == "1"
        if cmd[0] == tailscale.MAC_APP_CLI:
            payload = {"BackendState": "Running", "Self": {"HostName": "mac"}}
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"BackendState": "Stopped"}), stderr="")

    monkeypatch.setattr(tailscale.subprocess, "run", fake_run)
    status = tailscale.read_status()
    assert status and status["BackendState"] == "Running"
    assert calls == ["/opt/homebrew/bin/tailscale", tailscale.MAC_APP_CLI]


def test_tmux_operations_use_resolved_executable(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    executable = tmp_path / "tmux"
    executable.touch(mode=0o700)
    monkeypatch.setattr(terminal, "TMUX_FALLBACKS", (str(executable),))
    calls = []

    def record(argv, **kwargs):
        calls.append(argv)
        output = {"list-sessions": "sample|1|0|$1|42-90-100|%2|100 100", "new-session": "$1|42-90-100", "if-shell": "nodehq-ok\nready"}.get(argv[1], "ready")
        return subprocess.CompletedProcess(argv, 0, stdout=output)

    monkeypatch.setattr(subprocess, "run", record)
    manager = terminal.TerminalManager(mode="tmux", allowlist_configured=True)
    assert manager.list_sessions()[0]["name"] == "sample"
    assert manager.create_session("sample")["mode"] == "tmux"
    pane = terminal.LivePane("$1", "42-90-100", "%2")
    manager.send_key("sample", "Tab", pane.session_id, pane.generation, pane.pane_id)
    assert manager.execute_command("sample", "echo ready", demo=False, pane=pane) == ["ready"]
    assert manager.capture_pane(pane) == ["ready"]
    commands = [args[-1] for args in calls if args[1] == "if-shell"]
    assert commands[0].endswith("send-keys -t '%2' Tab")
    assert commands[1].endswith("-H " + b"echo ready".hex(" "))
    assert commands[2].endswith("-H 0d")
    assert all("capture-pane" in cmd for cmd in commands[3:])
    assert all(args[0] == str(executable) for args in calls)


def test_tmux_bin_falls_back_when_not_on_path(monkeypatch):
    monkeypatch.setattr(terminal.shutil, "which", lambda _: None)
    monkeypatch.setattr(terminal.os.path, "isfile", lambda path: path == "/opt/homebrew/bin/tmux")
    monkeypatch.setattr(terminal.os, "access", lambda path, mode: path == "/opt/homebrew/bin/tmux")
    assert terminal.tmux_bin() == "/opt/homebrew/bin/tmux"
    monkeypatch.setattr(terminal.shutil, "which", lambda _: "/somewhere/tmux")
    assert terminal.tmux_bin() == "/somewhere/tmux"
    monkeypatch.setattr(terminal.shutil, "which", lambda _: None)
    monkeypatch.setattr(terminal.os.path, "isfile", lambda path: False)
    assert terminal.tmux_bin() == "tmux"


def test_llamacpp_speedtest_uses_friendly_model_name(settings, monkeypatch):
    from nodehq.services.v2_hub import NodeHQV2Manager

    digest = "sha256-" + "a" * 64

    def handler(request):
        messages = [
            {"content": "one", "tokens_predicted": 1, "stop": False},
            {"content": "", "tokens_predicted": 2, "stop": True, "model": digest,
             "timings": {"predicted_n": 2, "predicted_per_second": 10.0}},
        ]
        return httpx.Response(200, text="\n".join("data: " + json.dumps(m) for m in messages))

    client_factory = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client_factory(transport=httpx.MockTransport(handler)))
    monkeypatch.setenv("LLAMA_MODEL_ALIAS", "Friendly Model")
    benchmark = NodeHQV2Manager(settings)._live_speedtest_llamacpp()
    assert benchmark["model"] == "Friendly Model"
    assert "sha256-" not in benchmark["model"]


def test_shell_demo_alias_wins_over_dotenv_default_off(monkeypatch, tmp_path):
    _clear_nodehq_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text("NODEHQ_DEMO=0\n")
    monkeypatch.setenv("DEMO", "1")
    monkeypatch.setenv("NODEHQ_ALLOW_NO_AUTH", "1")
    cfg = load_settings(env_file)
    assert cfg.demo_mode and cfg.allow_no_auth
    # An explicit NODEHQ_DEMO=0 in the process environment still wins.
    monkeypatch.setenv("NODEHQ_DEMO", "0")
    with pytest.raises(ValueError, match="NODEHQ_DEMO=1"):
        load_settings(env_file)


def test_dotenv_quoted_values_with_trailing_comments(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _clear_nodehq_env(monkeypatch)
    config = tmp_path / "settings.txt"
    config.write_text(
        '\ufeffexport NODEHQ_PORT="9123" # custom port\n'
        "LOCAL_LLM_LABEL='Lab #2'  # display name\n",
        encoding="utf-8",
    )
    settings = load_settings(config)
    assert settings.port == 9123
    assert settings.local_llm_label == "Lab #2"


@pytest.mark.parametrize("quote", ['"', "'"])
def test_dotenv_comment_ending_in_value_quote(monkeypatch, tmp_path, quote):
    monkeypatch.chdir(tmp_path)
    _clear_nodehq_env(monkeypatch)
    monkeypatch.setenv("FILE_BROWSER_ROOT", str(tmp_path / "shared"))
    config = tmp_path / "settings.txt"
    config.write_text(
        f"LOCAL_LLM_LABEL={quote}Lab #2{quote} # note ends with {quote}\n",
        encoding="utf-8",
    )
    settings = load_settings(config)
    assert settings.local_llm_label == "Lab #2"
    assert settings.file_browser_root == (tmp_path / "shared").resolve()
