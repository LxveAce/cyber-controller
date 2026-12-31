"""A desktop sleep request scoped to active work and a single review window."""

import ctypes
from math import ceil
from threading import Event, Lock, Thread
from time import monotonic

from flask import abort, current_app

CHECK = "receivers.sleep.check"
ENABLE = "receivers.sleep.enable"
CANCEL = "receivers.sleep.cancel"
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
READY_WAIT = 2.0


def _execution_state():
    try:
        return ctypes.windll.kernel32.SetThreadExecutionState
    except (AttributeError, OSError):
        return None


class _Window:
    """Windows associates the request with the calling thread, including its release."""

    def __init__(self, receivers, work, set_state, minutes, include_jobs):
        self.receivers = receivers
        self.work = work
        self.set_state = set_state
        self.minutes = minutes
        self.include_jobs = include_jobs
        self.deadline = monotonic() + minutes * 60
        self.ready = Event()
        self.cancel = Event()
        self.worker = Thread(target=self._run, name="desktop-sleep", daemon=True)

    def _run(self):
        held = False
        outcome = "unknown"
        try:
            while not self.cancel.is_set():
                with self.receivers._lock:
                    claims = sum(map(len, self.receivers._claims.values()))
                jobs = len(self.work.snapshot()) if self.include_jobs else 0
                remaining = self.deadline - monotonic()
                if remaining <= 0:
                    outcome = "expired"
                    break
                if self.cancel.is_set():
                    break
                needed = bool(claims or jobs)
                if needed and not held:
                    if not self.set_state(ES_CONTINUOUS | ES_SYSTEM_REQUIRED):
                        outcome = "denied"
                        break
                    held = True
                elif held and not needed:
                    held = False
                    if not self.set_state(ES_CONTINUOUS):
                        break
                self.sample = dict(state="held" if held else "waiting", claims=claims,
                                   jobs=jobs if self.include_jobs else None)
                self.ready.set()
                # Neither ownership source publishes all transitions. Sample memory only
                # during the approved window. Cancellation wakes this thread immediately.
                self.cancel.wait(min(0.5, remaining))
            if self.cancel.is_set():
                outcome = "cancelled"
        except Exception:
            outcome = "unknown"
        finally:
            if held:
                try:
                    if not self.set_state(ES_CONTINUOUS):
                        outcome = "unknown"
                except Exception:
                    outcome = "unknown"
            self.sample = dict(state=outcome)
            self.ready.set()

    def status(self):
        sample = self.sample
        active = sample["state"] in {"held", "waiting"}
        return dict(sample, active=active, minutes=self.minutes, includeJobs=self.include_jobs,
                    secondsLeft=max(0, ceil(self.deadline - monotonic())) if active else 0)


class _Preference:
    def __init__(self):
        self.lock = Lock()
        self.generation = 0
        self.window = None

    def status(self):
        if self.window:
            return self.window.status()
        return dict(state="off" if _execution_state() else "unsupported", active=False)

    def stop(self):
        if self.window:
            self.window.cancel.set()
            self.window.worker.join()

    def cancel_all(self):
        with self.lock:
            self.generation += 1
            self.stop()

    close = cancel_all


def bind(services):
    preference = _Preference()

    def snapshot():
        return dict(kind="hostSleep", generation=preference.generation, **preference.status())

    def check(call):
        with preference.lock:
            return snapshot()

    def target(call):
        if not 1 <= call.request["minutes"] <= 120:
            abort(400, "Choose a whole number of minutes from 1 to 120.")
        if preference.status()["active"]:
            abort(409, "Cancel the existing sleep request before starting another.")
        if not _execution_state():
            abort(503, "Sleep requests require a supported Windows desktop.")
        return (f"desktop-sleep:{preference.generation}",)

    def subjects(call):
        field = services.field
        with field._lock, preference.lock:
            selected = target(call)
            # Include pending reviews in the app's STOP ALL and shutdown fence.
            field._services.setdefault("desktop_sleep", preference)
            return selected

    def review(call):
        scope = "receiver claims"
        if call.request["includeJobs"]:
            scope += " or tracked background jobs"
        return (f"For the next {call.request['minutes']} minutes, ask Windows to prevent "
                f"idle sleep only while this app has {scope}. This can use more battery. "
                "The display may turn off. No power settings are saved.")

    def enable(call):
        field = services.field
        receivers = field.service("receiver_owner")
        if receivers is None:
            abort(503, "Receiver ownership is unavailable.")
        with field.starting() as ready, preference.lock:
            if not ready:
                abort(503, "The app is closing.")
            if target(call) != call.subjects:
                abort(409, "Sleep request changed. Check the current request.")
            window = _Window(receivers, current_app.extensions["cc_runtime_work"],
                             _execution_state(), call.request["minutes"], call.request["includeJobs"])
            window.worker.start()
            preference.window = window
            preference.generation += 1
            if not window.ready.wait(READY_WAIT):
                window.cancel.set()
                preference.window = None
                abort(503, "Sleep prevention did not start in time and was cancelled. Try again.")
            return snapshot()

    def cancel(call):
        with preference.lock:
            if call.request["generation"] != preference.generation:
                abort(409, "Sleep request changed. Check the current request.")
            preference.stop()
            return snapshot()

    enable.subjects = subjects
    enable.review = review
    return {CHECK: check, ENABLE: enable, CANCEL: cancel}
