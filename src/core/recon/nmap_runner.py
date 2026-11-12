from __future__ import annotations

import codecs
import io
import os
import re
import shlex
import shutil
import subprocess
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
    try:
        output_fd = process.stdout.fileno()
        os.set_blocking(output_fd, False)
    except (OSError, ValueError):
        try:
            if process.poll() is None:
                _stop(process)
        finally:
            process.stdout.close()
        return Scan(id=Path(scan_dir).name, engine="nmap", command=shlex.join(argv),
                    state="failed", message="Could not enable nonblocking Nmap output reads.")
    decoder = io.IncrementalNewlineDecoder(codecs.getincrementaldecoder("utf-8")("replace"), True)
    pending_output = ""
    output_eof = False
    output_warning = ""
    exit_deadline = None
    feed = NmapXmlFeed()
    offset = 0
    last_percent = None
    last_line = ""
    cancelled = False
    code = None

    def cancel_if_requested():
        nonlocal cancelled, code
        if not cancelled and code is None and should_cancel():
            code = process.poll()
            if code is None:
                cancelled = True
                _stop(process)
                code = process.poll()

    def drain_output():
        nonlocal last_line, pending_output, output_eof
        activity = False
        if not output_eof and "\n" not in pending_output:
            try:
                chunk = os.read(output_fd, 65536)
            except BlockingIOError:
                pass
            else:
                output_eof = not chunk
                pending_output += decoder.decode(chunk, final=output_eof)
                activity = bool(chunk)
        count = 0
        for _ in range(128):
            end = pending_output.find("\n") + 1
            if not end:
                end = len(pending_output) if output_eof else 0
            if not end:
                break
            line, pending_output = pending_output[:end], pending_output[end:]
            if line.strip():
                last_line = line.strip()
            on_output(line)
            count += 1
            if code is None and should_cancel():
                break
        return activity or bool(count)

    def read_xml():
        nonlocal offset, last_percent
        try:
            stream = xml_path.open("rb")
        except FileNotFoundError:
            return False
        with stream:
            stream.seek(offset)
            chunk = stream.read(65536)
            if chunk:
                for host in feed.feed(chunk):
                    on_host(host)
                    cancel_if_requested()
                offset = stream.tell()
                progress = feed.progress
                if progress is not None and progress.percent != last_percent:
                    last_percent = progress.percent
                    on_progress(progress)
            return bool(chunk)

    try:
        while True:
            was_running = code is None
            cancel_if_requested()
            output_count = drain_output()
            cancel_if_requested()
            xml_read = read_xml()
            cancel_if_requested()
            if code is None:
                code = process.poll()
            if code is not None and not output_eof:
                if exit_deadline is None:
                    exit_deadline = clock() + 1.0
                elif clock() >= exit_deadline:
                    output_warning = ("Nmap's output pipe was not closed within one second after "
                                      "exit; later text may be missing.")
                    pending_output += decoder.decode(b"", final=True)
                    output_eof = True
            if not was_running and output_eof and not pending_output and not xml_read:
                break
            if not output_count and not xml_read:
                time.sleep(0.02)
    finally:
        try:
            if process.poll() is None:
                _stop(process)
        finally:
            process.stdout.close()
    try:
        scan = feed.close()
    except NmapXmlError:
        scan = Scan(state="failed", message="Nmap did not produce readable XML output.")
    if output_warning:
        scan.warnings.append(output_warning)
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
