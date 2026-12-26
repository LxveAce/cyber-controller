"""Manual update availability and the resources owned by one web application lifetime."""
from __future__ import annotations

import threading

from src.core.update_checker import AVAILABLE, ERROR, OFFLINE, UP_TO_DATE, UpdateChecker
from src.ui.web.server_lifecycle import raise_cleanup_failure


#: How long a close waits for the update worker before deciding where it is stuck.
CHECKER_BRIEF_SECONDS = 0.25
#: How long a close waits for an update worker that is not inside the fetch.
CHECKER_JOIN_SECONDS = 5.0


def valid_identity(value: object) -> bool:
    return (type(value) is str and len(value) == 32
            and all(char in "0123456789abcdef" for char in value))


class UpdateAvailability:
    """A protocol view over an injected checker; construction and reads never start work."""

    def __init__(self, checker: UpdateChecker, *, legacy_wait_seconds: float = 25.0):
        if (isinstance(legacy_wait_seconds, bool)
                or not isinstance(legacy_wait_seconds, (int, float))
                or not 0 <= legacy_wait_seconds <= 25):
            raise ValueError("legacy wait must be between zero and 25 seconds")
        self.checker = checker
        self.legacy_wait_seconds = legacy_wait_seconds

    def terminal(self, view):
        if view.phase != "completed" or view.result is None:
            return None
        result = view.result
        current = self.checker.snapshot().current
        if result.state == OFFLINE:
            return {"ok": False, "status": "OFFLINE", "current": current,
                    "reason": result.error_code}
        if result.state not in (UP_TO_DATE, AVAILABLE):
            return None
        return {"ok": True, "status": "NEWER" if result.state == AVAILABLE else "UP_TO_DATE",
                "current": current, "behind": result.behind,
                "latest_tag": result.latest_tag or "",
                "latest_url": (result.latest_url or "") if result.state == AVAILABLE else ""}

    def wire_view(self, view):
        wire = {"schema_version": 2, "runtime_id": view.runtime_id,
                "operation_id": view.operation_id, "phase": view.phase,
                "result": self.terminal(view), "retirement_reason": view.retirement_reason}
        if view.phase == "retired":
            wire["error"] = "retired"
        elif view.phase == "completed" and view.result is not None and view.result.state == ERROR:
            wire["error"] = "classification_error"
        return wire


class WebRuntimeCleanup:
    """Retain one runtime's unfinished cleanup, including a factory that never returned an app."""

    def __init__(self, callbacks, hub, history=None):
        self.callbacks = callbacks
        self.hub = hub
        self.history = history
        self.checker = None
        self.app_begin = self.app_finish = None
        self._close_lock = threading.Lock()
        self._fence_lock = threading.Lock()
        self._fenced = set()
        self._checker_done = self._app_done = self._hub_done = self._history_done = False
        self.closed = False

    def attach_app(self, app):
        self.app_begin = app.extensions["cc_begin_close"]
        self.app_finish = app.extensions["cc_finish_close"]
        app.config["cc_runtime_cleanup"] = self

    def in_callback(self):
        """Whether the calling thread is inside a callback or a request of the app's scope, or a
        call of the hub's. A close waits for those, and also for the app's background work, such
        as a crack, and for its field services' workers. This does not know those threads."""
        return self.callbacks.in_callback() or self.hub.in_callback()

    def begin_close(self):
        """Stop admitting work and tell running work to stop, which can wait for a field
        service's worker to end. It drains none of the calls ``in_callback`` knows of, so it does
        not ask: the desktop close hold calls the app's own part of it from inside a request on
        purpose."""
        errors = []
        with self._fence_lock:
            if self.closed:
                return
            # The application fence always precedes any drain, and no failed fence skips the checker.
            stages = [("callbacks", self.callbacks.fence)]
            if self.app_begin is not None:
                stages.append(("app", self.app_begin))
            for name, fence in stages:
                if name not in self._fenced:
                    try:
                        fence()
                        self._fenced.add(name)
                    except BaseException as exc:
                        errors.append(exc)
            if self.checker is not None and not self._checker_done:
                try:
                    if self.checker.stop(0):
                        self._checker_done = True
                except BaseException as exc:
                    errors.append(exc)
            if "hub" not in self._fenced:
                try:
                    self.hub.fence()
                    self._fenced.add("hub")
                except BaseException as exc:
                    errors.append(exc)
        if errors:
            raise_cleanup_failure(self, errors, "web runtime fencing did not complete")

    def close(self):
        """Close everything this runtime owns, and keep what is unfinished for a retry.

        A call ``in_callback`` knows of cannot ask for it. It is refused with a ``RuntimeError``
        before anything has changed. A thread of the app's background work or of a field service
        must not ask either: nothing refuses it in time, and the close can then fail with the app
        already fenced."""
        # Asked before the lock, which a close under way holds while it waits for this very call.
        if not self.closed and self.in_callback():
            raise RuntimeError("the web runtime cannot close from inside a callback or a request "
                               "its close would wait for")
        with self._close_lock:
            if self.closed:
                return
            errors = []
            try:
                self.begin_close()
            except BaseException as exc:
                errors.append(exc)
            # Join the update worker before the app stage, which can wait minutes for a flash.
            if self.checker is not None and not self._checker_done:
                try:
                    done = self.checker.stop(CHECKER_BRIEF_SECONDS)
                    # A stopped checker discards late replies, so its daemon can finish a slow
                    # fetch on its own. A worker stuck anywhere else still fails cleanup.
                    if not done and not self.checker.waiting_on_network:
                        done = self.checker.stop(CHECKER_JOIN_SECONDS)
                        if not done and not self.checker.waiting_on_network:
                            raise RuntimeError("update worker cleanup is incomplete")
                    self._checker_done = True
                except BaseException as exc:
                    errors.append(exc)
            if not self._app_done:
                try:
                    if self.app_finish is None:
                        self.callbacks.close()
                    else:
                        self.app_finish()
                    self._app_done = True
                except BaseException as exc:
                    errors.append(exc)
            # Callbacks already in progress may still need the hub.
            if self._app_done and not self._hub_done:
                try:
                    self.hub.close()
                    self._hub_done = True
                except BaseException as exc:
                    errors.append(exc)
            # The hub may submit a final row as it drains. Close the journal afterwards.
            # If a callback is still active or the drain times out, retry with the same
            # journal so we keep its pending rows and handles.
            if self._hub_done and not self._history_done:
                try:
                    result = self.history.close() if self.history is not None else None
                    if result is None or (result.resolved and result.lock_released):
                        self._history_done = True
                    else:
                        raise RuntimeError("BLE history journal cleanup is incomplete")
                except BaseException as exc:
                    errors.append(exc)
            if errors:
                raise_cleanup_failure(self, errors, "web runtime cleanup did not complete")
            self.closed = True
