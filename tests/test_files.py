from __future__ import annotations

import os
from pathlib import Path
from fastapi.testclient import TestClient


def test_file_list_preview_download_and_dotfile_secret_denylist(client: TestClient) -> None:
    r_list = client.get("/api/files/list")
    assert r_list.status_code == 200
    names = [e["name"] for e in r_list.json()["entries"]]
    assert "notes.txt" in names
    assert "sub" in names
    assert ".env" not in names
    assert "private.pem" not in names
    assert "fleet.db" not in names

    assert client.get("/api/files/preview", params={"path": ".env"}).status_code == 403
    assert client.get("/api/files/download", params={"path": "private.pem"}).status_code == 403
    assert client.get("/api/files/preview", params={"path": "fleet.db"}).status_code == 403

    r_prev = client.get("/api/files/preview", params={"path": "notes.txt"})
    assert r_prev.status_code == 200
    assert "hello nodehq" in r_prev.json()["content"]

    r_dl = client.get("/api/files/download", params={"path": "sub/config.json"})
    assert r_dl.status_code == 200
    assert '{"ok": true}' in r_dl.text


def test_file_browser_blocks_traversal_and_symlink_escape(client: TestClient, tmp_root: Path, tmp_path_factory) -> None:
    assert client.get("/api/files/list", params={"path": ".."}).status_code == 403
    assert client.get("/api/files/preview", params={"path": "../../etc/passwd"}).status_code == 403
    assert client.get("/api/files/preview", params={"path": "/etc/passwd"}).status_code == 403
    assert client.get("/api/files/preview", params={"path": "notes.txt\x00.png"}).status_code == 403

    outside_dir = tmp_path_factory.mktemp("outside")
    secret_file = outside_dir / "secret.txt"
    secret_file.write_text("TOP_SECRET_DATA", encoding="utf-8")
    escape_link = tmp_root / "escape.txt"
    os.symlink(secret_file, escape_link)

    assert client.get("/api/files/preview", params={"path": "escape.txt"}).status_code == 403
    assert client.get("/api/files/download", params={"path": "escape.txt"}).status_code == 403
    listing = client.get("/api/files/list").json()["entries"]
    assert all(e["name"] != "escape.txt" for e in listing)


def test_file_browser_rejects_hardlinks(client: TestClient, tmp_root: Path, tmp_path: Path) -> None:
    source = tmp_path / "outside-share.txt"
    source.write_text("fixture")
    os.link(source, tmp_root / "link.txt")
    names = {e["name"] for e in client.get("/api/files/list").json()["entries"]}
    assert "link.txt" not in names
    for action in ("preview", "download"):
        assert client.get(f"/api/files/{action}", params={"path": "link.txt"}).status_code == 403


def test_sensitive_files_hidden_and_rejected_on_read_and_upload(client: TestClient, tmp_root: Path) -> None:
    restricted = {
        "prod.env", "config.env", "authorized_keys", "private.ppk", "data.sqlite-wal",
        "data.sqlite3-shm", "data.db-journal", "data.sqlite-journal", "data.sqlite3-journal",
        "vault.kdbx", "connection.ovpn", "private.gpg", "infra.tfstate", "infra.tfstate.backup",
        "kubeconfig", "wallet.dat", "credentials", "public.ASC", "private.age",
        "service-account.json", "service-account-prod.json",
    }
    for name in restricted:
        (tmp_root / name).touch()
    listing = {entry["name"] for entry in client.get("/api/files/list").json()["entries"]}
    assert listing.isdisjoint(restricted)
    for name in restricted:
        assert client.get("/api/files/preview", params={"path": name}).status_code == 403, name
        assert client.get("/api/files/download", params={"path": name}).status_code == 403, name
        assert client.post("/api/files/upload/init", json={"filename": name, "total_size": 0}).status_code == 403, name


def test_hidden_config_symlink_target(client, tmp_root, tmp_path, monkeypatch):
    target = tmp_root / "inventory.json"
    target.write_text("{}")
    config = tmp_path / "pairings.json"
    config.symlink_to(target)
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(config))
    names = {entry["name"] for entry in client.get("/api/files/list").json()["entries"]}
    assert target.name not in names
    for action in ("preview", "download"):
        assert client.get(f"/api/files/{action}", params={"path": target.name}).status_code == 403


def test_config_alias_checked_after_open(client, tmp_root, tmp_path, monkeypatch):
    # Different path strings can name the same file (e.g. Windows short names).
    # Simulate that identity at open time, after the path checks have run.
    config = tmp_path / "pairings.json"
    config.write_text("{}")
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(config))
    alias = tmp_root / "PAIRIN~1.JSO"
    alias.touch()
    real_open = os.open

    def open_alias(path, flags, *args, **kwargs):
        if Path(path).name == alias.name:
            return real_open(config, flags)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_alias)
    for action in ("preview", "download"):
        assert client.get(f"/api/files/{action}", params={"path": alias.name}).status_code == 403


def test_custom_config_basename_does_not_reserve_share(client, tmp_path, tmp_root, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text("{}")
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(config))
    assert client.get("/api/files/preview", params={"path": "sub/config.json"}).status_code == 200
    assert client.get("/api/files/download", params={"path": "sub/config.json"}).status_code == 200
    for name, allowed in (("config.json", True), ("devices.local.json", False)):
        legacy = client.post("/api/files/upload/init", json={"filename": name, "total_size": 0})
        transfer = client.post("/api/transfers", json={"name": name, "size": 0})
        assert (legacy.status_code, transfer.status_code) == ((200, 201) if allowed else (403, 400))

    # A symlink in the config path may identify a destination that doesn't exist yet.
    alias = tmp_path / "inventory.json"
    alias.symlink_to(tmp_root / "config.json")
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(alias))
    assert client.post("/api/files/upload/init", json={"filename": "config.json", "total_size": 0}).status_code == 403
    assert client.post("/api/transfers", json={"name": "config.json", "size": 0}).status_code == 403


def test_upload_collision_rechecks_config_before_publish(client, tmp_root, monkeypatch):
    import hashlib

    (tmp_root / "example.txt").touch()
    uid = client.post("/api/files/upload/init", json={"filename": "example.txt", "total_size": 0}).json()["upload_id"]
    tid = client.post("/api/transfers", json={"name": "example.txt", "size": 0}).json()["id"]
    destination = tmp_root / "example (2).txt"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(destination))
    digest = hashlib.sha256(b"").hexdigest()
    assert client.post("/api/files/upload/complete", json={"upload_id": uid, "sha256": digest}).status_code == 403
    assert client.post(f"/api/transfers/{tid}/complete", json={"sha256": digest}).status_code == 403
    assert not destination.exists()


def test_public_assets_never_serve_device_config(settings, tmp_path, monkeypatch):
    from nodehq import main

    static = tmp_path / "static"
    static.mkdir()
    private = static / "config.json"
    private.write_bytes(b"private fixture")
    (static / "safe.js").write_bytes(b"void 0")
    (static / "devices.local.json").write_bytes(b"private fixture")
    (static / "icon-192.png").symlink_to(private)
    (static / "og.jpg").hardlink_to(private)
    (static / "index.html").hardlink_to(private)
    monkeypatch.setattr(main, "STATIC_DIR", static)
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(private))
    with TestClient(main.create_app(settings), base_url="http://localhost") as anonymous:
        assert anonymous.get("/static/safe.js").content == b"void 0"
        for path in ("/static/config.json", "/static/devices.local.json", "/static/og.jpg",
                     "/static/icon-192.png", "/static/index.html", "/", "/favicon.ico", "/og.jpg"):
            for method in ("GET", "HEAD"):
                result = anonymous.request(method, path, headers={"Range": "bytes=0-6"})
                assert result.status_code in (403, 404, 405) and b"private" not in result.content, path


def test_static_single_link_alias_checked_after_open(settings, tmp_path, monkeypatch):
    from nodehq import main

    static = tmp_path / "static"
    static.mkdir()
    config = tmp_path / "custom.json"
    config.write_bytes(b"private fixture")
    (static / "alias.js").touch()
    monkeypatch.setattr(main, "STATIC_DIR", static)
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(config))
    original = os.open

    def open_alias(path, flags, *args, **kwargs):
        if Path(path).name == "alias.js":
            return original(config, flags)
        return original(path, flags, *args, **kwargs)

    with TestClient(main.create_app(settings), base_url="http://localhost") as anonymous:
        monkeypatch.setattr(os, "open", open_alias)
        assert anonymous.get("/static/alias.js").status_code in (403, 404)


def test_public_asset_checks_current_config_and_preserves_caching(settings, tmp_path, monkeypatch):
    from nodehq import main

    static = tmp_path / "static"
    static.mkdir()
    sample = static / "sample.js"
    sample.write_bytes(b"void 0")
    monkeypatch.setattr(main, "STATIC_DIR", static)
    with TestClient(main.create_app(settings), base_url="http://localhost") as anonymous:
        url = "/static/sample.js"
        response = anonymous.get(url)
        assert response.content == b"void 0"
        conditional = {"If-None-Match": response.headers["etag"]}
        assert anonymous.get(url, headers=conditional).status_code == 304
        assert anonymous.head(url).headers["content-length"] == "6"
        assert anonymous.get(url, headers={"Range": "bytes=0-3"}).content == b"void"
        for config in (sample, tmp_path / "inventory.json"):
            if config != sample:
                config.symlink_to(sample)
            monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(config))
            assert anonymous.get(url).status_code == 404
            assert anonymous.head(url).status_code == 404
            assert anonymous.get(url, headers=conditional).status_code == 404
