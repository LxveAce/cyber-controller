"""Preview and download a diagnostics report. POST returns the full text for review before saving.
GET by id returns those same bytes. The app writes no file and sends nothing elsewhere.

A report can leave the computer, and these routes are its door. The values ``gather`` hands
over are used to take them out of a report and for nothing else: they are never logged, never
written, never put in an answer and never kept once the report is made.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

from src.core import redaction


def gathered(*, targets: Callable[[], Iterable], captures: Callable[[], Iterable],
             devices: Callable[[], Iterable], credentials, settings: Callable[[], dict],
             environ: Mapping[str, str], ui: str) -> tuple[dict, redaction.Known]:
    """The facts a report writes of the app, and what the app knows is private: the names of
    the networks in the target pool and the capture store, the devices' names and ports, the
    web user, a web password the app made, and the tokens of the settings and the environment.
    A secret that is empty or not set is not handed over."""
    listed = list(devices())
    token = str(settings().get("uploads", {}).get("wigle_token", "")).strip()
    secrets = (token, credentials.generated_password or "", environ.get("GITHUB_TOKEN", ""),
               environ.get("GH_TOKEN", ""))
    known = redaction.Known(
        secrets=tuple(secret for secret in secrets if secret.strip()),
        network_names=tuple(seen.ssid for seen in (*targets(), *captures()) if seen.ssid),
        device_names=tuple(device.name for device in listed if device.name),
        user_names=(credentials.username,),
        ports=tuple(device.port for device in listed))
    facts = {"ui": ui, "devices": len(listed),
             "connected": sum(1 for device in listed if device.connected),
             "ports": len({device.port for device in listed})}
    return facts, known


def register(app, *, requires_auth, requires_csrf, audit: Callable[..., None],
             limited: Callable[[], bool], local_only: bool, behind_proxy: bool,
             gather: Callable[[], tuple[dict, redaction.Known]]) -> None:
    """See gate_api.asked_here for local_only and behind_proxy."""
