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
