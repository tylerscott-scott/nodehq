from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from nodehq.config import Settings, load_settings
from nodehq.main import create_app
from nodehq.services.local_ai import LocalAITelemetryService


def test_local_llm_unset_means_not_configured(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.delenv("LOCAL_LLM_URL", raising=False)
    monkeypatch.delenv("LLAMA_SERVER_URL", raising=False)
    monkeypatch.delenv("LOCAL_LLM_LABEL", raising=False)
    cfg = load_settings(dotenv_path=tmp_path / ".env.missing")
    assert cfg.local_llm_configured is False
    assert cfg.llama_server_url == ""
    assert cfg.local_llm_label == "Local AI"


def test_local_llm_url_and_label_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("LOCAL_LLM_URL", "http://127.0.0.1:11434/")
    monkeypatch.setenv("LOCAL_LLM_LABEL", "Workshop AI")
    cfg = load_settings(dotenv_path=tmp_path / ".env.missing")
    assert cfg.local_llm_configured is True
    assert cfg.llama_server_url == "http://127.0.0.1:11434"
    assert cfg.local_llm_label == "Workshop AI"


def test_meta_reports_local_ai_configuration(settings: Settings) -> None:
    client = TestClient(create_app(replace(settings, llama_server_url="", local_llm_configured=False)),
                        base_url="http://localhost", headers={"X-API-Token": settings.api_token})
    health = client.get("/api/meta").json()
    assert health["local_ai_configured"] is False
    assert health["local_llm_label"] == "Local AI"
    live = client.get("/api/local-ai?demo=0").json()
    assert live["configured"] is False
    assert live["status"] == "not_configured"
    # Demo mode still shows the simulated Local AI dashboard
    demo = client.get("/api/local-ai?demo=1").json()
    assert demo["mode"] == "demo"
    assert demo["configured"] is True
    assert client.get("/api/meta?demo=1").json()["local_ai_configured"] is True


def test_speedtest_without_endpoint_is_honest_error(settings: Settings) -> None:
    client = TestClient(create_app(replace(settings, llama_server_url="", local_llm_configured=False)),
                        base_url="http://localhost", headers={"X-API-Token": settings.api_token})
    r = client.post("/api/local-ai/speedtest?demo=0")
    assert r.status_code == 503
    assert "LOCAL_LLM_URL" in r.json()["detail"]


@pytest.mark.anyio
@pytest.mark.parametrize("loaded", [False, True])
async def test_ollama_endpoint_is_detected(loaded) -> None:
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(404)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "demo-model:latest", "details": {"quantization_level": "Q4_K_M"}}]})
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "demo-model:latest", "context_length": 8192}] if loaded else []})
        return httpx.Response(404)

    svc = LocalAITelemetryService("http://127.0.0.1:11434")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        snap = await svc.get_snapshot(demo=False, client=http)
    assert snap["reachable"] is True
    assert snap["backend"] == "ollama"
    assert snap["model"]["name"] == ("demo-model:latest" if loaded else "No model loaded")
    assert snap["performance"]["gen_tps"] is None
    assert snap["model"]["accelerator"] == "Ollama"


@pytest.mark.parametrize("screen_flag", ["NODEHQ_ENABLE_SCREEN_CONTROL", "ENABLE_SCREEN_CONTROL"])
def test_dotenv_preserves_labels_and_json(monkeypatch, tmp_path, screen_flag):
    import os
    from unittest.mock import patch

    env_file = tmp_path / ".env"
    env_file.write_text(
        'LOCAL_LLM_LABEL=Local AI\n'
        'NODEHQ_ALIASES={"host": "Studio Host"}\n'
        'WOL_ALLOWLIST_JSON={"desktop": "02:00:00:00:00:12"}\n'
        f'{screen_flag}=1\n'
        'NODEHQ_PORT=9000\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    with patch.dict(os.environ, {"NODEHQ_PORT": "8841"}, clear=True):
        cfg = load_settings(env_file)
        assert cfg.local_llm_label == "Local AI"
        assert os.environ["NODEHQ_ALIASES"] == '{"host": "Studio Host"}'
        assert cfg.wol_allowlist == (("desktop", "02:00:00:00:00:12"),)
        assert cfg.screen_control_enabled == (screen_flag == "NODEHQ_ENABLE_SCREEN_CONTROL")
        assert cfg.fleet_db_path == tmp_path / "data" / "nodehq.db"
        assert cfg.port == 8841

def test_unconfigured_endpoint_skips_host_probes(monkeypatch):
    def unexpected():
        pytest.fail("An unconfigured endpoint must not collect host telemetry")
    monkeypatch.setattr("nodehq.services.local_ai.collect_host_telemetry", unexpected)
    assert LocalAITelemetryService("").not_configured_snapshot()["hardware"] == {}
