from __future__ import annotations

import codecs
import io
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from src.core import flash_core, tool_process

from .model import Scan
from .nmap_command import build_argv, recorded, taken, without_taken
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
    result = tool_process.capture(
        tool_process.Command([selected, "--version"], tool_process.Touch.COMPUTER), whole=3)
    match = re.search(r"\bNmap version\s+(\S+)", result.stdout + result.stderr)
    return (
        NmapInfo(selected, match.group(1)) if result.code == 0 and result.seen_gone and match
        else None
    )


def run_scan(command, nmap, scan_dir, *, on_output, on_host, on_progress, should_cancel,
             start_tree=tool_process.OwnedTree, clock=time.monotonic) -> Scan:
    xml_path = Path(scan_dir) / "nmap.xml"
    argv = build_argv(command, nmap.path, str(xml_path))
    # Nmap prints a word it was given back, in a line about a bad option or a name it cannot
    # look up. What the record takes out of the command is taken out of those lines too.
    hidden = taken(command.args)
    started = clock()
    if should_cancel():
        return Scan(id=Path(scan_dir).name, engine="nmap", command=recorded(command.args),
                    state="cancelled", message="The Nmap scan was cancelled before it started.")
    try:
        tree = start_tree(tool_process.Command(argv, tool_process.Touch.COMPUTER), None, split=False)
    except OSError:
        return Scan(id=Path(scan_dir).name, engine="nmap", command=recorded(command.args),
                    state="failed", message="The Nmap scan could not be started.")
    process = tree.process
    try:
        output_fd = tree.output
    except BaseException:
        tree.end()
        tree.close()
        raise
    decoder = io.IncrementalNewlineDecoder(codecs.getincrementaldecoder("utf-8")("replace"), True)
    pending_output = ""
    output_eof = False
    exit_deadline = None
    feed = NmapXmlFeed()
    offset = 0
    last_percent = None
    last_line = ""
    cancelled = False
    code = None
    stop_code = None
    seen_gone = False

    def cancel_if_requested():
        nonlocal cancelled, code, stop_code, seen_gone
        if not cancelled and should_cancel() and not tree.gone():
            cancelled = True
            stop_code = tool_process.CANCELLED
            seen_gone = tree.end()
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
            line = without_taken(line, hidden)
            if line.strip():
                last_line = line.strip()
            on_output(line)
            count += 1
            if not cancelled and should_cancel():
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
                    if not cancelled:
                        stop_code = tool_process.OUTPUT_HELD
                        seen_gone = tree.end()
                    pending_output += decoder.decode(b"", final=True)
                    output_eof = True
            if (tree.gone() or cancelled or stop_code is tool_process.OUTPUT_HELD) and (
                    output_eof and not pending_output and not xml_read):
                break
            if not output_count and not xml_read:
                time.sleep(0.02)
    finally:
        try:
            if not tree.gone():
                seen_gone = tree.end()
            else:
                seen_gone = True
        finally:
            tree.close()
    if code is None and seen_gone:
        code = process.poll()
    try:
        scan = feed.close()
    except NmapXmlError:
        scan = Scan(state="failed", message="Nmap did not produce readable XML output.")
    scan.message = without_taken(scan.message, hidden)
    outcome = tool_process.CANCELLED if cancelled else stop_code if stop_code is not None else code
    if outcome is None:
        scan.state = "failed"
        scan.message = ("Nmap ended, but the app could not read its exit status." if seen_gone
                        else "The app could not see Nmap end or read its exit status.")
    else:
        ending = flash_core.tool_ended(outcome, nmap.path, seen_gone=seen_gone,
                                       on_port=False, writes_board=False)
        if not ending.ok and (not seen_gone or stop_code is tool_process.OUTPUT_HELD):
            scan.state = "failed"
            scan.message = ending.message
        elif cancelled:
            scan.state = "cancelled"
            scan.message = ending.message
        elif code != 0:
            scan.state = "failed"
            scan.message = last_line or f"Nmap exited with status {code}."
    scan.id = Path(scan_dir).name
    scan.engine = "nmap"
    scan.command = recorded(command.args)
    if scan.elapsed_s is None:
        scan.elapsed_s = max(0.0, clock() - started)
    return scan
