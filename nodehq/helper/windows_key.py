"""Create and verify a user-only helper key with Win32, without a shell."""

from __future__ import annotations

import ctypes as ct
import os
import stat
from contextlib import ExitStack
from ctypes import wintypes as wt
from pathlib import Path

from nodehq import winfiles

# OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
OWNER_DACL = 0x05
OPEN_REPARSE_POINT = 0x00200000
INVALID_HANDLE = wt.HANDLE(-1).value


class _SecurityAttributes(ct.Structure):
    _fields_ = [("length", wt.DWORD), ("descriptor", wt.LPVOID), ("inherit", wt.BOOL)]


class _AttributeTag(ct.Structure):
    _fields_ = [("attributes", wt.DWORD), ("tag", wt.DWORD)]


def _check(ok: int) -> None:
    if not ok:
        raise ct.WinError(ct.get_last_error())


def _private_file(path: Path, create: bool, stack: ExitStack) -> int:
    import msvcrt

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    security = ct.WinDLL("advapi32", use_last_error=True)
    # Give every pointer-sized argument and return value its native width.
    pointer = ct.POINTER(wt.LPVOID)
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    kernel.LocalFree.argtypes = [wt.LPVOID]
    kernel.LocalFree.restype = wt.LPVOID
    kernel.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ct.POINTER(_SecurityAttributes),
                                   wt.DWORD, wt.DWORD, wt.HANDLE]
    kernel.CreateFileW.restype = wt.HANDLE
    kernel.GetFileInformationByHandleEx.argtypes = [wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD]
    security.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ct.POINTER(wt.HANDLE)]
    security.GetTokenInformation.argtypes = [wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD, wt.LPDWORD]
    security.ConvertSidToStringSidW.argtypes = [wt.LPVOID, ct.POINTER(wt.LPWSTR)]
    security.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wt.LPCWSTR, wt.DWORD, pointer, wt.LPDWORD]
    security.GetSecurityInfo.argtypes = [wt.HANDLE, ct.c_int, wt.DWORD, pointer, pointer, pointer, pointer, pointer]
    security.GetSecurityInfo.restype = wt.DWORD
    security.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        wt.LPVOID, wt.DWORD, wt.DWORD, ct.POINTER(wt.LPWSTR), wt.LPDWORD]

    # TOKEN_QUERY, TokenUser. TOKEN_USER starts with a pointer to the SID.
    process_token = wt.HANDLE()
    _check(security.OpenProcessToken(wt.HANDLE(-1), 0x08, ct.byref(process_token)))
    stack.callback(kernel.CloseHandle, process_token)
    length = wt.DWORD()
    security.GetTokenInformation(process_token, 1, None, 0, ct.byref(length))
    user = ct.create_string_buffer(length.value)
    _check(security.GetTokenInformation(process_token, 1, user, length, ct.byref(length)))
    sid = wt.LPWSTR()
    _check(security.ConvertSidToStringSidW(wt.LPVOID.from_buffer(user), ct.byref(sid)))
    stack.callback(kernel.LocalFree, sid)
    # Explicit owner, protected DACL, one full-access ACE for this user only.
    descriptor = wt.LPVOID()
    sddl = f"O:{sid.value}D:P(A;;FA;;;{sid.value})"
    _check(security.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ct.byref(descriptor), None))
    stack.callback(kernel.LocalFree, descriptor)
    attributes = _SecurityAttributes(ct.sizeof(_SecurityAttributes), descriptor, False)

    # CREATE_NEW applies the DACL atomically. OPEN_EXISTING never repairs or
    # follows an unsafe file. READ_CONTROL is required to check the actual ACL.
    access = 0x40000000 | 0x20000 | 0x80 if create else 0x80000000
    handle = kernel.CreateFileW(str(path), access, 1, ct.byref(attributes) if create else None,
                                1 if create else 3, OPEN_REPARSE_POINT, None)
    if handle == INVALID_HANDLE:
        raise ct.WinError(ct.get_last_error())

    def canonical(sd: wt.LPVOID) -> str:
        text = wt.LPWSTR()
        _check(security.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            sd, 1, OWNER_DACL, ct.byref(text), None))
        stack.callback(kernel.LocalFree, text)
        # An auto-inheritance marker is harmless on a protected, exact DACL.
        return text.value.replace("D:PAI(", "D:P(")

    try:
        tag = _AttributeTag()
        _check(kernel.GetFileInformationByHandleEx(handle, 9, ct.byref(tag), ct.sizeof(tag)))
        if tag.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Refusing helper.key reparse point")
        actual = wt.LPVOID()
        error = security.GetSecurityInfo(handle, 1, OWNER_DACL, None, None, None, None, ct.byref(actual))
        if error:
            raise ct.WinError(error)
        stack.callback(kernel.LocalFree, actual)
        if canonical(actual) != canonical(descriptor):
            raise ValueError("Use a private helper.key owned by you")
        return msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_WRONLY if create else os.O_RDONLY))
    except BaseException:
        kernel.CloseHandle(handle)
        raise


def open_key(path: Path, create: bool) -> int:
    path = path.absolute()
    for entry in (path, *path.parents):
        try:
            info = os.lstat(entry)
        except FileNotFoundError:
            if create and entry == path:
                continue
            raise
        if winfiles.is_link(info):
            raise ValueError("Refusing helper.key reparse point")
        if entry == path and not stat.S_ISREG(info.st_mode):
            raise ValueError("Expected a regular helper.key file")
    with ExitStack() as stack:
        fd = _private_file(path, create, stack)
    try:
        winfiles.verify_opened_path(fd, path)
        return fd
    except BaseException:
        os.close(fd)
        raise
