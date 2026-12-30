"""What a Windows access list and the process token say, for tests that depend on either."""
from __future__ import annotations

import contextlib
import ctypes
import re
import subprocess
from ctypes import wintypes
from pathlib import Path

from src.security import win_acl

#: Held by an elevated account, and turned on for everything Git Bash starts. While it is on,
#: Windows makes a folder inside one whose access list denies that.
RESTORE = "SeRestorePrivilege"

_ENABLED = 0x2
_NOT_HELD = 1300


class _Luid(ctypes.Structure):
    _fields_ = [("low", wintypes.DWORD), ("high", wintypes.LONG)]


class _Privileges(ctypes.Structure):
    _fields_ = [("count", wintypes.DWORD), ("luid", _Luid),
                ("attributes", wintypes.DWORD)]


class _PrivilegeSet(ctypes.Structure):
    _fields_ = [("count", wintypes.DWORD), ("control", wintypes.DWORD), ("luid", _Luid),
                ("attributes", wintypes.DWORD)]


def _libraries():
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    # Without these a handle or a pointer is cut to 32 bits.
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.HANDLE)]
    advapi.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR,
                                             ctypes.POINTER(_Luid)]
    advapi.AdjustTokenPrivileges.argtypes = [
        wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(_Privileges), wintypes.DWORD,
        ctypes.POINTER(_Privileges), ctypes.POINTER(wintypes.DWORD)]
    advapi.PrivilegeCheck.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PrivilegeSet),
                                      ctypes.POINTER(wintypes.BOOL)]
    advapi.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    return advapi, kernel


def _done(ok) -> None:
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


@contextlib.contextmanager
def _token(advapi, kernel):
    token = wintypes.HANDLE()
    _done(advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x20 | 0x8, ctypes.byref(token)))
    try:
        yield token
    finally:
        kernel.CloseHandle(token)


def _luid(advapi, name: str) -> _Luid:
    luid = _Luid()
    _done(advapi.LookupPrivilegeValueW(None, name, ctypes.byref(luid)))
    return luid


def privilege_is_on(name: str) -> bool:
    advapi, kernel = _libraries()
    asked = _PrivilegeSet(1, 1, _luid(advapi, name), 0)
    on = wintypes.BOOL()
    with _token(advapi, kernel) as token:
        _done(advapi.PrivilegeCheck(token, ctypes.byref(asked), ctypes.byref(on)))
    return bool(on)


@contextlib.contextmanager
def privilege(name: str, *, on: bool):
    """Turn a privilege of this process on or off for the body, then put it back as it was.
    One the account does not hold stays off."""
    advapi, kernel = _libraries()
    wanted = _Privileges(1, _luid(advapi, name), _ENABLED if on else 0)
    before, size = _Privileges(), wintypes.DWORD()
    with _token(advapi, kernel) as token:
        _done(advapi.AdjustTokenPrivileges(token, False, ctypes.byref(wanted),
                                           ctypes.sizeof(before), ctypes.byref(before),
                                           ctypes.byref(size)))
        if ctypes.get_last_error() not in (0, _NOT_HELD):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            # Windows gives back only what it changed, so a count of 0 leaves nothing to undo.
            if before.count:
                _done(advapi.AdjustTokenPrivileges(token, False, ctypes.byref(before), 0, None,
                                                   None))


def full_sid(account: str) -> str:
    """The SID for the short name an access list may show, such as ``SY`` or ``LA``. A SID
    is given back as it is."""
    advapi, kernel = _libraries()
    sid, text = ctypes.c_void_p(), ctypes.c_void_p()
    _done(advapi.ConvertStringSidToSidW(account, ctypes.byref(sid)))
    try:
        _done(advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)))
        try:
            return ctypes.wstring_at(text)
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.LocalFree(sid)


def allow_everyone_to_read(folder: Path) -> None:
    """Set the folder's grants before it has children. icacls would set auto-inheritance."""
    advapi, kernel = _libraries()
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
                        ctypes.POINTER(wintypes.DWORD)]
    advapi.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    descriptor = ctypes.c_void_p()
    rules = f"D:P(A;OICI;FA;;;{win_acl._current_user_sid()})(A;OICI;FR;;;WD)"
    _done(convert(rules, 1, ctypes.byref(descriptor), None))
    try:
        _done(advapi.SetFileSecurityW(str(folder), 0x80000004, descriptor))
    finally:
        kernel.LocalFree(descriptor)


def access_list(path: Path, saved: Path) -> str:
    """The access list of *path* as Windows writes it out. *saved* is a scratch file."""
    subprocess.run([win_acl._icacls_program(), str(path), "/save", str(saved)], check=True,
                   capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    return saved.read_text("utf-16-le")


def allowed(rules: str) -> set[str]:
    """The SID of every account an access list lets in. Windows shortens the well-known ones,
    and the built-in Administrator is one of them."""
    return {full_sid(who) for who in re.findall(r"\(A;[^)]*;([^;)]+)\)", rules)}
