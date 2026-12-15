"""Shared services and authenticated routes for field surveys."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import import_module
from typing import Any

log = logging.getLogger(__name__)

SERVICE_MODULES = {
    "receiver_owner": "src.core.sdr.owner",
    "position": "src.core.geo.position",
    "drive_store": "src.core.drive.store",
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

_FAMILIES = (
    "drive", "geo", "hostradio", "scanners", "qm/import", "qm/link",
    "sdr", "sdr/listen", "aircraft", "lora", "alerts", "uploads",
)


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
    hub: Any = field(default_factory=_new_hub)
    build_failures: int = field(init=False, default=0)
    _services: dict[str, object] = field(init=False, default_factory=dict)
    _attempted: set[str] = field(init=False, default_factory=set)
    _lock: threading.RLock = field(init=False, default_factory=threading.RLock)

    def service(self, name: str) -> object | None:
        module = SERVICE_MODULES.get(name)
        if module is None:
            return None
        # A builder can request other services. Insert only after it returns so
        # dependencies precede their users in the shutdown order.
        with self._lock:
            if name in self._attempted:
                return self._services.get(name)
            self._attempted.add(name)
            try:
                build = getattr(import_module(module), "build", None)
                instance = build(self) if build else None
            except Exception:
                self.build_failures += 1
                log.warning("Field service unavailable, failures %d", self.build_failures)
                return None
            if instance is not None:
                self._services[name] = instance
            return instance

    def stop_all(self) -> None:
        with self._lock:
            services = list(self._services.values())
        self._call_all(services, "cancel_all")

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


def register_field_routes(app, ctx: FieldContext) -> None:
    for family in _FAMILIES:
        name = family.replace("/", "_")
        module = f"src.ui.web.{name}_api"
        try:
            api = import_module(module)
        except ModuleNotFoundError as error:
            if error.name != module:
                raise

            @app.route(f"/api/{family}/state", endpoint=f"{name}_state")
            @ctx.requires_auth
            def state():
                return {"available": False, "message": "not ready yet"}
        else:
            api.register(app, ctx)

    for service in ("position", "qm_links", "dragon"):
        ctx.service(service)
