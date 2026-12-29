"""Deadline-bound HTTP for local daemon sockets and byte-mode Windows pipes."""

from __future__ import annotations

import io
import math
import socket
import time
from collections.abc import Callable
from http.client import HTTPResponse
from typing import Any

_OVERLAPPED = 0x40000000
_ANONYMOUS = 0x00100000  # SECURITY_SQOS_PRESENT | SECURITY_ANONYMOUS


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


class _Stream(io.RawIOBase):
    """Keep HTTPResponse buffering, but recheck the budget at every raw read."""

    def __init__(self, read_into: Callable[[memoryview], int]) -> None:
        self.read_into = read_into

    def makefile(self, mode: str) -> io.BufferedReader:
        return io.BufferedReader(self)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        return self.read_into(memoryview(buffer))


def _response(stream: _Stream, deadline: float, limit: int) -> tuple[int, bytes]:
    with HTTPResponse(stream) as response:
        response.begin()
        _remaining(deadline)
        if response.status != 200:
            return response.status, b""
        data = response.read(limit + 1)
        _remaining(deadline)
        if len(data) > limit:
            raise ValueError("Daemon response too large")
        return response.status, data


def socket_request(path: str, request: bytes, deadline: float, limit: int) -> tuple[int, bytes]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(_remaining(deadline))
        conn.connect(path)
        conn.settimeout(_remaining(deadline))
        conn.sendall(request)

        def read_into(buffer: memoryview) -> int:
            conn.settimeout(_remaining(deadline))
            return conn.recv_into(buffer)

        return _response(_Stream(read_into), deadline, limit)


def _finish(operation: Any, deadline: float) -> int:
    import _winapi

    try:
        millis = math.ceil(1000 * _remaining(deadline))
        if _winapi.WaitForSingleObject(operation.event, millis) != _winapi.WAIT_OBJECT_0:
            raise TimeoutError
    except BaseException:
        # The kernel still owns the operation's buffer until cancellation completes.
        try:
            operation.cancel()
        finally:
            operation.GetOverlappedResult(True)
        raise
    size, error = operation.GetOverlappedResult(True)
    if error:
        raise OSError(error, "Pipe operation failed")
    _remaining(deadline)
    return size


def pipe_request(path: str, request: bytes, deadline: float, limit: int, *,
                 anonymous: bool = False) -> tuple[int, bytes]:
    import _winapi

    _remaining(deadline)
    flags = _OVERLAPPED | (_ANONYMOUS if anonymous else 0)
    handle = _winapi.CreateFile(path, 0xC0000000, 0, 0, 3, flags, 0)
    try:
        _remaining(deadline)
        write, _ = _winapi.WriteFile(handle, request, overlapped=True)
        if _finish(write, deadline) != len(request):
            raise OSError("Incomplete pipe write")

        def read_into(buffer: memoryview) -> int:
            _remaining(deadline)
            try:
                read, _ = _winapi.ReadFile(handle, len(buffer), overlapped=True)
                size = _finish(read, deadline)
            except BrokenPipeError:
                return 0
            buffer[:size] = read.getbuffer()
            return size

        return _response(_Stream(read_into), deadline, limit)
    finally:
        _winapi.CloseHandle(handle)
