"""Runs scans: one thread each, with what they find kept on disk as it comes in.

The engines do the scanning. This module owns everything around them: the scan's folder and
state, the output file, the hosts found so far, cancelling, and the rule that a scan is never
left as "running" once its thread has ended.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from itertools import count
from typing import BinaryIO, Callable

from src.core import netscan, safety

from . import builtin_scan, nmap_runner, radio, radio_net
from .builtin_scan import BuiltinOptions
from .model import SCAN_ID_RE, Host, Scan, new_scan_id
from .nmap_command import NmapCommand, kept_words, recorded
from .nmap_runner import NmapInfo
from .radio import BoardInfo, Boards, RadioRefused
from .radio_model import MAX_SIGHTINGS, Sighting, SurveyLog
from .radio_net import NetScan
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
#: The hosts and the sightings of a running scan are written from the thread that reads its
#: engine's or its board's lines, so in an attempt a refused write is tried again only this
#: often and this far apart. An attempt that fails for good is tried again at the next
#: interval. If the disk still refuses when the scan ends, the scan is kept in memory as it
#: ended, and is saved when a later save is made, or when the person asks, or at close.
PERIODIC_SAVE_TRIES = 3
PERIODIC_SAVE_PAUSE_S = 0.05

#: Scans that ended and could not be saved are kept in memory, each with all it found. While
#: this many are kept, no new scan is started, and nothing kept is dropped to make room.
MAX_UNSAVED_SCANS = 8

_ENDED = ("done", "cancelled", "failed", "interrupted")
#: The engines that send probes from this computer onto the network.
NETWORK_ENGINES = frozenset({"nmap", "builtin", "netscan"})


class ReconBusy(RuntimeError):
    """As many scans as allowed are running, as many as may be kept in memory could not be
    saved, or the scan asked about is still running."""


class ReconStopped(ReconBusy):
    """STOP ALL was pressed after the scan was admitted (see :meth:`ReconService.admit`) and
    before it could start. It was not started."""

    def __init__(self) -> None:
        super().__init__(safety.STOPPED_FIRST.format("scan"))


@dataclass
class _Live:
    """A running scan: its record so far, its open output file and its cancel flag."""

    scan: Scan
    output: BinaryIO
    began: float           # the service's clock when the scan started
    tried_at: float        # the service's clock when the hosts were last tried to be written
    cancel: threading.Event = field(default_factory=threading.Event)
    cancel_hook: Callable[[], None] | None = None
    progress: dict | None = None
    #: For a radio job: the port of its board, which takes no second job while this one runs.
    port: str = ""
    #: For a survey: what it has seen so far.
    survey: SurveyLog | None = None
    sightings_dirty: bool = False


@dataclass
class _Unsaved:
    """A scan that has ended and whose result could not be saved: its record as it ended, and
    for a survey what it saw. It is kept in memory until a save of it is made."""

    scan: Scan
    survey: SurveyLog | None


def _start_daemon_thread(run: Callable[[], None], label: str) -> None:
    threading.Thread(target=run, name=label, daemon=True).start()


def _seen(held: _Live | _Unsaved) -> tuple[list[Sighting], int]:
    """What a survey that is held in memory saw, as copies that its caller may change, and how
    many rows it could not keep. A scan that is no survey has none."""
    survey = held.survey
    return ([replace(row) for row in survey.sightings], survey.not_kept) if survey else ([], 0)


def _not_saved(scan: Scan, error: Exception) -> Scan:
    """*scan* as it is held when a write of it failed: with the reason in plain words, which
    has no path in it."""
    if isinstance(error, OSError):
        reason = f"The system said: {error.strerror or 'a system error'}."
    elif isinstance(error, ValueError):
        reason = "The app could not use the scan's files."
    else:
        reason = "The app stopped on an internal error."
    return replace(scan, saved=False, problem=(
        f"This scan's results could not be saved. {reason} They are kept until the app closes."))


def _progress(value) -> dict:
    """One shape for both engines. Nmap reports a task with a percentage and the seconds left,
    the built-in engine a bare percentage."""
    if isinstance(value, (int, float)):
        return {"task": "", "percent": float(value), "remaining_s": None}
    return {"task": value.task, "percent": value.percent, "remaining_s": value.remaining_s}


class ReconService:
    def __init__(self, store: ScanStore, *, find_nmap=nmap_runner.find_nmap,
                 run_nmap=nmap_runner.run_scan, run_builtin=builtin_scan.run_scan,
                 boards: Boards | None = None, run_survey=radio.run_survey,
                 run_net=radio_net.run_net_scan,
                 start_thread: Callable[[Callable[[], None], str], None] = _start_daemon_thread,
                 max_running: int = 2,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.store = store
        self._find_nmap = find_nmap
        self._run_nmap = run_nmap
        self._run_builtin = run_builtin
        self._boards = boards
        self._run_survey = run_survey
        self._run_net = run_net
        self._start_thread = start_thread
        self._max_running = max_running
        self._now = now
        self._clock = clock
        self._last_started: datetime | None = None
        self._lock = threading.RLock()
        self._live: dict[str, _Live] = {}
        self._unsaved: dict[str, _Unsaved] = {}
        #: How many times every network scan was asked to stop (see :meth:`admit`).
        self._network_stops = 0

    def nmap(self, configured: str | None) -> NmapInfo | None:
        """The Nmap this computer has, looking first at the path the user set."""
        return self._find_nmap(configured or None)

    def engines(self, nmap_path: str | None) -> dict:
        info = self.nmap(nmap_path)
        return {
            "nmap": {"available": info is not None, "path": info.path if info else "",
                     "version": info.version if info else ""},
            "builtin": {"available": True},
            "netscan": {"available": True},
            "radio": {"available": bool(self.boards()), "boards": [
                {"port": board.port, "version": board.version}
                for board in self.boards()], "services": dict(radio_net.SERVICES)},
            # Scans that ended and could not be saved. They are held until they are saved or
            # the app closes, and a scan holds no more than it could while it ran.
            "unsaved_scans": len(self._unsaved),
        }

    def boards(self) -> list[radio.BoardInfo]:
        """The connected boards a radio job can use."""
        return self._boards.list() if self._boards is not None else []

    def attach_boards(self, boards: Boards) -> None:
        """Give the service its boards, unless whoever built it gave it some."""
        if self._boards is None:
            self._boards = boards

    def start_nmap(self, command: NmapCommand, targets: list[str], label: str,
                   nmap: NmapInfo, *, admitted: int | None = None) -> Scan:
        """Run the user's Nmap with *command* and *targets*. Returns the scan at once. A scan
        *admitted* earlier (see :meth:`admit`) is refused as :meth:`start_netscan` says."""
        full = replace(command, args=(*command.args, *targets))
        # What the user asked for. The path of the binary and the XML file this app adds to
        # the command are left out: neither is theirs. So is the value of --script-args, which
        # can hold a script's password: the scan's header, the history and the JSON export
        # show the record, and the targets as the record keeps them. Nmap gets the value whole.
        asked = recorded(full.args)
        live, folder = self._begin("nmap", label or "Nmap scan", asked,
                                   kept_words(full.args)[len(command.args):],
                                   f"Nmap {nmap.version}", admitted)
        return self._launch(live, lambda **hooks: self._run_nmap(full, nmap, folder, **hooks))

    def start_builtin(self, targets: TargetSet, options: BuiltinOptions, label: str, *,
                      admitted: int | None = None) -> Scan:
        """Run the built-in scanner. Returns the scan at once. A scan *admitted* earlier (see
        :meth:`admit`) is refused as :meth:`start_netscan` says."""
        live, _folder = self._begin("builtin", label or "Built-in scan", "", targets.specs, "",
                                    admitted)
        return self._launch(live, lambda **hooks: self._run_builtin(
            targets, options, scan_id=live.scan.id, **hooks))

    def admit(self) -> int:
        """Admit network work that will start later. Give what this returns to the start: once
        STOP ALL asks the network scans to stop, the start is refused, as one already running
        would have been stopped. It waits for no lock: a request asks before its sign-in, and the
        start compares the count under the lock that registers it."""
        return self._network_stops

    def start_netscan(self, scope: netscan.Scope, options: netscan.Options, label: str,
                      started_by: str, *, authorized: bool = False,
                      previous: Scan | None = None, admitted: int | None = None) -> Scan:
        """Run a native inventory scan through the same store and lifecycle as other engines.
        A scan *admitted* earlier (see :meth:`admit`) is refused with :class:`ReconStopped`
        when STOP ALL came in between, checked under the lock that registers it."""
        if scope.needs_consent and not authorized:
            raise PermissionError("Confirm authorization for the network before starting.")
        command = netscan.preview(scope, options, started_by)
        if previous is not None and (previous.engine != "netscan"
                                     or previous.state not in {"cancelled", "interrupted", "failed"}
                                     or previous.targets != list(scope.targets)
                                     or previous.command != command):
            raise ValueError("The saved scan does not match this scope and its options.")
        live, _folder = self._begin("netscan", label or "Active inventory scan", command,
                                    scope.targets, "native", admitted)
        if previous is not None:
            with self._lock:
                try:
                    live.scan.hosts = [host for host in previous.hosts if host.ended_at is not None]
                    self.store.save(live.scan)
                except BaseException:
                    live.output.close()
                    self._live.pop(live.scan.id, None)
                    self.store.mark_live(self._live)
                    self.store.delete(live.scan.id)
                    raise

        def run(**hooks):
            async def work():
                control = netscan.Control()
                loop = asyncio.get_running_loop()

                def cancel():
                    try:
                        loop.call_soon_threadsafe(control.cancel)
                    except RuntimeError:
                        pass

                with self._lock:
                    live.cancel_hook = cancel
                    if live.cancel.is_set():
                        control.cancel()

                def event(item: dict) -> None:
                    if item["kind"] == "port" and item["total"]:
                        hooks["on_progress"](100 * item["completed"] / item["total"])
                    elif item["kind"] in {"started", "finished"}:
                        hooks["on_output"](item["detail"])

                try:
                    return await netscan.scan(
                        scope, options, started_by=started_by, authorized=authorized,
                        on_event=event, on_host=hooks["on_host"], control=control,
                        previous=previous)
                finally:
                    with self._lock:
                        live.cancel_hook = None

            return asyncio.run(work())

        return self._launch(live, run)

    def start_radio_survey(self, port: str, mode: str, seconds: float | None, *,
                           stopped: Callable[[], bool] | None = None) -> Scan:
        """Listen with the board on *port* for access points and stations (``wifi``) or for
        Bluetooth (``bluetooth``), until it is stopped or *seconds* have passed. Returns the
        scan at once.

        Raises:
            RadioRefused: no such board is connected, or it already has a radio job.
        """
        chosen = radio.MODES[mode]
        boards, board, live = self._begin_on_board(port, chosen.label, chosen.command,
                                                   stopped=stopped)
        live.survey = SurveyLog()
        return self._launch(live, lambda **hooks: self._run_survey(
            boards, board, chosen, seconds,
            take=lambda event_type, data: self._take(live, event_type, data),
            on_idle=lambda: self._checkpoint_survey(live), **hooks))

    def start_radio_net(self, port: str, plan: NetScan, seconds: float | None, *,
                        confirmed: bool = False, stopped: Callable[[], bool] | None = None) -> Scan:
        """Have the board on *port* scan the network it has joined: a sweep, or every port of
        one address. Returns the scan at once.

        Raises:
            RadioRefused: no such board is connected, or it already has a radio job.
        """
        boards, board, live = self._begin_on_board(
            port, plan.label, plan.command, plan.targets, stopped=stopped,
            approved=plan if confirmed is True else None)
        # The board reports an address first and its open ports later, so a host comes more
        # than once. The service's own hook for hosts only adds.
        return self._launch(live, lambda on_host, **hooks: self._run_net(
            boards, board, plan, seconds,
            on_host=lambda host: self._put_host(live, host), **hooks))

    def _begin_on_board(self, port: str, label: str, command: str,
                        targets: list[str] | None = None, *,
                        stopped: Callable[[], bool] | None = None,
                        approved: NetScan | None = None) -> tuple[Boards, BoardInfo, _Live]:
        """A new scan of the radio engine that holds the board on *port*. One board takes one
        job at a time. *targets* is what the scan is pointed at, when that is known before the
        board has said anything."""
        board = next((found for found in self.boards() if found.port == port), None)
        if board is None or self._boards is None:
            raise RadioRefused(f"No board that runs Marauder is connected on {port}.")
        with self._lock:
            if stopped is not None and stopped():
                raise ReconStopped()
            if any(live.port == port for live in self._live.values()):
                raise RadioRefused(f"The board on {port} already has a Recon job. Wait for it "
                                   "or stop it.")
            live, _folder = self._begin("radio", label, command, list(targets or []),
                                        board.scanner)
            live.port = port
        bind = getattr(self._boards, "for_job", None)
        consent = (port, approved) if approved is not None else None
        boards = (bind(live.scan.id, count(1), consent=consent, stopped=stopped)
                  if bind else self._boards)
        return boards, board, live

    def _begin(self, engine, label, command, targets, scanner, admitted=None):
        with self._lock:
            if admitted is not None and admitted != self._network_stops:
                raise ReconStopped()
            if len(self._live) >= self._max_running:
                raise ReconBusy(
                    f"{self._max_running} scans are already running. Wait for one or cancel it.")
            if len(self._unsaved) >= MAX_UNSAVED_SCANS:
                raise ReconBusy("Eight scans could not be saved and are kept in memory. Save "
                                "them again, or delete them, before starting another.")
            started = self._now()
            if self._last_started is not None and started <= self._last_started:
                started = self._last_started + timedelta(microseconds=1)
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
            self._last_started = started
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
            self._save_hosts_now_and_then(live)

    def _put_host(self, live: _Live, host: Host) -> None:
        """A host that is new, or one that is known and has changed. It takes the place of the
        record with the same address."""
        with self._lock:
            known = [at for at, old in enumerate(live.scan.hosts) if old.key == host.key]
            if known:
                live.scan.hosts[known[0]] = host
            else:
                live.scan.hosts.append(host)
            self._save_hosts_now_and_then(live)

    def _save_hosts_now_and_then(self, live: _Live) -> None:
        self._save_now_and_then(live, "hosts", lambda: self.store.save(live.scan))

    def _take(self, live: _Live, event_type: str, data: dict) -> bool:
        """One parsed line of a survey's board. True when it was a sighting that was kept.
        What it adds is written to disk now and then."""
        with self._lock:
            kept = live.survey.take(event_type, data, self._now().isoformat()) is not None
            if kept:
                live.sightings_dirty = True
            self._checkpoint_survey(live)
            return kept

    def _checkpoint_survey(self, live: _Live) -> None:
        def write():
            self._save_sightings(live.scan.id, live.survey)
            live.sightings_dirty = False

        with self._lock:
            if live.sightings_dirty:
                self._save_now_and_then(live, "sightings", write)

    def _save_now_and_then(self, live: _Live, what: str, save: Callable[[], None]) -> None:
        """*save* writes what a running scan has found so far, once in an interval, whether the
        last write was made or not. A write the system refuses is tried again a few times with
        a short wait, so a disk that keeps refusing costs those tries once in an interval and
        not at every thing found. One that still fails is said in the log. What was found is
        in memory, so the next attempt has it. A disk that still refuses when the scan ends
        costs nothing found: the end of the scan tries :data:`FINAL_SAVE_TRIES` times and then
        keeps the scan in memory, where it stays until it is saved or the app closes."""
        now = self._clock()
        if now - live.tried_at < HOSTS_SAVE_INTERVAL_S:
            return
        live.tried_at = now
        for attempt in range(PERIODIC_SAVE_TRIES):
            try:
                save()
            except OSError:
                if attempt == PERIODIC_SAVE_TRIES - 1:
                    log.warning("scan %s: %s so far could not be saved", live.scan.id, what,
                                exc_info=True)
                else:
                    time.sleep(PERIODIC_SAVE_PAUSE_S)
            else:
                self._try_unsaved_scans()
                return

    def _save_sightings(self, scan_id: str, survey: SurveyLog | None) -> None:
        if survey is not None:
            self.store.save_sightings(scan_id, survey.sightings, survey.not_kept)

    def _try_unsaved_scans(self) -> list[Scan]:
        """One try for each scan that ended and could not be saved, now that a save of
        another has been made. Nothing waits. Returns the scans that are still not saved."""
        still = []
        for scan_id in list(self._unsaved):
            scan = self._try_unsaved(scan_id)
            if not scan.saved:
                still.append(scan)
        return still

    def _try_unsaved(self, scan_id: str) -> Scan:
        """One try to save a scan that ended and could not be saved. A scan that is saved is no
        longer held. Whatever goes wrong is kept to this scan: it stays held, with the reason,
        and the scan or the close that made the try goes on. The record comes back as it is
        after the try."""
        held = self._unsaved[scan_id]
        saved = replace(held.scan, saved=True, problem="")
        try:
            self._save_sightings(scan_id, held.survey)
            self.store.save(saved)
        except Exception as error:  # noqa: BLE001 -- another scan's save must not end with it
            if not isinstance(error, (OSError, ValueError)):
                log.exception("scan %s: the try to save it again stopped on an error", scan_id)
            held.scan = _not_saved(saved, error)
            return self._copy(held)
        del self._unsaved[scan_id]
        return saved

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
                # results. What the user asked for stays as it was recorded at the start. A
                # board's scan has no targets until the board has printed its own subnet.
                final = replace(
                    result, id=started.id, engine=started.engine, label=started.label,
                    command=started.command or result.command,
                    targets=started.targets or result.targets,
                    started_at=started.started_at, scanner=result.scanner or started.scanner,
                    hosts=result.hosts or started.hosts)
                if final.state not in _ENDED:
                    final.state, final.message = "failed", "The scan ended without a result."
            final.finished_at = self._now().isoformat()
            if final.elapsed_s is None:
                final.elapsed_s = max(0.0, self._clock() - live.began)
            if live.survey is not None and live.survey.status()["dropped"]:
                final.warnings.append(
                    f"The survey is full. It keeps {MAX_SIGHTINGS:,} sightings, and "
                    f"{live.survey.dropped:,} oldest sightings were dropped for newer ones.")
            live.output.close()
            try:
                for attempt in range(FINAL_SAVE_TRIES):
                    try:
                        self._save_sightings(started.id, live.survey)
                        self.store.save(final)
                        self._try_unsaved_scans()
                        break
                    except OSError as error:
                        if attempt == FINAL_SAVE_TRIES - 1:
                            # On disk it is still "running", with no thread: it would read back
                            # as interrupted, with the hosts of the last save during the run.
                            # What the scan found is kept here instead, as it ended.
                            log.exception("scan %s: the result could not be saved", started.id)
                            self._unsaved[started.id] = _Unsaved(
                                _not_saved(final, error), live.survey)
                        else:
                            time.sleep(FINAL_SAVE_PAUSE_S)
            finally:
                self._live.pop(started.id, None)
                self.store.mark_live(self._live)

    @staticmethod
    def _copy(held: _Live | _Unsaved) -> Scan:
        return replace(held.scan, hosts=list(held.scan.hosts))

    def active_surveys(self) -> dict[str, str]:
        with self._lock:
            return {key: mode for key, live in self._live.items()
                    if live.scan.engine == "radio" and live.scan.state == "running"
                    for mode in ("wifi", "bluetooth")
                    if live.scan.command == radio.MODES[mode].command}

    def exists(self, scan_id: str) -> bool:
        """Whether there is a scan of this ID: on disk, or held because it could not be saved."""
        return (isinstance(scan_id, str) and bool(SCAN_ID_RE.fullmatch(scan_id))
                and (scan_id in self._unsaved
                     or (self.store.root / scan_id / "scan.json").is_file()))

    def get(self, scan_id: str) -> tuple[Scan, dict | None]:
        """A running scan with its hosts and progress so far, a scan that ended and could not
        be saved as it ended, or a saved one from disk."""
        # Reads of the store hold the lock its writers hold: on Windows a file that is open
        # for reading cannot be replaced, and a save would fail.
        with self._lock:
            live = self._live.get(scan_id)
            if live is not None:
                return self._copy(live), live.progress
            unsaved = self._unsaved.get(scan_id)
            if unsaved is not None:
                return self._copy(unsaved), None
            return self.store.load(scan_id), None

    def sightings(self, scan_id: str) -> tuple[list[Sighting], int]:
        """What a survey saw, so far or in all, and how many rows it could not keep. A scan
        that is no survey has none."""
        with self._lock:
            held = self._live.get(scan_id) or self._unsaved.get(scan_id)
            if held is None:
                return self.store.load_sightings(scan_id)
            return _seen(held)

    def kept(self) -> tuple[list[tuple[Scan, list[Sighting]]], list[str]]:
        """Every scan that has ended, newest first, with its hosts and its sightings, and the
        IDs of the scans whose files could not be read. A scan held because it could not be
        saved is among them whether its folder is still there or not."""
        with self._lock:
            found, unreadable = [], []
            on_disk = {scan.id for scan in self.store.list()}
            for scan_id in sorted(on_disk | set(self._unsaved), reverse=True):
                if scan_id in self._live:
                    continue
                unsaved = self._unsaved.get(scan_id)
                if unsaved is not None:
                    found.append((self._copy(unsaved), _seen(unsaved)[0]))
                    continue
                try:
                    found.append((self.store.load(scan_id), self.store.load_sightings(scan_id)[0]))
                except (OSError, ValueError):
                    unreadable.append(scan_id)
            found.sort(key=lambda entry: (entry[0].id[:15], entry[0].started_at or "",
                                          entry[0].id), reverse=True)
            return found, unreadable

    def list(self) -> list[Scan]:
        """Every kept scan, newest first, without hosts. A scan held because it could not be
        saved is listed whether its folder is still there or not."""
        with self._lock:
            listed = {scan.id: scan for scan in self.store.list()}
            listed.update((scan_id, replace(held.scan, hosts=[]))
                          for scan_id, held in self._unsaved.items())
            return sorted(listed.values(),
                          key=lambda scan: (scan.id[:15], scan.started_at or "", scan.id),
                          reverse=True)

    def read_output(self, scan_id: str, offset: int) -> tuple[str, int, bool]:
        """Output text from a byte offset, where to read from next, and whether it is complete."""
        with self._lock:
            running = scan_id in self._live
            text, following = self.store.read_output(scan_id, offset)
        return text, following, not running

    def cancel(self, scan_id: str) -> bool:
        """Ask a running scan to stop. False when it is not running."""
        with self._lock:
            live = self._live.get(scan_id)
            if live is None:
                return False
            live.cancel.set()
            if live.cancel_hook is not None:
                live.cancel_hook()
            return True

    def cancel_all(self) -> None:
        with self._lock:
            self._network_stops += 1
            for live in self._live.values():
                live.cancel.set()
                if live.cancel_hook is not None:
                    live.cancel_hook()

    def cancel_network(self) -> list[str]:
        """Ask every running scan that probes the network to stop, as STOP ALL does. A radio
        job is left to its board's own stop. A scan admitted and not started yet is not started
        (see :meth:`admit`). Gives the IDs of the scans asked."""
        with self._lock:
            self._network_stops += 1
            asked = [scan_id for scan_id, live in self._live.items()
                     if live.scan.engine in NETWORK_ENGINES]
            for scan_id in asked:
                self.cancel(scan_id)
            return asked

    def save_again(self, scan_id: str) -> Scan | None:
        """One try to save a scan that ended and could not be saved. Gives its record, saved or
        not, or None when the service holds no such scan."""
        with self._lock:
            return self._try_unsaved(scan_id) if scan_id in self._unsaved else None

    def close(self) -> None:
        """Try once more to save each scan that could not be saved, as the app closes. What
        still cannot be saved is said in the log, and is lost with the app."""
        with self._lock:
            for scan in self._try_unsaved_scans():
                log.warning("scan %s: the result could not be saved when the app closed", scan.id)

    def delete(self, scan_id: str) -> None:
        with self._lock:
            if scan_id in self._live:
                raise ReconBusy("The scan is still running. Cancel it first.")
            try:
                self.store.delete(scan_id)
            except FileNotFoundError:
                # A scan that could not be saved may have lost its folder to something else.
                # It is still the person's to delete.
                if scan_id not in self._unsaved:
                    raise
            self._unsaved.pop(scan_id, None)

    def import_xml(self, data: bytes, label: str) -> Scan:
        return self.store.import_xml(data, label, self._now())
