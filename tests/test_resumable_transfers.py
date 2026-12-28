from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nodehq.services.transfers import SPOOL_DIR_NAME, TransferStore

TOKEN = {"X-API-Token": "test-automation-token"}
ORIGIN = {"Origin": "http://localhost"}
HEAD = {**TOKEN, **ORIGIN}
FAKE = "abcdefghijk"


@pytest.fixture()
def small_chunks(monkeypatch):
    monkeypatch.setenv("NODEHQ_TRANSFER_CHUNK_BYTES", "4")
    monkeypatch.setenv("NODEHQ_TRANSFER_MAX_BYTES", "64")


@pytest.fixture()
def client(settings, small_chunks):
    with TestClient(create(settings), base_url="http://localhost", headers=HEAD) as c:
        yield c


def create(settings):
    from nodehq.main import create_app
    return create_app(settings)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def init(client, name="a.bin", size=9, **extra):
    return client.post("/api/transfers", json={"name": name, "size": size, **extra})


def put(client, tid, index, data, digest=True):
    params = {"sha256": sha(data)} if digest else {}
    return client.put(f"/api/transfers/{tid}/chunks/{index}", content=data, params=params)


def spool(settings) -> Path:
    return Path(settings.file_browser_root) / SPOOL_DIR_NAME


def upload_all(client, tid, data, chunk=4, order=None):
    count = (len(data) + chunk - 1) // chunk
    for i in (order if order is not None else range(count)):
        r = put(client, tid, i, data[i * chunk:(i + 1) * chunk])
        assert r.status_code == 200, r.text


# 1
def test_init_happy_path(client):
    r = init(client)
    assert r.status_code == 201
    body = r.json()
    assert body["chunk_bytes"] == 4 and body["received"] == [] and len(body["id"]) == 11


# 2
def test_init_oversize(client):
    assert init(client, size=65).status_code == 413


# 3
def test_init_negative(client):
    assert init(client, size=-1).status_code == 400


# 4
def test_zero_byte_file(client, settings):
    tid = init(client, "empty.txt", 0).json()["id"]
    r = client.post(f"/api/transfers/{tid}/complete", json={"sha256": sha(b"")})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert (Path(settings.file_browser_root) / "empty.txt").read_bytes() == b""


# 5
@pytest.mark.parametrize("name", ["../x", "a/b", "/etc/passwd", "a\\b", "..", ""])
def test_name_traversal_rejected(client, settings, name):
    assert init(client, name, 4).status_code == 400
    assert not spool(settings).exists() or not any(spool(settings).iterdir())


def test_unicode_name_lands_inside_root(client, settings):
    data = "héllo wörld".encode()
    tid = init(client, "résumé ✓.txt", len(data)).json()["id"]
    upload_all(client, tid, data)
    r = client.post(f"/api/transfers/{tid}/complete", json={"sha256": sha(data)})
    assert r.status_code == 200
    target = Path(settings.file_browser_root) / r.json()["path"]
    assert target.parent == Path(settings.file_browser_root) and target.read_bytes() == data


# 6
@pytest.mark.parametrize("name", ["wallet.p12", "cert.pfx", "keys.jks", ".env", "id_rsa"])
def test_denied_extension(client, name):
    assert init(client, name, 4).status_code == 400


# 7
def test_single_chunk(client, settings):
    tid = init(client, "one.bin", 4).json()["id"]
    upload_all(client, tid, b"abcd")
    assert client.post(f"/api/transfers/{tid}/complete", json={"sha256": sha(b"abcd")}).status_code == 200
    assert (Path(settings.file_browser_root) / "one.bin").read_bytes() == b"abcd"


# 8
def test_multi_chunk_in_order(client, settings):
    data = b"abcdefghi"
    tid = init(client, size=len(data)).json()["id"]
    upload_all(client, tid, data)
    r = client.post(f"/api/transfers/{tid}/complete", json={"sha256": sha(data)})
    assert r.status_code == 200 and r.json()["sha256"] == sha(data)
    assert (Path(settings.file_browser_root) / "a.bin").read_bytes() == data


# 9
def test_out_of_order(client, settings):
    data = b"abcdefghi"
    tid = init(client, size=len(data)).json()["id"]
    upload_all(client, tid, data, order=[2, 0, 1])
    assert client.get(f"/api/transfers/{tid}").json()["received"] == [0, 1, 2]
    assert client.post(f"/api/transfers/{tid}/complete", json={"sha256": sha(data)}).status_code == 200
    assert (Path(settings.file_browser_root) / "a.bin").read_bytes() == data


# 10
def test_idempotent_reput(client, settings):
    tid = init(client, size=4).json()["id"]
    assert put(client, tid, 0, b"aaaa").status_code == 200
    r = put(client, tid, 0, b"bbbb")
    assert r.status_code == 200 and r.json()["received"] == [0]
    parts = [p for p in (spool(settings) / tid).iterdir() if p.name.startswith("part-")]
    assert len(parts) == 1
    client.post(f"/api/transfers/{tid}/complete", json={"sha256": sha(b"bbbb")})
    assert (Path(settings.file_browser_root) / "a.bin").read_bytes() == b"bbbb"


def test_chunk_sha_mismatch_rejected(client, settings):
    tid = init(client, size=4).json()["id"]
    r = client.put(f"/api/transfers/{tid}/chunks/0", content=b"abcd", params={"sha256": sha(b"xxxx")})
    assert r.status_code == 409 and r.json()["error"] == "chunk_sha256_mismatch"
    assert client.get(f"/api/transfers/{tid}").json()["received"] == []
    r = client.put(f"/api/transfers/{tid}/chunks/0", content=b"abcd", headers={"X-Chunk-SHA256": sha(b"abcd")})
    assert r.status_code == 200


# 11
def test_chunk_overrun(client):
    tid = init(client, size=8).json()["id"]
    assert put(client, tid, 0, b"12345", digest=False).status_code == 413


# 12
def test_index_out_of_range(client):
    tid = init(client, size=9).json()["id"]
    assert put(client, tid, 3, b"a", digest=False).status_code == 400
    assert put(client, tid, -1, b"a", digest=False).status_code in {400, 404, 405}


# 13
def test_short_chunk_rejected(client):
    tid = init(client, size=8).json()["id"]
    assert put(client, tid, 0, b"12", digest=False).status_code == 400


# 14
def test_complete_missing_chunk(client):
    tid = init(client, size=9).json()["id"]
    put(client, tid, 0, b"abcd")
    put(client, tid, 2, b"i")
    r = client.post(f"/api/transfers/{tid}/complete", json={"sha256": sha(b"abcdefghi")})
    assert r.status_code == 409 and r.json()["missing"] == [1]


# 15
def test_complete_sha_mismatch(client, settings):
    data = b"abcdefghi"
    tid = init(client, size=len(data)).json()["id"]
    upload_all(client, tid, data)
    r = client.post(f"/api/transfers/{tid}/complete", json={"sha256": sha(b"wrong")})
    assert r.status_code == 409
    assert r.json()["error"] == "sha256_mismatch" and r.json()["server_sha256"] == sha(data)
    assert not (Path(settings.file_browser_root) / "a.bin").exists()
    # staged chunks survive for a corrected retry
    assert client.post(f"/api/transfers/{tid}/complete", json={"sha256": sha(data)}).status_code == 200


def test_collision_gets_unique_name(client, settings):
    for _ in range(2):
        tid = init(client, size=4).json()["id"]
        upload_all(client, tid, b"abcd")
        client.post(f"/api/transfers/{tid}/complete", json={"sha256": sha(b"abcd")})
    assert (Path(settings.file_browser_root) / "a (2).bin").read_bytes() == b"abcd"


# 16
def test_resume_after_restart(client, settings):
    data = b"abcdefghijklmnopq"  # 5 chunks of 4, last 1
    tid = init(client, size=len(data)).json()["id"]
    upload_all(client, tid, data, order=[0, 1])
    with TestClient(create(settings), base_url="http://localhost", headers=HEAD) as fresh:
        status = fresh.get(f"/api/transfers/{tid}").json()
        assert status["received"] == [0, 1] and status["missing"] == [2, 3, 4]
        upload_all(fresh, tid, data, order=[2, 3, 4])
        assert fresh.post(f"/api/transfers/{tid}/complete", json={"sha256": sha(data)}).status_code == 200
    assert (Path(settings.file_browser_root) / "a.bin").read_bytes() == data


# 17
def test_put_after_done(client):
    tid = init(client, size=4).json()["id"]
    upload_all(client, tid, b"abcd")
    assert client.post(f"/api/transfers/{tid}/complete", json={"sha256": sha(b"abcd")}).status_code == 200
    assert put(client, tid, 0, b"abcd").status_code == 409
    assert client.get(f"/api/transfers/{tid}").json()["done"] is True


# 18
def test_unknown_id(client):
    assert client.get(f"/api/transfers/{FAKE}").status_code == 404
    assert put(client, FAKE, 0, b"abcd").status_code == 404
    assert client.post(f"/api/transfers/{FAKE}/complete", json={"sha256": sha(b"")}).status_code == 404
    assert client.delete(f"/api/transfers/{FAKE}").status_code == 404
    assert client.get("/api/transfers/..%2F..%2Fetc").status_code in {400, 404}


# 19
def test_delete_cleanup(client, settings):
    tid = init(client, size=8).json()["id"]
    put(client, tid, 0, b"abcd")
    assert client.delete(f"/api/transfers/{tid}").json() == {"ok": True}
    assert not (spool(settings) / tid).exists()
    assert client.get(f"/api/transfers/{tid}").status_code == 404
    assert client.delete(f"/api/transfers/{tid}").status_code == 404


# 20
def _demo_settings(settings, hosted):
    return replace(settings, demo_mode=True, hosted_demo=hosted)


@pytest.mark.parametrize("hosted", [False, True])
@pytest.mark.parametrize("query_demo", [False, True])
def test_demo_blocks_every_route(settings, small_chunks, hosted, query_demo):
    cfg = settings if query_demo and not hosted else _demo_settings(settings, hosted)
    q = "?demo=1" if query_demo else ""
    with TestClient(create(cfg), base_url="http://localhost", headers=HEAD) as c:
        calls = [
            c.post("/api/transfers" + q, json={"name": "a.bin", "size": 4}),
            c.get(f"/api/transfers/{FAKE}" + q),
            c.put(f"/api/transfers/{FAKE}/chunks/0" + q, content=b"abcd"),
            c.post(f"/api/transfers/{FAKE}/complete" + q, json={"sha256": sha(b"")}),
            c.delete(f"/api/transfers/{FAKE}" + q),
        ]
    assert [r.status_code for r in calls] == [403] * 5
    assert not spool(settings).exists()


# 21
def test_ttl_janitor(tmp_path):
    root = tmp_path / "share"
    root.mkdir()
    store = TransferStore(root, chunk_bytes=4, ttl_seconds=24 * 3600)
    old = store.init("old.bin", 4)["id"]
    fresh = store.init("fresh.bin", 4)["id"]
    manifest_path = store.spool / old / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["created"] = time.time() - 25 * 3600
    manifest_path.write_text(json.dumps(manifest))
    store.janitor()
    assert not (store.spool / old).exists()
    assert (store.spool / fresh).exists()


# 22
def test_orphan_tmp_removed(tmp_path):
    root = tmp_path / "share"
    root.mkdir()
    store = TransferStore(root, chunk_bytes=4, ttl_seconds=3600)
    tid = store.init("a.bin", 4)["id"]
    stray = store.spool / tid / "part-000000.dead.tmp"
    stray.write_bytes(b"x")
    old = time.time() - 7200
    os.utime(stray, (old, old))
    store.janitor()
    assert not stray.exists()
    assert (store.spool / tid).exists()


# 23
def test_concurrent_chunks(client, settings):
    data = bytes(range(20))
    tid = init(client, size=len(data)).json()["id"]
    results = []

    def work(i):
        results.append(put(client, tid, i, data[i * 4:(i + 1) * 4]).status_code)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [200] * 5
    assert client.post(f"/api/transfers/{tid}/complete", json={"sha256": sha(data)}).status_code == 200
    assert (Path(settings.file_browser_root) / "a.bin").read_bytes() == data


# 24
def test_range_full(client):
    r = client.get("/api/files/download", params={"path": "notes.txt"})
    assert r.status_code == 200 and r.headers["accept-ranges"] == "bytes"
    assert r.content == b"hello nodehq\nline 2\n"


# 25
def test_range_partial_resume(client):
    full = b"hello nodehq\nline 2\n"
    a = client.get("/api/files/download", params={"path": "notes.txt"}, headers={"Range": "bytes=0-3"})
    b = client.get("/api/files/download", params={"path": "notes.txt"}, headers={"Range": "bytes=4-"})
    assert a.status_code == 206 and b.status_code == 206
    assert a.headers["content-range"] == f"bytes 0-3/{len(full)}"
    assert a.content + b.content == full


# 26
def test_range_invalid(client):
    r = client.get("/api/files/download", params={"path": "notes.txt"}, headers={"Range": "bytes=999-"})
    assert r.status_code == 416


# 27
@pytest.mark.parametrize("method,path", [
    ("POST", "/api/transfers"),
    ("GET", f"/api/transfers/{FAKE}"),
    ("PUT", f"/api/transfers/{FAKE}/chunks/0"),
    ("POST", f"/api/transfers/{FAKE}/complete"),
    ("DELETE", f"/api/transfers/{FAKE}"),
])
def test_unauth_rejected(settings, small_chunks, method, path):
    with TestClient(create(settings), base_url="http://localhost", headers=ORIGIN) as anon:
        r = anon.request(method, path, json={"name": "a.bin", "size": 4, "sha256": sha(b"")})
    assert r.status_code == 401
    assert not spool(settings).exists()


def test_spool_not_listed_in_shared_files(client):
    init(client, size=4)
    names = [e["name"] for e in client.get("/api/files/list").json()["entries"]]
    assert SPOOL_DIR_NAME not in names


def test_concurrent_transfer_cap(settings, monkeypatch):
    monkeypatch.setenv("NODEHQ_TRANSFER_MAX_ACTIVE", "2")
    with TestClient(create(settings), base_url="http://localhost", headers=HEAD) as c:
        assert init(c, size=1).status_code == 201
        assert init(c, size=1).status_code == 201
        assert init(c, size=1).status_code == 429


def test_frontend_has_no_inner_html():
    js = Path(__file__).resolve().parents[1] / "nodehq" / "static" / "transfers.js"
    text = js.read_text()
    assert "innerHTML" not in text and "insertAdjacentHTML" not in text
