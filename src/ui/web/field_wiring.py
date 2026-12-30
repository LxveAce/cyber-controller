"""Shared services and authenticated routes for field surveys."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import import_module
from typing import Any

from flask import current_app, has_request_context, request

from src.core import stop_gate
from src.core.alerts.notices import NoticeBook
from src.core.stop_order import Admission, StopOrder

log = logging.getLogger(__name__)

RETRY_SECONDS = 30
Stopped = Admission

#: For a view entered by name without the original request's admission. Every stop overtook it.
not_admitted = Admission(StopOrder(), -1)


SERVICE_MODULES = {
    "receiver_owner": "src.core.sdr.owner",
    "position": "src.core.geo.position",
    "handheld_logs": "src.core.handheld_logs",
    "drive_store": "src.core.drive.store",
    "survey": "src.core.drive.front",
    "drive": "src.core.drive.service",
    "boards": "src.core.drive.board_feed",
    "hostradio": "src.core.hostradio.service",
    "host_ble": "src.core.hostradio.ble_host",
    "deepscan": "src.core.hostradio.deepscan",
    "node_registry": "src.core.qmnode.registry",
    "node_feed": "src.core.qmnode.feed",
    "qm_links": "src.core.qmnode.link",
    "scanners": "src.core.qmnode.run",
    "qm_hub": "src.core.qmnode.hub",
    "sdr": "src.core.sdr.service",
    "listen": "src.core.sdr.audio",
    "capture_library": "src.core.aircraft.captures",
    "live_capture": "src.core.live_capture",
    "aircraft": "src.core.aircraft.service",
    "lora": "src.core.lora.session",
    "lora_sender": "src.core.lora.sender",
    "alert_watch": "src.core.alerts.drive_watch",
    "recon": "src.core.alerts.recon",
    "finder": "src.core.alerts.finder",
    "dragon": "src.core.alerts.dragon",
    "uploads": "src.core.uploads.queue",
    "upload_stats": "src.core.uploads.stats",
}


def _startup_reason(name, error):
    if isinstance(error, ImportError):
        cause = "a required dependency could not load"
    elif isinstance(error, PermissionError):
        cause = "access was denied"
    elif isinstance(error, OSError):
        cause = "a required resource could not be opened"
    elif isinstance(error, ValueError):
        cause = "startup data was invalid"
    else:
        cause = "initialization failed"
    return (f"The {name} service could not start because {cause}. "
            f"The app retries on the next request after {RETRY_SECONDS} seconds.")


def _new_hub():
    try:
        from src.core.field.hub import FieldHub
    except ModuleNotFoundError as error:
        if error.name != "src.core.field.hub":
            raise
        return None
    return FieldHub()


@dataclass(kw_only=True)
class FieldContext:
    requires_auth: Callable
    requires_csrf: Callable
    requires_csrf_header: Callable
    audit: Callable
    limited: Callable
    starting: Callable
    local_only: bool
    behind_proxy: bool
    load_settings: Callable
    patch_settings: Callable
    device_manager: Any
    event_bus: Any
    ingestor: Any
    gps_tracker: Any
    health: Callable
    vault: Callable
    work_dispatch: Callable
    app_version: str
    account_names: Callable[[], tuple[str, ...]] = tuple
    hub: Any = field(default_factory=_new_hub)
    notices: NoticeBook = field(default_factory=NoticeBook)
    build_failures: int = field(init=False, default=0)
    _services: dict[str, object] = field(init=False, default_factory=dict)
    _attempted: set[str] = field(init=False, default_factory=set)
    _failed: dict[str, tuple[float, str]] = field(init=False, default_factory=dict)
    _lock: threading.RLock = field(init=False, default_factory=threading.RLock)
    _stopping: dict[str, list[threading.Thread]] = field(init=False, default_factory=dict)
    _stop_lock: threading.Lock = field(init=False, default_factory=threading.Lock)
    _before_uploads: object = field(init=False, default_factory=object)
    _order: StopOrder = field(init=False)

    def __post_init__(self) -> None:
        # A context without boards keeps an order of its own for the app's work.
        self._order = StopOrder() if self.device_manager is None else self.device_manager.stop_order

    def admit(self) -> Stopped:
        return self._order.admit()

    def service_error(self, name: str) -> str | None:
        failure = self._failed.get(name)
        return failure[1] if failure else None

    def _report_failure(self, name):
        if has_request_context():
            request.environ.setdefault("cc.field_failures", {})[name] = self.service_error(name)

    def service(self, name: str) -> object | None:
        module = SERVICE_MODULES.get(name)
        if module is None:
            return None
        # The lock is held for as long as any service is being built. One that runs already must
        # still be found, or its stop would wait for that build.
        built = self._services.get(name)
        if built is not None:
            return built
        # A builder can request other services. Insert only after it returns so
        # dependencies precede their users in the shutdown order.
        with self._lock:
            if name in self._attempted:
                return self._services.get(name)
            failure = self._failed.get(name)
            if failure and time.monotonic() < failure[0]:
                self._report_failure(name)
                return None
            self._attempted.add(name)
            try:
                instance = import_module(module).build(self)
                if instance is None:
                    raise RuntimeError("Builder returned no service")
            except Exception as error:
                self._attempted.remove(name)
                self.build_failures += 1
                reason = _startup_reason(name, error)
                self._failed[name] = time.monotonic() + RETRY_SECONDS, reason
                log.exception("Cannot start field service %s", name)
                self._report_failure(name)
                return None
            self._failed.pop(name, None)
            self._services[name] = instance
            return instance

    def loaded_service(self, name: str) -> object | None:
        """Observe activity without starting a service or recovering its files."""
        if name in self._failed:
            raise RuntimeError("Service unavailable")
        return self._services.get(name)

    def stop_all(self) -> None:
        self._before_uploads = object()
        with self._lock:
            services = list(self._services.values())
        self._call_all(services, "cancel_all")

    def ask_to_stop(self) -> list[str] | None:
        """Tell every field service to stop its running work, as STOP ALL does, and give the
        names of those told while they said they had work running, or ``None`` when a service
        could not be told.

        A service that keeps the place of the request its work was asked for has a
        ``cancel_overtaken``, which leaves work asked for since the last press. It is told by
        that one, and any other service by ``cancel_all``, which ends what it finds.

        Each stop runs on a thread of its own: some wait for a worker to end, and neither the
        caller nor another service waits on that. A stop that fails is logged and the others
        go on. Nothing here takes the context's lock, which a service being built holds.

        A service with ``cancel_overtaken`` is told at every press: its stop from an earlier
        STOP ALL may have looked at its work before this press was counted. Any other whose
        earlier stop is still at work is told again only when it says work is running: work
        started since then, or work that earlier stop did not end, would otherwise go on while
        the receipt named it. One that says nothing runs is left to that earlier stop and not
        named.

        A service is named when its ``running()`` said so before it was told. One without
        ``running()`` is told all the same and not named."""
        with stop_gate.pressing():
            self._order.ask()
        self._before_uploads = object()
        services = self._services.copy()
        named, told = [], True
        for name, service in services.items():
            overtaken = getattr(service, "cancel_overtaken", None)
            cancel = overtaken or getattr(service, "cancel_all", None)
            if cancel is None:
                continue
            try:
                running = getattr(service, "running", None)
                busy = bool(running()) if running is not None else False
            except Exception:  # noqa: BLE001 - it is told to stop all the same
                log.exception("A field service could not say whether it was running")
                busy = False
            with self._stop_lock:
                earlier = [thread for thread in self._stopping.get(name, ()) if thread.is_alive()]
                self._stopping[name] = earlier
                # Uploads can still be preparing a file or checking a key with no worker.
                # Publish their stop now. Only cleanup waits for the queue lock.
                request_stop = getattr(service, "request_stop", None) if name == "uploads" else None
                if request_stop is not None:
                    try:
                        cancel = request_stop()
                    except Exception:
                        log.exception("The upload queue could not record the stop immediately")
                        told = False
                elif earlier and not busy and overtaken is None:
                    continue
                thread = threading.Thread(target=self._cancel_one, args=(name, cancel),
                                          name=f"stop-{name}", daemon=True)
                try:
                    thread.start()
                except RuntimeError:
                    log.exception("A field service could not be told to stop")
                    told = False
                    continue
                earlier.append(thread)
            if busy:
                named.append(name)
        return named if told else None

    @staticmethod
    def _cancel_one(name: str, cancel: Callable[[], object]) -> None:
        try:
            cancel()
        except Exception:  # noqa: BLE001 - a thread of its own; the others are not touched
            log.exception("The field service %s could not stop", name)

    def close_all(self) -> None:
        with self._lock:
            services = list(reversed(self._services.values()))
        self._call_all(services, "close")

    @staticmethod
    def _call_all(services: list[object], method: str) -> None:
        failures = []
        for service in services:
            try:
                action = getattr(service, method, None)
                if action is not None:
                    action()
            except Exception as error:
                failures.append(error)
        if failures:
            raise ExceptionGroup("Field services could not shut down", failures)


def admitted_on_arrival(app, endpoint: str, name: str, take: Callable[[], object]) -> None:
    """Hand the view of *endpoint* what *take* gives, as its argument *name*. It is taken when
    the address is matched, before a request hook, the sign-in or the token check can read the
    body: a STOP ALL that lands while the body arrives then counts against the request.

    *take* runs for anyone who asks, signed in or not. It only reads a count: it builds no
    service, waits for none, writes nothing and does not raise."""
    app._check_setup_finished("admitted_on_arrival")
    arrivals = app.extensions.get("cc_arrivals")
    if arrivals is None:
        arrivals = app.extensions["cc_arrivals"] = {}

        @app.url_value_preprocessor
        def admit(matched, values):
            for given, ask in arrivals.get(matched, ()):
                values[given] = ask()
    arrivals.setdefault(endpoint, []).append((name, take))


def admit_upload(app, ctx=None):
    """Hand an upload's view the queue and its stop count as they were on arrival."""
    def admission():
        # Don't build a service or wait for a builder before authentication.
        field = ctx if ctx is not None else app.extensions["cc_field"]
        if isinstance(field, FieldContext):
            before = field._before_uploads
            queue = field._services.get("uploads")
        else:
            before = None
            queue = field.service("uploads")
        return (queue, queue.admit()) if queue is not None else (before, 0)

    def decorate(view):
        admitted_on_arrival(app, view.__name__, "upload_admission", admission)
        return view
    return decorate


def upload_stop_count(ctx, queue, admission):
    """A first request can precede construction of the queue. STOP ALL invalidates it too."""
    origin, count = admission
    if origin is queue or origin is getattr(ctx, "_before_uploads", None):
        return count
    return -1


def upload_stopped(ctx, admission):
    """Check a direct upload without starting the queue."""
    queue = ctx._services.get("uploads") if isinstance(ctx, FieldContext) else ctx.service("uploads")
    return upload_stop_count(ctx, queue, admission) != (queue.admit() if queue is not None else 0)


def _explain_unavailable(response, failures):
    """Keep the route's status and error codes, replacing only its public explanation."""
    data = response.get_json()
    if not isinstance(data, dict) or data.get("interrupted"):
        return response
    reason = " ".join(failures.values())
    if response.status_code == 200 and request.endpoint == "hostradio_state":
        for name, key in (("hostradio", "wifi"), ("host_ble", "ble"), ("deepscan", "deepscan")):
            if name in failures and data.get(key, {}).get("available") is False:
                data[key]["reason"] = failures[name]
    elif response.status_code == 200 and request.endpoint == "drive_hardware":
        for name in failures.keys() & data.keys():
            data[name] = failures[name]
    elif data.get("available") is False or response.status_code == 503 or (
            response.status_code == 409 and "listen" in failures):
        if "message" in data or data.get("error") == "not_available":
            data["message"] = reason
        elif "error" in data:
            data["error"] = reason
        else:
            data["reason"] = reason
    else:
        return response
    response.set_data(current_app.json.dumps(data))
    return response


def register_field_routes(app, ctx: FieldContext) -> None:
    from src.ui.web import (
        aircraft_api,
        alerts_api,
        drive_api,
        geo_api,
        hostradio_api,
        lora_api,
        qm_import_api,
        qm_link_api,
        scanners_api,
        sdr_api,
        sdr_listen_api,
        uploads_api,
    )

    # The local web login has one configurable name. It can change while the app runs.
    credentials = app.extensions.get("cc_web_credentials")
    if credentials is not None and ctx.account_names is tuple:
        ctx.account_names = lambda: (credentials.username,)

    existing = set(app.view_functions)
    for api in (
        drive_api, geo_api, hostradio_api, scanners_api, qm_import_api, qm_link_api,
        sdr_api, sdr_listen_api, aircraft_api, lora_api, alerts_api, uploads_api,
    ):
        api.register(app, ctx)

    endpoints = (set(app.view_functions) - existing) | {"workspace.invoke"}

    @app.after_request
    def explain_service_failure(response):
        if (request.endpoint not in endpoints
                or response.status_code not in (200, 409, 503) or not response.is_json):
            return response
        failures = request.environ.get("cc.field_failures", {})
        # Scanner links are obtained at route registration, before any request exists.
        if not failures and request.endpoint in {"scanners_state", "scanners_link", "scanners_control"}:
            if reason := ctx.service_error("qm_links"):
                failures = {"qm_links": reason}
        return _explain_unavailable(response, failures) if failures else response

    for service in ("position", "qm_links", "dragon"):
        ctx.service(service)
