from __future__ import annotations


def test_pwa_manifest_icons_and_head_tags(client):
    home = client.get("/")
    assert home.status_code == 200
    assert '<link rel="manifest" href="/static/manifest.webmanifest"' in home.text
    assert '<link rel="apple-touch-icon" sizes="180x180" href="/static/apple-touch-icon.png"' in home.text
    assert '<meta name="apple-mobile-web-app-capable" content="yes"' in home.text
    assert '<meta name="theme-color" content="#0A84FF"' in home.text

    assert '<meta property="og:image" content="https://nodehq.apps.grok.bot/og.jpg"' in home.text

    manifest = client.get("/static/manifest.webmanifest")
    assert manifest.status_code == 200
    data = manifest.json()
    assert data["name"] == "NodeHQ"
    assert data["short_name"] == "NodeHQ"
    assert data["start_url"] == "/"
    assert data["display"] == "standalone"
    assert data["theme_color"] == "#0A84FF"
    assert data["background_color"] == "#EAF3FF"

    for icon_path in ("/static/apple-touch-icon.png", "/static/icon-192.png", "/static/icon-512.png"):
        res = client.get(icon_path)
        assert res.status_code == 200
        assert res.content.startswith(b"\x89PNG\r\n\x1a\n")
