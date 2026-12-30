"""In-memory helper connections shared by fleet and update tests."""

import asyncio
import json
from unittest.mock import Mock

from nodehq.helper.metrics import Providers, collect


def sample():
    return collect(Providers(lambda: 20, lambda: (8, 16), lambda: None, lambda: (10, 100)))


def reply(body=None, headers=None, status=200):
    if body is None:
        body = json.dumps(sample()).encode()
    fields = {"Content-Type": "application/json", **(headers or {})}
    lines = [f"HTTP/1.1 {status} Test", *(f"{k}: {v}" for k, v in fields.items())]
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


def network(monkeypatch, respond=None, *, connected=None, source=None, peer=None):
    """Exercise the real HTTP framing and record the first socket write separately."""
    writes = []

    async def connect(host, port, **kwargs):
        if connected:
            await connected()
        reader = asyncio.StreamReader()
        writer = Mock()
        sock = writer.get_extra_info.return_value
        local = "fd7a:115c:a1e0::2" if ":" in host else "100.64.10.11"
        sock.getsockname.return_value = source if source is not None else (local, 49152)
        sock.getpeername.return_value = peer if peer is not None else (host, port)
        writer.write.side_effect = lambda data: writes.append(host)

        async def drain():
            data = writer.write.call_args.args[0]
            assert data.startswith(b"GET /metrics HTTP/1.1\r\n")
            reader.feed_data(await respond(host, data) if respond else reply())
            reader.feed_eof()

        writer.drain = drain
        return reader, writer

    monkeypatch.setattr(asyncio, "open_connection", connect)
    return writes


def authorized(data, token):
    return f"Authorization: Bearer {token}".encode() in data.split(b"\r\n")
