"""A fresh live install opened on loopback shows setup instructions, not access denied."""

from pathlib import Path

from fastapi.testclient import TestClient

from nodehq.main import create_app


def test_direct_loopback_live_root_is_setup_guide(settings):
    from dataclasses import replace

    cfg = replace(
        settings,
        demo_mode=False,
        allow_no_auth=False,
        hosted_demo=False,
        tailscale_allowed_users=("owner@example.com",),
        port=8849,
    )
    client = TestClient(create_app(cfg), client=("127.0.0.1", 50000), base_url="http://127.0.0.1:8849")
    page = client.get("/")
    assert page.status_code == 200
    assert "Access denied" not in page.text
    assert "NodeHQ is running" in page.text
    assert "tailscale serve --bg --https=8849 http://127.0.0.1:8849" in page.text
    assert "127.0.0.1:8849" in page.text
    denied = client.get("/api/meta")
    assert denied.status_code == 401
    assert denied.json()["detail"] == "Missing Tailscale identity or API token"


def test_serve_root_still_serves_dashboard(settings):
    from dataclasses import replace

    cfg = replace(
        settings,
        demo_mode=False,
        allow_no_auth=False,
        hosted_demo=False,
        tailscale_allowed_users=("owner@example.com",),
    )
    client = TestClient(create_app(cfg), client=("127.0.0.1", 50000), base_url="http://127.0.0.1")
    page = client.get("/", headers={
        "Host": "node.example.ts.net:8840",
        "X-Forwarded-Proto": "https",
        "Tailscale-User-Login": "owner@example.com",
    })
    assert page.status_code == 200
    assert "NodeHQ · Connections" in page.text
    assert "NodeHQ is running" not in page.text


def test_readme_quickstart_explains_loopback_setup():
    readme = Path(__file__).resolve().parents[1].joinpath("README.md").read_text()
    assert "shows setup instructions instead of the dashboard" in readme
    assert "https://<machine>.<tailnet>.ts.net:8840/" in readme
