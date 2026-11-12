#!/usr/bin/env python3
"""Start a built Cyber Controller in browser mode and check that it serves.

    python scripts/smoke_web.py dist/CyberController.exe --expect-version 2.1.0-beta.1

The app is started with ``--ui web --no-browser --port 0`` and a home directory of its own, so it
opens no window and no browser and touches no real settings. The script waits for the app's log to
name the address, then asks for the workspace page, two static files and the socket script with the
credentials it set, compares ``/api/version`` with the version it was told to expect, and checks
that a request without credentials is refused. Then it stops the app and reads its log for errors.

Exit 0 only when every probe passed and the log is clean. ``--out`` writes the report as JSON. Only
the standard library is used, so a release job can run this before anything else is installed.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

SERVING = re.compile(r"Starting web UI on (http://127\.0\.0\.1:\d+)")
#: Lines of the log that mean something went wrong while the app ran.
BAD_LOG = re.compile(r"\b(ERROR|CRITICAL)\b|Traceback \(most recent call last\)")
PAGES = ("/reform", "/static/reform.js", "/static/reform.css", "/static/vendor/socket.io.min.js")


def _get(url: str, user: str | None = None, password: str = "", timeout: float = 10.0):
    """(status, body). A refusal is an answer here, not an exception."""
    request = urllib.request.Request(url)
    if user is not None:
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        request.add_header("Authorization", "Basic " + token)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as reply:
            return reply.status, reply.read()
    except urllib.error.HTTPError as refused:
        return refused.code, refused.read()
    except OSError as error:
        return None, str(error).encode()


def _wait_for_address(log_file: Path, process: subprocess.Popen, seconds: float) -> str | None:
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


def smoke(command: list[str], expect_version: str, *, wait: float = 90.0) -> dict:
    """Run *command* as the app and return the report. ``report["ok"]`` is the verdict."""
    report: dict = {"command": command, "expect_version": expect_version, "ok": False,
                    "probes": [], "problems": []}
    with tempfile.TemporaryDirectory(prefix="cc-smoke-") as home:
        log_file = Path(home) / "smoke.log"
        user, password = "smoke", secrets.token_urlsafe(18)
        env = dict(os.environ, USERPROFILE=home, HOME=home, CC_WEB_USER=user, CC_WEB_PASS=password,
                   LOCALAPPDATA=str(Path(home) / "Local"), APPDATA=str(Path(home) / "Roaming"))
        for name in [key for key in env if key.startswith("CC_")
                     and key not in ("CC_WEB_USER", "CC_WEB_PASS")]:
            del env[name]
        full = [*command, "--ui", "web", "--no-browser", "--port", "0",
                "--log-file", str(log_file)]
        process = subprocess.Popen(full, env=env, cwd=home, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            base = _wait_for_address(log_file, process, wait)
            report["address"] = base
            if base is None:
                ended = process.poll()
                report["problems"].append(
                    f"the app ended with exit code {ended} before it served" if ended is not None
                    else f"the app's log did not name an address within {wait:g} seconds")
            else:
                for path in PAGES:
                    status, body = _get(base + path, user, password)
                    report["probes"].append({"path": path, "status": status, "bytes": len(body)})
                    if status != 200 or not body:
                        report["problems"].append(f"{path} answered {status}, not 200 with a body")
                status, body = _get(base + "/api/version", user, password)
                try:
                    answer = json.loads(body.decode("utf-8")) if status == 200 else {}
                    version = answer.get("version")
                except (ValueError, AttributeError):
                    version = None
                report["probes"].append({"path": "/api/version", "status": status,
                                         "version": version})
                if version != expect_version:
                    report["problems"].append(f"/api/version says {version!r}, and the build "
                                              f"should be {expect_version!r}")
                status, _body = _get(base + "/reform")
                report["probes"].append({"path": "/reform without credentials", "status": status})
                if status != 401:
                    report["problems"].append(
                        f"/reform without credentials answered {status}, not 401")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(15)
            report["exit_code"] = process.returncode
        text = log_file.read_text(encoding="utf-8", errors="replace") if log_file.is_file() else ""
        bad = [line for line in text.splitlines() if BAD_LOG.search(line)]
        report["log_lines"] = len(text.splitlines())
        report["log_errors"] = bad[:20]
        if bad:
            report["problems"].append(f"the app's log has {len(bad)} error line(s)")
        if not text:
            report["problems"].append("the app wrote no log")
        report["log_tail"] = text.splitlines()[-15:]
    report["ok"] = not report["problems"]
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("executable", help="the built app")
    parser.add_argument("--app-arg", action="append", default=[], metavar="ARG",
                        help="an argument to put in front of the ones this script adds")
    parser.add_argument("--expect-version", required=True, help="what /api/version must say")
    parser.add_argument("--wait", type=float, default=90.0,
                        help="seconds to wait for the app to name its address (default 90)")
    parser.add_argument("--out", help="write the report here as JSON")
    args = parser.parse_args(argv)
    report = smoke([args.executable, *args.app_arg], args.expect_version, wait=args.wait)
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    for probe in report["probes"]:
        print(f"  {probe['status']}  {probe['path']}"
              + (f"  version {probe['version']}" if "version" in probe else ""))
    for problem in report["problems"]:
        print("SMOKE FAIL: " + problem)
    print("smoke OK: the built app serves" if report["ok"] else "smoke FAILED")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
