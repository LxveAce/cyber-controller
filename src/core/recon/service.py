"""Runs scans: one thread each, with what they find kept on disk as it comes in.

The engines do the scanning. This module owns everything around them: the scan's folder and
state, the output file, the hosts found so far, cancelling, and the rule that a scan is never
left as "running" once its thread has ended.
"""
from __future__ import annotations

import logging
import secrets
import shlex
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import BinaryIO, Callable

from . import builtin_scan, nmap_runner
from .builtin_scan import BuiltinOptions
from .model import SCAN_ID_RE, Host, Scan, new_scan_id
from .nmap_command import NmapCommand
from .nmap_runner import NmapInfo
from .scan_store import ScanStore
from .targets import TargetSet

log = logging.getLogger(__name__)

#: While a scan runs its hosts are written to disk at most this often, and once more at the end.
HOSTS_SAVE_INTERVAL_S = 5.0
#: A scan's result is saved up to this many times, this far apart, before it is given up on.
#: On Windows a file another program has open for a moment (a virus scanner, an indexer)
#: cannot be replaced.
FINAL_SAVE_TRIES = 5
FINAL_SAVE_PAUSE_S = 0.2

_ENDED = ("done", "cancelled", "failed", "interrupted")


class ReconBusy(RuntimeError):
    """As many scans as allowed are running, or the scan asked about is still running."""


@dataclass
class _Live:
    """A running scan: its record so far, its open output file and its cancel flag."""

    scan: Scan
    output: BinaryIO
    began: float           # the service's clock when the scan started
    saved_at: float        # the service's clock when the hosts were last written
    cancel: threading.Event = field(default_factory=threading.Event)
    progress: dict | None = None


def _start_daemon_thread(run: Callable[[], None], label: str) -> None:
    threading.Thread(target=run, name=label, daemon=True).start()


def _progress(value) -> dict:
    """One shape for both engines. Nmap reports a task with a percentage and the seconds left,
    the built-in engine a bare percentage."""
    if isinstance(value, (int, float)):
        return {"task": "", "percent": float(value), "remaining_s": None}
    return {"task": value.task, "percent": value.percent, "remaining_s": value.remaining_s}


class ReconService:
    def __init__(self, store: ScanStore, *, find_nmap=nmap_runner.find_nmap,
                 run_nmap=nmap_runner.run_scan, run_builtin=builtin_scan.run_scan,
                 start_thread: Callable[[Callable[[], None], str], None] = _start_daemon_thread,
                 max_running: int = 2,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.store = store
        self._find_nmap = find_nmap
        self._run_nmap = run_nmap
        self._run_builtin = run_builtin
        self._start_thread = start_thread
        self._max_running = max_running
        self._now = now
        self._clock = clock
        self._lock = threading.RLock()
        self._live: dict[str, _Live] = {}

    # ── what can run ─────────────────────────────────────────────────

    def nmap(self, configured: str | None) -> NmapInfo | None:
        """The Nmap this computer has, looking first at the path the user set."""
        return self._find_nmap(configured or None)

    def engines(self, nmap_path: str | None) -> dict:
        info = self.nmap(nmap_path)
        return {
            "nmap": {"available": info is not None, "path": info.path if info else "",
                     "version": info.version if info else ""},
            "builtin": {"available": True},
        }

    # ── starting ─────────────────────────────────────────────────────

    def start_nmap(self, command: NmapCommand, targets: list[str], label: str,
                   nmap: NmapInfo) -> Scan:
        """Run the user's Nmap with *command* and *targets*. Returns the scan at once."""
        full = replace(command, args=(*command.args, *targets))
        # What the user asked for. The path of the binary and the XML file this app adds to
        # the command are left out: neither is theirs.
        asked = shlex.join(("nmap", *full.args))
        live, folder = self._begin("nmap", label or "Nmap scan", asked, targets,
                                   f"Nmap {nmap.version}")
        return self._launch(live, lambda **hooks: self._run_nmap(full, nmap, folder, **hooks))

    def start_builtin(self, targets: TargetSet, options: BuiltinOptions, label: str) -> Scan:
        """Run the built-in scanner. Returns the scan at once."""
        live, _folder = self._begin("builtin", label or "Built-in scan", "", targets.specs, "")
        return self._launch(live, lambda **hooks: self._run_builtin(
            targets, options, scan_id=live.scan.id, **hooks))

    def _begin(self, engine, label, command, targets, scanner):
        with self._lock:
            if len(self._live) >= self._max_running:
                raise ReconBusy(
                    f"{self._max_running} scans are already running. Wait for one or cancel it.")
            started = self._now()
            for _ in range(100):
                scan = Scan(id=new_scan_id(started, secrets.token_bytes(2)), engine=engine,
                            label=label, command=command, targets=list(targets), state="running",
                            started_at=started.isoformat(), scanner=scanner)
                try:
                    folder = self.store.create(scan)
                    break
                except FileExistsError:
                    continue
            else:
                raise FileExistsError("A unique scan ID could not be allocated.")
            began = self._clock()
            try:
                output = (folder / "output.txt").open("ab")
            except OSError:
                self.store.delete(scan.id)
                raise
            live = _Live(scan, output, began, began)
            self._live[scan.id] = live
            self.store.mark_live(self._live)
            return live, folder

    def _launch(self, live: _Live, engine) -> Scan:
        try:
            self._start_thread(lambda: self._run(live, engine), f"scan {live.scan.id}")
        except BaseException:
            # Nothing ran, so nothing is kept: no folder that would read as an interrupted scan.
            with self._lock:
                self._live.pop(live.scan.id, None)
                self.store.mark_live(self._live)
                live.output.close()
            self.store.delete(live.scan.id)
            raise
        return self._copy(live)

    # ── the scan's thread ────────────────────────────────────────────

    def _run(self, live: _Live, engine) -> None:
        result, message = None, ""
        try:
            result = engine(
                on_output=lambda line: self._on_output(live, line),
                on_host=lambda host: self._on_host(live, host),
                on_progress=lambda value: self._on_progress(live, value),
                should_cancel=live.cancel.is_set,
            )
        except ValueError as error:        # a name that does not resolve, a refused option
            message = str(error)
        except OSError as error:
            message = f"The scan could not run: {error.strerror or 'a system error'}."
        except Exception:  # noqa: BLE001 -- whatever happens, the scan must not stay "running"
            log.exception("scan %s stopped on an error", live.scan.id)
            message = "The scan stopped on an internal error."
        self._finish(live, result, message)

    def _on_output(self, live: _Live, line: str) -> None:
        # One whole line per write, so a reader that starts where the last read ended never
        # gets half a line or half a character.
        data = (line.rstrip("\r\n") + "\n").encode("utf-8", errors="replace")
        with self._lock:
            if not live.output.closed:
                live.output.write(data)
                live.output.flush()

    def _on_host(self, live: _Live, host: Host) -> None:
        with self._lock:
            live.scan.hosts.append(host)
            if self._clock() - live.saved_at >= HOSTS_SAVE_INTERVAL_S:
                live.saved_at = self._clock()
                try:
                    self.store.save(live.scan)
                except OSError:
                    log.warning("scan %s: hosts so far could not be saved", live.scan.id)

    def _on_progress(self, live: _Live, value) -> None:
        with self._lock:
            live.progress = _progress(value)

    def _finish(self, live: _Live, result: Scan | None, message: str) -> None:
        with self._lock:
            started = live.scan
            if result is None:
                final = replace(started, state="failed", message=message)
            else:
                # The engine's record holds what only it knows: counts, warnings, script
                # results. What the user asked for stays as it was recorded at the start.
                final = replace(
                    result, id=started.id, engine=started.engine, label=started.label,
                    command=started.command or result.command, targets=started.targets,
                    started_at=started.started_at, scanner=result.scanner or started.scanner,
                    hosts=result.hosts or started.hosts)
                if final.state not in _ENDED:
                    final.state, final.message = "failed", "The scan ended without a result."
            final.finished_at = self._now().isoformat()
            if final.elapsed_s is None:
                final.elapsed_s = max(0.0, self._clock() - live.began)
            live.output.close()
            try:
                for attempt in range(FINAL_SAVE_TRIES):
                    try:
                        self.store.save(final)
                        break
                    except OSError:
                        if attempt == FINAL_SAVE_TRIES - 1:
                            # Left as "running" on disk with no thread, it reads back as
                            # interrupted, with the hosts of the last save during the run.
                            log.exception("scan %s: the result could not be saved", started.id)
                        else:
                            time.sleep(FINAL_SAVE_PAUSE_S)
            finally:
                self._live.pop(started.id, None)
                self.store.mark_live(self._live)

    # ── reading ──────────────────────────────────────────────────────

    @staticmethod
    def _copy(live: _Live) -> Scan:
        return replace(live.scan, hosts=list(live.scan.hosts))

    def exists(self, scan_id: str) -> bool:
        return (isinstance(scan_id, str) and bool(SCAN_ID_RE.fullmatch(scan_id))
                and (self.store.root / scan_id / "scan.json").is_file())

    def get(self, scan_id: str) -> tuple[Scan, dict | None]:
        """A running scan with its hosts and progress so far, or a finished one from disk."""
        # Reads of the store hold the lock its writers hold: on Windows a file that is open
        # for reading cannot be replaced, and a save would fail.
        with self._lock:
            live = self._live.get(scan_id)
            if live is not None:
                return self._copy(live), live.progress
            return self.store.load(scan_id), None

    def list(self) -> list[Scan]:
        """Every kept scan, newest first, without hosts."""
        with self._lock:
            return self.store.list()

    def read_output(self, scan_id: str, offset: int) -> tuple[str, int, bool]:
        """Output text from a byte offset, where to read from next, and whether it is complete."""
        with self._lock:
            running = scan_id in self._live
            text, following = self.store.read_output(scan_id, offset)
        return text, following, not running

    # ── stopping and removing ────────────────────────────────────────

    def cancel(self, scan_id: str) -> bool:
        """Ask a running scan to stop. False when it is not running."""
        with self._lock:
            live = self._live.get(scan_id)
            if live is None:
                return False
            live.cancel.set()
            return True

    def cancel_all(self) -> None:
        with self._lock:
            for live in self._live.values():
                live.cancel.set()

    def delete(self, scan_id: str) -> None:
        with self._lock:
            if scan_id in self._live:
                raise ReconBusy("The scan is still running. Cancel it first.")
            self.store.delete(scan_id)

    def import_xml(self, data: bytes, label: str) -> Scan:
        return self.store.import_xml(data, label, self._now())
