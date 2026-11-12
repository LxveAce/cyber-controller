r"""Run slow tool jobs off the HTTP request thread, one worker per job. The injected worker owns
all I/O. State survives a page refresh but ends on server restart. Bound progress lines and
errors and prune only completed jobs beyond the retention count. Never prune active jobs or
their reservations.

Use opaque job IDs. Reading, cancelling or retrieving a result requires the original
authenticated session ID and credential generation. One writer owns each canonical
destination, with case folded on Windows. Conflicts return 409.

Jobs move from queued to running and end as succeeded, failed or cancelled. Call
begin_commit() before irreversible publication. It atomically raises JobCancelled for pending
cancellation or refuses later cancellation. Only JobCancelled means cancelled. A normal
return succeeds and other exceptions report failure with their message, even if cancellation
was requested.
"""

from __future__ import annotations

import json
import math
import threading
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Callable, Deque, Optional

from .tool_bundle import canonical_dest

#: Job lifecycle states. ``queued``/``running`` are active; the rest are terminal (exactly one).
QUEUED = "queued"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELLED = "cancelled"
_TERMINAL = frozenset({SUCCEEDED, FAILED, CANCELLED})

DEFAULT_LOG_LINES = 500       #: retained log lines per job (a ring buffer; older lines drop)
MAX_LINE_CHARS = 2000         #: per-line cap so one giant line can't blow memory
MAX_ERROR_CHARS = 2000        #: per-error cap
MAX_PHASE_CHARS = 200         #: max phase-label length; a longer label is rejected, never truncated
MAX_RESULT_BYTES = 8192       #: cap on the JSON-serialized worker result retained per job
MAX_RESULT_FIELDS = 32        #: max number of fields in a result envelope (checked BEFORE any copy/serialize)
MAX_RESULT_KEY_CHARS = 128    #: max length of a result-envelope field name
MAX_RESULT_VALUE_CHARS = 2048  #: max length of a result-envelope string value (a path, a version, a hash)
MAX_PROGRESS_COUNT = 2 ** 53 - 1  #: largest safe integer in JavaScript
DEFAULT_MAX_TERMINAL = 200    #: retained terminal jobs (older ones pruned; active jobs never pruned)

#: Prebuilt (no allocation on the failure path) diagnostics for a result that can't be retained as-is.
_RESULT_DROPPED_INVALID = '{"result_dropped": "worker result was not a valid tool-result envelope"}'
_RESULT_DROPPED_TOO_LARGE = f'{{"result_dropped": "worker result exceeded {MAX_RESULT_BYTES} bytes"}}'
# The worker finished before formatting was interrupted. Only the result is unavailable.
_RESULT_DROPPED_INTERRUPTED = '{"result_dropped": "worker succeeded; result formatting was interrupted"}'
#: Report cleanup failure without exposing exception text or changing the job outcome.
_FINALIZER_FAILED_NOTE = ("[cleanup] post-job cleanup failed; this install destination may remain reserved "
                          "until the service restarts")


def _as_result_envelope(result: object) -> "tuple[bool, Optional[dict]]":
    """Return (ok, cleaned) for None or a flat mapping of bounded primitives. Check
    MAX_RESULT_FIELDS before copying or iterating to bound work. Require string keys and
    exact built-in values (str, JS-safe int, finite float, bool or None). Subclasses can
    retain mutable attributes. Reject nested containers and oversize values so JSON stays
    bounded and browser numbers stay exact.
    """
    if result is None:
        return True, None
    if type(result) is not dict or len(result) > MAX_RESULT_FIELDS:
        return False, None
    clean: dict = {}
    for k, v in result.items():
        if type(k) is not str or len(k) > MAX_RESULT_KEY_CHARS:
            return False, None
        tv = type(v)
        if v is None or tv is bool:
            clean[k] = v
        elif tv is int:
            if not (-MAX_PROGRESS_COUNT <= v <= MAX_PROGRESS_COUNT):
                return False, None                         # outside JS-safe integer range
            clean[k] = v
        elif tv is float:
            if not math.isfinite(v):
                return False, None                         # JSON excludes NaN and infinity.
            clean[k] = v
        elif tv is str:
            if len(v) > MAX_RESULT_VALUE_CHARS:
                return False, None
            clean[k] = v
        else:
            return False, None                             # nested container / subtype / other -> reject
    return True, clean


def _bounded_result_json(result: object) -> str:
    """Store standard JSON so each result call returns a fresh copy. Use allow_nan=False for
    browser compatibility. Fall back to a bounded diagnostic on any error, including invalid
    shape, nonfinite numbers, size limits or serializer failures. Never let a bad result
    prevent release of the destination.
    """
    try:
        ok, envelope = _as_result_envelope(result)
        if not ok:
            return _RESULT_DROPPED_INVALID
        s = json.dumps(envelope, allow_nan=False)
    except Exception:  # noqa: BLE001 — normalization must NEVER raise into the terminal path (J7)
        return _RESULT_DROPPED_INVALID
    return s if len(s) <= MAX_RESULT_BYTES else _RESULT_DROPPED_TOO_LARGE


class JobConflict(RuntimeError):
    """Raised by :meth:`JobRegistry.start` when the destination already has an active job."""


class JobLaunchError(RuntimeError):
    """Raised by :meth:`JobRegistry.start` when the worker thread could not be launched."""


class JobCancelled(RuntimeError):
    """Raised only when the worker stops for a cancellation request before committing."""


def _cap(text: str, limit: int) -> str:
    text = str(text)
    return text if len(text) <= limit else text[:limit] + "…[truncated]"


_UNRENDERABLE_ERROR = "<error message was not renderable>"   #: fixed fallback when an error can't be formatted


def _safe_error_text(exc: BaseException, prefix: str = "") -> str:
    """Format an exception message that CANNOT raise. A pathological ``__str__`` (one that itself raises, or
    returns a ``str`` subclass whose own ``__str__``/``__len__`` raises) must not escape the terminal-failure
    path and strand the destination reservation. ALL conversion, the exact-``str`` check and the length cap
    happen inside one guard; a non-exact result or any raise falls back to a fixed message. Bounded by
    ``MAX_ERROR_CHARS``."""
    fallback = f"{prefix}: {_UNRENDERABLE_ERROR}" if prefix else _UNRENDERABLE_ERROR
    try:
        msg = f"{prefix}: {exc}" if prefix else str(exc)
        if type(msg) is not str:            # a str subclass could re-enter a raising __str__/__len__ below
            return fallback
        return msg if len(msg) <= MAX_ERROR_CHARS else msg[:MAX_ERROR_CHARS] + "…[truncated]"
    except Exception:  # noqa: BLE001 — a broken __str__/__len__ must never break cleanup
        return fallback


def _clean_counter(value: object) -> Optional[int]:
    """Accept only plain ints in [0, MAX_PROGRESS_COUNT] for exact browser values. Return None
    for no update or invalid input, including bool and int subclasses that could retain
    mutable attributes.
    """
    if type(value) is not int or not (0 <= value <= MAX_PROGRESS_COUNT):
        return None
    return value


def _classify_phase(phase: object) -> "tuple[bool, Optional[str]]":
    """Return (True, None) for None or a plain empty string to keep the phase and accept
    counters. Return (True, phase) for plain strings of 1..MAX_PHASE_CHARS. Otherwise return
    (False, None) and discard counters to avoid assigning them to the wrong phase. Truncation
    could merge distinct names. Check exact type before equality so subclasses cannot retain
    mutable state and foreign comparisons cannot fake the sentinel or raise.
    """
    if phase is None:
        return True, None
    if type(phase) is not str:
        return False, None          # non-exact/foreign object: malformed, never invoke its __eq__
    if phase == "":
        return True, None           # exact empty string = the no-change sentinel
    return (True, phase) if len(phase) <= MAX_PHASE_CHARS else (False, None)


Emit = Callable[[str, Optional[int], Optional[int], Optional[str]], None]
ShouldCancel = Callable[[], bool]
BeginCommit = Callable[[], None]
#: Call begin_commit before publishing. Only JobCancelled means cancellation. Results are
#: available through JobRegistry.result and stay out of public snapshots.
Worker = Callable[[Emit, ShouldCancel, BeginCommit], object]


class DispatchOwnership:
    """Track who owns on_finish even when start() raises. Registration sets ``registered``
    before thread creation. The registry then runs cleanup exactly once on worker exit or
    launch failure. A control exception can escape after the worker enters, so relying on
    normal return could release resources twice. Only a conflict or failure before
    registration leaves registered=False and cleanup with the caller.
    """

    __slots__ = ("registered",)

    def __init__(self) -> None:
        self.registered = False


@dataclass
class _Job:
    job_id: str
    tool: str
    dest_key: str          # the canonical destination key (one writer per key)
    owner: str
    state: str = QUEUED
    phase: str = ""
    completed: Optional[int] = None
    total: Optional[int] = None
    error: str = ""
    result_json: str = "null"   # the bounded, JSON-serialized worker result (see _bounded_result_json)
    log: Deque[str] = field(default_factory=lambda: deque(maxlen=DEFAULT_LOG_LINES))
    on_finish: Optional[Callable[[], None]] = None   # cleanup run ONCE at the terminal transition
    _cancel: bool = False
    _committing: bool = False
    _finalized: bool = False
    _entered: bool = False    # The worker claims ownership on entry.
    _revoked: bool = False    # A late worker must leave a finalized job alone.

    def snapshot(self) -> dict:
        """A JSON-serializable, owner-free view for the status endpoint / an event payload. Excludes
        ``result`` (fetched separately by the owner) so a worker result is never broadcast on an event."""
        return {
            "job_id": self.job_id,
            "tool": self.tool,
            "state": self.state,
            "phase": self.phase,
            "completed": self.completed,
            "total": self.total,
            "error": self.error,
            "log": list(self.log),
            "active": self.state not in _TERMINAL,
        }


class JobRegistry:
    """Thread-safe registry of tool jobs. One shared instance drives the async Get-tools routes."""

    def __init__(self, log_lines: int = DEFAULT_LOG_LINES,
                 max_terminal: int = DEFAULT_MAX_TERMINAL) -> None:
        # Require finite retention and room for at least one log line and one completed job so
        # a reconnect can see the last outcome.
        if not isinstance(log_lines, int) or isinstance(log_lines, bool) or log_lines < 1:
            raise ValueError(f"log_lines must be a positive int, got {log_lines!r}")
        if not isinstance(max_terminal, int) or isinstance(max_terminal, bool) or max_terminal < 1:
            raise ValueError(f"max_terminal must be a positive int, got {max_terminal!r}")
        self._log_lines = log_lines
        self._max_terminal = max_terminal
        self._jobs: "OrderedDict[str, _Job]" = OrderedDict()
        self._active_dest: dict[str, str] = {}   # canonical dest_key -> job_id (only ACTIVE jobs)
        self._lock = threading.Lock()

    def start(self, tool: str, dest_key: str, owner: str, worker: Worker,
              on_finish: Optional[Callable[[], None]] = None,
              ownership: Optional["DispatchOwnership"] = None) -> str:
        """Return an opaque job ID for the canonical destination. JobConflict leaves cleanup
        with the caller. A launch failure before worker entry marks the job failed and
        releases its reservation before raising JobLaunchError.

        Registration sets ownership.registered before launch. From then on the registry runs
        on_finish exactly once on every terminal path, including cancellation before entry
        and launch failure. Callers must never release again, even if a control exception
        escapes after entry.

        The callback runs under the registry lock. Keep it fast and never reenter the
        registry. Ordinary callback exceptions are swallowed. Control exceptions are noted
        and raised again.
        """
        key = canonical_dest(dest_key)
        with self._lock:
            if key in self._active_dest:
                raise JobConflict(f"an install for {tool!r} is already running")
            job = _Job(job_id=uuid.uuid4().hex, tool=tool, dest_key=key, owner=owner, on_finish=on_finish)
            job.log = deque(maxlen=self._log_lines)
            self._jobs[job.job_id] = job
            self._active_dest[key] = job.job_id
            if ownership is not None:
                # The registry owns cleanup even if launch raises. The caller must not release
                # twice.
                ownership.registered = True
        try:
            threading.Thread(target=self._run, args=(job.job_id, worker),
                             name=f"tool-job-{tool}", daemon=True).start()
        except BaseException as exc:  # noqa: BLE001 — control exceptions too (R-DL2): must not strand
            with self._lock:
                already_terminal = job.state in _TERMINAL
                entered = job._entered
                if not already_terminal and not entered:
                    # Revoke before cleanup so a delayed worker cannot run after we release
                    # the reservation. Count failed launches toward terminal retention too.
                    job._revoked = True
                    job.state = FAILED
                    try:
                        job.error = _safe_error_text(exc, "could not start the install thread")
                    except BaseException as fmt_control:  # noqa: BLE001 — R-DL7: format itself interrupted by a
                        # control signal. Use a fixed diagnostic and preserve the interruption
                        # if cleanup also raises.
                        job.error = _UNRENDERABLE_ERROR
                        self._finish_preserving(job, fmt_control)
                        raise
                    if isinstance(exc, Exception):
                        self._finish_locked(job)
                    else:
                        # Chain cleanup failure under the launch interruption.
                        self._finish_preserving(job, exc)
                # An entered worker owns cleanup. A late launch error must also leave any
                # completed cancellation intact.
            if isinstance(exc, Exception):
                if entered or already_terminal:
                    return job.job_id
                # Reuse the safe message. Formatting the exception again can itself fail.
                raise JobLaunchError(job.error or "could not start the install") from exc
            # Propagate interruptions even if the worker took ownership or already finished.
            raise
        return job.job_id

    def _run(self, job_id: str, worker: Worker) -> None:
        job = self._jobs.get(job_id)
        if job is None:
            return

        def emit(phase: str, completed: Optional[int], total: Optional[int],
                 line: Optional[str]) -> None:
            # Store only bounded immutable values. Truncating a phase could merge two names.
            # Discard counters with a malformed phase to avoid reporting them against the
            # wrong one.
            counters_ok, new_phase = _classify_phase(phase)
            new_completed = _clean_counter(completed)
            new_total = _clean_counter(total)
            with self._lock:
                if job.state in _TERMINAL:
                    return   # Late progress cannot change a terminal snapshot.
                if new_phase is not None and new_phase != job.phase:
                    job.phase = new_phase
                    job.completed = None
                    job.total = None
                if counters_ok:
                    if new_completed is not None:
                        job.completed = new_completed
                    if new_total is not None:
                        job.total = new_total
                if line:
                    job.log.append(_cap(line, MAX_LINE_CHARS))

        def should_cancel() -> bool:
            with self._lock:
                return job._cancel

        def begin_commit() -> None:
            # Check cancellation and claim the commit under one lock so a late request cannot
            # interrupt publication.
            with self._lock:
                if job._cancel:
                    raise JobCancelled("cancelled before commit")
                job._committing = True

        with self._lock:
            if job._revoked or job.state in _TERMINAL:
                return   # Launch failed or the job ended before this worker ran.
            if job._cancel:
                job.state = CANCELLED          # a cancel that landed before we started still wins
                self._finish_locked(job)
                return
            job._entered = True                # The worker now owns finalization.
            job.state = RUNNING
        try:
            result = worker(emit, should_cancel, begin_commit)
        except JobCancelled:
            with self._lock:
                job.state = CANCELLED          # Only JobCancelled means cancellation.
                self._finish_locked(job)
            return
        except Exception as exc:  # noqa: BLE001 — J2: any other error is a FAILURE, even if cancel was set
            # An interruption in __str__ must not strand the job in RUNNING.
            try:
                error = _safe_error_text(exc)
            except BaseException as fmt_control:  # noqa: BLE001 — control from a pathological __str__ during
                # formatting. Finish with a fixed error and keep this interruption primary.
                with self._lock:
                    if job.state not in _TERMINAL:
                        job.state = FAILED
                        job.error = _UNRENDERABLE_ERROR
                        self._finish_preserving(job, fmt_control)
                raise
            with self._lock:
                if job.state not in _TERMINAL:
                    job.state = FAILED
                    job.error = error
                    self._finish_locked(job)
            return
        except BaseException as exc:  # noqa: BLE001 — R-DL3: a control interruption (KeyboardInterrupt/
            # SystemExit) must still release the job. Chain any cleanup failure under the
            # original interruption.
            try:
                error = _safe_error_text(exc)
            except BaseException:  # noqa: BLE001 — even formatting the control exc was interrupted
                error = _UNRENDERABLE_ERROR
            with self._lock:
                if job.state not in _TERMINAL:
                    job.state = FAILED
                    job.error = error
                    self._finish_preserving(job, exc)
            raise
        # Serialize outside the registry lock. The worker succeeded even if result formatting
        # is interrupted. Record an unavailable result before propagating the interruption.
        try:
            result_json = _bounded_result_json(result)
        except BaseException as norm_control:  # noqa: BLE001 — control during result formatting; worker succeeded
            with self._lock:
                if job.state not in _TERMINAL:
                    job.state = SUCCEEDED
                    job.result_json = _RESULT_DROPPED_INTERRUPTED
                    self._finish_preserving(job, norm_control)
            raise
        with self._lock:
            if job.state not in _TERMINAL:
                job.state = SUCCEEDED          # A late cancel cannot undo completed work.
                job.result_json = result_json
                self._finish_locked(job)

    def _finish_preserving(self, job: _Job, primary: BaseException) -> None:
        """With self._lock held, run _finish_locked once and keep its cleanup note. The caller
        normally re-raises primary. If cleanup also raises a control exception, propagate
        primary with the cleanup exception as its cause.
        """
        try:
            self._finish_locked(job)
        except BaseException as cleanup_error:  # noqa: BLE001 — R-DL9: keep the primary; chain cleanup as cause
            raise primary from cleanup_error

    def _finish_locked(self, job: _Job) -> None:
        """On a terminal transition: release the destination reservation and prune old terminal jobs.
        Caller holds ``self._lock``."""
        if self._active_dest.get(job.dest_key) == job.job_id:
            del self._active_dest[job.dest_key]
        # Prune by completion time so a long-running job survives long enough for reconnecting
        # clients to see its result.
        self._jobs.move_to_end(job.job_id)
        terminal = [jid for jid, j in self._jobs.items() if j.state in _TERMINAL]
        for jid in terminal[:max(0, len(terminal) - self._max_terminal)]:
            self._jobs.pop(jid, None)
        # Run cleanup once under the lock. The callback must be quick and must never re-enter
        # the registry.
        if job.on_finish is not None and not job._finalized:
            job._finalized = True
            cb = job.on_finish
            job.on_finish = None   # Release references held by the callback.
            try:
                cb()               # Deferred release can return a false value.
            except Exception:  # noqa: BLE001 — an ORDINARY finalizer failure must never break the transition
                # The destination may remain reserved. Report that without exposing callback
                # text or changing the completed result.
                job.log.append(_FINALIZER_FAILED_NOTE)
            except BaseException:  # noqa: BLE001 — R-DL9: a CONTROL signal (KeyboardInterrupt/SystemExit) from
                # the finalizer must propagate. The caller can chain it under an earlier
                # interruption. The registry has already released the destination and recorded
                # the outcome.
                job.log.append(_FINALIZER_FAILED_NOTE)
                raise

    def _owned(self, job_id: str, owner: str) -> Optional[_Job]:
        job = self._jobs.get(job_id)
        return job if (job is not None and job.owner == owner) else None

    def get(self, job_id: str, owner: str) -> Optional[dict]:
        """Snapshot of *job_id* if it exists AND *owner* matches; else None (no cross-session read)."""
        with self._lock:
            job = self._owned(job_id, owner)
            return job.snapshot() if job else None

    def result(self, job_id: str, owner: str) -> object:
        """Return a fresh copy decoded from JSON only for a successful job owned by *owner*,
        else None. Keep results out of snapshots so events cannot broadcast them.
        """
        with self._lock:
            job = self._owned(job_id, owner)
            return json.loads(job.result_json) if (job and job.state == SUCCEEDED) else None

    def status_and_result(self, job_id: str, owner: str) -> Optional[dict]:
        """Owner-scoped snapshot of BOTH status and result under ONE lock acquisition, so retention can't
        prune the job between a separate status read and result read and make the two disagree. Returns None
        for an unknown/foreign job (a route maps that to 404). ``is_success`` disambiguates a genuinely empty
        success from a non-successful/inaccessible one, so a running job never looks like a null result;
        ``result`` is the decoded outcome only when ``is_success`` (a fresh copy), else None."""
        with self._lock:
            job = self._owned(job_id, owner)
            if job is None:
                return None
            is_success = job.state == SUCCEEDED
            return {
                "snapshot": job.snapshot(),
                "result": json.loads(job.result_json) if is_success else None,
                "is_success": is_success,
            }

    def cancel(self, job_id: str, owner: str) -> Optional[bool]:
        """Request cooperative cancellation. Returns True if the flag was set on a still-cancellable job;
        False if it's too late (already terminal, or past ``begin_commit``); None if it doesn't exist / the
        owner mismatches."""
        with self._lock:
            job = self._owned(job_id, owner)
            if job is None:
                return None
            return self._request_cancel(job)

    def cancel_all(self) -> None:
        """Request cooperative cancellation of every job, whoever owns it. Used when the app closes.
        A job past ``begin_commit`` is left to finish its publish, as with :meth:`cancel`."""
        with self._lock:
            for job in self._jobs.values():
                self._request_cancel(job)

    @staticmethod
    def _request_cancel(job: _Job) -> bool:
        if job.state in _TERMINAL or job._committing:
            return False
        job._cancel = True
        return True
