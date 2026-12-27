#!/usr/bin/env python3
"""Start a built Cyber Controller in browser mode and check that it serves.

    python scripts/smoke_web.py dist/CyberController.exe --expect-version 2.1.0-beta.3

The app is started with ``--ui web --no-browser --port 0`` and a home directory of its own, so it
opens no browser and touches no real settings. The script waits for the app's log to name the
address, then asks for the workspace page, two static files and the socket script with the
credentials it set, compares ``/api/version`` with the version it was told to expect, and checks
that a request without credentials is refused. It signs in to Socket.IO and asks for a live
workspace status before stopping the app and reading its log for errors.

On Windows the app runs on a desktop of its own. A one-file build shows a splash while it unpacks,
and a build that cannot start shows a message box and waits for a click. Neither reaches a screen
from there, and the smoke is not held up by a dialog nobody can see. ``--visible-desktop`` starts
it on the ordinary desktop instead. The app and every process it starts are in one job: stopping
the app stops them all, and they are stopped if this script dies first.

Exit 0 only when every probe passed and the log is clean. ``--out`` writes the report as JSON.
Polling needs only the standard library. With the Windows build dependencies installed, the
default connection also tries the WebSocket upgrade when the server offers it.
"""
from __future__ import annotations

import argparse
import base64
import http.client
import http.cookiejar
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SERVING = re.compile(r"Starting web UI on (http://127\.0\.0\.1:\d+)")
BAD_LOG = re.compile(r"\b(ERROR|CRITICAL)\b|Traceback \(most recent call last\)")
PAGES = ("/reform", "/static/reform.js", "/static/reform.css", "/static/vendor/socket.io.min.js")
#: The mutex one running Cyber Controller holds (src/app.py). The installer asks for it too.
MUTEX = "CyberController_SingleInstance"
RUNNING = ("Cyber Controller is already running on this computer. The app under test would only "
           "say so and stop, so it was not started. Close it and run this again.")


def app_is_running() -> bool:
    """True when a Cyber Controller holds the single-instance mutex in this Windows session."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.restype = wintypes.HANDLE
    kernel32.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenMutexW(0x00100000, False, MUTEX)  # SYNCHRONIZE
    if not handle:
        return False
    kernel32.CloseHandle(handle)
    return True


class _WindowsProcess:
    """A process in a job of its own and, unless *visible*, on a desktop of its own."""

    def __init__(self, command: list[str], env: dict[str, str], cwd: str, visible: bool) -> None:
        import ctypes
        from ctypes import wintypes

        class StartupInfo(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
                        ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                        ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
                        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                        ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
                        ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

        class ProcessInformation(ctypes.Structure):
            _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

        class BasicLimits(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                        ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BasicLimits),
                        ("IoInfo", ctypes.c_uint64 * 6),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        class Accounting(ctypes.Structure):
            _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                        ("ThisPeriodTotalUserTime", ctypes.c_int64),
                        ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                        ("TotalPageFaultCount", wintypes.DWORD),
                        ("TotalProcesses", wintypes.DWORD),
                        ("ActiveProcesses", wintypes.DWORD),
                        ("TotalTerminatedProcesses", wintypes.DWORD)]

        self._accounting = Accounting
        self._ctypes, self._wintypes = ctypes, wintypes
        self._k = k = ctypes.WinDLL("kernel32", use_last_error=True)
        self._u = u = ctypes.WinDLL("user32", use_last_error=True)
        handle, dword = wintypes.HANDLE, wintypes.DWORD
        k.CreateJobObjectW.restype = handle
        k.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        k.SetInformationJobObject.argtypes = (handle, ctypes.c_int, ctypes.c_void_p, dword)
        k.QueryInformationJobObject.argtypes = (handle, ctypes.c_int, ctypes.c_void_p, dword,
                                                ctypes.c_void_p)
        k.AssignProcessToJobObject.argtypes = (handle, handle)
        k.OpenProcess.argtypes = (dword, wintypes.BOOL, dword)
        k.OpenProcess.restype = handle
        k.IsProcessInJob.argtypes = (handle, handle, ctypes.POINTER(wintypes.BOOL))
        k.TerminateJobObject.argtypes = (handle, wintypes.UINT)
        k.TerminateProcess.argtypes = (handle, wintypes.UINT)
        k.ResumeThread.argtypes = (handle,)
        k.WaitForSingleObject.argtypes = (handle, dword)
        k.GetExitCodeProcess.argtypes = (handle, ctypes.POINTER(dword))
        k.CloseHandle.argtypes = (handle,)
        k.CreateProcessW.argtypes = (
            wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
            dword, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p)
        u.CreateDesktopW.restype = handle
        u.CreateDesktopW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, dword,
                                     dword, ctypes.c_void_p)
        u.CloseDesktop.argtypes = (handle,)
        u.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(dword))

        self.returncode: int | None = None
        self.desktop = ""
        self._desktop = self._job = self._process = None
        try:
            startup = StartupInfo()
            startup.cb = ctypes.sizeof(startup)
            if not visible:
                self.desktop = f"cc-smoke-{os.getpid()}-{secrets.token_hex(4)}"
                self._desktop = u.CreateDesktopW(self.desktop, None, None, 0, 0x10000000, None)
                if not self._desktop:
                    raise OSError(
                        f"no desktop could be made for the app (Windows error "
                        f"{ctypes.get_last_error()}). --visible-desktop starts it on the "
                        "ordinary one, where anything it shows is seen.")
                startup.lpDesktop = self.desktop
            self._job = k.CreateJobObjectW(None, None)
            limits = ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = 0x2000  # kill on job close
            if not self._job or not k.SetInformationJobObject(
                    self._job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise OSError(f"no job could be made (Windows error {ctypes.get_last_error()})")
            block = "".join(f"{name}={value}\0" for name, value in
                            sorted(env.items(), key=lambda item: item[0].upper())) + "\0"
            made = ProcessInformation()
            # Suspended, so that the app is in the job before it can start a process of its own.
            if not k.CreateProcessW(
                    None, ctypes.create_unicode_buffer(subprocess.list2cmdline(command)), None,
                    None, False, 0x4 | 0x400 | 0x08000000,  # suspended, unicode env, no console
                    ctypes.create_unicode_buffer(block), cwd, ctypes.byref(startup),
                    ctypes.byref(made)):
                raise OSError(f"Windows error {ctypes.get_last_error()} starting {command[0]}")
            self._process = made.hProcess
            self.pid = made.dwProcessId
            joined = k.AssignProcessToJobObject(self._job, made.hProcess)
            error = ctypes.get_last_error()
            if joined:
                k.ResumeThread(made.hThread)
            k.CloseHandle(made.hThread)
            if not joined:
                k.TerminateProcess(made.hProcess, 1)
                raise OSError(f"the app could not be put in a job (Windows error {error})")
        except BaseException:
            self.close()
            raise

    def poll(self) -> int | None:
        return self.wait(0)

    def wait(self, seconds: float) -> int | None:
        if self.returncode is None and self._process:
            if self._k.WaitForSingleObject(self._process, int(seconds * 1000)) == 0:
                code = self._ctypes.c_ulong()
                self._k.GetExitCodeProcess(self._process, self._ctypes.byref(code))
                self.returncode = code.value
        return self.returncode

    def _alive(self) -> int:
        """How many processes of the job are running."""
        counted = self._accounting()
        if not self._job or not self._k.QueryInformationJobObject(
                self._job, 1, self._ctypes.byref(counted), self._ctypes.sizeof(counted), None):
            return 0
        return counted.ActiveProcesses

    def wait_all(self, seconds: float) -> int | None:
        deadline = time.monotonic() + seconds
        if self.wait(seconds) is None:
            return None
        while self._alive() and time.monotonic() < deadline:
            time.sleep(0.2)
        return None if self._alive() else self.returncode

    def windows(self) -> list[dict]:
        """Visible windows owned by the app or its children, including a one-file child."""
        ctypes, wintypes, user32 = self._ctypes, self._wintypes, self._u
        each_window = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumDesktopWindows.argtypes = (wintypes.HANDLE, each_window, wintypes.LPARAM)
        user32.GetThreadDesktop.restype = wintypes.HANDLE
        user32.GetThreadDesktop.argtypes = (wintypes.DWORD,)
        user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        seen: list[dict] = []

        def look(window, _unused) -> bool:
            if not user32.IsWindowVisible(window):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
            owner = self._k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not owner:
                return True
            try:
                ours = wintypes.BOOL()
                if not self._k.IsProcessInJob(owner, self._job, ctypes.byref(ours)) or not ours:
                    return True
            finally:
                self._k.CloseHandle(owner)
            title, kind = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(window, title, 256)
            user32.GetClassNameW(window, kind, 256)
            if title.value:
                box = wintypes.RECT()
                user32.GetWindowRect(window, ctypes.byref(box))
                seen.append({"title": title.value, "class": kind.value,
                             "size": [box.right - box.left, box.bottom - box.top]})
            return True

        desktop = self._desktop or user32.GetThreadDesktop(self._k.GetCurrentThreadId())
        user32.EnumDesktopWindows(desktop, each_window(look), 0)
        return seen

    def stop(self) -> int | None:
        if self._job:
            self._k.TerminateJobObject(self._job, 1)
        code = self.wait(15)
        # Wait for child processes to release files before the caller removes the temporary
        # home.
        deadline = time.monotonic() + 10
        while self._alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        return code

    def close(self) -> None:
        if self._job:
            self._k.TerminateJobObject(self._job, 1)
        for handle in (self._process, self._job):
            if handle:
                self._k.CloseHandle(handle)
        if self._desktop:
            self._u.CloseDesktop(self._desktop)
        self._process = self._job = self._desktop = None


class _PosixProcess:
    """A process in a session of its own, so that it and what it starts can be stopped together."""

    desktop = ""

    def __init__(self, command: list[str], env: dict[str, str], cwd: str, visible: bool) -> None:
        self._popen = subprocess.Popen(
            command, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
        self.pid = self._popen.pid
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.wait(0)

    def wait(self, seconds: float) -> int | None:
        try:
            self.returncode = self._popen.wait(seconds)
        except subprocess.TimeoutExpired:
            pass
        return self.returncode

    wait_all = wait

    def windows(self) -> list[dict]:
        return []

    def stop(self) -> int | None:
        import signal
        for sent in (signal.SIGTERM, signal.SIGKILL):
            if self.wait(0) is None:
                try:
                    os.killpg(self.pid, sent)
                except OSError:
                    pass
                self.wait(15)
        return self.returncode

    def close(self) -> None:
        self.stop()


def start(command: list[str], env: dict[str, str], cwd: str, *, visible: bool = False):
    """Start *command* where nothing it shows reaches a screen. Raises OSError when it cannot.

    The process has ``poll()``, ``wait(seconds)``, ``wait_all(seconds)``, which also waits for
    everything it started, ``stop()``, which ends it and everything it started, and ``close()``.
    Each of the first four gives the exit code, or None while something still runs.
    ``windows()`` lists the titled windows showing on its desktop (Windows only).
    """
    args = [str(part) for part in command]
    # POSIX looks up relative paths after changing to the child's isolated home.
    # Keep PATH lookup for bare commands and do not follow virtualenv symlinks.
    if os.path.dirname(args[0]):
        args[0] = os.path.abspath(args[0])
    kind = _WindowsProcess if sys.platform == "win32" else _PosixProcess
    return kind(args, env, str(cwd), visible)


def own_home(home: str) -> dict[str, str]:
    """This session's environment with *home* as the home, the data folders and the temp folder.

    The temp folder matters for a one-file build: it unpacks itself there on every start.
    """
    temp = Path(home) / "Temp"
    temp.mkdir(parents=True, exist_ok=True)
    data = Path(home) / "AppData"
    env = dict(os.environ, USERPROFILE=home, HOME=home, TEMP=str(temp), TMP=str(temp),
               LOCALAPPDATA=str(data / "Local"), APPDATA=str(data / "Roaming"))
    for name in [key for key in env if key.upper().startswith("CC_")]:
        del env[name]
    return env


def _get(url: str, user: str | None = None, password: str = "", timeout: float = 10.0,
         *, cookies=None):
    """(status, body). A refusal is an answer here, not an exception."""
    request = urllib.request.Request(url)
    if user is not None:
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        request.add_header("Authorization", "Basic " + token)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         urllib.request.HTTPCookieProcessor(cookies))
    try:
        with opener.open(request, timeout=timeout) as reply:
            return reply.status, reply.read()
    except urllib.error.HTTPError as refused:
        return refused.code, refused.read()
    except OSError as error:
        return None, str(error).encode()


def log_entries(text: str) -> list[str]:
    """The log as whole entries: a line that starts with a date, and the lines that follow it
    without one, which is how a traceback is written."""
    entries: list[str] = []
    for line in text.splitlines():
        if entries and not re.match(r"\d{4}-\d\d-\d\d ", line):
            entries[-1] += "\n" + line
        else:
            entries.append(line)
    return entries


def wait_for_address(log_file: Path, process, seconds: float) -> str | None:
    """The address the app's log says it serves on, or None if it ended or the time ran out."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if log_file.is_file():
            found = SERVING.search(log_file.read_text(encoding="utf-8", errors="replace"))
            if found:
                return found.group(1)
        if process.poll() is not None:
            return None
        time.sleep(0.2)
    return None


class LiveFailure(Exception):
    """A live page failed to sign in or receive its status."""


def _workspace_status(send, receive, csrf: str) -> None:
    """Require an accepted namespace and a status before the event acknowledgement."""
    deadline = time.monotonic() + 10

    def packets():
        while time.monotonic() < deadline:
            batch = receive().split("\x1e")
            if any(packet.startswith("44") for packet in batch):
                raise LiveFailure("the app refused the live page")
            if any(not packet or packet.startswith(("1", "41")) for packet in batch):
                raise LiveFailure("the app dropped the live page")
            for packet in batch:
                if packet == "2":
                    send("3")
                elif packet != "6":
                    yield packet
        raise LiveFailure("timed out waiting for the live page")

    send("40" + json.dumps({"csrf": csrf}))
    accepted = next(packets())
    if not accepted.startswith("40{") or not json.loads(accepted[2:]).get("sid"):
        raise LiveFailure("the app did not accept the live page")
    # An acknowledgement alone can also come from a handler that refused the session.
    send('421["watch_workspace_status"]')
    answered = False
    for packet in packets():
        if packet.startswith("42"):
            match json.loads(packet[2:]):
                case ["workspace_status", {"revision": int()}]:
                    answered = True
        elif packet == "431[]":
            if not answered:
                raise LiveFailure("the live page got no workspace_status")
            send("41")
            return


def _live(base: str, page: bytes, cookies: http.cookiejar.CookieJar, mode: str) -> str:
    config = re.search(rb'<script\b[^>]*\bid="workspace-config"[^>]*>(.*?)</script>', page, re.S)
    if not config:
        raise LiveFailure("the workspace page has no connection token")
    boot, _catalog = json.loads(config[1])
    csrf = boot.get("csrf") if isinstance(boot, dict) else None
    if not isinstance(csrf, str) or not csrf:
        raise LiveFailure("the workspace page has no connection token")
    endpoint = base + "/socket.io/?EIO=4&transport=polling"
    request = urllib.request.Request(endpoint)
    cookies.add_cookie_header(request)
    cookie = request.get_header("Cookie")
    if not cookie:
        raise LiveFailure("the workspace page set no session cookie")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def poll(packet=None):
        data = None if packet is None else packet.encode()
        headers = {"Cookie": cookie, "Origin": base, "Content-Type": "text/plain;charset=UTF-8"}
        with opener.open(urllib.request.Request(endpoint, data, headers), timeout=10) as reply:
            return reply.read().decode()

    opening = poll()
    if not opening.startswith("0{"):
        raise LiveFailure("the server refused the Engine.IO handshake")
    hello = json.loads(opening[1:])
    endpoint += "&sid=" + urllib.parse.quote(hello["sid"], safe="")
    if mode == "default" and "websocket" in hello["upgrades"]:
        try:
            from websockets.exceptions import WebSocketException
            from websockets.sync.client import connect
        except ImportError:
            # The wheel and installer checks run in a bare Python outside the app.
            connect = None
        if connect:
            url = endpoint.replace("http:", "ws:", 1).replace("transport=polling",
                                                              "transport=websocket", 1)
            try:
                with connect(url, origin=base, additional_headers={"Cookie": cookie},
                             proxy=None, close_timeout=2) as ws:
                    ws.send("2probe")
                    if ws.recv(timeout=10) != "3probe":
                        raise LiveFailure("the server refused the WebSocket upgrade")
                    ws.send("5")
                    _workspace_status(ws.send, lambda: ws.recv(timeout=10), csrf)
                    return "websocket"
            except WebSocketException as error:
                raise LiveFailure("the server refused or dropped the WebSocket") from error
    _workspace_status(poll, poll, csrf)
    poll("1")
    return "polling"


def _probe(base: str, user: str, password: str, expect_version: str, report: dict) -> None:
    cookies = http.cookiejar.CookieJar()
    page = b""
    for path in PAGES:
        status, body = _get(base + path, user, password,
                            cookies=cookies if path == "/reform" else None)
        if path == "/reform":
            page = body
        report["probes"].append({"path": path, "status": status, "bytes": len(body)})
        if status != 200 or not body:
            report["problems"].append(f"{path} answered {status}, not 200 with a body")
    status, body = _get(base + "/api/version", user, password)
    try:
        answer = json.loads(body.decode("utf-8")) if status == 200 else {}
        version = answer.get("version")
    except (ValueError, AttributeError):
        version = None
    report["probes"].append({"path": "/api/version", "status": status, "version": version})
    if version != expect_version:
        report["problems"].append(f"/api/version says {version!r}, and the build "
                                  f"should be {expect_version!r}")
    status = _get(base + "/reform")[0]
    report["probes"].append({"path": "/reform without credentials", "status": status})
    if status != 401:
        report["problems"].append(f"/reform without credentials answered {status}, not 401")
    for mode in ("default", "polling"):
        probe = {"path": f"Socket.IO ({mode})", "status": "failed"}
        report["probes"].append(probe)
        try:
            probe["transport"] = _live(base, page, cookies, mode)
            probe["status"] = "workspace_status"
        except LiveFailure as error:
            report["problems"].append(f"{probe['path']}: {error}")
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as error:
            report["problems"].append(
                f"{probe['path']}: live page refused, dropped or invalid ({type(error).__name__})")


def smoke(command: list[str], expect_version: str, *, wait: float = 90.0,
          visible: bool = False) -> dict:
    """Run *command* as the app and return the report. ``report["ok"]`` is the verdict."""
    report: dict = {"command": command, "expect_version": expect_version, "ok": False,
                    "probes": [], "problems": []}
    if app_is_running():
        report["problems"].append(RUNNING)
        return report
    with tempfile.TemporaryDirectory(prefix="cc-smoke-", ignore_cleanup_errors=True) as home:
        log_file = Path(home) / "smoke.log"
        user, password = "smoke", secrets.token_urlsafe(18)
        env = dict(own_home(home), CC_WEB_USER=user, CC_WEB_PASS=password)
        # Final releases hide the workspace and its status event by default.
        if re.fullmatch(r"\d+\.\d+\.\d+", expect_version):
            env["CC_WORKSPACE"] = "1"
        full = [*command, "--ui", "web", "--no-browser", "--port", "0",
                "--log-file", str(log_file)]
        try:
            process = start(full, env, home, visible=visible)
        except OSError as error:
            report["problems"].append(f"the app could not be started: {error}")
            return report
        report["screen"] = ("the ordinary desktop" if visible or not process.desktop
                            else "a desktop of its own")
        started = time.monotonic()
        try:
            base = wait_for_address(log_file, process, wait)
            report["address"] = base
            report["seconds_to_serve"] = round(time.monotonic() - started, 1) if base else None
            if base is None:
                ended = process.poll()
                report["problems"].append(
                    f"the app ended with exit code {ended} before it served" if ended is not None
                    else f"the app's log did not name an address within {wait:g} seconds")
            else:
                _probe(base, user, password, expect_version, report)
        finally:
            report["exit_code"] = process.stop()
            process.close()
        text = log_file.read_text(encoding="utf-8", errors="replace") if log_file.is_file() else ""
        bad = [entry for entry in log_entries(text) if BAD_LOG.search(entry)]
        report["log_lines"] = len(text.splitlines())
        report["log_errors"] = bad[:20]
        if bad:
            report["problems"].append(f"the app's log has {len(bad)} error(s)")
        if not text:
            report["problems"].append("the app wrote no log")
        report["log_tail"] = text.splitlines()[-15:]
    report["ok"] = not report["problems"]
    return report


def _show_build(executable: str) -> None:
    path = Path(os.path.realpath(shutil.which(executable) or executable))
    print(f"  executable: {path}")
    try:
        mode = path.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        print("  exists=False mode=unavailable")
    except OSError as error:
        print(f"  exists=unknown mode=unavailable ({error})")
    else:
        print(f"  exists=True mode={stat.S_IMODE(mode):04o} ({stat.filemode(mode)})")
    try:
        print("  dist/: " + json.dumps(sorted(os.listdir("dist"))))
    except OSError as error:
        print(f"  dist/ unavailable ({error})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("executable", help="the built app")
    parser.add_argument("--app-arg", action="append", default=[], metavar="ARG",
                        help="an argument to put in front of the ones this script adds")
    parser.add_argument("--expect-version", required=True, help="what /api/version must say")
    parser.add_argument("--wait", type=float, default=90.0,
                        help="seconds to wait for the app to name its address (default 90)")
    parser.add_argument("--visible-desktop", action="store_true",
                        help="Windows: start the app on the ordinary desktop")
    parser.add_argument("--out", help="write the report here as JSON")
    args = parser.parse_args(argv)
    report = smoke([args.executable, *args.app_arg], args.expect_version, wait=args.wait,
                   visible=args.visible_desktop)
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    for probe in report["probes"]:
        print(f"  {probe['status']}  {probe['path']}"
              + (f"  version {probe['version']}" if "version" in probe else ""))
    for problem in report["problems"]:
        print("SMOKE FAIL: " + problem)
    for entry in report.get("log_errors", []):
        print("    " + entry.replace("\n", "\n    "))
    if not report["ok"]:
        _show_build(args.executable)
    print("smoke OK: the built app serves" if report["ok"] else "smoke FAILED")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
