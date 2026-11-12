from __future__ import annotations

import os
import queue
import re
import shlex
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .model import Scan
from .nmap_command import build_argv
from .nmap_xml import NmapXmlError, NmapXmlFeed


@dataclass(frozen=True)
class NmapInfo:
    path: str
    version: str


def find_nmap(configured: str | None = None, *, which=shutil.which, environ=os.environ):
    candidates = [configured, which("nmap")]
    if os.name == "nt":
        candidates.extend(str(Path(environ[name]) / "Nmap" / "nmap.exe")
                          for name in ("ProgramFiles", "ProgramFiles(x86)") if environ.get(name))
    selected = next((path for path in candidates if path and Path(path).is_file()), None)
    if selected is None:
        return None
    try:
        result = subprocess.run(
            [selected, "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
            timeout=3, shell=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"\bNmap version\s+(\S+)", result.stdout)
    return NmapInfo(selected, match.group(1)) if result.returncode == 0 and match else None


def _stop(process):
    process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=3)


def run_scan(command, nmap, scan_dir, *, on_output, on_host, on_progress, should_cancel,
             popen=subprocess.Popen, clock=time.monotonic) -> Scan:
    xml_path = Path(scan_dir) / "nmap.xml"
    argv = build_argv(command, nmap.path, str(xml_path))
    started = clock()
    process = popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1, shell=False,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    lines: queue.SimpleQueue[str] = queue.SimpleQueue()

    def read_lines():
        for line in process.stdout:
            lines.put(line)

    reader = threading.Thread(target=read_lines, name="nmap-output", daemon=True)
    reader.start()
    feed = NmapXmlFeed()
    offset = 0
    last_percent = None
    last_line = ""
    cancelled = False

    def drain_output():
        nonlocal last_line
        while True:
            try:
                line = lines.get_nowait()
            except queue.Empty:
                break
            if line.strip():
                last_line = line.strip()
            on_output(line)

    def read_xml():
        nonlocal offset, last_percent
        try:
            stream = xml_path.open("rb")
        except FileNotFoundError:
            return
        with stream:
            stream.seek(offset)
            while chunk := stream.read(65536):
                for host in feed.feed(chunk):
                    on_host(host)
                offset = stream.tell()
                progress = feed.progress
                if progress is not None and progress.percent != last_percent:
                    last_percent = progress.percent
                    on_progress(progress)

    try:
        while True:
            drain_output()
            read_xml()
            if should_cancel() and process.poll() is None:
                cancelled = True
                _stop(process)
            code = process.poll()
            if code is not None:
                reader.join(timeout=1)
                drain_output()
                read_xml()
                break
            time.sleep(0.02)
    finally:
        if process.poll() is None:
            _stop(process)
        reader.join(timeout=1)
        if not reader.is_alive():
            process.stdout.close()
    try:
        scan = feed.close()
    except NmapXmlError:
        scan = Scan(state="failed", message="Nmap did not produce readable XML output.")
    if cancelled:
        scan.state = "cancelled"
    elif code != 0:
        scan.state = "failed"
        scan.message = last_line or f"Nmap exited with status {code}."
    scan.id = Path(scan_dir).name
    scan.engine = "nmap"
    scan.command = shlex.join(argv)
    if scan.elapsed_s is None:
        scan.elapsed_s = max(0.0, clock() - started)
    return scan
