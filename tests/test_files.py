from __future__ import annotations

import os
from pathlib import Path
from fastapi.testclient import TestClient
import pytest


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
        "audit.jsonl.1", "prod.env", "config.env", "authorized_keys", "private.ppk", "data.sqlite-wal",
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


def test_hardlinked_package_keeps_dashboard_and_protects_config(settings, tmp_path, monkeypatch):
    from nodehq import main

    static = tmp_path / "static"
    static.mkdir()
    for name in ("index.html", "app.js"):
        source = tmp_path / name
        source.write_bytes((main.STATIC_DIR / name).read_bytes())
        (static / name).hardlink_to(source)
    monkeypatch.setattr(main, "STATIC_DIR", static)
    with TestClient(main.create_app(settings), base_url="http://localhost") as anonymous:
        for url, name in (("/", "index.html"), ("/static/app.js", "app.js")):
            response = anonymous.get(url)
            assert response.status_code == 200 and response.content == (tmp_path / name).read_bytes()
            monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(tmp_path / name))
            assert anonymous.get(url).status_code == 404
            assert anonymous.head("/static/" + name).status_code == 404


def test_windows_component_syntax_denied_before_join(client, tmp_root, monkeypatch):
    from nodehq import winfiles
    from nodehq.security import PathTraversalError, resolve_safe_path

    monkeypatch.setattr(winfiles, "WINDOWS", True)
    for path in ("sub/C:notes.txt", "sub/D:/notes.txt", "sub\\Z:notes.txt", "notes.txt:stream",
                 "notes.txt::$DATA", "sub/.. /notes.txt", "sub/NUL.txt"):
        with pytest.raises(PathTraversalError):
            resolve_safe_path(tmp_root, path)
        assert client.get("/static/" + path).status_code == 404
        assert client.get("/api/files/download", params={"path": path}).status_code == 403


def test_reparse_parent_rejected_on_both_routes(settings, tmp_root, monkeypatch):
    import stat
    from types import SimpleNamespace
    from nodehq import main

    original = os.lstat

    def junction(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if Path(path).name == "sub":
            return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return info

    monkeypatch.setattr(main, "STATIC_DIR", tmp_root)
    with TestClient(main.create_app(settings), base_url="http://localhost") as browser:
        monkeypatch.setattr(os, "lstat", junction)
        assert browser.get("/static/sub/config.json").status_code == 404
        result = browser.get("/api/files/download", params={"path": "sub/config.json"},
                             headers={"X-API-Token": settings.api_token})
        assert result.status_code == 403


def test_opened_windows_handle_must_stay_under_root(settings, tmp_root, tmp_path, monkeypatch):
    from nodehq import main, winfiles

    monkeypatch.setattr(main, "STATIC_DIR", tmp_root)
    outside = tmp_path / "other" / "notes.txt"
    checked = []

    def opened(fd):
        checked.append(os.fstat(fd).st_size)
        return str(outside)

    with TestClient(main.create_app(settings), base_url="http://localhost") as browser:
        monkeypatch.setattr(winfiles, "_final_path", opened)
        assert browser.get("/static/notes.txt").status_code == 404
        result = browser.get("/api/files/download", params={"path": "notes.txt"},
                             headers={"X-API-Token": settings.api_token})
        assert result.status_code == 403
        assert len(checked) == 2


def test_public_multipart_ranges_and_head(client):
    from email.parser import BytesParser
    from email.policy import default

    url = "/static/app.js"
    whole = client.get(url)
    ranges = {"Range": "bytes=0-2, 8-12, -4"}
    response = client.get(url, headers=ranges)
    assert response.status_code == 206
    assert response.headers["content-type"].startswith("multipart/byteranges;")
    assert int(response.headers["content-length"]) == len(response.content)
    message = BytesParser(policy=default).parsebytes(
        b"Content-Type: " + response.headers["content-type"].encode() + b"\r\n\r\n" + response.content)
    parts = list(message.iter_parts())
    assert [part.get_payload(decode=True) for part in parts] == [
        whole.content[:3], whole.content[8:13], whole.content[-4:]]
    assert parts[0]["Content-Range"] == f"bytes 0-2/{len(whole.content)}"
    head = client.head(url, headers=ranges)
    assert head.status_code == 206 and not head.content
    assert head.headers["content-length"] == response.headers["content-length"]
    assert client.get(url, headers={**ranges, "If-Range": '"other"'}).content == whole.content
    assert client.get(url, headers={"Range": "bytes=0-2,1-4"}).content == whole.content[:5]


@pytest.mark.parametrize("ranges", [None, "bytes=3-180000", "bytes=3-180000,190000-"])
def test_public_asset_streams_bounded_reads(client, tmp_path, monkeypatch, ranges):
    from nodehq import main

    data = bytes(range(256)) * 1200
    path = tmp_path / "large.png"
    path.write_bytes(data)
    monkeypatch.setattr(main, "STATIC_DIR", tmp_path)
    opened = []
    reads = []
    original = main.open_asset

    def track(root, name):
        handle = original(root, name)
        opened.append(handle)
        read = handle.read

        def recorded(count=-1):
            reads.append(count)
            return read(count)

        handle.read = recorded
        return handle

    monkeypatch.setattr(main, "open_asset", track)
    headers = {"Range": ranges} if ranges else {}
    head = client.head("/static/large.png", headers=headers)
    assert opened[-1].closed and not reads
    response = client.get("/static/large.png", headers=headers)
    assert response.status_code == (206 if ranges else 200)
    assert int(head.headers["content-length"]) == len(response.content)
    assert len(opened) == 2 and opened[-1].closed
    assert reads and all(0 < count <= 65536 for count in reads)
    if not ranges:
        assert response.content == data
    elif "," in ranges:
        assert data[3:180001] in response.content and data[190000:] in response.content
    else:
        assert response.content == data[3:180001]


@pytest.mark.anyio
async def test_cancelled_asset_closes_verified_descriptor(client, monkeypatch):
    import asyncio
    from fastapi import Request
    from nodehq import main

    handle = main.open_asset(main.STATIC_DIR, "og.jpg")
    monkeypatch.setattr(main, "open_asset", lambda root, name: handle)
    scope = {"type": "http", "method": "GET", "headers": [], "asgi": {"spec_version": "2.4"}}
    asset = next(route.endpoint for route in client.app.routes if route.name == "static")
    response = asset(Request(scope), "og.jpg")
    assert not handle.closed and handle.tell() == 0

    async def cancel(message):
        if message["type"] == "http.response.body":
            assert 0 < len(message["body"]) <= 65536
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await response(scope, None, cancel)
    assert handle.closed


def test_oversized_range_fields_rejected_for_assets_and_downloads(client):
    long = "9" * 5000
    for field in (long + "-", "0-" + long, "-" + long, "bad"):
        headers = {"Range": "bytes=" + field}
        for verb in ("GET", "HEAD"):
            assert client.request(verb, "/static/app.js", headers=headers).status_code in (400, 416)
        assert client.get("/api/files/download", params={"path": "notes.txt"}, headers=headers).status_code == 416


def test_hardlinked_asset_must_match_wheel_record(settings, tmp_path, monkeypatch):
    import base64
    import hashlib
    from importlib import metadata
    from nodehq import main

    static = tmp_path / "nodehq" / "static"
    static.mkdir(parents=True)
    dist = tmp_path / "nodehq.dist-info"
    dist.mkdir()
    source = tmp_path / "source.js"
    source.write_bytes(b"void 0")
    (static / "app.js").hardlink_to(source)
    digest = base64.urlsafe_b64encode(hashlib.sha256(source.read_bytes()).digest()).decode().rstrip("=")
    (dist / "RECORD").write_text(f"nodehq/static/app.js,sha256={digest},6\n")
    monkeypatch.setattr(main, "STATIC_DIR", static)
    monkeypatch.setattr(metadata, "distribution", lambda name: metadata.Distribution.at(dist))
    with TestClient(main.create_app(settings), base_url="http://localhost") as browser:
        assert browser.get("/static/app.js").content == b"void 0"
        source.write_bytes(b"void 1")
        assert browser.get("/static/app.js").status_code == 404


def test_windows_upload_names_rejected_before_join(client, monkeypatch):
    from nodehq import winfiles

    monkeypatch.setattr(winfiles, "WINDOWS", True)
    for name in ("D:outside.txt", "file.txt:stream", "notes.txt::$DATA", "NUL.txt",
                 "COM1", "untitled.", "trailing ", "bad?.txt"):
        legacy = client.post("/api/files/upload/init", json={"filename": name, "total_size": 0})
        transfer = client.post("/api/transfers", json={"name": name, "size": 0})
        assert legacy.status_code in (400, 403) and transfer.status_code in (400, 403), name


def test_upload_publication_stays_inside_share(client, tmp_path, monkeypatch):
    import hashlib
    from nodehq.services import v2_services, transfers

    outside = tmp_path / "outside.txt"
    uid = client.post("/api/files/upload/init", json={"filename": "x.txt", "total_size": 0}).json()["upload_id"]
    tid = client.post("/api/transfers", json={"name": "x.txt", "size": 0}).json()["id"]
    monkeypatch.setattr(v2_services, "_unique_destination", lambda *args: str(outside))
    monkeypatch.setattr(transfers.TransferStore, "_unique_destination", lambda *args: outside)
    digest = hashlib.sha256(b"").hexdigest()
    assert client.post("/api/files/upload/complete", json={"upload_id": uid, "sha256": digest}).status_code == 403
    assert client.post(f"/api/transfers/{tid}/complete", json={"sha256": digest}).status_code == 403
    assert not outside.exists()


@pytest.fixture
def posix_filenames() -> None:
    # Check platform support at setup so the ledger can verify this regression.
    if os.name != "posix":
        pytest.skip("POSIX filenames")


@pytest.mark.usefixtures("posix_filenames")
def test_posix_upload_names_round_trip(client):
    import hashlib

    digest = hashlib.sha256(b"").hexdigest()
    for name in ("my log 12:30.txt", "NUL.txt", "untitled.", "x:report.txt"):
        uid = client.post("/api/files/upload/init", json={"filename": name, "total_size": 0}).json()["upload_id"]
        first = client.post("/api/files/upload/complete", json={"upload_id": uid, "sha256": digest})
        tid = client.post("/api/transfers", json={"name": name, "size": 0}).json()["id"]
        second = client.post(f"/api/transfers/{tid}/complete", json={"sha256": digest})
        names = {item["name"] for item in client.get("/api/files/list").json()["entries"]}
        assert first.json()["path"] == name and second.json()["path"] != name
        for response in (first, second):
            path = response.json()["path"]
            assert path in names
            for verb in ("preview", "download"):
                assert client.get(f"/api/files/{verb}", params={"path": path}).status_code == 200


def test_non_directory_config_parent_is_absent(client, tmp_path, monkeypatch):
    parent = tmp_path / "file"
    parent.touch()
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(parent / "devices.json"))
    for url in ("/", "/static/app.js", "/static/styles.css", "/favicon.ico", "/og.jpg",
                "/api/files/preview?path=notes.txt", "/api/files/download?path=notes.txt"):
        assert client.get(url).status_code == 200, url


def test_ambiguous_config_requires_verified_asset(client, tmp_path, monkeypatch):
    import base64
    import hashlib
    from nodehq import main
    from nodehq.services import files

    config = tmp_path / "devices.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(config))
    original = Path.stat

    def denied(self, *args, **kwargs):
        if self == config:
            raise PermissionError
        return original(self, *args, **kwargs)

    asset = main.STATIC_DIR / "app.js"
    digest = base64.urlsafe_b64encode(hashlib.sha256(asset.read_bytes()).digest()).decode().rstrip("=")
    monkeypatch.setattr(Path, "stat", denied)
    monkeypatch.setattr(files, "_wheel_hashes", lambda root: {asset: digest})
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 404
    assert client.get("/api/files/download?path=notes.txt").status_code == 403
    monkeypatch.setattr(files, "_wheel_hashes", lambda root: {asset: "mismatch"})
    assert client.get("/static/app.js").status_code == 404


def test_transfer_rechecks_manifest_before_windows_publication(client, monkeypatch):
    import hashlib
    import json
    from nodehq import winfiles

    store = client.app.state.transfers
    tid = client.post("/api/transfers", json={"name": "file.txt", "size": 0}).json()["id"]
    path = store.spool / tid / "manifest.json"
    manifest = json.loads(path.read_text())
    path.write_text(json.dumps({**manifest, "name": "NUL.txt"}))
    monkeypatch.setattr(winfiles, "WINDOWS", True)
    digest = hashlib.sha256(b"").hexdigest()
    assert client.post(f"/api/transfers/{tid}/complete", json={"sha256": digest}).status_code == 400


def test_directory_listing_reads_config_identity_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from nodehq.services.files import list_directory

    shared = tmp_path / "shared"
    shared.mkdir()
    for i in range(30):
        (shared / f"note-{i}.txt").write_text("ok")
    config = tmp_path / "devices.local.json"
    config.write_text("{}")
    os.link(config, shared / "alias.txt")
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(config))
    calls = 0
    original = Path.stat

    def counted(self: Path, *args: object, **kwargs: object) -> os.stat_result:
        nonlocal calls
        if self == config:
            calls += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", counted)
    listing = list_directory(shared)
    names = [entry["name"] for entry in listing["entries"]]
    assert "alias.txt" not in names
    assert "note-0.txt" in names
    assert calls <= 4


def test_directory_listing_resolves_config_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from nodehq.services.files import list_directory

    shared = tmp_path / "shared"
    shared.mkdir()
    for i in range(30):
        (shared / f"note-{i}.txt").write_text("ok")
    target = shared / "inventory.json"
    target.write_text("{}")
    config = tmp_path / "pairings.json"
    config.symlink_to(target)
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(config))
    calls = []
    original = Path.resolve

    def counted(self: Path, *args: object, **kwargs: object) -> Path:
        if self == config:
            calls.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counted)
    names = {entry["name"] for entry in list_directory(shared)["entries"]}
    assert "inventory.json" not in names
    assert len(names) == 30
    assert len(calls) <= 2


def test_directory_listing_retries_when_config_symlink_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nodehq import security
    from nodehq.services.files import list_directory

    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "note.txt").write_text("ok")
    config = tmp_path / "pairings.json"
    config.symlink_to(shared / "first.json")
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(config))
    original = security.config_identity_changed
    observations = []

    def change_before_check() -> bool:
        if not observations:
            config.unlink()
            config.symlink_to(shared / "second.json")
        result = original()
        observations.append(result)
        return result

    monkeypatch.setattr("nodehq.services.files.config_identity_changed", change_before_check)
    names = {entry["name"] for entry in list_directory(shared)["entries"]}
    assert observations == [True, False]
    assert names == {"note.txt"}
