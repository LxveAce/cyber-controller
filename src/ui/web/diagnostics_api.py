"""Preview and download a diagnostics report. POST returns the full text for review before saving.
GET by id returns those same bytes. The app writes no file and sends nothing elsewhere.

Reports can leave this computer, so only signed-in local requests qualify. Creating one also
requires the request token. Use private values from gather only for redaction. Never log,
write or return them. Discard them as soon as the report is ready.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import fields, replace
from pathlib import Path
from time import monotonic, time
from typing import NamedTuple
from urllib.parse import urlsplit

from flask import Response, jsonify, request

from src.core import diagnostics, redaction
from src.core.uploads import keys
from src.ui.web.gate_api import asked_here, refusals, sent
from src.ui.web.problem_reports import SEND_TO, Reports

MESSAGE = ("This is the whole report. The app has not sent it anywhere. Save it, then send it "
           "yourself if you want to.\nIssues there are public.")
REFUSED = {
    "too_long": ("too_long", f"The description is longer than {diagnostics.NOTE_MOST:,} "
                             "characters. Shorten it."),
    "logs": ("bad_logs", "Choose the log of this run, the end of the log file, or no log."),
}
#: Keep the newest reports for at most HELD_FOR seconds.
HELD, HELD_FOR = 4, 30 * 60
ENV_SECRETS = ("GITHUB_TOKEN", "GH_TOKEN", "CC_WEB_PASS")
_SECRET_NAME = re.compile("token|pass|key|secret", re.IGNORECASE)
CAPTURE_SECRETS = ("password", "password_hex", "pmkid", "hc22000_line")


class _Held:
    """Keep up to HELD reports in memory, oldest first, so the user can save the preview. Expire
    entries older than HELD_FOR on creation or lookup.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reports: OrderedDict[str, tuple[float, float, diagnostics.Report, tuple | None]] = OrderedDict()

    def put(self, report: diagnostics.Report, owner: tuple | None = None) -> str:
        """Hold *report* and give its id: random, and never the hash, which the activity log
        keeps."""
        report_id = secrets.token_hex(16)
        with self._lock:
            self._drop_old()
            self._reports[report_id] = (monotonic(), time(), report, owner)
            while len(self._reports) > HELD:
                self._reports.popitem(last=False)
        return report_id

    def get(self, report_id: str) -> diagnostics.Report | None:
        with self._lock:
            self._drop_old()
            held = self._reports.get(report_id)
        return held[2] if held and held[3] is None else None

    def find(self, owner: tuple, digest: str) -> diagnostics.Report | None:
        with self._lock:
            self._drop_old()
            return next((report for _, _, report, key in self._reports.values()
                         if key is not None and key == owner and report.sha256 == digest), None)

    def _drop_old(self) -> None:
        """Drop each report that is too old by either clock: the monotonic one stops while the
        computer sleeps, and the wall's can be set back."""
        awake, wall = monotonic(), time()
        for report_id, (made_awake, made_wall, _report, _owner) in list(self._reports.items()):
            if awake - made_awake > HELD_FOR or wall - made_wall > HELD_FOR:
                del self._reports[report_id]


class Gathered(NamedTuple):
    """What the app hands a report: the facts it writes, the values it takes out, the kinds
    of ``diagnostics.KIND_WORDS`` the app could not list, and the kind of each value it held
    and did not hand over."""

    facts: dict
    known: redaction.Known
    not_listed: tuple[str, ...]
    passed_over: tuple[str, ...]


def _saved(path: Path):
    """Read the saved settings or return {} for a missing file. Read errors raise and _secrets_of
    rejects non-objects. Falling back to defaults as load_settings does would hide saved secrets
    from the redactor.
    """
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {}


def _secrets_of(settings: Mapping, above: bool = False) -> list:
    """Collect values whose field or parent (*above*) names a secret, at any depth. List items
    inherit the list's name. Skip None. Convert numbers with at least four digits to log text
    and leave other non-text values for gathered to count.
    """
    found = []
    for name, value in settings.items():
        found += _under(value, bool(_SECRET_NAME.search(name)), above)
    return found


def _under(value, named: bool, above: bool) -> list:
    """*named* marks a secret field and *above* marks a secret parent."""
    if isinstance(value, Mapping):
        return _secrets_of(value, named)
    if isinstance(value, list):
        return [found for item in value for found in _under(item, named, above)]
    return [_as_printed(value)] if value is not None and (named or above) else []


def _as_printed(value):
    """*value* as a log prints it when it is a number of four digits or more, or else as it is."""
    if isinstance(value, int | float) and sum(map(str.isdigit, str(value))) >= 4:
        return str(value)
    return value


#: Match these parts only within the full address.
_ONLY_WHOLE = "only-whole"


def _of_the_address(settings: Mapping) -> list[tuple[str, str]]:
    """Classify private parts of the RuView URL without a network lookup. Named hosts count as
    computer names. The address rule handles numeric hosts. Redact an unparseable URL whole.

    User info, a path, query or fragment could carry a token. In that case treat the URL and its
    suffix after the authority as secrets so quoted addresses are removed too. Include the
    password and username under their own kinds. A query key naming a secret makes its value a
    secret regardless of shape.

    Check distinct path segments, other query values (the whole term without an equals sign) and
    the fragment at or above the minimum secret length. Treat possible tokens as computer names
    for whole-word matching. Secret substring matching would also erase words like "live" inside
    other words. Mark the rest _ONLY_WHOLE.
    """
    section = settings.get("ruview")
    url = section.get("url") if isinstance(section, Mapping) else None
    if not isinstance(url, str):
        return []
    try:
        parts = urlsplit(url)
    except ValueError:
        return [("secret", url)]
    found = [("computer", parts.hostname)] if parts.hostname and not _a_number(
        parts.hostname) else []
    if parts.path in ("", "/") and not (parts.query or parts.fragment or "@" in parts.netloc):
        return found
    keyed, rest = [], [*parts.path.split("/"), parts.fragment]
    for name, joined, value in (pair.partition("=") for pair in parts.query.split("&")):
        (keyed if joined and redaction.names_a_secret(name) else rest).append(
            value if joined else name)
    return found + [(kind, value) for kind, value in (
        ("secret", url), ("secret", url.partition("//" + parts.netloc)[2]),
        ("secret", parts.password), ("user", parts.username),
        *(("secret", value) for value in keyed),
        *(("computer" if _a_token(part) else _ONLY_WHOLE, part) for part in dict.fromkeys(rest)
          if len(part) >= redaction.SECRET_LEAST)) if value]


#: Shorter address parts need both a letter and a digit to count as possible tokens.
_TOKEN_MIXED, _TOKEN_ANY = 8, 16


def _a_token(part: str) -> bool:
    return len(part) >= _TOKEN_ANY or (len(part) >= _TOKEN_MIXED and any(map(
        str.isalpha, part)) and any(map(str.isdigit, part)))


def _a_number(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _secrets_of_rows(rows: Iterable) -> list:
    """Take CAPTURE_SECRETS from saved capture rows, skipping non-objects."""
    return [row[name] for row in rows if isinstance(row, Mapping) for name in CAPTURE_SECRETS
            if name in row]


def _named(device) -> bool:
    """Whether *device* has a name: not pyserial's ``n/a``, nor the port's own name the system
    gives a port with no description, nor the app's ``Device@<port>``."""
    return device.name not in {"n/a", device.port, os.path.basename(device.port),
                               f"Device@{device.port}"}


def _names_of(device) -> list[str]:
    """What names *device*: its name when it is one, the USB serial number of its board and the
    tags the person gave it."""
    return [*([device.name] if _named(device) else []), device.serial_number, *device.tags]


def _text_leaves(value) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for part in value.values():
            yield from _text_leaves(part)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for part in value:
            yield from _text_leaves(part)


def _held_text_of(device) -> Iterable[str]:
    for field in ("fw_banner", "telemetry", "last_alert", "last_snapshot", "link"):
        yield from _text_leaves(getattr(device, field))


def gathered(*, targets: Callable[[], Iterable], captures: Callable[[], Iterable],
             held_apart: Callable[[], Iterable], devices: Callable[[], Iterable], credentials,
             settings_file: Path, environ: Mapping[str, str], ui: str) -> Gathered:
    """Gather report facts and values to redact. Reserve space for the computer's home, user and
    name, environment secrets, a user-set login name, an app-issued web password, settings
    secrets (including parent fields), private RuView URL parts and device names, serials, tags
    and ports. Skip placeholder device names.

    Nearby senders can supply thousands of names and captures. Within redaction.MOST_VALUES,
    secrets take precedence over names. Use redaction.fitting so all selected values fit
    alongside the user's own, regardless of read order. Offer each capture's keys, PMKID, hash
    line and network names newest first, then secrets from rows held apart, target network names
    and finally text from device replies and displays.

    Trim text but pass even short nonempty values so the redactor counts them. Count non-text
    values, URL parts matched only in the full address and each value that didn't fit in
    passed_over. If a source raises, omit its values and add its kinds to not_listed. Never
    inspect the error because it may contain the very names we couldn't list.
    """
    not_listed: list[str] = []
    passed_over: list[str] = []

    def listed(read: Callable[[], Iterable], *kinds: str) -> list | None:
        try:
            return list(read())
        except Exception:  # noqa: BLE001 - the report is made without what a source holds
            not_listed.extend(kinds)
            return None

    def handed(values: Iterable, kind: str) -> tuple[str, ...]:
        """Trim text and skip empty strings. Count non-text values under *kind* in passed_over."""
        texts = []
        for value in values:
            if not isinstance(value, str):
                passed_over.append(kind)
            elif text := value.strip():
                texts.append(text)
        return tuple(texts)

    def offered(kind: str, values: Iterable) -> list[tuple[str, str]]:
        return [(kind, text) for text in handed(values, kind)]

    found = listed(devices, "device-name", "port")
    captured = listed(captures, "network-name", "secret") or []
    seen = listed(targets, "network-name") or []

    def of_the_settings() -> list[tuple[str, str]]:
        settings = _saved(settings_file)
        return [*(("secret", value) for value in _secrets_of(settings)),
                *_of_the_address(settings)]

    of_settings = listed(of_the_settings, "secret", "computer", "user") or []
    passed_over.extend("secret" for kind, _value in of_settings if kind == _ONLY_WHOLE)
    tokens =(*(value for kind, value in of_settings if kind == "secret"),
              *(listed(keys.in_vault, "secret") or ()),
              credentials.generated_password or "",
              *(environ.get(name, "") for name in ENV_SECRETS))
    # The name the app uses when none was set names nobody.
    named_user = credentials.source == "saved" or environ.get("CC_WEB_USER")
    own = _with_this_computer(redaction.Known(
        secrets=handed(tokens, "secret"),
        device_names=handed((name for device in found or () for name in _names_of(device)),
                            "device-name"),
        user_names=handed([*([credentials.username] if named_user else []),
                           *(value for kind, value in of_settings if kind == "user")], "user"),
        computer_names=handed((value for kind, value in of_settings if kind == "computer"),
                              "computer"),
        ports=tuple(device.port for device in found or ())))
    in_bulk = [
        *(pair for one in reversed(captured) for pair in (
            *offered("secret", (getattr(one, name) for name in CAPTURE_SECRETS)),
            *offered("network-name", [one.ssid, one.cracked_ssid]))),
        *offered("secret", listed(lambda: _secrets_of_rows(held_apart()), "secret") or ()),
        *offered("network-name", (one.ssid for one in seen)),
        *offered("device-name", (text for device in found or ()
                                 for text in _held_text_of(device)))]
    given, left = redaction.fitting(own, in_bulk)
    facts: dict = {"ui": ui}
    if found is not None:
        facts.update(devices=len(found), connected=sum(1 for device in found if device.connected),
                     ports=len({device.port for device in found}))
    return Gathered(facts, replace(
        own, secrets=own.secrets + tuple(value for kind, value in given if kind == "secret"),
        network_names=tuple(value for kind, value in given if kind == "network-name"),
        device_names=own.device_names + tuple(value for kind, value in given
                                              if kind == "device-name")),
        tuple(not_listed), (*passed_over, *left))


def _with_this_computer(known: redaction.Known) -> redaction.Known:
    here = redaction.Known.here()
    return redaction.Known(**{field.name: getattr(known, field.name) + getattr(here, field.name)
                              for field in fields(known)})


def register(app, *, requires_auth, requires_csrf, audit: Callable[..., None],
             limited: Callable[[], bool], local_only: bool, behind_proxy: bool,
             gather: Callable[[], Gathered]) -> None:
    """See gate_api.asked_here for local_only and behind_proxy."""
    reports = app.extensions["cc_problem_reports"] = Reports(gather, _Held())

    @app.route("/api/diagnostics", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def diagnostics_make():
        """Make a report of a note and the log asked for, and answer all of it."""
        asked_here(local_only, behind_proxy, "A diagnostics report is made")
        if limited():
            return jsonify({"error": "rate limited"}), 429
        data = sent("note", "logs")
        try:
            report_id, report = reports.make(data.get("note") or "", data.get("logs", "this_run"))
        except ValueError as refused:
            if str(refused) not in REFUSED:
                raise
            error, message = REFUSED[str(refused)]
            return jsonify({"error": error, "message": message}), 400
        return jsonify({"id": report_id, "text": report.text, "sha256": report.sha256,
                        "size": report.size, "made_at": f"{report.made_at:%Y-%m-%dT%H:%M:%SZ}",
                        "logs": report.logs, "removed": report.removed, "send_to": SEND_TO,
                        "message": MESSAGE})

    @app.route("/api/diagnostics/terminal-history", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def diagnostics_terminal_history():
        asked_here(local_only, behind_proxy, "Serial history for reports is changed")
        if limited():
            return jsonify({"error": "rate limited"}), 429
        try:
            reports.exclude(sent("scope").get("scope"))
        except ValueError:
            return jsonify({"error": "invalid", "message": "Choose all serial ports."}), 400
        except LookupError:
            return jsonify({"error": "unavailable"}), 409
        return jsonify({"ok": True})

    @app.route("/api/diagnostics/<report_id>")
    @requires_auth
    @refusals
    def diagnostics_give(report_id: str):
        """Serve the preview bytes as a download without rebuilding the report."""
        asked_here(local_only, behind_proxy, "A diagnostics report is made")
        report = reports.get(report_id)
        if report is None:
            return jsonify({"error": "gone",
                            "message": "This report is no longer kept. Make it again."}), 404
        # Keep the report and any redacted values out of the activity log.
        # A HEAD request gets no report bytes.
        if request.method == "GET":
            audit("diagnostics_given", size=report.size, sha256=report.sha256)
        name = f"cc-diagnostics-{report.made_at:%Y%m%d-%H%M%S}Z.txt"
        return Response(report.text.encode("utf-8"), content_type="text/plain; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"',
                                 "X-Content-SHA256": report.sha256})
