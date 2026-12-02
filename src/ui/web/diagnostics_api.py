"""The routes for a diagnostics report, and what the app hands them to take out of one.

``POST /api/diagnostics`` makes a report and answers its whole text, so that a person reads all
of it before anything is saved. ``GET /api/diagnostics/<id>`` gives the same bytes as a file to
save. Nothing is written to a file and nothing is sent anywhere.

A report can leave the computer, and these routes are its door. They answer only at this
computer, to a signed-in session, and making a report needs the request token. The values
``gather`` hands over are used to take them out of a report and for nothing else: they are
never logged, never written, never put in an answer and never kept once the report is made.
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
from src.ui.web.gate_api import asked_here, refusals, sent

#: Where a person can send a report themselves. The app never opens it, and puts nothing of a
#: report in it: a filled-in address would send the report before the person decides.
SEND_TO = "https://github.com/LxveAce/cyber-controller/issues/new"
MESSAGE = ("This is the whole report. The app has not sent it anywhere. Save it, then send it "
           "yourself if you want to.\nIssues there are public.")
#: What a report refused says, by the word ``build_report`` refuses it with.
REFUSED = {
    "too_long": ("too_long", f"The description is longer than {diagnostics.NOTE_MOST:,} "
                             "characters. Shorten it."),
    "logs": ("bad_logs", "Choose the log of this run, the end of the log file, or no log."),
}
#: How many reports are held, the newest, and for how many seconds each.
HELD, HELD_FOR = 4, 30 * 60
#: The secrets the app reads from the environment, by their names.
ENV_SECRETS = ("GITHUB_TOKEN", "GH_TOKEN", "CC_WEB_PASS")
#: A field of the settings whose name says this holds a secret.
_SECRET_NAME = re.compile("token|pass|key|secret", re.IGNORECASE)
#: The fields of a capture that hold the key a crack found, or what a crack starts from.
CAPTURE_SECRETS = ("password", "password_hex", "pmkid", "hc22000_line")


class _Held:
    """The reports made lately, in memory only, the oldest first: no more than ``HELD``, and
    none older than ``HELD_FOR`` once another is made or asked for. A report is held so that it
    can be saved after it was read."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reports: OrderedDict[str, tuple[float, float, diagnostics.Report]] = OrderedDict()

    def put(self, report: diagnostics.Report) -> str:
        """Hold *report* and give its id: random, and never the hash, which the activity log
        keeps."""
        report_id = secrets.token_hex(16)
        with self._lock:
            self._drop_old()
            self._reports[report_id] = (monotonic(), time(), report)
            while len(self._reports) > HELD:
                self._reports.popitem(last=False)
        return report_id

    def get(self, report_id: str) -> diagnostics.Report | None:
        with self._lock:
            self._drop_old()
            held = self._reports.get(report_id)
        return held[2] if held else None

    def _drop_old(self) -> None:
        """Drop each report that is too old by either clock: the monotonic one stops while the
        computer sleeps, and the wall's can be set back."""
        awake, wall = monotonic(), time()
        for report_id, (made_awake, made_wall, _report) in list(self._reports.items()):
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
    """What the settings file at *path* holds: nothing when there is none. A file that cannot
    be read raises, and ``_secrets_of`` raises for one that holds no object. ``load_settings``
    takes the defaults in its place, and the secrets it holds are then not known."""
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {}


def _secrets_of(settings: Mapping, above: bool = False) -> list:
    """Every value of *settings*, at any depth of objects and lists, under a field whose own
    name or whose parent's name says it holds a secret: *above* says the parent's does. An item
    of a list stands under the list's name. A value that is not set is none. A number of four
    digits or more is given as its text, as a log prints it; any other value that is not text
    is given as it is, for ``gathered`` to count."""
    found = []
    for name, value in settings.items():
        found += _under(value, bool(_SECRET_NAME.search(name)), above)
    return found


def _under(value, named: bool, above: bool) -> list:
    """What ``_secrets_of`` takes of *value*, the value of a field whose own name says it holds
    a secret when *named* is true, and whose parent's name does when *above* is."""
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


#: The kind ``_of_the_address`` gives a part of the address that is looked for only within it.
_ONLY_WHOLE = "only-whole"


def _of_the_address(settings: Mapping) -> list[tuple[str, str]]:
    """What the RuView address of *settings* holds of the person's, each with its kind. A host
    that is a name and not a number is a computer's name: the rule for addresses takes out a
    number. When the address holds more than a host and a port, as a path, a query, a fragment
    or a user can carry a token, the whole address and what follows its port are secrets, so
    that the address goes wherever it is quoted, its password is a secret and its user a user's
    name. A value of its query whose key names a secret is a secret alone, whatever its shape.
    Of the other parts, a segment of its path, the value after ``=`` or the whole part of its
    query where it has none, and its fragment, one that can be a token is a computer's name,
    which is taken out only as a whole word: a secret is taken out of every word it is part of,
    and a word such as ``live`` would be. Any other part of a secret's least length or more is
    of the kind ``_ONLY_WHOLE``, once each. An address that cannot be read goes whole. Nothing
    is asked of the network."""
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


#: A part of an address alone can be a token when it has this many characters or more with a
#: letter and a digit among them, or the second number of any.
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
    """Each field of ``CAPTURE_SECRETS`` that *rows*, saved rows of the capture store as they
    were read, hold: a row that is no object gives nothing."""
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
    """The facts a report writes of the app, and what the app knows is private: the names of
    the networks in the target pool and the capture store, the keys the capture store
    recovered with each capture's PMKID and hash line, the same of the saved rows the store
    holds apart and does not list, the devices' names, serial numbers, tags and ports, the web
    user, a web password the app made, every value of the settings under a field whose name or
    whose parent's name says it holds a secret, what a RuView address holds of the person's,
    text held in the devices' replies and displays, the secrets of the environment, and this
    computer's home, user and name. A value is handed
    over without the spaces around it, also when it is too short for the redactor to look for,
    so that the redactor counts it. A value that is not text, as a capture file written by hand
    can hold, is not handed over and is in ``passed_over``, and so is a part of the RuView
    address that is looked for only with the rest of it. The web user is handed over only when
    the person named one, and a device's name only when it is a name.

    The redactor looks for at most ``redaction.MOST_VALUES`` values, every secret before any
    name. The names of networks and what captures hold are filled by whoever is near and come
    in thousands, so they are offered last: each capture's secrets and its network's name, the
    newest capture first, then those of the rows held apart, then the names of the target pool.
    Device-held text follows every capture and target value. These are handed over only as far
    as ``redaction.fitting`` says the redactor looks for them beside the person's own secrets and
    names, which are always looked for. So the redactor
    looks for all it is handed, and the order it reads them in decides nothing. What did not
    fit is in ``passed_over``, once each.

    A source that raises gives nothing, and the kinds it would have given are named in
    ``not_listed``. Its error is not looked at: it may hold the very names it could not list."""
    not_listed: list[str] = []
    passed_over: list[str] = []

    def listed(read: Callable[[], Iterable], *kinds: str) -> list | None:
        try:
            return list(read())
        except Exception:  # noqa: BLE001 - the report is made without what a source holds
            not_listed.extend(kinds)
            return None

    def handed(values: Iterable, kind: str) -> tuple[str, ...]:
        """*values* that are text, without the spaces around them: an empty one is no value.
        A value that is not text is passed over under *kind*."""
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
    """Add the routes to *app*. Everything they need of the app is handed in.
    ``gate_api.asked_here`` says what the two flags mean."""
    held = _Held()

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
        facts, known, not_listed, passed_over = gather()
        try:
            report = diagnostics.build_report(
                data.get("note") or "", facts=facts, logs=data.get("logs", "this_run"),
                known=known, not_listed=not_listed, passed_over=passed_over)
        except ValueError as refused:
            if str(refused) not in REFUSED:
                raise
            error, message = REFUSED[str(refused)]
            return jsonify({"error": error, "message": message}), 400
        return jsonify({"id": held.put(report), "text": report.text, "sha256": report.sha256,
                        "size": report.size, "made_at": f"{report.made_at:%Y-%m-%dT%H:%M:%SZ}",
                        "logs": report.logs, "removed": report.removed, "send_to": SEND_TO,
                        "message": MESSAGE})

    @app.route("/api/diagnostics/<report_id>")
    @requires_auth
    @refusals
    def diagnostics_give(report_id: str):
        """The bytes of a report that was made, as a file to save: the text that was answered,
        not made again."""
        asked_here(local_only, behind_proxy, "A diagnostics report is made")
        report = held.get(report_id)
        if report is None:
            return jsonify({"error": "gone",
                            "message": "This report is no longer kept. Make it again."}), 404
        # Nothing of the report goes into the activity log, nor anything of what it took out. A
        # request for the headers alone is given no bytes.
        if request.method == "GET":
            audit("diagnostics_given", size=report.size, sha256=report.sha256)
        name = f"cc-diagnostics-{report.made_at:%Y%m%d-%H%M%S}Z.txt"
        return Response(report.text.encode("utf-8"), content_type="text/plain; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"',
                                 "X-Content-SHA256": report.sha256})
