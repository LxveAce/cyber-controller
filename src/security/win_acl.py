"""Restrict access to the user's configuration directory and secret files on NTFS.

On POSIX the app already creates these paths ``0600``/``0700``. On Windows those mode bits are
silently ignored, so ``~/.cyber-controller`` (the Flask secret key, the encrypted vault, and
settings.json) is protected only by the *inherited* NTFS ACL — typically readable by other local
accounts. A local user who can read the secret key can forge authenticated session cookies for the
web remote, so on the Windows-primary deployment this is the ACL that actually matters.

This module replaces the inherited and explicit ACL entries with an owner-only one.
Directories get ``(OI)(CI)`` so files created inside inherit the restrictive ACL.
A failure does not stop the write: a drive with no ACLs must keep working. :func:`owner_only`
returns a :class:`Protection` that says what happened, and every path it could not protect is kept
in a list that :func:`unprotected` gives, with the reason, until a later attempt succeeds.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# Well-known, locale-independent SID for the LocalSystem account ("SYSTEM" / "SYSTÈME" / …).
_SYSTEM_SID = "*S-1-5-18"
_ICACLS_TIMEOUT = 15
# Avoid a console flash when launched from a GUI build.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_unprotected: dict[str, str] = {}
_unprotected_lock = threading.Lock()


class AclNotApplied(OSError):
    """The owner-only ACL could not be applied. Its words are fixed, as they are shown on the
    status page; what the system said, which can name the file and so the account, is in
    :attr:`detail` for the log."""

    def __init__(self, words: str, detail: object = ""):
        super().__init__(words)
        self.words, self.detail = words, str(detail)


@dataclass(frozen=True)
class Protection:
    """What :func:`owner_only` did to *path*: ``applied``, or ``failed`` with a ``reason``, or
    neither where there is nothing to do (off Windows the POSIX mode bits hold)."""

    path: str
    applied: bool
    failed: bool
    reason: str = ""

    def __bool__(self) -> bool:
        # A bare truth test reads "not applied" and "nothing to do" alike, which is how a failed
        # ACL used to go unnoticed. The caller names the one it means.
        raise TypeError("a Protection is not a yes or no: read .applied or .failed")


def unprotected() -> dict[str, str]:
    """Every path this process could not make owner-only, with the reason, that no later
    attempt has protected since."""
    with _unprotected_lock:
        return dict(_unprotected)


def _token_user_sid_ctypes() -> str | None:
    """Resolve the process token user SID via advapi32 (ctypes), for when pywin32 isn't installed."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # Declare the Win32 signatures. Without argtypes/restype, ctypes assumes 32-bit ints, so on 64-bit
    # Windows the process HANDLE and SID pointers get truncated and every call below fails (SID=None) —
    # which made owner_only() silently no-op and leave the secret on its inherited ACL in
    # frozen builds (pywin32 isn't bundled, so the ctypes fallback is the only path).
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetCurrentProcess.argtypes = []
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.LocalFree.restype = wintypes.HGLOBAL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    TOKEN_QUERY = 0x0008
    TokenUser = 1

    htok = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(htok)):
        return None
    try:
        size = wintypes.DWORD(0)
        advapi32.GetTokenInformation(htok, TokenUser, None, 0, ctypes.byref(size))  # size probe
        if not size.value:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(htok, TokenUser, buf, size, ctypes.byref(size)):
            return None
        # TOKEN_USER begins with SID_AND_ATTRIBUTES whose first member is the PSID.
        sid_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
        str_ptr = ctypes.c_wchar_p()
        if not advapi32.ConvertSidToStringSidW(ctypes.c_void_p(sid_ptr), ctypes.byref(str_ptr)):
            return None
        try:
            return str_ptr.value
        finally:
            kernel32.LocalFree(str_ptr)
    finally:
        kernel32.CloseHandle(htok)


def _current_user_sid() -> str | None:
    """The current process token's user SID (e.g. ``S-1-5-21-…``), locale- and env-independent.

    icacls is granted this SID (as ``*<sid>``) rather than a :func:`getpass.getuser` name, which is
    read from the ``USER``/``LOGNAME``/``USERNAME`` env vars and is therefore spoofable under Git
    Bash/MSYS — a spoofed name could hand the file to another account or, if unresolvable, make
    icacls fail and leave the secret on its readable inherited ACL. Mirrors how SYSTEM is already
    granted by well-known SID."""
    try:
        import win32api
        import win32security
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(),
                                                win32security.TOKEN_QUERY)
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        return win32security.ConvertSidToStringSid(sid)
    except Exception:
        pass
    try:
        return _token_user_sid_ctypes()
    except Exception:
        return None


def _icacls_program() -> str:
    """Full path of icacls in the Windows system folder.

    Started by bare name, the program is whatever the search path finds first, and on some
    setups that begins with the folder the app was started from.
    """
    try:
        import ctypes

        buffer = ctypes.create_unicode_buffer(260)
        length = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
        if 0 < length < len(buffer):
            return os.path.join(buffer.value, "icacls.exe")
    except Exception:  # noqa: BLE001 -- fall back to the documented location
        pass
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe")


def _run_icacls(path: Path, grant_spec: str) -> bool:
    try:
        owner_sid = _token_user_sid_ctypes()
    except OSError as exc:
        raise AclNotApplied("the current user's SID could not be resolved", exc) from exc
    if not owner_sid:
        raise AclNotApplied("the current user's SID could not be resolved")
    try:
        import ctypes
        from ctypes import wintypes

        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
        convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
                            ctypes.POINTER(wintypes.DWORD)]
        convert.restype = wintypes.BOOL
        set_security = advapi32.SetFileSecurityW
        set_security.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
        set_security.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        flags = "OICI" if grant_spec.startswith("(OI)(CI)") else ""
        descriptor = ctypes.c_void_p()
        sddl = f"D:P(A;{flags};FA;;;{owner_sid})(A;{flags};FA;;;SY)"
        if not convert(sddl, 1, ctypes.byref(descriptor), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not set_security(str(path), 0x80000004, descriptor):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel32.LocalFree(descriptor)
    except OSError as exc:
        raise AclNotApplied("the explicit ACL could not be replaced", exc) from exc

    # SetFileSecurityW does not propagate a folder's ACL. Run icacls last so existing
    # files inherit the replacement grants without the old ones.
    cmd = [
        _icacls_program(), str(path),
        "/inheritance:r",
        "/grant:r", f"*{owner_sid}:{grant_spec}",
        "/grant:r", f"{_SYSTEM_SID}:{grant_spec}",
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=_ICACLS_TIMEOUT, creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise AclNotApplied("icacls could not be run", exc) from exc
    if proc.returncode != 0:
        raise AclNotApplied("icacls refused to change the permissions",
                            f"exit {proc.returncode}: {(proc.stderr or '').strip()}")
    return True


def owner_only(path: str | Path, *, is_dir: bool = False) -> Protection:
    """Restrict *path* to the current user + SYSTEM via an explicit NTFS ACL.

    For directories pass ``is_dir=True`` so the grant carries ``(OI)(CI)`` and new children
    inherit the owner-only ACL. A path that could not be protected is logged and kept in
    :func:`unprotected`; one protected later is taken off it.
    """
    path = Path(path)
    key = str(path)
    if sys.platform != "win32":
        return Protection(key, applied=False, failed=False,
                          reason="not Windows: the POSIX mode bits hold")
    detail = ""
    if not path.exists():
        applied, reason = False, "the file was not there to protect"
    else:
        try:
            applied = _run_icacls(path, "(OI)(CI)F" if is_dir else "F")
            reason = "" if applied else "the owner-only ACL was not applied"
        except AclNotApplied as exc:
            applied, reason, detail = False, exc.words, exc.detail
    with _unprotected_lock:
        if applied:
            _unprotected.pop(key, None)
        else:
            _unprotected[key] = reason
    if not applied:
        log.warning("win_acl: %s is left on its inherited ACL, which other local accounts may "
                    "be able to read: %s %s", path, reason, detail)
        return Protection(key, applied=False, failed=True, reason=reason)
    return Protection(key, applied=True, failed=False)


def secure_dir(path: str | Path) -> Protection:
    """Create *path* (parents too) and apply the owner-only ACL with child inheritance."""
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return owner_only(p, is_dir=True)
