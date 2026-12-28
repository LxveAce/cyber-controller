"""Owned loopback servers and work that must finish before desktop teardown."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from src.core import tool_process
from src.core.lifecycle import ScopeClosedError, dispatch_owned

if TYPE_CHECKING:
    from src.ui.web.update_runtime import WebRuntimeCleanup

log = logging.getLogger(__name__)

# Close gives work that is safe to stop (a crack, a macro, a tool install) this long to end.
STOP_WAIT_SECONDS = 10.0
# Interrupting a write to a device can leave it unable to boot, so close waits for a flash to
# finish. This is the ceiling on that wait.
FLASH_WAIT_SECONDS = 15 * 60.0

_UNNAMED_WORK = "background work"


@dataclass(frozen=True)
class CloseWork:
    kind: str
    target: str
    phase: str
    consequence: str
    stoppable: bool
    relation: str = "on"
    #: The engine's key for the job, or "" while no tool of its has a port.
    job: str = ""


@dataclass(frozen=True)
class CloseDecision:
    may_close: bool
    work: tuple[CloseWork, ...]
    error: str = ""
    requested: bool = False
    waiting: bool = False


@dataclass(frozen=True)
class TrackedWork:
    label: str
    must_finish: bool
    kind: str
    target: str
    relation: str = "on"
    #: The id its route gave the job, which the engine knows it by too.
    job: str = ""


def close_work_facts(kind: str, phase: str) -> tuple[str, bool]:
    if kind == "qFlipper backup":
        return "The backup folder would be left incomplete.", False
    if kind == "OS image":
        if phase in ("writing", "read-back"):
            return "The drive may be incomplete and need another write.", False
        return "This work can stop before writing to the drive.", True
    if phase in ("writing", "unknown"):
        if kind == "erase":
            return "The erase may still be running on the chip.", False
        return "The board may be left without working firmware.", False
    return "This work can stop before writing to the board.", True


def reviewed_writes(rows: Any) -> frozenset[str]:
    """The jobs that a page's review of ending work showed as writing.

    A job in an unknown phase was not shown to write, and a row that cannot be read names
    nothing: neither lets a write be cut."""
    if not isinstance(rows, list):
        return frozenset()
    return frozenset(row["job"] for row in rows
                     if isinstance(row, dict) and row.get("phase") == "writing"
                     and isinstance(row.get("job"), str) and row["job"])


class FallbackClose:
    """A safe notification can arrive before the request that triggered it has replied."""

    def __init__(self):
        self.safe = threading.Event()
        self._lock = threading.Lock()
        self._pending = 0
        self.active = True

    def begin_reply(self) -> bool:
        with self._lock:
            if not self.active:
                return False
            self._pending += 1
            return True

    def finish_reply(self) -> None:
        with self._lock:
            self._pending -= 1

    def take_shutdown(self) -> bool:
        with self._lock:
            if not self.active or self._pending or not self.safe.is_set():
                return False
            self.active = False
            return True

    def disarm(self) -> None:
        with self._lock:
            self.active = False


class DesktopCloseHold:
    """The desktop runtime's single answer about closing and its admission fence."""

    def __init__(self, active: Callable[[], tuple[CloseWork, ...]],
                 begin_close: Callable[[], None],
                 before_request: Callable[[], list[str]] = lambda: [],
                 wait: Callable[[], None] | None = None,
                 stop_now: Callable[[frozenset[str]], None] = lambda reviewed: None):
        self._active = active
        self._begin_close = begin_close
        self._before_request = before_request
        self._wait = wait
        self._stop_now = stop_now
        self._lock = threading.Lock()
        self._started = False
        self._error = ""
        self._requested = False
        self._stopped: tuple[CloseWork, ...] = ()
        self._wait_started = False
        self._forced = False
        # Avoid duplicate close requests. The window resets this flag if it can't close.
        self._window_closing = False
        self._has_window = False
        self._on_safe: Callable[[], None] = lambda: None
        self._on_error: Callable[[], None] = lambda: None

    def on_safe(self, callback: Callable[[], None]) -> None:
        self._on_safe = callback
        self._has_window = True

    def on_fallback_safe(self, callback: Callable[[], None]) -> None:
        """The browser may quit its server without acquiring native window controls."""
        self._on_safe = callback

    @property
    def has_window(self) -> bool:
        """Whether a window has given the hold its close. The browser launch has none."""
        return self._has_window

    def on_error(self, callback: Callable[[], None]) -> None:
        self._on_error = callback

    def _begin(self) -> None:
        if self._started:
            return
        self._error = ""
        try:
            self._begin_close()
        except Exception as exc:
            self._error = str(exc)
        else:
            self._started = True

    def status(self) -> CloseDecision:
        with self._lock:
            return self._decision()

    def _decision(self) -> CloseDecision:
        active = self._active()
        return CloseDecision(self._forced or self._started and not active and not self._error,
                             active + self._stopped, self._error, self._requested,
                             self._wait_started)

    def request(self) -> CloseDecision:
        """The window's own close asks. Told no, the window stays open and is told again later."""
        with self._lock:
            answer = self._request()
            self._window_closing = answer.may_close
            return answer

    def quit(self) -> CloseDecision:
        """request(), asked from a page: when the window may close, it is told to, once."""
        with self._lock:
            answer = self._request()
            close = answer.may_close and self._tell_window()
        # The window's close asks the hold again, from the window's own thread.
        if close:
            self._on_safe()
        return answer

    def _tell_window(self) -> bool:
        """Mark the window's close under way. True when the window has yet to be told."""
        tell = not self._window_closing
        self._window_closing = True
        return tell

    def _request(self) -> CloseDecision:
        if self._forced:
            return self._decision()
        stopped = self._before_request() or []
        self._stopped += tuple(CloseWork("OS image", target, "stopped",
                                         "Nothing was written to this drive.", True)
                               for target in stopped)
        if not self._active() and not self._stopped:
            if self._started:
                self._error = ""
            else:
                self._begin()
        answer = self._decision()
        self._requested = not answer.may_close
        return self._decision()

    def dismiss(self) -> CloseDecision:
        with self._lock:
            if not self._wait_started:
                self._requested = False
            if not self._started:
                self._stopped = ()
            return self._decision()

    def close_when_safe(self) -> CloseDecision:
        with self._lock:
            if self._forced:
                return self._decision()
            self._requested = True
            self._stopped = ()
            self._begin()
            if self._started and not self._wait_started:
                self._error = ""
            if self._wait is not None and not self._wait_started and not self._error:
                self._wait_started = True
                threading.Thread(target=self._wait_and_report, name="cc-desktop-close-wait",
                                 daemon=True).start()
            return self._decision()

    def end_now(self, reviewed: frozenset[str] = frozenset()) -> CloseDecision:
        """Close without waiting for work to be safe. Only the writes of the *reviewed* jobs may
        be cut: any other goes on, and teardown waits for it."""
        with self._lock:
            if self._forced:
                return self._decision()
            self._requested = True
            self._stopped = ()
            self._begin()
            try:
                self._stop_now(reviewed)
            except Exception as exc:
                self._error = str(exc)
            self._forced = True
            notify = self._tell_window()
            answer = self._decision()
        if notify:
            self._on_safe()
        return answer

    def _wait_and_report(self) -> None:
        try:
            self._wait()
        except Exception as exc:
            with self._lock:
                self._wait_started = False
                if not self._forced:
                    self._error = str(exc)
                    notify = True
                else:
                    notify = False
            if notify:
                self._on_error()
        else:
            with self._lock:
                self._wait_started = False
                notify = self._tell_window()
            if notify:
                self._on_safe()


def tracked_board_work(tracker, engine) -> tuple[CloseWork, ...]:
    """Join dispatch reservations to the board engine's current write phase.

    A row's key lets End cut that write, so a reservation takes a key only from the hold with
    its own job id, and only when no other reservation has that id. A shared port proves
    nothing: a job lets go of its port before its last event is sent, and another can hold it
    by then. Otherwise the hold and the reservation are a row each."""
    holds = list(engine.close_work())
    entries = [entry for entry in tracker.snapshot() if entry.must_finish]
    jobs = [entry.job for entry in entries]
    result = []
    for entry in entries:
        kind, target = entry.kind, entry.target
        own = entry.job and jobs.count(entry.job) == 1
        row = next((hold for hold in holds if own and hold["id"] == entry.job), None)
        if row:
            holds.remove(row)
        phase = ("writing" if row["writing"] else "reading") if row else "unknown"
        if row and row["over"]:
            phase = "unknown"
        consequence, stoppable = close_work_facts(kind, phase)
        result.append(CloseWork(kind, target, phase, consequence, stoppable, entry.relation,
                                row["key"] if row else ""))
    for row in holds:
        phase = "unknown" if row["over"] else "writing" if row["writing"] else "reading"
        kind = row["kind"] or "board work"
        consequence, stoppable = close_work_facts(kind, phase)
        result.append(CloseWork(kind, row["port"], phase, consequence, stoppable, job=row["key"]))
    return tuple(result)


def os_close_work(service) -> tuple[CloseWork, ...]:
    return tuple(CloseWork("OS image", row["target"], row["phase"],
                           *close_work_facts("OS image", row["phase"]))
                 for row in service.close_work())


class DesktopCleanupError(RuntimeError):
    """An old desktop runtime has not fully stopped; starting another would duplicate it."""

    def __init__(self, *args, cleanup_owner=None, secondary_errors=()):
        super().__init__(*args)
        self.cleanup_owner = cleanup_owner
        self.secondary_errors = tuple(secondary_errors[:8])

    def retry_cleanup(self):
        if self.cleanup_owner is None:
            raise RuntimeError("this cleanup error has no retry owner")
        return self.cleanup_owner.close()


def cleanup_owner_from(error):
    """Find the nearest cleanup owner along an exception's cause and context chain."""
    for _ in range(8):
        if error is None:
            return None
        if isinstance(error, DesktopCleanupError) and error.cleanup_owner is not None:
            return error.cleanup_owner
        error = error.__cause__ if error.__cause__ is not None else error.__context__
    return None


def _raise_control(primary, carrier):
    """Re-raise a control exception with the carrier placed in front of its existing chain."""
    carrier.__cause__ = primary.__cause__
    carrier.__context__ = primary.__context__
    carrier.__suppress_context__ = primary.__suppress_context__
    raise primary from carrier


def raise_cleanup_failure(owner, errors, message):
    """Raise one error that says why cleanup stopped and keeps the owner for a retry.

    A control exception stays the primary.
    """
    primary = next((error for error in errors if not isinstance(error, Exception)), errors[0])
    carrier = DesktopCleanupError(f"{message}: {primary}", cleanup_owner=owner,
                                  secondary_errors=errors)
    if not isinstance(primary, Exception):
        _raise_control(primary, carrier)
    raise carrier from primary


def close_preserving_primary(owner, primary=None):
    """Use in factory rollback/finally: successful cleanup leaves the active exception untouched."""
    try:
        owner.close()
    except BaseException as cleanup_error:
        if primary is None:
            raise
        if isinstance(primary, Exception) and not isinstance(cleanup_error, Exception):
            raise_cleanup_failure(owner, (primary, cleanup_error),
                                  "runtime cleanup did not complete")
        carrier = DesktopCleanupError(f"runtime cleanup did not complete: {cleanup_error}",
                                      cleanup_owner=owner, secondary_errors=(cleanup_error,))
        if not isinstance(primary, Exception):
            _raise_control(primary, carrier)
        raise carrier from primary


class WorkTracker:
    """Reserve background work before dispatch, so close can wait for it and name what is left.

    Work that must not be interrupted, such as a flash, is reserved with ``must_finish=True``.
    """

    def __init__(self) -> None:
        # Reentrant, so that reserve_write can make its mark in the same hold as the note.
        self._condition = threading.Condition(threading.RLock())
        self._active: list[TrackedWork] = []
        self._closing = False

    def reserve(self, label: str = _UNNAMED_WORK, *,
                must_finish: bool = False, kind: str = "work",
                target: str = "", relation: str = "on", job: str = "") -> Callable[[], None]:
        """Note work the close waits for, and give the call that lets it go. Work that must
        finish and writes no board, such as a backup, is reserved here with ``must_finish``."""
        release, _live = self._reserve(
            TrackedWork(label, must_finish, kind, target or label, relation, job))
        return release

    def reserve_write(self, label: str, *, kind: str, target: str,
                      relation: str = "on") -> tuple[Callable[[], None], tool_process.WriteMark]:
        """Note a board write that must finish, and make the mark its tool is started with.

        The close reads this note, so the mark is made with it under one hold of the lock: a
        close cannot land between them. The mark is live until the release is called, and is
        good for the start of one tool.

        Raises:
            ScopeClosedError: the app is closing; no mark is made.
        """
        entry = TrackedWork(label, True, kind, target or label, relation)
        with self._condition:
            release, live = self._reserve(entry)
            return release, tool_process._write_mark(
                f"{entry.kind} {entry.relation} {entry.target}", live)

    def _reserve(self, entry: TrackedWork) -> tuple[Callable[[], None], Callable[[], bool]]:
        """Note *entry*, and give the call that lets it go and the call that says it has not
        been let go of yet."""
        released = False

        def release() -> None:
            nonlocal released
            with self._condition:
                if not released:
                    released = True
                    self._active.remove(entry)
                    self._condition.notify_all()

        with self._condition:
            if self._closing:
                raise ScopeClosedError("web runtime is closing")
            self._active.append(entry)
        return release, lambda: not released

    def snapshot(self) -> tuple[TrackedWork, ...]:
        with self._condition:
            return tuple(self._active)

    def dispatch(self, start: Callable[[Callable[[], None]], Any], work: Callable[[], None],
                 label: str = _UNNAMED_WORK, *, must_finish: bool = False,
                 kind: str = "work", target: str = "", relation: str = "on",
                 job: str = "") -> Any:
        return dispatch_owned(start, work, self.reserve(
            label, must_finish=must_finish, kind=kind, target=target, relation=relation, job=job))

    def close(self, timeout: float, must_finish_timeout: float | None = None) -> None:
        """Refuse new work, then wait for what is running.

        Work gets ``timeout`` seconds to end. While work that must finish is still running, the
        limit is ``must_finish_timeout`` instead (the same as ``timeout`` when not given). Raises
        TimeoutError naming whatever is still running when the limit passes.
        """
        if must_finish_timeout is None:
            must_finish_timeout = timeout
        started = time.monotonic()
        with self._condition:
            self._closing = True
            if self._active:
                log.info("Waiting for %s to finish before closing", self._running())
            while self._active:
                limit = (
                    must_finish_timeout if any(row.must_finish for row in self._active) else timeout
                )
                remaining = started + limit - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"still running after the close wait: {self._running()}")
                self._condition.wait(remaining)

    def _running(self) -> str:
        return ", ".join(sorted(row.label for row in self._active))


class OwnedWebServer:
    """Bind once on loopback, retain the real port, and own the server thread and app cleanup.

    ``build(port)`` returns an app and the runtime that owns what the app uses. The factory must
    clean up any partially constructed resources if it raises. No GUI or device access lives here.
    """

    def __init__(self, build: Callable[[int], tuple[Any, WebRuntimeCleanup]], *, port: int = 0):
        from werkzeug.serving import make_server

        self._ready, self._finished = threading.Event(), threading.Event()
        self._stop_requested = threading.Event()
        self._thread: threading.Thread | None = None
        self._failure: BaseException | None = None
        self._closed = False
        self._launch_attempted = False
        self._thread_done = False
        self._listener_closed = False
        self._runtime_done = False
        self._runtime: WebRuntimeCleanup | None = None
        # Whether the build gave no runtime. What it left behind has tried to close once already.
        self._build_failed = False
        self._close_lock = threading.Lock()
        try:
            self._server = make_server("127.0.0.1", port, lambda environ, start: (), threaded=True)
        except SystemExit:
            # Werkzeug exits on a busy port. Return control to the launcher's error handling.
            raise OSError(f"Could not listen on 127.0.0.1 port {port}. Try --port 0.") from None
        self.port = self._server.server_port
        try:
            app, self._runtime = build(self.port)
            self._server.app = app
        except BaseException as original:
            # The factory may not return, but its runtime owner must survive alongside our socket.
            # One that returned just before an interrupt has already given it.
            if self._runtime is None:
                self._build_failed = True
                self._runtime = cleanup_owner_from(original)
            close_preserving_primary(self, original)
            raise
        original_service_actions = self._server.service_actions

        def serving() -> None:
            self._ready.set()
            original_service_actions()

        self._server.service_actions = serving

    def start(self) -> None:
        if self._thread is not None or self._closed:
            raise RuntimeError("desktop server cannot be started twice")

        def run() -> None:
            try:
                if not self._stop_requested.is_set():
                    self._server.serve_forever(poll_interval=0.05)
            except BaseException as exc:
                self._failure = exc
                log.exception("Desktop web server stopped unexpectedly")
            finally:
                self._finished.set()

        try:
            self._thread = threading.Thread(target=run, name="cc-desktop-web", daemon=True)
            self._launch_attempted = True
            self._thread.start()
        except BaseException as original:
            close_preserving_primary(self, original)
            raise

    def wait_ready(self, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while not self._finished.is_set() and time.monotonic() < deadline:
            if self._ready.wait(min(0.05, max(0, deadline - time.monotonic()))):
                return not self._finished.is_set()
        return False

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def app(self):
        return self._server.app

    @property
    def failure(self) -> BaseException | None:
        """The error that ended the serving thread on its own, or None while it has not failed."""
        return self._failure

    def close(self) -> None:
        """Stop admission/listening, drain the app, and release only this runtime's resources.

        A call the runtime's ``in_callback`` knows of cannot ask for it. It is refused with a
        ``RuntimeError`` before anything has changed."""
        runtime = self._runtime
        # Asked before the lock, which a close under way holds while it waits for this very call.
        if not self._closed and runtime is not None and runtime.in_callback():
            raise RuntimeError("the desktop server cannot close from inside a callback or a "
                               "request its close would wait for")
        with self._close_lock:
            if self._closed:
                return
            if self._thread is threading.current_thread():
                raise DesktopCleanupError("a desktop server cannot join its own serving thread",
                                          cleanup_owner=self)
            self._stop_requested.set()
            errors = []
            # A runtime that a failed build left has tried its fences in a close of its own. It
            # tries again in the one below, once the listener is closed, and not here as well.
            if runtime is not None and not self._build_failed:
                try:
                    runtime.begin_close()
                except BaseException as exc:
                    errors.append(exc)
            try:
                if self.alive:
                    if not self._ready.wait(5) and self.alive:
                        raise TimeoutError("desktop server did not enter its serving loop")
                    if self.alive:
                        self._server.shutdown()
            except BaseException as exc:
                errors.append(exc)
            if not self._listener_closed:
                try:
                    self._server.server_close()
                    self._listener_closed = True
                except BaseException as exc:
                    errors.append(exc)
            if not self._thread_done:
                try:
                    if self._thread is not None and self._launch_attempted:
                        # A native thread can start before ident or is_alive reflects it.
                        self._thread.join(5)
                        if self.alive:
                            raise TimeoutError("desktop server thread did not stop")
                    self._thread_done = True
                except BaseException as exc:
                    errors.append(exc)
            if not self._runtime_done:
                try:
                    if runtime is not None:
                        runtime.close()
                    self._runtime_done = True
                except BaseException as exc:
                    errors.append(exc)
            if errors:
                raise_cleanup_failure(self, errors, "desktop runtime cleanup did not complete")
            self._closed = True
