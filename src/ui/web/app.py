"""Mobile-friendly Flask remote for headless Cyber Controller.

Bind to 127.0.0.1 unless CC_WEB_ALLOW_LAN=1. TLS via CC_WEB_CERT and CC_WEB_KEY is strongly
recommended on a LAN. There are no default credentials. Without a configured password the server
prints a strong one-time password. Credential checks take constant time.

Socket.IO requires an authenticated session and a valid CSRF token at connect. Each event
rechecks authentication and validates its target port. State-changing POSTs also require CSRF.
Keep cors_allowed_origins explicit, never '*'. Sign-ins, commands and flashes are rate-limited
by IP.

The signing key persists with mode 0600 so signatures survive restarts. Use strict security
headers and an HttpOnly, SameSite=Strict cookie, Secure over TLS. The optional shared AuditTrail
records flashes, commands and authentication events.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import hmac
import json
import logging
import os
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Iterable, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from flask import (
    Flask,
    Response,
    abort,
    after_this_request,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
)
from flask.globals import request_ctx
from flask_socketio import SocketIO, emit, join_room, leave_room

from src.config import loadout
from src.config import settings as app_settings
from src.config.settings_schema import SETTINGS, SettingsView, rejected_in
from src.core import flash_backends, flash_badges, host_shell, node_provision, tool_process
from src.core.action_resolver import FailedWrite, failed_write
from src.core.channel_survey import survey_channels
from src.core.command_secrets import lines_without_secrets
from src.core.cross_comm import EventBus, TargetPool
from src.core.deadman_auth import MOST_WRONG
from src.core.device_manager import (
    BeforeWrite,
    ConnectionBinding,
    DeviceManager,
    Presses,
    UnlockMayHaveCounted,
    UnlockNotKnown,
    presses_in,
    usb_identity,
)
from src.core.device_readiness import DeviceStatusFacts, explain_readiness
from src.core.flash_engine import CRACK_SCRATCH_FOLDER, FlashEngine
from src.core.health_monitor import AccessoryHealth
from src.core.lifecycle import CallbackScope, ScopeClosedError, dispatch_owned
from src.core.macro_catalog import MacroCatalog, MacroInvalid, MacroLocked, MacroNotFound
from src.core.nodes_controller import AlreadyAttachedError, NodesController
from src.core.redaction import Known
from src.core.resources import resource_path
from src.core.serial_handler import PortInUse, WithheldLine, WriteDisposition
from src.core.storage import paths
from src.core.target_freshness import summarize_freshness
from src.core.uploads import keys as upload_keys
from src.models.device import Device
from src.protocols import resolve_protocol_name
from src.security import secure_store, web_lockout
from src.security.audit_trail import AuditTrail
from src.security.desktop_bootstrap import LOOPBACK_HOSTS, BootstrapResult, DesktopBootstrap
from src.security.file_lock import LockNotHeld
from src.security.web_auth import (
    RateLimiter,
    csrf_valid,
    load_or_create_secret_key,
    new_csrf_token,
    resolve_web_credentials,
)
from src.ui.web import (
    activity_api,
    analysis_api,
    board_api,
    crack_file_api,
    diagnostics_api,
    downloads_api,
    event_log_api,
    field_wiring,
    firmware_files_api,
    flash_list_api,
    gate_api,
    help_api,
    logs_api,
    macro_api,
    map_cache_api,
    map_files_api,
    map_trail_api,
    mesh_api,
    recon_api,
    recon_boards,
    request_log,
    ruview_api,
    tool_lines,
    update_install_api,
)
from src.ui.web.body_wait import limit_body_wait
from src.ui.web.door import (
    OLD_PAGES,
    WHILE_SHUT,
    Ends,
    Farewell,
    Handshake,
    Made,
    SignedIn,
    WebApp,
)
from src.ui.web.json_body import NestedTooDeep
from src.ui.web.sockets import Sockets

log = logging.getLogger(__name__)

# In a frozen build, __file__ points to a directory without web assets.
# resource_path finds the templates and static files bundled by build.py.
_TEMPLATE_DIR = resource_path("src", "ui", "web", "templates")
_STATIC_DIR = resource_path("src", "ui", "web", "static")
_MAPS_DIR = resource_path("src", "config", "maps")


def _world_outline_response(maps_dir: "Path | None" = None):
    """Serve the bundled Natural Earth 1:110m country and coastline outline as
    application/geo+json. Return JSON with 503 if missing. Only resource_path or the internal
    maps_dir test override can select the asset. No request paths or providers, network access
    or writes.
    """
    directory = Path(maps_dir) if maps_dir is not None else _MAPS_DIR
    if not (directory / "world_110m.geojson").is_file():
        return jsonify({"error": "world outline is currently unavailable"}), 503
    return send_from_directory(directory, "world_110m.geojson", mimetype="application/geo+json")


_MAX_CONTENT_LENGTH = 256 * 1024
_MAX_COMMAND_LEN = 256
SENT_NOT_KNOWN = ("The command may have reached {port}. The write began and then failed, so the "
                  "app cannot tell. Check what the board printed in the Terminal. Do not send "
                  "the command again until you know the board's state.")
#: Only a serial receipt showing zero bytes makes it safe to suggest a retry.
NOTHING_SENT = ("The app failed while sending to {port}, before any of the command reached the "
                "port. The command was not sent. You can send it again.")
#: A failed write may still count toward erasing the board. The failure also
#: puts the connection in an error state, so the gate disappears until reconnect.
GATE_NOT_KNOWN = (
    "The password may have reached the Dead Man's Switch gate on {port}, and the gate may have "
    "counted it as a wrong attempt. The write began and then failed, so the app cannot tell. "
    "The gate erases the board after {most} wrong ones. Do not type the password again yet. "
    "The connection to {port} failed with the write, and the app shows no gate for {port} "
    "until it is connected again. Connect {port} again and read what the board prints first: "
    "its prompt again, or the attempts it has left. If it prints nothing, check the board "
    "itself before you try again.")
GATE_NOT_SENT = "No byte of the password was sent to {port}. Check the connection, then try again."
#: The whole line went out. Failure to read the reply doesn't imply a lost connection.
GATE_NOT_READ = (
    "The password went to the Dead Man's Switch gate on {port}, and the gate counted it if it "
    "was wrong. The app failed before it read the gate's answer, so it cannot tell whether the "
    "gate took the password. The gate erases the board after {most} wrong ones. Do not type the "
    "password again yet. Read what the board on {port} printed after it first: its prompt "
    "again, or the attempts it has left. If it printed nothing, check the board itself before "
    "you try again.")
#: Losing the link before the reply leaves both acceptance and refusal possible.
GATE_NO_ANSWER = (
    "The password went to the Dead Man's Switch gate on {port}, and the connection ended before "
    "the board answered. The board may have taken it and started, or counted it as a wrong "
    "attempt: the app cannot tell. The gate erases the board after {most} wrong ones. Do not "
    "type the password again yet. Connect {port} again and read what the board prints first. "
    "Its prompt again means it is still locked. If it prints nothing, check the board itself. "
    "This stays until {port} shows its prompt again, until Identify finds what the board runs, "
    "or until you dismiss it.")
UNLOCK_WORDS = {UnlockNotKnown.WRITE_BROKE: GATE_NOT_KNOWN,
                UnlockNotKnown.ANSWER_NOT_READ: GATE_NOT_READ,
                UnlockNotKnown.NO_ANSWER: GATE_NO_ANSWER}
_MAX_LABEL_LEN = 64
#: qFlipper-cli finds the device itself, without a port.
_FLIPPER_OVER_USB = "the Flipper over USB"


def _named_port(value: object) -> str:
    """The requested port, stripped, or "" for a missing or invalid name. Require one printable
    line within the label limit. Controls such as tabs or line breaks could inject text into the
    flash log every page sees.
    """
    if not isinstance(value, str):
        return ""
    name = value.strip()
    return name if len(name) <= _MAX_LABEL_LEN and name.isprintable() else ""


def _load_profiles() -> dict[str, Path]:
    """Firmware profile names and paths, as the firmware list has them."""
    return flash_badges.profiles()


def _flash_rows(installed=None, profiles=None) -> dict[str, list]:
    """Pass *installed* and *profiles* to flash_badges.rows. Keep Row.as_dict() order within
    flashable and unavailable, with cats covering both groups.
    """
    listing = flash_badges.rows(installed, profiles)
    return {
        "flashable": [row.as_dict() for row in listing if not row.reason],
        "unavailable": [row.as_dict() for row in listing if row.reason],
        "cats": flash_badges.categories(listing),
    }


def _resolve_client_ip(remote_addr: str | None, forwarded_for: str,
                       trusted_proxy_ips: frozenset[str]) -> str:
    """Client address for rate limits and audit, independent of Flask.

    By default use the peer address, even if everyone behind a proxy then shares one bucket and
    audit identity. Trust X-Forwarded-For only from a trusted peer. Walk from the right to the
    first untrusted hop, falling back to the peer. Each trusted proxy must append the peer it
    saw so we stop before any entries the client could forge on the left.
    """
    peer = remote_addr or "unknown"
    if peer not in trusted_proxy_ips:
        return peer  # An untrusted peer can forge X-Forwarded-For.
    for hop in reversed([h.strip() for h in forwarded_for.split(",") if h.strip()]):
        if hop not in trusted_proxy_ips:
            return hop
    return peer  # No client address beyond the trusted proxies.


def _prints_from_air(hub: Any, port: str) -> "tuple[str, ...] | None":
    """What the hub's ingestor knows of *port*: the names of what its board showed running that
    prints what other devices send, an empty tuple when it is known that nothing such runs, None
    when not known. With no hub nothing is known, so no position is taken as sure.
    """
    ingestor = getattr(hub, "ingestor", None)
    return None if ingestor is None else ingestor.prints_from_air(port)


def note_page(response):
    page_served = current_app.extensions.get("cc_page_served")
    if page_served is None:
        return response
    # A late opener failure must not interrupt someone already using the app.
    page = response.status_code == 200 and response.mimetype == "text/html"
    signed_in = request.endpoint == "desktop_auth" and response.status_code == 302
    if request.method == "GET" and (page or signed_in):
        page_served.set()
    return response


def create_app(
    device_manager: DeviceManager,
    flash_engine: FlashEngine,
    event_bus: EventBus,
    target_pool: TargetPool,
    *,
    audit: Any = None,
    allowed_origins: list[str] | None = None,
    nodes_controller: NodesController | None = None,
    trusted_proxies: list[str] | None = None,
    desktop_token: str | DesktopBootstrap | None = None,
    capture_store: Any = None,
    host_shell_loopback: bool = False,
    macro_recorder: Any = None,
    auto_router: Any = None,
    tail_tracker: Any = None,
    sensing_model: Any = None,
    lifecycle: CallbackScope | None = None,
    availability=None,
    ble_history=None,
    recon=None,
    clock: Callable[[], float] | None = None,
    analyzer_ingestor: Any = None,
    observed: Any = None,
    field: Callable[..., field_wiring.FieldContext] | None = None,
) -> tuple[Flask, SocketIO]:
    """Return the Flask app and SocketIO server.

    The caller supplies and closes the manual update service (*availability*). Without it,
    version reads still work but checks do not. Requests never create or start a checker.

    Sign-in and request limits use *clock* or the monotonic clock so tests can control the
    windows independently of machine speed. A test *field* factory takes FieldContext keywords,
    including the app's auth and CSRF decorators. *capture_store* is the optional CaptureStore
    shared with the hub.

    Only the loopback desktop shell supplies *desktop_token*, a one-time secret or a
    DesktopBootstrap whose owner issues it. /desktop-auth?token= consumes it once and opens a
    session at a clean URL. Browsers refuse relative fetch() from a user:pass@host page. The
    holder can also carry the server login without putting it in the environment. On the LAN web
    server the route returns 404.
    """

    app = WebApp(
        __name__,
        template_folder=str(_TEMPLATE_DIR),
        static_folder=str(_STATIC_DIR),
        while_shut=WHILE_SHUT,
        old_pages=OLD_PAGES,
    )
    app.json = NestedTooDeep(app)
    callbacks = lifecycle if lifecycle is not None else CallbackScope()
    analyzers = analysis_api.AnalyzerState(now=clock or time.monotonic)
    app.extensions["cc_analyzers"] = analyzers
    if observed is not None:
        app.extensions["cc_observed"] = observed
    accessories = AccessoryHealth(now=clock or time.monotonic)
    app.extensions["cc_accessory_health"] = accessories
    startup_port = app_settings.saved_serial_port()
    if analyzer_ingestor is not None:
        analyzers.attach(analyzer_ingestor, callbacks)
        callbacks.register(analyzer_ingestor.add_event_observer,
                           analyzer_ingestor.remove_event_observer, accessories.observe)
    from src.ui.web import server_lifecycle

    work = server_lifecycle.WorkTracker()
    app.extensions["cc_runtime_work"] = work
    # Starting stoppable work and closing share this lock. A request admitted before
    # shutdown mustn't start a job after the last stop request.
    # A workspace binding can enter the same start guard in an existing service.
    _start_lock = threading.RLock()
    _closing = threading.Event()

    def _closing_answer():
        return jsonify({"error": "Cyber Controller is closing, so this was not started."}), 503

    @app.before_request
    def _enter_runtime_request():
        if request.path.startswith("/api/desktop-close/"):
            return None
        lease = callbacks.activity()
        try:
            lease.__enter__()
        except ScopeClosedError:
            return jsonify({"error": "application is closing"}), 503
        # Kept on the context of this one request. One made inside it, as a save of the workspace's
        # appearance makes one, can share its ``g``, and a copy of its context on another thread
        # shares its ``request``. The end of either would give this lease back too early.
        request_ctx._cc_runtime_lease = lease
        limit_body_wait(request.environ)

    @app.teardown_request
    def _leave_runtime_request(_error):
        # A streamed answer can end its request twice, so the lease is taken off the first time.
        lease = request_ctx.__dict__.pop("_cc_runtime_lease", None)
        if lease is not None:
            lease.__exit__(None, None, None)
    # The signing key persists with mode 0600. Session validity also depends on the generation.
    app.secret_key = load_or_create_secret_key()
    tls_enabled = bool(os.environ.get("CC_WEB_CERT") and os.environ.get("CC_WEB_KEY"))
    # Secure cookies stay off plaintext connections. Local TLS enables them by default.
    # When a proxy terminates TLS, set CC_WEB_COOKIE_SECURE=1 because this process sees HTTP.
    # Use 0 for plain HTTP. Never let a request header choose the policy.
    _cookie_secure_env = os.environ.get("CC_WEB_COOKIE_SECURE")
    cookie_secure = tls_enabled if _cookie_secure_env is None else _cookie_secure_env == "1"
    app.config.update(
        MAX_CONTENT_LENGTH=_MAX_CONTENT_LENGTH,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=cookie_secure,
    )

    # Keep the origin list explicit. Never allow a wildcard.
    origins = allowed_origins if allowed_origins is not None else []
    socketio = Sockets(app, signed_in=lambda: _socket_authed(), running=callbacks,
                       shut=gate_api.shut,
                       async_mode="threading", cors_allowed_origins=origins)
    profiles = _load_profiles()
    # The workspace judges a flash by the row of the same profiles, for the build it names.
    app.extensions["cc_flash_profiles"] = profiles

    # The shell and server must share the same single-use token.
    _desktop_bootstrap = (desktop_token if isinstance(desktop_token, DesktopBootstrap)
                          else DesktopBootstrap(desktop_token))

    creds, _generated = resolve_web_credentials(log, _desktop_bootstrap.credential)
    login_limiter = RateLimiter(max_events=8, window_seconds=60.0, clock=clock)
    cmd_limiter = RateLimiter(max_events=60, window_seconds=10.0, clock=clock)

    # In-process callers need the live generation. Never serialize this object into a response.
    app.extensions["cc_web_credentials"] = creds

    # A password change, clear or restart invalidates cookies from the previous generation, and a
    # sign-out one sign-in. Passive serial subscribers and live shells may never send another
    # event, so track each socket's generation and sign-in at connect time and disconnect the
    # sockets of an ended one.
    _connected_sids: dict[str, tuple[str, bytes | None]] = {}
    # The cookie holds the whole session, so a copy of it stays good until its sign-in is named
    # here. The generation says when the name can be forgotten.
    _ended: dict[bytes, str] = {}
    _sids_lock = threading.Lock()

    def _sign_in_name() -> bytes | None:
        from src.ui.web.workspace.kit.staging import session_id

        return session_id() if "csrf" in session else None

    def _clear_login():
        if "csrf" in session and "cc_staged" in app.extensions:
            from src.ui.web.workspace.kit.staging import session_id
            app.extensions["cc_staged"].revoke(session_id())
        session.clear()

    def _session_live() -> bool:
        """True iff the current request's session carries the live credential generation and was
        not signed out."""
        return (csrf_valid(creds.generation, session.get("cred_gen"))
                and _sign_in_name() not in _ended)

    def _revoke_other_sessions() -> None:
        """Disconnect sockets with a stale credential generation.

        creds.generation is read under _sids_lock, where connect also rechecks it before
        registering a socket. A change or clear may have overtaken the caller. Using the
        caller's generation could drop a newer session or spare a stale one.

        The acting tab loses its old socket too. Socket.IO won't reconnect after a server
        disconnect, so recoverSocketAfterAuthChange in reform.js reconnects with the new cookie.
        """
        if "cc_staged" in app.extensions:
            app.extensions["cc_staged"].revoke()
        _drop_sockets(lambda generation, _name: not csrf_valid(creds.generation, generation))
        with _sids_lock:
            for name in [n for n, gen in _ended.items() if not csrf_valid(creds.generation, gen)]:
                del _ended[name]

    def _drop_sockets(ended: Callable[[str, bytes | None], bool]) -> None:
        """Disconnect every socket whose generation and sign-in *ended* picks."""
        with _sids_lock:
            stale = [sid for sid, made in _connected_sids.items() if ended(*made)]
            for sid in stale:
                _connected_sids.pop(sid, None)
        socketio.settle(stale)
        for sid in stale:
            try:
                if socketio.connecting(sid):
                    socketio.shut_out(sid)
                socketio.server.disconnect(sid, namespace="/")
            except Exception:  # noqa: BLE001 — a sid already gone is fine; keep sweeping the rest
                log.debug("disconnect of stale socket %s failed (already gone?)", sid)

    # The host shell runs commands on this machine. Register its handlers only on loopback
    # with CC_WEB_HOST_SHELL=1 and LAN access disabled. The UI reads the reason from
    # /api/host-shell when the shell is unavailable.
    host_shell_enabled, host_shell_reason = host_shell.availability_from_env(is_loopback=host_shell_loopback)
    if host_shell_enabled:
        log.info("Host shell ENABLED (loopback, opt-in) — a console onto this machine is exposed on the UI")

    # The controller keeps vault keys out of the web request path.
    nodes = nodes_controller if nodes_controller is not None else NodesController(device_manager)

    # Share one recorder so concurrent requests can't both start playback.
    if macro_recorder is None:
        from src.core.macro_recorder import MacroRecorder

        macro_recorder = MacroRecorder()

    # The tracker reports repeat sightings across time windows and takes no action.
    if tail_tracker is None:
        from src.core.tail_detect import PersistenceTracker

        tail_tracker = PersistenceTracker()

    # An embedded app can omit the audit trail. Warn if sign-ins and device operations
    # will go unrecorded.
    if audit is None:
        log.warning(
            "Web remote created without an audit sink — auth/flash/serial events will NOT be "
            "recorded. Pass audit=AuditTrail(persist_path=...) for a durable forensic trail."
        )

    # Trust X-Forwarded-For only from a direct peer listed in CC_WEB_TRUSTED_PROXIES.
    # Otherwise a client could choose its own rate-limit bucket and audit identity.
    trusted_proxy_ips = frozenset(p.strip() for p in (trusted_proxies or ()) if p.strip())

    def local_request(what: str) -> None:
        gate_api.asked_here(bool(host_shell_loopback), bool(trusted_proxy_ips), what)

    def _client_ip() -> str:
        return _resolve_client_ip(
            request.remote_addr, request.headers.get("X-Forwarded-For", ""), trusted_proxy_ips
        )

    def _audit(action: str, **details: Any) -> None:
        if audit is not None:
            try:
                audit.record(action, {"ip": _client_ip(), **details})
            except Exception:
                log.exception("audit record failed")

    def _audit_counted(action: str, **details: Any) -> None:
        """Record something that can happen many times a minute: a refusal that a client with
        no session can cause as often as it likes, a key typed into the host terminal. After
        the first from an address, the ones that follow within a minute are counted and not
        written, so a flood cannot fill the log."""
        if audit is not None:
            try:
                ip = _client_ip()
                audit.record_repeat(action, {"ip": ip, **details}, source=ip)
            except Exception:
                log.exception("audit record failed")

    def _audit_command(action: str, command: str | Sequence[str], **details: Any) -> None:
        """Record a command that went to a board, or the lines of a run, and in a ``not_known``
        detail the lines after them that may have gone, without a password that is in one.
        They are cleaned as the lines of one run: the tables know a command by its first words,
        and a password may begin the line after its flag."""
        went = [command] if isinstance(command, str) else list(command)
        lines, removed = lines_without_secrets([*went, *details.get("not_known", ())])
        if "not_known" in details:
            details["not_known"] = " ; ".join(lines[len(went):])
        if removed:
            details["secret_removed"] = True
        _audit(action, command=" ; ".join(lines[:len(went)]), **details)

    def _ensure_csrf() -> str:
        token = session.get("csrf")
        if not token:
            token = new_csrf_token()
            session["csrf"] = token
        return token

    def _csp_nonce() -> str:
        # The template and the CSP header need the same nonce for this request.
        nonce = getattr(g, "_csp_nonce", None)
        if nonce is None:
            nonce = secrets.token_urlsafe(16)
            g._csp_nonce = nonce
        return nonce

    def _locked_words(lockout: dict) -> str:
        """What a refused sign-in is told: when to try again, and, for an address counted with
        every other new one, where the owner can sign in meanwhile."""
        words = f"Locked: too many failed attempts. Try again in {lockout['remaining_secs']}s."
        if lockout.get("shared"):
            words += (" Wrong passwords from addresses that have not signed in here before are"
                      " counted together. To sign in now, use a device that has signed in here"
                      " before, or sign in at this computer.")
        return words + "\n"

    def _shut_answer() -> Response | None:
        """The door's answer in place of this request's view while the access gate is locked,
        or None to let it through."""
        if request.endpoint not in OLD_PAGES:
            return gate_api.refusal(shown=request.method in ("GET", "HEAD", "OPTIONS"))
        closed = gate_api.shut()
        if closed is None:
            return None
        from src.ui.web.workspace.kit import development

        _ensure_csrf()
        return Response(
            render_template("locked.html", closed=closed,
                            workspace_served=development.served(app.config)),
            423, {**closed.headers, "Cache-Control": "no-store"})

    def _challenge() -> Response:
        return Response("Authentication required.\n", 401,
                        {"WWW-Authenticate": 'Basic realm="Cyber Controller"'})

    def requires_auth(f):
        @functools.wraps(f)
        def decorated(*args, **kwargs):
            if session.get("signed_out") and request.authorization:
                # The browser sends the password it remembers. Refused once, unread, it forgets
                # that one and asks the person.
                session.clear()
                return _challenge()
            if session.get("authenticated"):
                if _session_live():
                    _ensure_csrf()
                    return f(*args, **kwargs)
                # A stale cookie triggers a new challenge. The cookie alone doesn't count
                # as a failed password attempt.
                _clear_login()
            ip = _client_ip()
            if not login_limiter.allow(ip):
                _audit_counted("web_auth_ratelimited")
                return Response("Too many attempts. Try again later.\n", 429)
            # Restarting resets the per-IP limiter. The web login has a separate persistent
            # lockout so failed guesses here can't lock the local access gate or vice versa.
            auth = request.authorization
            # Browsers often send a first request without credentials. Counting it would
            # let anyone lock the login just by linking to the page. A sign-in that presents
            # a password takes its attempt first, so sign-ins sent together are each counted
            # before any is checked; a right password gives the attempt back.
            try:
                lockout = web_lockout.take_attempt(ip) if auth else web_lockout.status(ip)
            except LockNotHeld:
                return Response(web_lockout.NOT_COUNTED + "\n", 503, {"Retry-After": "1"})
            if lockout["locked"]:
                _audit_counted("web_auth_locked", remaining=lockout["remaining_secs"])
                return Response(_locked_words(lockout), 429)
            # Verify and read the generation together. A concurrent password change mustn't
            # stamp a session for the new password after verifying the old one.
            login_generation = creds.verify_generation(auth.username, auth.password) if auth else None
            if auth and login_generation is not None:
                web_lockout.record_success(ip)
                # Discard any session or CSRF token an attacker could have set before sign-in.
                _clear_login()
                session["authenticated"] = True
                session["user"] = auth.username
                session["csrf"] = new_csrf_token()
                session["cred_gen"] = login_generation
                _audit("web_auth_ok", user=auth.username)
                # The hook below let this request by with no sign-in to judge.
                shut = _shut_answer() if hasattr(request_ctx, "_cc_unjudged") else None
                return f(*args, **kwargs) if shut is None else shut
            # A mistyped username could be a password. Record only a known name.
            named = bool(auth) and hmac.compare_digest(
                (auth.username or "").encode("utf-8"), creds.username.encode("utf-8"))
            _audit_counted("web_auth_fail", user=(creds.username if named else None),
                           presented=bool(auth))
            return _challenge()

        return app.guarded(decorated, Made(SignedIn(), app.token_of(f)))

    def requires_csrf(f):
        @functools.wraps(f)
        def decorated(*args, **kwargs):
            token = request.headers.get("X-CSRF-Token")
            if not token:
                token = _json_body().get("_csrf")
            if not csrf_valid(session.get("csrf"), token):
                _audit_counted("web_csrf_fail", path=request.path)
                abort(403)
            return f(*args, **kwargs)

        return app.asks_token(decorated, "header or body")

    def requires_csrf_header(f):
        """Check only X-CSRF-Token before reading a raw body. A missing or invalid header must fail
        without the JSON fallback used by requires_csrf.
        """
        @functools.wraps(f)
        def decorated(*args, **kwargs):
            if not csrf_valid(session.get("csrf"), request.headers.get("X-CSRF-Token")):
                _audit_counted("web_csrf_fail", path=request.path)
                abort(403)
            return f(*args, **kwargs)

        return app.asks_token(decorated, "header")

    # Track scans so shutdown can tell the user which ones are still running.
    def _start_scan_thread(run, label):
        work.dispatch(
            lambda body: threading.Thread(target=body, name="recon-scan", daemon=True).start(),
            run, label, kind="scan")

    if recon is None:
        def recon(start_thread):
            from src.core import install
            from src.core.recon.scan_store import ScanStore
            from src.core.recon.service import ReconService

            return ReconService(ScanStore(install.recon_dir() / "scans"), start_thread=start_thread)

    recon_service = recon(_start_scan_thread)
    # Radio jobs use the same send checks as interactive commands.
    recon_service.attach_boards(recon_boards.AppBoards(
        device_manager, lambda port, command, confirmed, *, stopped=None: _send(
            port, command, confirmed, origin=Origin.STEP, stopped=stopped),
        lambda: app.config.get("cc_hub")))
    app.extensions["cc_recon"] = recon_service

    @contextlib.contextmanager
    def _starting_stoppable_work():
        """Hold the start lock around the start of stoppable work. False once closing began."""
        with _start_lock:
            yield not _closing.is_set()

    recon_api.register(
        app, service=recon_service, requires_auth=requires_auth, requires_csrf=requires_csrf,
        requires_csrf_header=requires_csrf_header, audit=_audit,
        load_settings=lambda: app_settings.load_settings(),
        patch_settings=lambda changes: app_settings.patch_settings(changes),
        starting=_starting_stoppable_work, local_only=bool(host_shell_loopback),
        behind_proxy=bool(trusted_proxy_ips))

    ruview_api.register(
        app, requires_auth=requires_auth, requires_csrf=requires_csrf, audit=_audit,
        load_settings=lambda: app_settings.load_settings(),
        patch_settings=lambda changes: app_settings.patch_settings(changes))

    gate_api.register(
        app, requires_auth=requires_auth, requires_csrf=requires_csrf,
        local_only=bool(host_shell_loopback), behind_proxy=bool(trusted_proxy_ips))

    help_api.register(app, requires_auth=requires_auth)

    firmware_files_api.register(
        app, requires_auth=requires_auth, requires_csrf=requires_csrf,
        requires_csrf_header=requires_csrf_header, audit=_audit,
        limited=lambda: not cmd_limiter.allow(_client_ip()),
        local_only=bool(host_shell_loopback), behind_proxy=bool(trusted_proxy_ips))

    downloads_api.register(app, requires_auth=requires_auth, requires_csrf=requires_csrf,
                           audit=_audit)

    request_log.register(app, behind_proxy=bool(trusted_proxy_ips))

    def _dispatch_board(run, label, *, kind, target, relation="on", job=""):
        with _start_lock:
            if _closing.is_set():
                abort(503)
            return work.dispatch(
                lambda go: threading.Thread(target=go, daemon=True).start(), run, label,
                must_finish=True, kind=kind, target=target, relation=relation, job=job)

    tell = functools.partial(tool_lines.ToolLines(Known.here()).tell, socketio)
    board_api.register(
        app, engine=flash_engine, emit=tell,
        requires_auth=requires_auth, requires_csrf=requires_csrf, body=lambda: _json_body(),
        audit=_audit, load_settings=lambda: app_settings.load_settings(),
        limited=lambda: not cmd_limiter.allow(_client_ip()),
        known_port=lambda port: _known_port(port),
        release_port=lambda port: device_manager.close_connection(port),
        hand_over=lambda port, board: _hand_over(port, board),
        dispatch=_dispatch_board,
        local_only=bool(host_shell_loopback), behind_proxy=bool(trusted_proxy_ips))

    flash_list_api.register(app, requires_auth=requires_auth, profiles=profiles)
    map_trail_api.register(app, requires_auth=requires_auth, requires_csrf=requires_csrf,
                           body=lambda: _json_body(), behind_proxy=bool(trusted_proxy_ips))

    diagnostics_api.register(
        app, requires_auth=requires_auth, requires_csrf=requires_csrf, audit=_audit,
        limited=lambda: not cmd_limiter.allow(_client_ip()),
        local_only=bool(host_shell_loopback), behind_proxy=bool(trusted_proxy_ips),
        gather=functools.partial(
            diagnostics_api.gathered, targets=target_pool.all,
            captures=capture_store.all if capture_store is not None else list,
            held_apart=capture_store.rows_held_apart if capture_store is not None else list,
            devices=device_manager.list_devices, credentials=creds,
            settings_file=paths.file("settings"), environ=os.environ,
            ui="desktop" if desktop_token is not None else "web"))

    # Look up the hub lazily because the app gets it after registration.
    from src.ui.web import target_actions_api
    target_actions_api.register(
        app, hub=lambda: app.config.get("cc_hub"), requires_auth=requires_auth,
        requires_csrf=requires_csrf, body=lambda: _json_body(), audit_command=_audit_command,
        limited=lambda: not cmd_limiter.allow(_client_ip()),
        known_port=lambda port: _known_port(port), busy=flash_engine.is_port_busy,
        load_settings=lambda: app_settings.load_settings(),
        confirmed=lambda data: _confirmed(data),
        confirm_body=lambda danger, text, error: _confirm_body(danger, text, error),
        gated=lambda port: _gated(port), max_line=_MAX_COMMAND_LEN,
        danger_of=lambda line, port: _danger_of(line, port), admit=lambda: field_ctx.admit())

    from src.ui.web import relay_api
    relay_api.register(
        app, hub=lambda: app.config.get("cc_hub"), requires_auth=requires_auth,
        requires_csrf=requires_csrf, body=lambda: _json_body(),
        known_port=lambda port: _known_port(port))

    from src.ui.web import firmware_choice_api
    firmware_choice_api.register(
        app, dm=device_manager, requires_auth=requires_auth,
        requires_csrf=requires_csrf, body=lambda: _json_body(), audit=_audit)

    def _stop_network_scans() -> list[str]:
        """STOP ALL stops this app's network scans too, each with the scan service's own stop.
        What was asked is recorded by ``_record_app_stops``, after the boards' send."""
        return list(recon_service.cancel_network())

    def _stop_app_work() -> dict:
        """STOP ALL also stops this app's own work that sends, listens or records: every field
        service (Drive, SDR jobs, Listen, aircraft, LoRa listen, chat and sender, host radio,
        deep scan, scanner nodes, alert watches, the upload queue) and a macro being played.
        A new live source joins by being a field service in ``field_wiring.SERVICE_MODULES``
        with ``cancel_all`` and ``close``: STOP ALL and shutdown then reach it with no other
        change. The crack, the tool installs and anything that writes a board (flash, erase,
        restore) are left alone: none of them sends, listens or records.

        The field services are told on threads of their own, so nothing here waits for one to
        end, and nothing here writes the activity log: ``_record_app_stops`` does, once the
        boards were sent their stop. What is said is what was asked, not what has stopped:
        ``macro_stopped`` when a macro was playing and ``field_stopped`` with the services that
        had work running, each ``None`` when it could not be asked."""
        said: dict = {}
        # Publish the stop before the macro releases a port to a waiting command.
        try:
            field_work = field_ctx.ask_to_stop()
        except Exception:  # noqa: BLE001 - the boards are still stopped whatever this did
            log.exception("STOP ALL could not ask the field services to stop")
            field_work = None
        if field_work is None:
            said["field_stopped"] = None
        elif field_work:
            said["field_stopped"] = field_work
        try:
            playing = macro_recorder.is_playing
            macro_recorder.stop_playback()
        except Exception:  # noqa: BLE001 - the boards are still stopped
            log.exception("STOP ALL could not ask the macro to stop")
            said["macro_stopped"] = None
        else:
            if playing:
                said["macro_stopped"] = True
        return said

    def _record_app_stops(said: dict) -> None:
        """Write to the activity log what STOP ALL asked of this app's own work, as *said* in
        its receipt. Each record takes the log's file lock and waits for the disk, so it is
        written after the boards' send, never before."""
        from src.core.alerts.notices import tell

        tell(getattr(app.extensions.get("cc_field"), "notices", None), "event", "stop_all")
        user = session.get("user")
        for scan_id in said.get("scans_stopped") or ():
            _audit("recon_cancel", user=user, scan=scan_id)
        if said.get("macro_stopped") is True:
            _audit("stop_all_work", user=user, work="macro")
        for name in said.get("field_stopped") or ():
            _audit("stop_all_work", user=user, work=name)

    from src.ui.web import broadcast_api
    broadcast_api.register(
        app, hub=lambda: app.config.get("cc_hub"), requires_auth=requires_auth,
        requires_csrf=requires_csrf, body=lambda: _json_body(), audit_command=_audit_command,
        limited=lambda: not cmd_limiter.allow(_client_ip()),
        known_ports=lambda ports: _known_ports(ports),
        load_settings=lambda: app_settings.load_settings(),
        confirmed=lambda data: _confirmed(data),
        confirm_body=lambda danger, text, error: _confirm_body(danger, text, error),
        gate_body=lambda port: _gate_body(port), stop_order=device_manager.stop_order,
        admit=lambda: field_ctx.admit(), stop_scans=_stop_network_scans,
        stop_work=_stop_app_work, record_stops=_record_app_stops)

    # The SAFE lamp and send confirmations share the board's reported arm state.
    from src.core import arm_gate
    from src.ui.web import arm_api
    arm_api.register(
        app, dm=device_manager, requires_auth=requires_auth, requires_csrf=requires_csrf,
        body=lambda: _json_body(), audit=_audit,
        limited=lambda: not cmd_limiter.allow(_client_ip()),
        known_port=lambda port: _known_port(port), busy=flash_engine.is_port_busy,
        gated=lambda port: _gated(port), admit=lambda: field_ctx.admit())

    # Refresh the SAFE lamp on reports and link changes. Aging alone needs no event.
    lamp_told: dict = {}
    lamp_lock = threading.Lock()

    def _lamp_boards() -> dict:
        # A disconnected board may still be transmitting.
        return arm_gate.lamp(device_manager.list_devices() + device_manager.list_gone(),
                             time.monotonic())

    def _lamp_moved() -> None:
        boards = _lamp_boards()
        for board in boards["armed_boards"]:
            del board["age_s"]
        with lamp_lock:
            if boards == lamp_told.get("boards"):
                return
            lamp_told["boards"] = boards
        socketio.emit("safety_changed")

    from src.core.gps_tracker import GpsTracker

    _gps_tracker = GpsTracker(lambda port: _prints_from_air(app.config.get("cc_hub"), port))
    _gps_connections: dict[int, tuple[Any, Callable[[str], None]]] = {}
    _gps_connections_lock = threading.RLock()
    _gps_links = {}

    def _link_number(port, conn):
        previous = _gps_links.get(port)
        if previous is None or previous[0] is not conn:
            _gps_links[port] = conn, _gps_tracker.begin_link(port)
        return _gps_links[port][1]

    def _feed_gps(port):
        with _gps_connections_lock:
            conn = device_manager.get_connection(port)
            if conn is None or not hasattr(conn, "on_line"):
                return
            token = _link_number(port, conn)
            earlier = _gps_connections.pop(id(conn), None)
            if earlier is not None:
                conn.remove_line_callback(earlier[1])
            feed = callbacks.guard(functools.partial(_gps_tracker.update, port=port, token=token))
            _gps_connections[id(conn)] = (conn, feed)
            conn.on_line(feed)

    def _watch_link(_port: str, conn) -> None:
        with _gps_connections_lock:
            token = _link_number(_port, conn)

        # The board's last report stays valid until the link reports it has closed.
        def changed(_state):
            with _gps_connections_lock:
                if _gps_links.get(_port) == (conn, token):
                    _gps_links.pop(_port)
                _gps_tracker.forget(_port, token=token)
            accessories.forget(_port)
            socketio.emit("safety_changed")

        accessories.forget(_port)
        conn.on_state_change(callbacks.guard(changed))

    callbacks.register(device_manager.on_connection_opened,
                       device_manager.remove_connection_opened_callback, _watch_link)
    callbacks.register(lambda cb: event_bus.subscribe(arm_gate.SAID, cb),
                       lambda cb: event_bus.unsubscribe(arm_gate.SAID, cb),
                       lambda _topic, _payload: _lamp_moved())

    from src.core import mesh_messages

    heard = mesh_api.register(
        app, hub=lambda: app.config.get("cc_hub"), requires_auth=requires_auth,
        requires_csrf=requires_csrf, now=time.time, store=mesh_messages.MeshMessages(),
        device_manager=device_manager, emit=lambda event, payload: socketio.emit(event, payload),
        body=lambda: _json_body(), audit=_audit,
        limited=lambda: not cmd_limiter.allow(_client_ip()),
        known_port=lambda port: _known_port(port))
    callbacks.register(lambda cb: event_bus.subscribe("mesh.text", cb),
                       lambda cb: event_bus.unsubscribe("mesh.text", cb), heard)

    # A write-only audit sink can't supply the activity log.
    activity_api.register(
        app, requires_auth=requires_auth, requires_csrf=requires_csrf,
        trail=audit if isinstance(audit, AuditTrail) else None,
        local_only=bool(host_shell_loopback), behind_proxy=bool(trusted_proxy_ips))

    logs_api.register(app, requires_auth=requires_auth, requires_csrf=requires_csrf, audit=_audit)
    record_action = event_log_api.register(
        app, hub=lambda: app.config.get("cc_hub"), requires_auth=requires_auth, now=time.time)
    callbacks.register(lambda cb: event_bus.subscribe("action.executed", cb),
                       lambda cb: event_bus.unsubscribe("action.executed", cb), record_action)
    map_files_api.register(app, requires_auth=requires_auth,
                           requires_csrf=requires_csrf_header,
                           behind_proxy=bool(trusted_proxy_ips))

    # A process-local HMAC key keeps clients from deriving job owner IDs.
    from src.core import tool_jobs as _tool_jobs
    _tool_job_registry = _tool_jobs.JobRegistry()
    _tool_job_owner_key = secrets.token_bytes(32)
    _TOOL_JOB_OWNER_DOMAIN = b"cc.tooljobs.owner.v1"

    def _tool_job_owner() -> "str | None":
        """Identify the job owner by an HMAC of the session CSRF token and credential generation
        with a process-local key. Only the digest reaches the registry. Keep the raw token and
        key in this process. Ignore request body fields. A refresh with the same cookie keeps
        ownership, but a new login or generation loses it. Return None for an invalid session
        so the route returns 401.
        """
        csrf_token = session.get("csrf")
        cred_gen = session.get("cred_gen")
        if not isinstance(csrf_token, str) or not csrf_token or not _session_live():
            return None
        msg = json.dumps([_TOOL_JOB_OWNER_DOMAIN.decode(), csrf_token, str(cred_gen)]).encode("utf-8")
        return hmac.new(_tool_job_owner_key, msg, hashlib.sha256).hexdigest()

    def _make_enable_worker(pack, lease):
        """Borrow the queued destination lease and stream log lines to the job. At commit,
        translate JobCancelled to ToolCancelled. Map a cancelled EnableOutcome back to
        JobCancelled, a failure to an error (FAILED) and success to the typed result.
        """
        from src.core import tool_bundle

        def worker(emit, should_cancel, begin_commit):
            def on_line(line):
                emit("", None, None, str(line))   # Leave phase and counters unchanged.

            def bridged_begin_commit():
                try:
                    begin_commit()
                except _tool_jobs.JobCancelled:
                    raise tool_bundle.ToolCancelled("cancelled before commit")

            outcome = tool_bundle.enable_bundled_result(
                pack, on_line=on_line, should_cancel=should_cancel,
                begin_commit=bridged_begin_commit, lease=lease)
            if outcome.status == "cancelled":
                raise _tool_jobs.JobCancelled(outcome.message)
            if outcome.status == "failed":
                raise RuntimeError(outcome.message)
            return {"schema_version": 1, "tool": pack.tool, "path": outcome.exe,
                    "version": pack.version, "source": "bundled",
                    "verification_method": outcome.verification_method or "sha256",
                    "state": "succeeded"}

        return worker

    def _make_install_worker(spec, lease):
        """Borrow the queued lease for the staged install and stream logs and download progress in
        completed and total bytes. At commit translate JobCancelled to ToolCancelled, then back
        for the registry. RuntimeError marks the job FAILED. On success verification_method in
        the download result names the check install_tool actually used, in order of preference
        from SHA-256 to SHA-1 to size.
        """
        from src.core import tool_bundle
        from src.core.tool_installer import install_tool

        method = "sha256" if spec.sha256 else ("sha1" if spec.sha1 else "size")

        def worker(emit, should_cancel, begin_commit):
            def on_line(line):
                emit("", None, None, str(line))

            def on_progress(done, total):
                emit("download", done, (total or None), None)

            def bridged_begin_commit():
                try:
                    begin_commit()
                except _tool_jobs.JobCancelled:
                    raise tool_bundle.ToolCancelled("cancelled before commit")

            try:
                exe = install_tool(spec, on_line=on_line, should_cancel=should_cancel,
                                   begin_commit=bridged_begin_commit, on_progress=on_progress, lease=lease)
            except tool_bundle.ToolCancelled as exc:
                raise _tool_jobs.JobCancelled(str(exc))
            return {"schema_version": 1, "tool": spec.tool, "path": exe, "version": spec.version,
                    "source": "download", "verification_method": method, "state": "succeeded"}

        return worker

    def _known_port(port: str) -> bool:
        return port in _known_ports([port])

    def _known_ports(ports: Collection[str]) -> set[str]:
        """Accept registered ports and those present in a fresh scan, rejecting names in neither.
        Scan once and only for unregistered names. Flash lists live ports, but HotPlugMonitor
        seeds _known_ports without registering devices already plugged in at startup. The
        registry alone would reject those choices.
        """
        named = set(ports)
        known = named & {d.port for d in device_manager.list_devices()}
        if known == named:
            return known
        return known | (named & {d.port for d in device_manager.scan_ports()})

    def _devices_for_display() -> list:
        """Include live ports so devices plugged in at startup have a Connect action even though
        hot-plug discovery never registered them. Registered entries take precedence because
        they carry connection state.
        """
        registered = {d.port: d for d in device_manager.list_devices()}
        merged = list(registered.values())
        for d in device_manager.scan_ports():
            if d.port not in registered:
                merged.append(d)
        return merged

    @app.context_processor
    def _inject_csrf() -> dict[str, str]:
        return {"csrf_token": session.get("csrf", ""), "csp_nonce": _csp_nonce()}

    @app.after_request
    def _security_headers(resp: Response) -> Response:
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        # Inline scripts need this response's nonce to run. Keep event handlers
        # in those scripts. Inline styles are allowed separately for escaped template values.
        nonce = _csp_nonce()
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            # Serving Socket.IO locally keeps scripts available offline without trusting a CDN.
            f"script-src 'self' 'nonce-{nonce}'; "
            "style-src 'self' 'unsafe-inline'; "
            "connect-src 'self' ws: wss:; "
            "img-src 'self' data:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
            # Restrict even injected forms to same-origin submissions.
            "form-action 'self'"
        )
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    def _observe_tail(payload: dict) -> None:
        # Only BLE devices and client stations count. A stationary access point isn't a follower.
        try:
            ttype = str(payload.get("target_type", ""))
            if ttype in ("ble", "client"):
                mac = str(payload.get("mac", ""))
                if mac:
                    label = payload.get("ssid") or payload.get("vendor") or mac
                    tail_tracker.observe(f"{ttype}:{mac}", time.time(), label=str(label))
        except Exception:
            log.debug("tail observe skipped", exc_info=True)

    def _on_target_added(_topic: str, payload: dict) -> None:
        if gate_api.shut() is None:
            socketio.emit("target_discovered", payload)
        _observe_tail(payload)

    def _on_target_updated(_topic: str, payload: dict) -> None:
        # Detection needs sightings in at least two of four windows. target.added
        # only fires once per device.
        _observe_tail(payload)

    def _on_device_connected(device) -> None:
        from src.core.alerts.notices import tell

        tell(getattr(app.extensions.get("cc_field"), "notices", None), "board", device.port, here=True)
        socketio.emit("device_connected", device.to_dict())

    def _on_device_arrived(device) -> None:
        from src.core.device_manager import (
            Origin,
            PortState,
            SendRefused,
            connect_on_arrival_enabled,
        )

        if not connect_on_arrival_enabled():
            return
        port = device.port
        reason = device_manager.arrival_status(port)
        if not reason and flash_engine.is_port_busy(port):
            reason = "Port is busy with another operation. Connect manually when it finishes."
        if reason:
            if reason != "Already connected.":
                device_manager.set_arrival_note(port, reason)
            return
        try:
            baud = int(app_settings.load_settings().get("serial", {}).get("default_baud", 115200))
            device_manager.open_connection(port, baud=baud, owner="web")
        except Exception as error:
            reason = (PortInUse.message if isinstance(error, PortInUse) else
                      "Connection on arrival failed. Connect manually to try again.")
            device_manager.set_arrival_note(port, reason)
            if audit is not None:
                try:
                    audit.record("device_connect_failed", {"port": port, "on_arrival": True})
                except Exception:
                    log.error("connection activity record failed")
            log.warning("connection on arrival failed")
            return
        _feed_gps(port)
        state = device_manager.listen(port)
        if state is PortState.UNKNOWN:
            try:
                device_manager.identify(port, origin=Origin.IDENTIFY_ON_CONNECT)
            except SendRefused:
                pass
            except Exception:
                log.debug("identification on arrival failed")
        device_manager.set_arrival_note(port, "Connected on arrival. Opening the port can restart some boards.")
        if audit is not None:
            try:
                audit.record("device_connect", {"port": port, "on_arrival": True})
            except Exception:
                log.error("connection activity record failed")

    def _on_device_disconnected(device) -> None:
        from src.core.alerts.notices import tell

        tell(getattr(app.extensions.get("cc_field"), "notices", None), "board", device.port, here=False)
        with _gps_connections_lock:
            current = device_manager.get_device(device.port)
            if current is None or current is device:
                _gps_links.pop(device.port, None)
                _gps_tracker.forget(device.port)
        accessories.forget(device.port)
        socketio.emit("device_disconnected", device.to_dict())

    callbacks.register(lambda cb: event_bus.subscribe("target.added", cb),
                       lambda cb: event_bus.unsubscribe("target.added", cb), _on_target_added)
    callbacks.register(lambda cb: event_bus.subscribe("target.updated", cb),
                       lambda cb: event_bus.unsubscribe("target.updated", cb), _on_target_updated)
    callbacks.register(device_manager.on_device_connected,
                       device_manager.remove_device_connected_callback, _on_device_connected)
    callbacks.register(device_manager.on_device_arrived,
                       device_manager.remove_device_arrived_callback, _on_device_arrived)
    callbacks.register(device_manager.on_device_disconnected,
                       device_manager.remove_device_disconnected_callback, _on_device_disconnected)

    @app.route("/")
    @requires_auth
    def index():
        return redirect("/reform")

    def _dashboard_health() -> dict[str, Any]:
        from src.core.health_monitor import HealthMonitor

        fix = _gps_tracker.snapshot()
        fields = ("has_fix", "port", "age_s", "sure", "why", "stale")
        return {
            **HealthMonitor.get_system_health(),
            "gps_fix": fix["has_fix"],
            "gps": {key: fix[key] for key in fields if key in fix},
        }

    def _gauge_ctx() -> dict[str, Any]:
        """Seed System Health so the Dashboard isn't blank before reform.js polls
        /api/system-health every five seconds.
        """
        def _color(v: float | None, invert: bool = False) -> str:
            # Low battery and high resource use are the warning cases.
            if v is None:
                return "var(--dim)"
            bad = (100 - v) if invert else v
            if bad < 60:
                return "var(--green)"
            if bad < 85:
                return "var(--yellow)"
            return "var(--red)"

        s = _dashboard_health()
        cpu, ram, disk = s["cpu_percent"], s["memory_percent"], s["disk_percent"]
        batt = s.get("battery_percent")
        return {
            "cpu_v": round(cpu), "cpu_c": _color(cpu), "cpu_n": round(cpu), "cpu_d": f"{cpu:.1f}%",
            "ram_v": round(ram), "ram_c": _color(ram), "ram_n": round(ram),
            "ram_d": f"{s['memory_used_mb'] / 1024:.1f}/{round(s['memory_total_mb'] / 1024)} GB",
            "disk_v": round(disk), "disk_c": _color(disk), "disk_n": round(disk),
            "disk_d": f"{s['disk_used_gb']}/{s['disk_total_gb']} GB",
            "batt_v": round(batt) if batt is not None else 0,
            "batt_c": _color(batt, invert=True) if batt is not None else "var(--dim)",
            "batt_n": round(batt) if batt is not None else "--",
            "batt_d": f"{round(batt)}%" if batt is not None else "no battery",
            "gps": s["gps_fix"],
        }

    def _device_readiness(dev: Device) -> dict[str, str]:
        facts = DeviceStatusFacts(
            connected=dev.connected,
            health=dev.health,
            firmware=dev.firmware,
            driver_type=dev.driver_type,
        )
        report = explain_readiness(facts)
        return {"state": report.state.value, "label": report.label, "summary": report.summary}

    def _selected_caps(dev: Any) -> list[str]:
        """Uppercase device capabilities for the chips. Empty until device_info arrives."""
        if dev is None:
            return []
        caps = getattr(dev, "runtime_capabilities", None) or ()
        return sorted(str(c).upper() for c in caps)

    def _selected_detail(dev: Any) -> str:
        """Show only identity and telemetry reported by the selected device."""
        if dev is None:
            return ""
        t = getattr(dev, "telemetry", {}) or {}
        parts = [f"{key} {t[key]}" for key in ("board", "chip", "fw", "ui") if t.get(key)]
        ops = t.get("ops")
        if isinstance(ops, dict):
            parts.append(
                f"ops {ops.get('ready', 0)}/{ops.get('planned', 0)}/"
                f"{ops.get('attachable_unavailable', 0)}"
            )
        heap = t.get("heap")
        if isinstance(heap, int):
            parts.append(f"heap {heap // 1024} KB")
        return "  ·  ".join(parts)

    @app.route("/desktop-auth")
    @app.public("The local launcher exchanges a one-time token for a session.")
    def desktop_auth():
        # A forwarded header never turns a remote peer into the local desktop. launch_web also
        # refuses any non-loopback bind carrying a bootstrap holder, including an opted-in LAN bind.
        if not gate_api.from_loopback():
            abort(404)
        result = _desktop_bootstrap.consume(str(request.args.get("token", "")))
        if result is BootstrapResult.ABSENT:
            abort(404)
        if result is not BootstrapResult.CONSUMED:
            _audit_counted("desktop_auth_fail")
            abort(403)
        _clear_login()
        session["authenticated"] = True
        session["user"] = "cc-desktop"
        session["desktop"] = True
        session["csrf"] = new_csrf_token()
        # The token is spent. Bind this session to the current generation so a restart
        # or password change revokes it too.
        session["cred_gen"] = creds.generation
        _audit("desktop_auth_ok")
        return redirect("/reform")

    @app.route("/reform")
    @requires_auth
    def reform_page():
        from src.ui.web.workspace.kit import development

        devices = _devices_for_display()
        selected = next((d for d in devices if d.connected), None)
        stored = app_settings.load_settings()
        fallback = app.extensions.get("cc_fallback_close")
        fallback_role = app.extensions["cc_fallback_role"]() if fallback else None
        return render_template(
            "reform.html",
            devices=devices,
            readiness_by_port={d.port: _device_readiness(d) for d in devices},
            device_count=len(devices),
            selected=selected,
            sel_caps=_selected_caps(selected),
            sel_detail=_selected_detail(selected),
            targets=[t.to_dict() for t in target_pool.all()],
            target_count=target_pool.count,
            sys=_gauge_ctx(),
            flash=_flash_rows(profiles=profiles),
            simple_depth=stored["interface"]["mode"] == "simple",
            loadout_choices={"tools": loadout.WORKSPACE_TOOLS,
                             "hardware": loadout.HARDWARE, "firmwares": loadout.FIRMWARES},
            startup=loadout.workspace_loadout(stored["interface"].get("loadout")),
            loadout_defaults=loadout.workspace_loadout(None),
            first_run_due=safety.needs_first_run_disclaimer(stored),
            first_run_text=safety.legal_disclaimer_text(),
            ui="desktop" if desktop_token is not None else "web",
            has_window=close_hold.has_window,
            can_quit_fallback=fallback_role is not None,
            close_notice=desktop_token is not None and (not fallback or fallback_role is not None),
            can_end_work=not fallback or fallback_role == "operator",
            # The desktop window has no address bar. While the workspace is served, these pages
            # link to the panel that chooses which GUI opens.
            workspace_served=development.served(app.config),
        )

    @app.route("/api/system-health")
    @requires_auth
    def api_system_health():
        return jsonify(_dashboard_health())

    @app.route("/api/flock")
    @requires_auth
    def api_flock():
        """USER-INITIATED ALPR-camera awareness import for a bbox (this request IS the user action
        the core gates on). Awareness-only OSINT from OpenStreetMap via the fixed-host Overpass API
        (no SSRF surface, drives no device, transmits nothing). GET ?bbox=S,W,N,E (decimal deg)."""
        from src.core import flock_osm

        parts = str(request.args.get("bbox", "")).split(",")
        if len(parts) != 4:
            return jsonify({"error": "bbox must be S,W,N,E (four decimal degrees)"}), 400
        try:
            bbox = tuple(float(p) for p in parts)
        except ValueError:
            return jsonify({"error": "bbox values must be numbers"}), 400
        try:
            geojson = flock_osm.fetch_alpr_geojson(bbox)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception:
            log.exception("flock ALPR fetch failed")
            return jsonify({"error": "Overpass fetch failed (offline or rate-limited)"}), 502
        cams = []
        for f in geojson.get("features", []):
            geo = f.get("geometry") or {}
            coords = geo.get("coordinates") or []
            if len(coords) == 2:
                props = f.get("properties") or {}
                cams.append({"lat": coords[1], "lon": coords[0], "label": props.get("ssid", "")})
        return jsonify(
            {"count": len(cams), "cameras": cams, "attribution": flock_osm.ODBL_ATTRIBUTION}
        )

    @app.route("/api/antenna")
    @requires_auth
    def api_antenna():
        """Antenna lengths from ?freq=433MHz or ?freq=433&unit=mhz, with optional velocity factor
        ?vf=0.95. Return wavelength and full, 5/8, half, quarter and eighth elements in metric
        and imperial units. Pure math, no device I/O, transmits nothing.
        """
        from src.core import antenna_calc

        freq = request.args.get("freq", "")
        if not str(freq).strip():
            return jsonify({"error": "freq is required (e.g. freq=433MHz, or freq=433&unit=mhz)"}), 400
        unit = request.args.get("unit", "mhz")
        try:
            vf = float(request.args.get("vf", "1.0"))
        except ValueError:
            return jsonify({"error": "vf must be a number in (0, 1]"}), 400
        try:
            return jsonify(antenna_calc.compute(freq, unit, vf))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/maps/world-outline")
    @requires_auth
    def api_world_outline():
        """Bundled application/geo+json for coarse offline orientation only. No streets, navigation
        or location.
        """
        return _world_outline_response()

    @app.route("/api/maps/tile-providers")
    @requires_auth
    def api_tile_providers():
        """Code-defined XYZ tile providers (id/label/attribution/max_zoom) + default id. No paths,
        location, cache inventory, or upstream URLs."""
        return map_cache_api.tile_providers_response()

    @app.route("/api/incidents/import", methods=["POST"])
    @requires_auth
    @requires_csrf_header
    def api_incidents_import():
        """Import local AntiHunter incidents.jsonl bytes and return the default-redacted
        export_bytes with no-store. Header-only CSRF keeps the body unread until validation.
        Invalid or negative raw CONTENT_LENGTH gives 411, never a normalized zero. Read
        wsgi.input directly up to 2 MiB, bypassing Flask body accessors without raising the
        global cap. No client paths, outbound sends, storage or device access.
        """
        from src.ui.web import incident_workspace_api
        status, body, headers = incident_workspace_api.import_response(
            content_type=request.content_type,
            content_length=incident_workspace_api.validated_content_length(request.environ.get("CONTENT_LENGTH")),
            read_body=lambda limit: request.environ["wsgi.input"].read(limit),
        )
        return Response(body, status=status, headers=headers)

    @app.route("/api/offline-metadata/summarize", methods=["POST"])
    @requires_auth
    @requires_csrf_header
    def api_offline_metadata_summarize():
        """Summarize pasted SigMF .sigmf-meta bytes for Offline Data with summarize_sigmf_metadata.
        Return JSON with no-store. Header-only CSRF leaves the body unread until raw
        CONTENT_LENGTH passes validation (411 if invalid or negative). Read wsgi.input directly
        up to the parser's 262144-byte cap, bypassing Flask body accessors without raising the
        global limit. No client paths, files, outbound sends, storage or device access.
        """
        from src.core.sigmf_metadata import summarize_sigmf_metadata
        from src.ui.web import offline_metadata_api
        status, body, headers = offline_metadata_api.summarize_response(
            content_type=request.content_type,
            content_length=offline_metadata_api.validated_content_length(request.environ.get("CONTENT_LENGTH")),
            read_body=lambda limit: request.environ["wsgi.input"].read(limit),
            summarize=summarize_sigmf_metadata,
        )
        return Response(body, status=status, headers=headers)

    @app.route("/api/map-tiles/<provider>/<int:z>/<int:x>/<int:y>.png")
    @requires_auth
    def api_map_tile(provider, z, x, y):
        """Read a cached tile as PNG or JPEG by content, offline. Return 204 for a miss, 404 for an
        unknown provider, 400 for bad coordinates or 502 for unusable data.
        """
        return map_cache_api.tile_response(provider, z, x, y)

    @app.route("/api/analyzers")
    @requires_auth
    def api_analyzers():
        return jsonify(analyzers.snapshot())

    @app.route("/api/ble-history")
    @requires_auth
    def api_ble_history():
        """Authenticated, uncached GET of the selected BLE journal. Only cursor (opaque) and limit
        (1..256) are allowed, each once. Reject unknown or repeated parameters before journal
        access. Never start, flush, close, clear or export the journal or turn a row into a
        target or action.

        Return 200 for rows or disabled history, 400 for bad queries, 410 for a cursor from
        before restart or clear, and 503 for missing, unavailable or failed journals.
        """
        from src.ui.web import ble_history_runtime as hist

        def _resp(body, status):
            out = jsonify(body)
            out.status_code = status
            out.headers["Cache-Control"] = "no-store"
            return out

        if ble_history is None:
            return _resp({"error": "ble_history_unavailable"}, 503)
        allowed = ("cursor", "limit")
        unknown = sorted(k for k in request.args.keys() if k not in allowed)
        if unknown:
            return _resp({"error": "unknown_query_param", "params": unknown}, 400)
        for key in allowed:
            if len(request.args.getlist(key)) > 1:
                return _resp({"error": "duplicate_query_param", "param": key}, 400)
        result = ble_history.read_page(
            cursor=request.args.get("cursor"), limit=request.args.get("limit"))
        status = {
            hist.OUTCOME_OK: 200, hist.OUTCOME_DISABLED: 200, hist.OUTCOME_UNAVAILABLE: 503,
            hist.OUTCOME_BAD_REQUEST: 400, hist.OUTCOME_EXPIRED: 410,
        }.get(result.outcome, 503)
        return _resp(result.body, status)

    @app.route("/api/ble-history/clear", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_ble_history_clear():
        """Empty the BLE history kept in memory, for a person who asked. The page asks first."""
        try:
            n = ble_history.clear() if ble_history is not None else None
        except ValueError:
            n = None
        if n is None:
            return jsonify({"error": "The BLE history is not kept in memory, so there is nothing "
                                     "to clear here."}), 409
        _audit("ble_history_cleared", user=session.get("user"), count=n)
        return jsonify({"status": "cleared", "count": n})

    @app.route("/api/ble-history/storage")
    @requires_auth
    def api_ble_history_storage():
        from src.core.ble_journal import JournalUnavailable

        if ble_history is None:
            return jsonify({"error": "ble_history_unavailable"}), 503
        try:
            return jsonify({"status": ble_history.status(),
                            "segments": ble_history.segments()})
        except (JournalUnavailable, OSError):
            return jsonify({"error": "segment_unavailable"}), 503

    @app.route("/api/ble-history/storage", methods=["POST"])
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def api_ble_history_storage_choice():
        local_request("BLE history storage is changed")
        from src.config import settings as app_settings
        from src.core.ble_history_policy import decide_ble_history_policy

        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) - {"mode", "plaintext_ack"}:
            return jsonify({"error": "invalid_storage_choice"}), 400
        mode = data.get("mode")
        ack = data.get("plaintext_ack", False)
        if mode not in ("disabled", "memory", "persistent") or type(ack) is not bool:
            return jsonify({"error": "invalid_storage_choice"}), 400
        changes = {"ble_history": {"mode": mode, "plaintext_ack": ack}}
        snapshot = app_settings.load_settings()
        choice = decide_ble_history_policy({**snapshot, "ble_history": changes["ble_history"]})
        if choice.selected != mode:
            return jsonify({"error": choice.reason}), 409
        app_settings.patch_settings(changes)
        return jsonify({"selected": mode, "takes_effect": "restart",
                        "written": app_settings.last_change_written()})

    @app.route("/api/ble-history/segments", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def api_ble_history_segment_delete():
        local_request("A BLE history segment is removed")
        from src.core.ble_journal import JournalStateError, JournalUnavailable

        if ble_history is None:
            return jsonify({"error": "ble_history_unavailable"}), 503
        data = request.get_json(silent=True)
        name = data.get("name") if isinstance(data, dict) else None
        try:
            removed = ble_history.delete_segment(name)
        except ValueError:
            return jsonify({"error": "invalid_segment_name"}), 400
        except JournalStateError:
            return jsonify({"error": "active_segment"}), 409
        except JournalUnavailable:
            return jsonify({"error": "segment_unavailable"}), 503
        return jsonify({"removed": removed})

    @app.route("/api/nodes-status")
    @requires_auth
    def api_nodes_status():
        """Mesh card status uses key-redacted list_rows() only. A locked or unreadable vault
        returns unlocked=false and no rows, so no key bytes reach the response.
        """
        try:
            unlocked = nodes.is_unlocked()
            rows = nodes.list_rows() if unlocked else []
            gateways = nodes.available_gateways() if unlocked else []
        except Exception:
            log.exception("nodes-status read failed")
            unlocked, rows, gateways = False, [], []
        return jsonify({"unlocked": unlocked, "rows": rows, "gateways": gateways,
                        **nodes.readiness()})

    @app.route("/api/crack-tools")
    @requires_auth
    def api_crack_tools():
        """Read-only crack-engine availability for the CRACK card (native always works; hashcat +
        aircrack are optional accelerators). Detection only — running a crack stays behind its
        per-run consent gate and is NOT exposed here."""
        from src.core import defender, tool_bundle
        from src.core.crack_pipeline import available_backends, detect_tools
        from src.core.tool_installer import default_tools_dir, installable_tools, tool_availability

        tools = detect_tools()
        enable_dir = tool_bundle.enable_dir()
        return jsonify({
            "backends": available_backends(tools),
            "tools": [
                {"name": t.name, "present": t.present, "version": t.version}
                for t in tools.values()
            ],
            "availability": [
                {"tool": a.tool, "present": a.present, "source": a.source,
                 "can_autofetch": a.can_autofetch,
                 "guidance": " ".join(filter(None, (tool_bundle.left_out(a.tool), a.guidance)))}
                for a in tool_availability()
            ],
            # Bundled packs work offline. On Windows, Defender may quarantine an extracted
            # binary even after a successful unpack.
            "packs": [
                {"tool": p.tool, "version": p.version, "name": p.name, "platform": p.platform}
                for p in tool_bundle.list_packs()
            ],
            "defender": {
                "is_windows": defender.is_windows(),
                "pua_on": defender.pua_protection_on() is not False,
                "enable_dir": enable_dir,
                "exclusion_command": defender.exclusion_command(enable_dir),
            },
            "installable": installable_tools(),
            "tools_dir": default_tools_dir(),
        })

    @app.route("/api/crack/install-tool", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_crack_install_tool():
        """Auto-fetch ONE optional crack accelerator into CC's tools dir (today: aircrack-ng on Windows).
        Download + integrity-verify + extract + launch-probe, fail-closed — anything CC can't safely
        auto-install is refused here with the honest guidance instead. This grants NO authorization to
        crack: a crack RUN keeps its own separate per-run consent gate, never bypassed by installing a tool."""
        from src.core import tool_bundle
        from src.core.tool_installer import install_tool, installable_tools, spec_for

        data = _json_body()
        tool = str(data.get("tool", "")).strip()
        if tool not in installable_tools():
            return jsonify({"error": f"{tool or 'that tool'} can't be auto-installed on this system — "
                            "see the guidance next to it"}), 400
        spec = spec_for(tool)
        if spec is None:
            return jsonify({"error": f"no install spec for {tool}"}), 400
        _audit("crack_install_tool", user=session.get("user"), tool=tool)
        log_lines: list[str] = []
        try:
            exe = install_tool(spec, on_line=lambda line: log_lines.append(str(line)))
        except tool_bundle.DestinationBusy:
            # A queued job can already own this destination.
            return jsonify({"ok": False, "tool": tool,
                            "error": "an install for this tool is already running"}), 409
        except Exception as exc:  # noqa: BLE001 — surface the honest failure to the panel, install nothing
            return jsonify({"ok": False, "tool": tool, "error": str(exc), "log": log_lines}), 502
        return jsonify({"ok": True, "tool": tool, "path": exe, "log": log_lines})

    @app.route("/api/qflipper")
    @requires_auth
    def api_qflipper():
        """Report the qFlipper CLI and its source, GUI availability and supported operations. CC
        installs qFlipper on demand to keep the 65 MB Qt app out of the installer.
        """
        from src.core import qflipper_tool
        tools = qflipper_tool.find_qflipper()
        return jsonify({
            "present": tools.present,
            "cli": tools.cli,
            "gui": tools.gui,
            "source": tools.source,
            "can_provision": qflipper_tool.can_provision(),
            "tools_dir": qflipper_tool.default_qflipper_dir(),
            "control_ops": [
                {"op": op, **meta} for op, meta in qflipper_tool.CONTROL_OPS.items()
            ],
        })

    @app.route("/api/qflipper/install", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_qflipper_install():
        """On Windows, download the official portable qFlipper build, check SHA-256 and extract
        into CC's tools directory. Elsewhere return install instructions. This click authorizes
        the roughly 65 MB download. Fetch nothing before it.
        """
        _audit("qflipper_install", user=session.get("user"))
        return _qflipper_reply("install")

    def _install_qflipper():
        from src.core import qflipper_tool
        log_lines: list[str] = []
        try:
            cli = qflipper_tool.provision_qflipper(on_line=lambda line: log_lines.append(str(line)))
        except Exception as exc:  # noqa: BLE001 — keep the older page's failure details
            return {"ok": False, "error": str(exc), "log": log_lines}
        return {"ok": True, "cli": cli, "log": log_lines}

    @app.route("/api/qflipper/control", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_qflipper_control():
        """Run one qFlipper-cli device-management op on a connected Flipper: update (official firmware),
        backup / restore (internal storage), erase, wipe. Destructive ops (restore, erase, wipe,
        and update which overwrites custom firmware) require ``confirm: true``. A backup or restore
        names a folder of this computer, so it is taken only from a request made at it.
        qFlipper-cli finds the Flipper over USB itself, so no COM port is passed. Never reports
        success on a no-op."""
        from src.core import local_paths, qflipper_tool
        data = _json_body()
        op = str(data.get("op", "")).strip()
        meta = qflipper_tool.CONTROL_OPS.get(op)
        if meta is None:
            return jsonify({"error": f"unknown qFlipper op: {op or '(none)'}"}), 400
        # Only a local user may choose a backup or restore folder on this computer.
        if op in ("backup", "restore") and not gate_api.made_here(bool(trusted_proxy_ips)):
            return jsonify({"error": "not_here", "message": (
                "A Flipper is backed up to, or restored from, a folder only at this computer: "
                "in the app's own window, or in a browser on it.")}), 403
        tools = qflipper_tool.find_qflipper()
        if not tools.cli:
            if tools.gui:
                return jsonify({"error": (
                    "The qFlipper desktop app is installed, but qFlipper-cli was not found. "
                    "Install the CLI to use these controls, or use the desktop app directly.")}), 409
            guidance = ("use Get qFlipper first" if qflipper_tool.can_provision() else
                        "install it and make it available on PATH")
            return jsonify({"error": f"qFlipper-cli not installed — {guidance}"}), 409
        needs_confirm = meta["destructive"] or op == "update"
        if needs_confirm and data.get("confirm") is not True:
            return jsonify({"error": "confirm required", "needs_confirm": True,
                            "warning": meta["help"]}), 428
        path = ""
        if op in ("backup", "restore"):
            path = str(data.get("path") or "").strip()
            if not path:
                return jsonify({"error": f"{op} needs a folder path"}), 400
            refused = local_paths.refusal(path, folder=True)
            if refused:
                return jsonify({"error": refused}), 400
        _audit("qflipper_control", user=session.get("user"), op=op)
        return _qflipper_reply(op, str(data.get("channel") or "release"), tools.cli, path)

    def _qflipper_reply(op, channel="", cli=None, path=""):
        from src.core import qflipper_tool
        try:
            answer = _run_qflipper(op, channel, lambda: (cli, path))
        except qflipper_tool.FlipperBusy as busy:
            return jsonify({"error": str(busy)}), 409
        if answer is None:
            return _closing_answer()
        if summary := answer.pop("summary", ""):
            answer["log"].append(f"[error] {summary}")
        return jsonify(answer), 502 if op == "install" and not answer["ok"] else 200

    def _run_qflipper(op, channel, prepare, completed=None):
        from src.core import flash_core, qflipper_tool
        said: list[str] = []
        capture = said.append

        # Wait for both reads and writes on close. Interrupting a write can leave the
        # Flipper unbootable, and a partial backup can look complete. Serialize both
        # because qFlipper-cli's behavior with concurrent runs is unknown.
        writes = op not in ("backup", "install")
        with contextlib.ExitStack() as held:
            with _start_lock:
                if _closing.is_set():
                    return None
                held.enter_context(qflipper_tool.the_flipper(f"qFlipper {op}"))
                kind = "erase" if op == "erase" else f"qFlipper {op}"
                if op == "install":
                    release = work.reserve("qFlipper install", must_finish=True, kind=kind,
                                           target="this computer")
                elif writes:
                    release, touches = work.reserve_write(f"qFlipper {op}", kind=kind,
                                                          target=_FLIPPER_OVER_USB)
                else:
                    release = work.reserve(f"qFlipper {op}", must_finish=True, kind=kind,
                                           target=_FLIPPER_OVER_USB)
                    touches = tool_process.Touch.READS_BOARD
                held.callback(release)
            # Resolve the reviewed copy only after owning the device and holding close.
            cli, path = prepare()
            if op == "install":
                return _install_qflipper()
            if op == "update":
                argv = qflipper_tool.build_official_update_argv(cli, channel)
            elif op == "backup":
                argv = qflipper_tool.build_backup_argv(cli, path)
            elif op == "restore":
                argv = qflipper_tool.build_restore_argv(cli, path)
            elif op == "erase":
                argv = qflipper_tool.build_erase_argv(cli)
            elif op == "wipe":
                argv = qflipper_tool.build_wipe_argv(cli)
            else:
                raise ValueError("Unknown qFlipper operation")
            run = flash_core.stream_result(flash_core._run_stream(
                tool_process.Command(argv, touches), capture, result=True), said)
            outcome = flash_core.tool_ended(run.code, cli, seen_gone=run.seen_gone,
                                            writes_board=writes)
            if outcome.ok and completed:
                completed()
        return {"ok": outcome.ok, "op": op, "rc": run.code, "wrote": outcome.wrote,
                "log": said, "summary": outcome.message}

    app.extensions["cc_flipper_run"] = _run_qflipper

    @app.route("/api/rayhunter")
    @requires_auth
    def api_rayhunter():
        """Orbic RC400L / rayhunter status for the Cellular card: whether CC has the installer, whether
        the daemon is reachable + running (via its :8080 API), and whether a subnet collision is in the
        way. rayhunter is a headless daemon — nothing shows on the Orbic's own screen; capture also needs
        a (deactivated) SIM."""
        from src.core import rayhunter_monitor
        from src.core.backends import adb_backend
        admin_ip = request.args.get("admin_ip", "192.168.1.1")
        refused = rayhunter_monitor.address_refusal(admin_ip)
        if refused:
            return jsonify({"error": refused}), 400
        status = adb_backend.orbic_status(admin_ip)
        conflict = adb_backend.orbic_subnet_conflict(admin_ip)
        return jsonify({
            "installer_present": bool(adb_backend.find_installer()),
            "can_provision": True,
            "admin_ip": admin_ip,
            "status": status,
            "conflict": conflict,
        })

    @app.route("/api/rayhunter/install", methods=["POST"])
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def api_rayhunter_install():
        """Answer with the review of an install and its digest, or run the install when ``confirm``
        carries the digest of what the review would still say. The answer never holds the password.
        """
        from src.core import orbic_install, rayhunter_monitor
        # The gate below asks too. Asked first here, it comes before anything in the request counts.
        local_request("Rayhunter is installed")
        # An empty object asks for the review. A body that cannot be read must not pass for one:
        # the review looks for the device on the network.
        data = request.get_json(force=True, silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "Send a JSON object. " + orbic_install.NOT_STARTED}), 400
        admin_ip = str(data.get("admin_ip") or "192.168.1.1")
        refused = rayhunter_monitor.address_refusal(admin_ip)
        if refused:
            return jsonify({"error": refused}), 400
        try:
            ran = _run_rayhunter_install(
                str(data.get("admin_password") or ""), admin_ip, str(data.get("confirm")),
                admin_user=str(data.get("admin_username") or "admin"))
        except orbic_install.Refused as refused:
            answer = {"error": str(refused)}
            if refused.plan:
                answer.update(review=refused.plan.review, confirm=refused.plan.digest)
            return jsonify(answer), refused.status
        if ran is None:
            return _closing_answer()
        installed, log_lines, networks = ran
        conflict = networks or {"conflict": False, "orbic_iface": None, "other_ifaces": []}
        if conflict["conflict"]:
            log_lines.insert(0, "[warn] another network shares the Orbic's subnet ("
                             + ", ".join(conflict["other_ifaces"]) + "); if the install can't log in, "
                             "disconnect it or run CC as administrator.")
        return jsonify({"ok": installed.code == 0, "rc": installed.code,
                        "wrote": installed.wrote, "conflict": conflict, "log": log_lines})

    def _run_rayhunter_install(password, admin_ip, approved, *, admin_user="admin", stopped=None):
        """The one gate both Orbic pages install through: an operator at this computer, who
        confirmed what the review would still say, while the app stays open for it. Returns how it
        ended, the lines without the password and the networks found. None says the app is closing.
        """
        from src.core import orbic_install
        from src.core.backends import adb_backend
        local_request("Rayhunter is installed")
        if not gate_api.allows_operator(node_provision.current_vault):
            raise orbic_install.Refused(403, "Unlock the access gate first.")
        plan = orbic_install.plan(admin_ip, admin_user)
        if approved != plan.digest:
            raise orbic_install.Refused(
                428, "Review this install and confirm it. " + orbic_install.NOT_STARTED, plan)
        if not password:
            raise orbic_install.Refused(
                400, "admin_password is required (the Orbic's WiFi/admin password)")

        def check():
            if stopped and stopped():
                raise orbic_install.Refused(409, "STOP ALL was pressed. " + orbic_install.NOT_STARTED)
            if not plan.unchanged():
                raise orbic_install.Refused(
                    409, "The network or the device at this address changed. Review the install again. "
                    + orbic_install.NOT_STARTED)

        with _start_lock:
            if _closing.is_set():
                return None
            release, mark = work.reserve_write("Rayhunter install", kind="Rayhunter install",
                                               target=f"the Orbic at {admin_ip}")
        said: list[str] = []
        try:
            _audit("rayhunter_install", user=session.get("user"), admin_ip=admin_ip)
            installed = adb_backend.install_orbic_network(
                password, said.append, mark=mark, admin_ip=admin_ip, admin_username=admin_user,
                allow_provision=not plan.ready, before_start=check)
        finally:
            release()
        return installed, orbic_install.without(said, password), plan.networks

    app.extensions["cc_rayhunter_install"] = _run_rayhunter_install

    @app.route("/api/rayhunter/snapshot")
    @requires_auth
    def api_rayhunter_snapshot():
        """Read transport, recording state, version, storage and battery from the live Rayhunter
        daemon. Use only a validated local address, bounded reads and no redirects. A reachable
        daemon is NOT a 'safe' verdict. Warning counts come only from a parsed report.
        """
        from src.core import rayhunter_monitor
        admin_ip = request.args.get("admin_ip", "192.168.1.1")
        refused = rayhunter_monitor.address_refusal(admin_ip)
        if refused:
            return jsonify({"error": refused}), 400
        return jsonify(rayhunter_monitor.build_snapshot(*rayhunter_monitor.read_live(admin_ip)))

    def _rayhunter_report(admin_ip, name):
        """Shared: validate address, fetch the manifest, fetch+parse the named report. Returns
        (parsed, manifest, error_response_or_None)."""
        from src.core import rayhunter_monitor
        refused = rayhunter_monitor.address_refusal(admin_ip)
        if refused:
            return None, None, (jsonify({"error": refused}), 400)
        if not name or not rayhunter_monitor._valid_report_name(name):
            return None, None, (jsonify({"error": "invalid report name"}), 400)
        manifest = rayhunter_monitor.fetch_json(admin_ip, "/api/qmdl-manifest")
        parsed = rayhunter_monitor.read_report(admin_ip, name, manifest)
        if parsed is None:
            return None, manifest, (jsonify({"error": "report unavailable (unreachable, unknown name, "
                                             "or over budget)"}), 502)
        return parsed, manifest, None

    @app.route("/api/rayhunter/report")
    @requires_auth
    def api_rayhunter_report():
        """Validate one report name against the manifest and return its bounded summary and events.
        Count warnings from the parsed rows. Read only.
        """
        parsed, _manifest, err = _rayhunter_report(
            request.args.get("admin_ip", "192.168.1.1"), request.args.get("name", ""))
        if err:
            return err
        return jsonify(parsed)

    @app.route("/api/rayhunter/export")
    @requires_auth
    def api_rayhunter_export():
        """Build a redacted, escaped, self-contained local report export (HTML + JSON + digest) from a
        consistent snapshot. Raw event messages are excluded unless ``detailed=1``."""
        from src.core import rayhunter_monitor
        admin_ip = request.args.get("admin_ip", "192.168.1.1")
        name = request.args.get("name", "")
        detailed = request.args.get("detailed", "").lower() in ("1", "true", "yes")
        parsed, manifest, err = _rayhunter_report(admin_ip, name)
        if err:
            return err
        export = rayhunter_monitor.export_report(admin_ip, name, parsed, manifest, detailed=detailed)
        _audit("rayhunter_export", user=session.get("user"), detailed=detailed)
        return jsonify(export)

    @app.route("/api/crack/enable-bundled", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_crack_enable_bundled():
        """Enable a crack engine from its BUNDLED encrypted pack — offline, no network. This is the design
        path: the vendor host is unreliable, and Defender deletes the raw binary at rest, so CC ships it
        encrypted and unpacks it only into the user's Defender-excluded tools folder. Grants NO
        authorization to crack; a RUN keeps its own separate per-run consent gate."""
        from src.core import tool_bundle
        data = _json_body()
        name = str(data.get("pack") or data.get("tool", "")).strip()
        pack = next((p for p in tool_bundle.list_packs()
                     if p.name == name or p.tool == name), None)
        if pack is None:
            return jsonify({"ok": False, "error": f"no bundled pack for {name or 'that tool'}"}), 400
        _audit("crack_enable_bundled", user=session.get("user"), tool=pack.tool)
        log_lines: list[str] = []
        try:
            ok, msg = tool_bundle.enable_bundled(pack, on_line=lambda line: log_lines.append(str(line)))
        except tool_bundle.DestinationBusy:
            # A queued install already counts as busy.
            return jsonify({"ok": False, "error": "an install for this tool is already running"}), 409
        # The panel reads the explanation from a 200 response even if enabling failed.
        return jsonify({"ok": ok, "tool": pack.tool, "message": msg, "log": log_lines})

    # Async jobs reserve their destination when queued and release it on every terminal outcome.

    def _lookup_pack(name):
        from src.core import tool_bundle
        return next((p for p in tool_bundle.list_packs() if p.name == name or p.tool == name), None)

    @app.route("/api/crack/enable-bundled/async", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_crack_enable_bundled_async():
        """Start an async bundled-enable job. 202 {job_id}; 400 unknown pack; 409 destination busy; 503
        launch failure. The tool identity in the snapshot/result is the TOOL (pack.tool), not the pack name."""
        from src.core import tool_bundle
        owner = _tool_job_owner()
        if owner is None:
            return jsonify({"error": "authentication required"}), 401
        name = str(_json_body().get("pack") or "").strip()
        pack = _lookup_pack(name)
        if pack is None:
            return jsonify({"error": f"no bundled pack for {name or 'that tool'}"}), 400
        dest = os.path.join(tool_bundle.enable_dir(), pack.tool)
        try:
            lease = tool_bundle.acquire_destination(dest)
        except tool_bundle.DestinationBusy:
            return jsonify({"error": "an install for this tool is already running"}), 409
        # The request owns cleanup from acquisition through registration, including
        # failures during audit or setup. After registration finish_job owns it, even
        # if start() raises after the worker has begun.
        ownership = _tool_jobs.DispatchOwnership()
        release_work = None
        try:
            _audit("crack_enable_bundled_async", user=session.get("user"), tool=pack.tool)
            worker = _make_enable_worker(pack, lease)
            release_work = work.reserve(f"{pack.tool} enable", kind="tool-enable")

            def finish_job():
                try:
                    tool_bundle.release_destination(lease)
                finally:
                    release_work()

            with _start_lock:
                if _closing.is_set():
                    return _closing_answer()
                job_id = _tool_job_registry.start(pack.tool, dest, owner, worker,
                                                  on_finish=finish_job, ownership=ownership)
        except _tool_jobs.JobConflict:
            return jsonify({"error": "an install for this tool is already running"}), 409
        except _tool_jobs.JobLaunchError:
            return jsonify({"error": "could not start the install"}), 503
        except Exception:  # noqa: BLE001 — a pre-registration failure -> finite 503 (never the raw exception)
            log.exception("tool job start failed for %s", pack.tool)
            return jsonify({"error": "could not start the install"}), 503
        finally:
            if not ownership.registered:
                if release_work is not None:
                    release_work()
                tool_bundle.release_destination(lease)
        return jsonify({"job_id": job_id}), 202

    @app.route("/api/crack/install-tool/async", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_crack_install_tool_async():
        """Queue a staged tool install. Return 202 with job_id, 400 for unknown or unsupported
        tools, 422 for unsupported archives, 409 for a busy destination or 503 on launch
        failure. As for bundled jobs, reserve work at queue time. One idempotent finalizer
        releases both the destination and runtime reservation on every outcome.
        """
        from src.core import tool_bundle
        from src.core.tool_installer import default_tools_dir, installable_tools, spec_for
        owner = _tool_job_owner()
        if owner is None:
            return jsonify({"error": "authentication required"}), 401
        tool = str(_json_body().get("tool", "")).strip()
        if tool not in installable_tools():
            return jsonify({"error": f"{tool or 'that tool'} can't be auto-installed on this system"}), 400
        spec = spec_for(tool)
        if spec is None:
            return jsonify({"error": f"no install spec for {tool}"}), 400
        if spec.archive != "zip":
            return jsonify({"error": f"{spec.archive} auto-install isn't supported (needs a 7-Zip extractor); "
                            "install it another way"}), 422
        dest = os.path.join(default_tools_dir(), spec.tool)
        try:
            lease = tool_bundle.acquire_destination(dest)
        except tool_bundle.DestinationBusy:
            return jsonify({"error": "an install for this tool is already running"}), 409
        # Protect the lease through audit, worker setup and reservation. Registration
        # transfers cleanup to finish_job. A launch failure can run that finalizer,
        # and start() can raise even after the worker enters. Releasing twice could
        # free a destination still in use.
        ownership = _tool_jobs.DispatchOwnership()
        release_work = None
        try:
            _audit("crack_install_tool_async", user=session.get("user"), tool=tool)
            worker = _make_install_worker(spec, lease)
            release_work = work.reserve(f"{spec.tool} install", kind="tool-install")

            def finish_job():
                try:
                    tool_bundle.release_destination(lease)
                finally:
                    release_work()

            with _start_lock:
                if _closing.is_set():
                    return _closing_answer()
                job_id = _tool_job_registry.start(spec.tool, dest, owner, worker,
                                                  on_finish=finish_job, ownership=ownership)
        except _tool_jobs.JobConflict:
            return jsonify({"error": "an install for this tool is already running"}), 409
        except _tool_jobs.JobLaunchError:
            return jsonify({"error": "could not start the install"}), 503
        except Exception:  # noqa: BLE001 — a pre-registration failure -> finite 503 (never the raw exception)
            log.exception("tool install job start failed for %s", tool)
            return jsonify({"error": "could not start the install"}), 503
        finally:
            if not ownership.registered:
                if release_work is not None:
                    release_work()
                tool_bundle.release_destination(lease)
        return jsonify({"job_id": job_id}), 202

    @app.route("/api/crack/job/<job_id>", methods=["GET"])
    @requires_auth
    def api_crack_job_status(job_id):
        """On success (200), return the owner's snapshot with the last 200 log lines. Unknown
        and foreign jobs both get 404.
        """
        owner = _tool_job_owner()
        if owner is None:
            return jsonify({"error": "authentication required"}), 401
        snap = _tool_job_registry.get(job_id, owner)
        if snap is None:
            return jsonify({"error": "no such job"}), 404
        snap["log"] = snap["log"][-200:]
        return jsonify(snap), 200

    @app.route("/api/crack/job/<job_id>/result", methods=["GET"])
    @requires_auth
    def api_crack_job_result(job_id):
        """Read status and result atomically so pruning can't split them. Return 404 for unknown or
        foreign jobs, 409 with the owner's job state until success, then 200 with the typed
        result or a notice that its metadata was lost.
        """
        owner = _tool_job_owner()
        if owner is None:
            return jsonify({"error": "authentication required"}), 401
        bundle = _tool_job_registry.status_and_result(job_id, owner)
        if bundle is None:
            return jsonify({"error": "no such job"}), 404
        if not bundle["is_success"]:
            return jsonify({"state": bundle["snapshot"]["state"]}), 409
        result = bundle["result"]
        if isinstance(result, dict) and result.get("schema_version") == 1:
            return jsonify(result), 200
        # The registry can discard oversized result metadata even when the job succeeded.
        return jsonify({"state": "succeeded", "result_status": "unavailable",
                        "error_code": "result_metadata_unavailable"}), 200

    @app.route("/api/crack/job/<job_id>/cancel", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_crack_job_cancel(job_id):
        """Return 404 for unknown or foreign jobs. On 200, cancel_requested is true if
        the flag was set in time and false if too late. Only the cancelled state confirms a stop.
        """
        owner = _tool_job_owner()
        if owner is None:
            return jsonify({"error": "authentication required"}), 401
        outcome = _tool_job_registry.cancel(job_id, owner)
        if outcome is None:
            return jsonify({"error": "no such job"}), 404
        _audit("crack_job_cancel", user=session.get("user"), job=job_id, requested=bool(outcome))
        return jsonify({"cancel_requested": bool(outcome)}), 200

    @app.route("/api/crack/defender-exclusion", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_crack_defender_exclusion():
        """One-click: add a Windows Defender folder exclusion for CC's tools dir via an elevated (UAC)
        PowerShell, so an enabled PUA engine isn't re-quarantined. The user sees and can decline the UAC
        prompt; the exact command is also returned so they can run it manually instead."""
        from src.core import defender, tool_bundle
        enable_dir = tool_bundle.enable_dir()
        if not defender.is_windows():
            return jsonify({"ok": False, "error": "Defender exclusions are Windows-only",
                            "dir": enable_dir}), 400
        _audit("crack_defender_exclusion", user=session.get("user"))
        ok = defender.add_exclusion_elevated(enable_dir)
        return jsonify({"ok": bool(ok), "dir": enable_dir,
                        "command": defender.exclusion_command(enable_dir)})

    @app.route("/api/wordlists")
    @requires_auth
    def api_wordlists():
        """Wordlist inventory for the CRACK card: the bundled offline WPA core + whatever's installed on
        disk + the downloadable catalog (each flagged installed?). Read-only — downloading a list is the
        separate POST below, and a crack RUN keeps its own consent gate regardless of what's installed."""
        from src.core import wordlist_manager as wl
        return jsonify({
            "bundled": wl.bundled_wordlists(),
            "installed": wl.scan_installed(),
            "catalog": [
                {"id": s.id, "name": s.name, "description": s.description, "category": s.category,
                 "size_human": wl.format_size(s.size_bytes), "installed": wl.is_installed(s)}
                for s in wl.catalog()
            ],
            "dir": wl.default_wordlist_dir(),
        })

    @app.route("/api/wordlists/download", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_wordlists_download():
        """Download ONE catalog wordlist by id into the wordlist dir (verify + install, fail-closed). The
        id must be in the curated catalog; large lists (rockyou ~134 MiB) stream with a size cap. Opt-in —
        nothing downloads without this explicit call."""
        from src.core import wordlist_manager as wl
        data = _json_body()
        wid = str(data.get("id", "")).strip()
        spec = wl.spec_by_id(wid)
        if spec is None:
            return jsonify({"error": f"unknown wordlist id: {wid or '(none)'}"}), 400
        _audit("wordlist_download", user=session.get("user"), wordlist=wid)
        log_lines: list[str] = []
        try:
            path = wl.download_wordlist(spec, on_line=lambda line: log_lines.append(str(line)))
        except Exception as exc:  # noqa: BLE001 — surface the honest failure, install nothing
            return jsonify({"ok": False, "id": wid, "error": str(exc), "log": log_lines}), 502
        return jsonify({"ok": True, "id": wid, "path": path, "log": log_lines})

    @app.route("/api/wordlists/byo", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_wordlists_byo():
        """Register a bring-your-own wordlist by path — validated + read in place (no copy, no network).
        The path is only ever passed to validate_wordlist; the response echoes it back, never file bytes."""
        from src.core import wordlist_manager as wl
        data = _json_body()
        path = str(data.get("path", "")).strip()
        if not path:
            return jsonify({"error": "path is required"}), 400
        try:
            resolved = wl.register_byo(path)
        except Exception as exc:  # noqa: BLE001 — the validation message (missing/empty file) is safe to show
            return jsonify({"ok": False, "error": str(exc)}), 400
        _audit("wordlist_byo", user=session.get("user"))
        return jsonify({"ok": True, "path": resolved})

    @app.route("/api/wordlists/byo/validate", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_wordlists_byo_validate():
        """Re-check that previously-added bring-your-own wordlists still exist and are readable, through the
        same validation boundary as registration. The client tracks BYO paths in memory, so a file deleted
        on disk afterwards would otherwise keep showing as selectable — this lets the picker drop the ones
        that no longer validate and warn instead of silently cracking against a gone file. Read-only:
        validates paths, echoes back the valid ones, never returns file bytes, and writes no audit entry."""
        from src.core import wordlist_manager as wl
        data = _json_body()
        paths = data.get("paths")
        if not isinstance(paths, list):
            return jsonify({"error": "paths must be a list"}), 400
        valid = []
        for raw in paths[:64]:
            candidate = str(raw).strip()
            if not candidate:
                continue
            try:
                resolved = wl.register_byo(candidate)
            except Exception:  # noqa: BLE001 — an invalid/missing path is simply dropped from the result
                continue
            valid.append({"requested": candidate, "path": resolved})
        return jsonify({"valid": valid})

    @app.route("/api/wordlists/<name>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    def api_wordlist_delete(name: str):
        """Delete ONE installed wordlist by its name. Only a .txt file in the wordlist dir is one: a
        bundled list and a list read where it is are not, so they are never deleted. A list that a
        crack is reading is kept until the crack ends."""
        from src.core import kept_files
        from src.core import wordlist_manager as wl
        path = wl.installed_path(name)
        deleted = False
        if path is not None:
            with _crack_lock:
                reading = _crack_run["wordlist"]
                if reading and Path(reading).resolve() == Path(path).resolve():
                    return jsonify({"error": f"A crack is reading {name}. "
                                    "Delete it when the crack ends."}), 409
                try:
                    deleted = wl.delete_installed(name)
                except kept_files.NotDeleted as why:
                    return jsonify({"error": str(why)}), 409
        if not deleted:
            return jsonify({"error": f"There is no installed wordlist called {name}."}), 404
        _audit("wordlist_delete", user=session.get("user"), name=name)
        return jsonify({"deleted": name})

    @app.route("/api/captures")
    @requires_auth
    def api_captures():
        """Captured handshakes/PMKIDs for the CRACK card, from the shared CaptureStore (auto-logged as the
        connected devices capture them). Exposes ONLY display fields — never the raw pcap path, the crackable
        hc22000 hashline, or the raw serial line. The recovered ``password`` is the operator's own result and
        is shown once a capture has actually been cracked, and only to a request made at this computer.
        Any other request reads that the capture was cracked and no key, in text or in hex. Its answer
        says so, since an empty password says nothing of why it is empty: ``keys_shown`` is false, and
        ``keys_note`` says where the keys are shown."""
        if capture_store is None:
            return jsonify({"captures": []})
        keys_shown = gate_api.made_here(bool(trusted_proxy_ips))

        def _hhmm(dt: Any) -> str:
            try:
                return dt.strftime("%H:%M")
            except Exception:  # noqa: BLE001 — a bad/absent timestamp just renders blank
                return ""

        from src.core import crack_pipeline
        out = []
        for c in capture_store.all():
            # Only inline data is usable here. Looking up a board-supplied path can
            # authenticate this computer to a host the board chose.
            crackable = bool(crack_pipeline.hashline_from_capture(c))
            cracked = c.crack_status == "cracked"
            out.append({
                "key": c.key,
                "ssid": c.ssid or "",
                "bssid": c.bssid or "",
                "type": "PMKID" if c.capture_type == "pmkid" else "handshake",
                "source": c.device_source or "",
                "captured": _hhmm(c.captured_at),
                "crack_status": c.crack_status,
                "password": c.password if cracked and keys_shown else "",
                # Non-text keys use hex and leave password empty.
                "password_hex": c.password_hex if cracked and keys_shown else "",
                # The capture name can differ from the network the key belongs to.
                "cracked_ssid": c.cracked_ssid if cracked else "",
                "other_keys": capture_store.other_keys(c.key) if keys_shown else [],
                "crackable": crackable,
            })
        withheld = {} if keys_shown else {
            "keys_shown": False,
            "keys_note": gate_api.only_here("A recovered key is shown", bool(trusted_proxy_ips))}
        return jsonify({"captures": out, **withheld, **capture_store.state()})

    @app.route("/api/captures/<path:key>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    def api_capture_delete(key: str):
        """Delete one capture from the list by its key, with the saved rows of its other
        recovered keys that the list showed on it. The record goes and nothing else: a capture
        file it names is left where it is, since that path came from a device. The capture a
        crack is running for stays until the crack ends."""
        with _crack_lock:
            if _crack_run["key"] == key:
                return jsonify({"error": "That capture is being cracked. Stop the crack, or "
                                         "delete it when the crack ends."}), 409
            removed = capture_store.take(key) if capture_store is not None else None
        if removed is None:
            return jsonify({"error": f"There is no capture {key}."}), 404
        _taken, other_rows, networks = removed
        capture_store.save()
        # An unsaved deletion won't survive a restart.
        state = capture_store.state()
        _audit("capture_delete", user=session.get("user"), key=key, other_key_rows=other_rows,
               other_key_networks=networks, saved=state["saved"])
        return jsonify({"deleted": key, "other_key_rows": other_rows,
                        "other_key_networks": networks, "saved": state["saved"],
                        "problem": state["problem"]})

    @app.route("/api/captures/export")
    @requires_auth
    def api_captures_export():
        """Download the Captured Handshakes table as CSV. DISPLAY FIELDS ONLY — never the raw pcap
        path, the crackable hc22000 hashline, or the recovered password: an export file is portable
        and leaves the box, so no secret is baked in (stricter than /api/captures, which shows a
        cracked password on the loopback screen only). GET; mutates nothing."""
        # A network name can contain a spreadsheet formula. Use the same formula protection
        # as the target and wardrive exports for every string. _csv_field already handles
        # CSV quoting, so a second writer would quote cells twice.
        from src.core.wardrive import _csv_field

        def _hhmm(dt: Any) -> str:
            try:
                return dt.strftime("%Y-%m-%d %H:%M")
            except Exception:  # noqa: BLE001 — a bad/absent timestamp just renders blank
                return ""

        lines = ["ssid,bssid,type,source,captured,crack_status"]
        if capture_store is not None:
            for c in capture_store.all():
                lines.append(",".join([
                    _csv_field(c.ssid), _csv_field(c.bssid),
                    "PMKID" if c.capture_type == "pmkid" else "handshake",
                    _csv_field(c.device_source), _csv_field(_hhmm(c.captured_at)),
                    _csv_field(c.crack_status),
                ]))
        return Response(
            "\n".join(lines) + "\n",
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=cc-captures.csv"},
        )

    @app.route("/api/wardrive/upload", methods=["POST"])
    @field_wiring.admit_upload(app)
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def api_wardrive_upload(*, upload_admission):
        """Send one local file to WiGLE without adding it to the queue or keeping a receipt."""
        local_request("A file is sent to WiGLE")
        from src.core import local_paths, wardrive_upload
        data = _json_body()
        path = str(data.get("path", "")).strip()
        if not path:
            return jsonify({"ok": False, "error": "Pick a file to upload first"}), 400
        refused = local_paths.refusal(path)
        if refused:
            return jsonify({"ok": False, "error": refused}), 400
        if not os.path.isfile(path):
            return jsonify({"ok": False, "error": "That file is not available"}), 400
        token = upload_keys.key("wigle")
        if not token:
            return jsonify({"ok": False, "error": "Add a WiGLE token in Settings first"}), 400
        requests = 0

        def check_stop():
            if field_wiring.upload_stopped(field_ctx, upload_admission):
                raise wardrive_upload.UploadStopped

        def asked(*args):
            nonlocal requests
            check_stop()
            requests += 1
            return wardrive_upload.https_request(*args)

        _audit("wardrive_upload", user=session.get("user"))
        try:
            check_stop()
            result = wardrive_upload.send_file(
                "wigle", path, token, kind="wigle", donate=bool(data.get("donate")),
                any_format=True, timeout=60.0, transport=asked,
            )
        except wardrive_upload.UploadStopped:
            return jsonify({"ok": False, "stopped": True,
                            "error": "STOP ALL canceled the upload. Nothing was sent."}), 409
        except FileNotFoundError:
            return jsonify({"ok": False, "error": "That file is no longer available"}), 400
        if not requests:
            return jsonify({"ok": False, "error": result["detail"]}), 400
        if result["state"] != wardrive_upload.DONE:
            return jsonify({"ok": False, "state": result["state"], "error": result["detail"]}), 502
        return jsonify({"ok": True, "transid": result["ref"], "message": result["detail"],
                        "format": result["format"]})

    # Only one run can be active, so the worker can share a single stop flag.
    _crack_run = {"busy": False, "stop": False, "handle": None, "key": "", "wordlist": ""}
    _crack_lock = threading.Lock()

    def _cancel_crack_handle(handle: Any) -> None:
        if isinstance(handle, tool_process.CaptureHandle):
            handle.cancel()
        else:
            handle.terminate()

    def _stop_crack() -> None:
        with _crack_lock:
            _crack_run["stop"] = True
            handle = _crack_run["handle"]
        if handle is not None:
            _cancel_crack_handle(handle)

    @app.route("/api/crack/run", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_crack_run():
        """Launch a consent-gated dictionary crack of a captured handshake, streamed to the CRACK log over
        the `crack_log` / `crack_done` socket events. The per-run authorized-use consent is RE-CHECKED here
        server-side — the UI checkbox only gates the button; a run whose body lacks `consent: true` is
        refused (403). Dictionary-only, native engine (no external tool), one run at a time. safety.py is
        untouched; this recovers a key the operator affirms they own or are authorized to test.

        Every signed-in socket is told that the run started, how it ended and for which network, and
        never the key: a page reads that from ``/api/captures``, which asks where its request was made.
        What the engine prints can hold the key, so those lines go to the sockets made at this
        computer alone."""
        from src.core import crack_pipeline
        if not cmd_limiter.allow(_client_ip()):
            return jsonify({"error": "rate limited"}), 429
        data = _json_body()
        if data.get("consent") is not True:
            return jsonify({"error": "per-run authorized-use consent is required"}), 403
        if capture_store is None:
            return jsonify({"error": "no capture store"}), 400
        key = str(data.get("capture_key", "")).strip()
        rec = capture_store.get(key)
        if rec is None:
            return jsonify({"error": "select a captured handshake first"}), 400
        wordlist = str(data.get("wordlist", "")).strip()
        try:
            crack_pipeline.validate_wordlist(wordlist)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        # Use a separate file for the inline data. Opening a board-supplied path could
        # send this computer's credentials to a remote host.
        hashline = crack_pipeline.hashline_from_capture(rec)
        if not hashline:
            return jsonify({"error": "This capture has nothing this app can crack from. If the "
                                     "board saved a file for it, that file is on the board."}), 400
        engine = str(data.get("engine", "native")).strip().lower() or "native"
        if engine == "aircrack":
            # aircrack-ng reads a capture file and refuses a .hc22000 (validate_capture).
            engines = crack_pipeline.engines_for_hashline(hashline)
            cracks = "they crack" if len(engines) > 1 else "it cracks"
            return jsonify({"error": "The aircrack engine reads a capture file, and this capture "
                                     "has only its hash line. Choose the "
                                     f"{' or '.join(engines)} engine: {cracks} from the "
                                     "line."}), 400
        scratch_folder = tempfile.mkdtemp(prefix=CRACK_SCRATCH_FOLDER)

        def _remove_hash_file() -> None:
            try:
                shutil.rmtree(scratch_folder)
            except OSError as exc:
                log.warning("The crack's scratch folder could not be removed: %s", exc.strerror)

        try:
            fd, hash_file = tempfile.mkstemp(dir=scratch_folder,
                                             suffix=crack_pipeline.HASHFILE_EXT)
            os.close(fd)
        except OSError:
            _remove_hash_file()
            return jsonify({"error": "A temporary file for the crack could not be made."}), 500

        try:
            crack_pipeline.write_hc22000(hashline, hash_file)
        except OSError:
            _remove_hash_file()
            return jsonify({"error": "The capture's line could not be written to a file for the "
                                     "crack, so no crack was started."}), 500

        with _start_lock, _crack_lock:
            # Recheck under the deletion lock in case the capture disappeared since lookup.
            held = capture_store.get(key) is rec
            if _closing.is_set() or _crack_run["busy"] or not held:
                _remove_hash_file()
                if _closing.is_set():
                    return _closing_answer()
                if not held:
                    return jsonify({"error": "That capture was deleted just now, so no crack "
                                             "was started. Choose another capture."}), 400
                return jsonify({"error": "a crack is already running"}), 409
            _crack_run["busy"] = True
            _crack_run["stop"] = False
            _crack_run["key"] = key
            _crack_run["wordlist"] = wordlist
        _audit("crack_run", user=session.get("user"), ssid=rec.ssid, bssid=rec.bssid)

        def _emit(line: Any) -> None:
            socketio.emit("crack_log", {"line": str(line)})

        def _emit_here(line: Any) -> None:
            socketio.emit("crack_log", {"line": str(line)}, to=crack_file_api.HERE)

        def _register_proc(handle: Any) -> None:
            with _crack_lock:
                _crack_run["handle"] = handle
                stopped = _crack_run["stop"]
            if stopped:
                _cancel_crack_handle(handle)

        tree_seen_gone = True

        def _worker() -> None:
            nonlocal tree_seen_gone
            try:
                _emit(f"[consent affirmed] {rec.ssid or rec.bssid} · {os.path.basename(wordlist)} · engine={engine}")
                # The native engine stops cooperatively. Use on_proc to stop an external one.
                if engine == "hashcat":
                    tools = crack_pipeline.detect_tools()
                    res = crack_pipeline.run_hashcat(hash_file, wordlist, _emit_here, tools=tools,
                                                     on_proc=_register_proc)
                else:
                    res = crack_pipeline.run_native(
                        hash_file, wordlist, _emit_here, bssid=rec.bssid,
                        should_stop=lambda: _crack_run["stop"])
                tree_seen_gone = res.tree_seen_gone
                if not tree_seen_gone:
                    res = crack_pipeline.with_retained_hash_file(res, hash_file)
                if res.cracked:
                    capture_store.mark_cracked(key, res.password, res.detail, wordlist,
                                               password_hex=res.password_hex, ssid=res.ssid)
                    shown = crack_pipeline.recovered_key_text(res.password, res.password_hex)
                    _emit_here(f"RECOVERED -> {res.ssid or rec.ssid}: {shown}")
                    # The native engine can put non-text key bytes in the detail field.
                    socketio.emit("crack_done", {"cracked": True, "key": key,
                                                 "ssid": res.ssid or rec.ssid})
                else:
                    _emit(f"[done] {res.detail or 'key not in wordlist'}")
                    socketio.emit("crack_done", {"cracked": False, "key": key, "detail": res.detail})
            except Exception as exc:  # noqa: BLE001 — surface honestly to the log, never fake a result
                _emit(f"[error] {exc}")
                socketio.emit("crack_done", {"cracked": False, "key": key, "detail": str(exc)})

        release_work = work.reserve("crack", kind="crack")

        def _end_crack() -> None:
            # Release the slot even if launch failed. A child process we can't see
            # may still be reading the file.
            if tree_seen_gone:
                _remove_hash_file()
            with _crack_lock:
                _crack_run["busy"] = False
                _crack_run["handle"] = None
                _crack_run["key"] = ""
                _crack_run["wordlist"] = ""
            release_work()

        dispatch_owned(socketio.start_background_task, _worker, _end_crack)
        return jsonify({"started": True}), 202

    @app.route("/api/crack/stop", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_crack_stop():
        """Cancel the in-flight crack: the native engine polls should_stop; an external engine
        is ended through its owned cancellation handle."""
        _stop_crack()
        return jsonify({"stopping": True})

    crack_file_api.register(
        app, socketio, requires_auth=requires_auth, requires_csrf_header=requires_csrf_header,
        audit=_audit, owner=_crack_run, owner_lock=_crack_lock, start_lock=_start_lock,
        closing=_closing, closing_answer=_closing_answer,
        reserve=lambda label: work.reserve(label, kind="crack"),
        behind_proxy=bool(trusted_proxy_ips))

    @app.route("/api/gate-status")
    @requires_auth
    def api_gate_status():
        """The access gate's state for the SETTINGS card: what the command line prints, from the
        same function, and what the last change found of the recovery code. It holds no
        password, key or verifier byte. A state that cannot be read is an error here, never a
        gate that looks unconfigured."""
        try:
            state = gate_api.state()
        except Exception:
            log.exception("gate-status read failed")
            return jsonify({"error": "The access gate's state could not be read."}), 503
        return jsonify({**state, "configured": state["state"] == "configured",
                        "unprotected_files": _unprotected_files()})

    _FILE_KINDS = {
        "access_gate.json": "the access gate's settings",
        "access_gate.lock": "the access gate's lock",
        "vault.hdr.json": "the vault header",
        "web_auth.json": "the web sign-in password",
        "web_secret.key": "the web session key",
        "web_lockout.json": "the web sign-in count",
        "settings.json": "the app's settings",
    }

    def _unprotected_files() -> dict:
        """How many of the app's files could not be made owner-only and, for a request made at
        this computer, what each is and why. Never a path: it names the account."""
        from src.security import win_acl
        left = win_acl.unprotected()
        if not gate_api.made_here(bool(trusted_proxy_ips)):
            return {"count": len(left)}
        return {"count": len(left), "files": [
            {"kind": "a folder of the app's files" if Path(path).is_dir()
             else _FILE_KINDS.get(Path(path).name, "another file of the app"),
             "reason": reason}
            for path, reason in left.items()]}

    # The web and desktop settings share an atomic, owner-only store. Return only
    # whether a WiGLE token is set. Saving the masked value must preserve the secret.
    from src.core import safety

    _SETTINGS_BAUDS = (9600, 115200, 230400, 460800, 921600)

    from src.ui.web.workspace.handlers.machine_settings import SERIAL_BAUDS, Machine

    app.extensions["cc_machine"] = Machine(device_manager, _named_port, availability)

    def _live_serial_ports() -> set[str] | None:
        listing = app.extensions["cc_machine"].ports()
        return None if listing.state == "failed" else {row.port for row in listing.rows}

    def _vault_folder(s: dict, default: str) -> str:
        vault = s.get("vault")
        folder = vault.get("dir") if isinstance(vault, dict) else None
        return folder if isinstance(folder, str) and folder.strip() else default

    def _settings_public(s: dict) -> dict:
        """A secret-free projection of the settings the reform surface shows."""
        default_dir = str(paths.dir("firmware-vault"))
        interface = s["interface"]
        display = {"mode": interface["mode"], "theme": interface["theme"]}
        if "loadout" in interface:
            display["loadout"] = loadout.workspace_loadout(interface["loadout"])
        return {
            "serial": {"default_baud": s["serial"]["default_baud"],
                       "default_port": _named_port(s["serial"].get("default_port"))},
            "flash": {"flash_baud": s["flash"]["flash_baud"]},
            "interface": display,
            "updates": {"enabled": s["updates"]["enabled"]},
            "safety": {
                "confirm_dangerous": s["safety"]["confirm_dangerous"],
                "suppress_all_warnings": s["safety"]["suppress_all_warnings"],
                "identify_on_connect": s["safety"].get("identify_on_connect") is True,
                "connect_on_arrival": s["safety"].get("connect_on_arrival") is True,
            },
            "security": {"secure_container": secure_store.enabled()},
            "vault": {"dir": _vault_folder(s, default_dir), "default_dir": default_dir},
            "uploads": {"wigle_token_set": upload_keys.kept("wigle").state == "set"},
        }

    def _with_problem(body: dict, *, view: dict | None = None, changed: bool = False,
                      recovery: bool = False) -> dict:
        """*body*, with what a person is told when the settings could not be read or opened."""
        if view is not None:
            # The warning and repair choices must refer to the same snapshot as the form.
            public = body["settings"] = _settings_public(view)
            rejected = view.rejected if isinstance(view, SettingsView) else frozenset()
            invalid = app_settings.rejected_words(rejected)
            if invalid:
                body["invalid"] = invalid
                body["rejected"] = sorted(
                    row.name for row in SETTINGS if row.key in public.get(row.section, {})
                    and (row.name in rejected or row.section in rejected))
        problem = app_settings.problem()
        if problem:
            body["problem"] = problem
            if changed and not app_settings.last_change_written():
                body["run_only"] = True
        if recovery:
            outcome = app_settings.recovery_outcome()
            if outcome is not None:
                body["recovery"] = outcome
        return body

    @app.route("/api/settings")
    @requires_auth
    def api_settings_get():
        """Live settings for the reform SETTINGS surface (secret-free). GET only, no mutation."""
        return jsonify(_with_problem({"ok": True}, view=app_settings.load_settings(), recovery=True))

    @app.route("/api/settings", methods=["POST"])
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def api_settings_post():
        """Owner write-back for the reform SETTINGS surface. Whitelists + validates each
        field, merges onto the current settings, then persists atomically. ``{"reset": true}``
        restores defaults. Out-of-range values 400 (nothing saved); unknown keys are not applied.
        These are the owner's own preferences — the safety toggles set confirm-friction, they do NOT
        weaken safety.py's command classification (which stays label/warn-only, never blocked)."""
        data = _json_body()

        if data.get("reset") is True:
            local_request("Settings are reset")
            try:
                with app_settings._WRITE_LOCK:
                    committed, removed, removed_more = app_settings.reset_settings()
                    body = _with_problem({"ok": True, "reset": True, "removed": removed,
                                          "removed_more": removed_more},
                                         view=committed, changed=True, recovery=True)
                    if body.get("run_only"):
                        body["message"] = "Reset for this run only. Saved settings could not be read."
            except app_settings.SettingsHeld:
                return jsonify(ok=False, error=app_settings.RESET_HELD), 409
            except app_settings.ResetFailed:
                return jsonify({"ok": False, "errors": ["write_failed"]}), 500
            except Exception:
                app.extensions["cc_machine"].follow_checks()
                return jsonify(ok=False, error=app_settings.RESET_UNCERTAIN), 500
            app.extensions["cc_machine"].follow_checks()
            _audit("web_settings_reset")
            return jsonify(body)

        from src.core.firmware_vault import vault_dir_problem

        changes: dict[str, dict] = {}
        errors: list[str] = []
        vault_problem = None

        def _put(section: str, key: str, value) -> None:
            changes.setdefault(section, {})[key] = value

        def _sec(name: str) -> dict:
            v = data.get(name)
            return v if isinstance(v, dict) else {}

        def _apply_int(section: str, key: str, allowed) -> None:
            values = _sec(section)
            if key not in values:
                return
            v = values[key]
            if type(v) not in (int, str):
                errors.append(f"{section}.{key}")
                return
            try:
                iv = int(v)
            except (TypeError, ValueError):
                errors.append(f"{section}.{key}")
                return
            if iv not in allowed:
                errors.append(f"{section}.{key}")
                return
            _put(section, key, iv)

        def _apply_bool(section: str, key: str) -> None:
            v = _sec(section).get(key)
            if v is None:
                return
            if type(v) is not bool:
                errors.append(f"{section}.{key}")
                return
            _put(section, key, v)

        def _apply_flash_baud() -> None:
            # Omitting flash_baud keeps the stored value. Null or auto restores the firmware
            # default. _apply_int would treat null as absent and keep the override.
            flash = _sec("flash")
            if "flash_baud" not in flash:
                return
            v = flash["flash_baud"]
            if v is None or v == "auto" or v == "":
                _put("flash", "flash_baud", None)
                return
            try:
                iv = int(v)
            except (TypeError, ValueError):
                errors.append("flash.flash_baud")
                return
            if iv not in _SETTINGS_BAUDS and iv != stored["flash"]["flash_baud"]:
                errors.append("flash.flash_baud")
                return
            _put("flash", "flash_baud", iv)

        tok = _sec("uploads").get("wigle_token")
        # A mask leaves the stored token alone. A blank clears it.
        if not isinstance(tok, str) or (tok.strip() and not tok.strip("•*· ")):
            tok = None
        if tok is not None:
            local_request("The WiGLE token is changed")
            if tok.strip() and upload_keys.problem("WiGLE", tok):
                errors.append("uploads.wigle_token")

        # Older pages can echo a stored speed that is absent from the current menu.
        stored = app_settings.load_settings()
        _apply_int("serial", "default_baud", (*SERIAL_BAUDS, stored["serial"]["default_baud"]))
        serial = _sec("serial")
        if "default_port" in serial:
            port = serial["default_port"]
            if port != _named_port(port):
                errors.append("serial.default_port")
            elif port != stored["serial"].get("default_port") or rejected_in(
                    stored, "serial", "serial.default_port"):
                ports = _live_serial_ports() if port else set()
                if ports is None:
                    return jsonify({"ok": False, "errors": ["serial.default_port"],
                                    "error": "Could not check serial ports. Refresh ports and try again."}), 503
                if port and port not in ports:
                    errors.append("serial.default_port")
                else:
                    _put("serial", "default_port", port)
        _apply_flash_baud()
        interface = _sec("interface")
        if "loadout" in interface:
            try:
                _put("interface", "loadout", loadout.parse_workspace_loadout(interface["loadout"]))
            except ValueError:
                errors.append("interface.loadout")
        mode = interface.get("mode")
        if mode in ("pro", "simple"):
            _put("interface", "mode", mode)
        elif mode is not None:
            errors.append("interface.mode")
        if "theme" in interface:
            if interface["theme"] == "dark":
                _put("interface", "theme", "dark")
            else:
                errors.append("interface.theme")
        _apply_bool("updates", "enabled")
        _apply_bool("safety", "confirm_dangerous")
        _apply_bool("safety", "suppress_all_warnings")
        _apply_bool("safety", "identify_on_connect")
        _apply_bool("safety", "connect_on_arrival")
        _apply_bool("security", "secure_container")

        vdir = _sec("vault").get("dir")
        if isinstance(vdir, str):
            # An unusable folder stops the next start, so a new one is checked before it is stored.
            if vdir.strip() != _vault_folder(stored, str(paths.dir("firmware-vault"))):
                vault_problem = vault_dir_problem(vdir)
            if vault_problem is None:
                _put("vault", "dir", vdir.strip())
            else:
                errors.append("vault.dir")
        elif vdir is not None:
            vault_problem = "The firmware vault folder must be text."
            errors.append("vault.dir")

        if errors:
            body = {"ok": False, "errors": errors}
            if vault_problem is not None:
                body["error"] = vault_problem
            elif "serial.default_port" in errors:
                body["error"] = "Refresh ports and choose an available serial port or no preference."
            elif "interface.theme" in errors:
                body["error"] = "Only Dark is available as a theme."
            elif "interface.loadout" in errors:
                body["error"] = "Check the startup tools, hardware and firmware choices."
            elif "uploads.wigle_token" in errors:
                body["error"] = upload_keys.problem("WiGLE", tok)
            return jsonify(body), 400

        try:
            if tok is not None:
                try:
                    if tok.strip():
                        upload_keys.save("wigle", tok)
                    else:
                        upload_keys.forget("wigle")
                except upload_keys.KeysKept as refused:
                    # The other choices wait too, so that one press either saves or does not.
                    return jsonify({"ok": False, "errors": ["uploads.wigle_token"],
                                    "error": str(refused)}), 409
            committed = app_settings.patch_settings(changes)
        except Exception:
            log.exception("settings write failed")
            return jsonify({"ok": False, "errors": ["write_failed"]}), 500
        app.extensions["cc_machine"].follow_checks()
        _audit("web_settings_saved")
        return jsonify(_with_problem({"ok": True}, view=committed, changed=True, recovery=True))

    @app.route("/api/first-run", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_first_run_acknowledge():
        """Record that the user accepted the notice, in the setting the desktop window used."""
        app_settings.patch_settings({safety.KEY_DISCLAIMER_ACK: True})
        _audit("first_run_acknowledged", user=session.get("user"))
        return jsonify(_with_problem({"due": False}, changed=True))

    window_sign_in = "This window signed in without a password. Close the app to end it."

    @app.route("/api/sign-out")
    @requires_auth
    def api_sign_out_offer():
        window = bool(session.get("desktop"))
        return jsonify({"offered": not window, "why": window_sign_in if window else None})

    @app.route("/api/sign-out", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_sign_out():
        """End this sign-in, in every tab and every copy of its cookie. A request that is running
        goes on."""
        if session.get("desktop"):
            return jsonify({"error": window_sign_in}), 409
        user, ended = session.get("user"), _sign_in_name()
        with _sids_lock:
            _ended[ended] = session["cred_gen"]
        _drop_sockets(lambda _generation, name: name == ended)
        _clear_login()
        session["signed_out"] = True
        _audit("web_sign_out", user=user)
        return jsonify({"ok": True, "note": "Signed out of this browser, every tab. Work that is "
                                            "running goes on. Sign in again to stop it."})

    @app.route("/api/version")
    @requires_auth
    def api_version():
        """Running version and last completed startup or manual check this run, or null if none has
        finished. GET reads the checker's state without network access.
        """
        from src.core import install
        from src.version import __version__
        update = None
        if availability is not None:
            finished = availability.checker.latest_completed()
            if finished is not None:
                update = availability.terminal(finished)
        state = install.snapshot()
        installation = {"current": state.current, "recorded": state.recorded,
                        "outcome": state.outcome, "warning": state.warning}
        return jsonify({"version": __version__, "update": update,
                        "installation": installation})

    def _update_error(code, status, retry=None):
        body = {"schema_version": 2, "error": code}
        if retry is not None:
            body["retry_after_seconds"] = retry
        response = jsonify(body)
        if retry is not None:
            response.headers["Retry-After"] = str(retry)
        return response, status

    @app.route("/api/updates/check", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_updates_check():
        """Admit one exact operation; legacy callers wait boundedly on that same owner."""
        body = request.get_json(silent=True)
        if type(body) is not dict or set(body) - {"schema_version"}:
            return _update_error("invalid_request", 400)
        versioned = "schema_version" in body
        if versioned and (type(body["schema_version"]) is not int or body["schema_version"] != 2):
            return _update_error("invalid_schema", 400)
        if availability is None:
            return _update_error("availability_unavailable", 503)
        admitted = availability.checker.request_operation()
        if not admitted.outcome.accepted:
            if admitted.outcome.reason == "cooldown":
                return _update_error("cooldown", 429, admitted.outcome.retry_after_seconds)
            return _update_error("availability_closed", 503)
        view = admitted.view
        if versioned:
            wire = availability.wire_view(view)
            wire.update(accepted=True, reason=admitted.outcome.reason)
            return jsonify(wire), 202
        view = availability.checker.wait_operation(
            view.runtime_id, view.operation_id, availability.legacy_wait_seconds)
        if view is None:
            return _update_error("operation_unavailable", 503)
        if view.phase == "retired":
            return _update_error("retired", 503)
        if view.phase != "completed":
            return _update_error("check_timeout", 503)
        terminal = availability.terminal(view)
        if terminal is None:
            return _update_error("classification_error", 503)
        # Only the compatibility route saves the check time and latest known tag.
        upd = {"last_check_iso": view.result.checked_at}
        if view.result.latest_tag:
            upd["last_seen_latest"] = view.result.latest_tag
        try:
            app_settings.patch_settings({"updates": upd})
        except Exception:
            log.debug("could not persist update-check bookkeeping", exc_info=True)
        return jsonify(terminal)

    @app.route("/api/updates/status")
    @requires_auth
    def api_updates_status():
        from src.ui.web.update_runtime import valid_identity
        if (set(request.args) != {"runtime_id", "operation_id"}
                or any(len(request.args.getlist(key)) != 1 for key in request.args)):
            return _update_error("invalid_identity", 400)
        runtime_id, operation_id = request.args["runtime_id"], request.args["operation_id"]
        if not valid_identity(runtime_id) or not valid_identity(operation_id):
            return _update_error("invalid_identity", 400)
        if availability is None:
            return _update_error("availability_unavailable", 503)
        if runtime_id != availability.checker.runtime_id:
            return _update_error("runtime_mismatch", 409)
        view = availability.checker.operation_view(runtime_id, operation_id)
        if view is None:
            return _update_error("operation_unavailable", 410)
        return jsonify(availability.wire_view(view))

    update_install_api.register(
        app, requires_auth=requires_auth, requires_csrf=requires_csrf, audit=_audit,
        availability=availability, desktop=desktop_token is not None,
        local_only=bool(host_shell_loopback), behind_proxy=bool(trusted_proxy_ips))

    @app.route("/api/sensing")
    @requires_auth
    def api_sensing():
        """Read the shared SensingModel fed by a connected node. Only presence and motion are
        supported on commodity 2.4 GHz Wi-Fi CSI. Report each node's readings and confidence,
        plus room occupancy. CC authors no RF and a sensed person is NEVER a scan target.

        not_taken lists ports rejected for lack of a sealed node link, newest first, with time
        and reason. not_taken_dropped counts older entries removed.
        """
        import time as _time

        empty = {"total": 0, "fresh": 0, "occupied": 0, "any_occupied": False}
        if sensing_model is None:
            return jsonify({"supported": True, "summary": empty, "nodes": [],
                            "not_taken": [], "not_taken_dropped": 0})
        now = _time.monotonic()
        rows = sensing_model.nodes(now=now)
        not_taken, dropped = sensing_model.not_taken()
        return jsonify({
            "supported": True,
            "summary": sensing_model.summary(now),
            "nodes": [
                {"node_id": n.node_id, "presence": n.presence, "motion": round(n.motion, 3),
                 "confidence": round(n.confidence, 3), "tier": n.tier,
                 "occupied": n.occupied(now), "fresh": n.is_fresh(now),
                 "freshness": round(n.freshness(now), 3), "verdicts": n.verdicts}
                for n in rows
            ],
            "not_taken": not_taken,
            "not_taken_dropped": dropped,
        })

    @app.route("/api/host-shell")
    @requires_auth
    def api_host_shell():
        """Show the Terminal host tab only when enabled on this bind. Return the flag and reason
        without host data. The gated shell socket handlers exist only when enabled.
        """
        return jsonify({"enabled": host_shell_enabled, "reason": host_shell_reason})

    @app.route("/api/quick-commands")
    @requires_auth
    def api_quick_commands():
        """The connected device's one-tap command set for the reform OPERATE console, folded into the
        canonical Scanning/Attack/Network/Other buckets. Commands come from the firmware's own
        protocol registry (no phantom verbs); each keeps its native category as a sub-label. Danger
        labels drive the client-side confirm (label-never-block). GET only, mutates nothing."""
        from src.core.quick_commands import canonical_grouped_quick_commands

        port = str(request.args.get("port", ""))
        dev = device_manager.get_device(port) if port else None
        firmware = getattr(dev, "firmware", "") if dev else str(request.args.get("firmware", ""))
        groups = [
            {
                "category": group,
                "commands": [
                    {"command": c.command, "label": c.label, "danger": c.danger,
                     "native": c.category}
                    for c in cmds
                ],
            }
            for group, cmds in canonical_grouped_quick_commands(firmware or "")
        ]
        return jsonify({"port": port, "firmware": firmware, "groups": groups})

    @app.route("/devices")
    @requires_auth
    def devices_page():
        return render_template("devices.html", devices=_devices_for_display())

    @app.route("/flash")
    @requires_auth
    def flash_page():
        ports = device_manager.scan_ports()
        # This page can't confirm unproven firmware, so omit every row with a refusal reason.
        modes = {row.name: row.mode for row in flash_badges.rows(paths=profiles) if not row.reason}
        # A flash names the board the page listed on its port, as the device list names it.
        boards = {p.port: _board_name(device_manager.get_device(p.port) or p) for p in ports}
        return render_template("flash.html", ports=ports, profiles=list(modes), modes=modes,
                               boards=boards, asks=_needs_confirm(safety.LAB_ONLY))

    @app.route("/targets")
    @requires_auth
    def targets_page():
        return render_template("targets.html", targets=target_pool.all())

    @app.route("/terminal/<port>")
    @requires_auth
    def terminal_page(port: str):
        device = device_manager.get_device(port)
        return render_template("terminal.html", port=port, device=device)

    @app.route("/nodes")
    @requires_auth
    def nodes_page():
        # A locked vault or a read failure must hide the table. Even unlocked rows omit keys.
        try:
            unlocked = nodes.is_unlocked()
            rows = nodes.list_rows() if unlocked else []
            gateways = nodes.available_gateways() if unlocked else []
        except Exception:
            log.exception("nodes page read failed")
            unlocked, rows, gateways = False, [], []
        return render_template("nodes.html", unlocked=unlocked, rows=rows, gateways=gateways,
                               **nodes.readiness())

    @app.route("/remote")
    @requires_auth
    def remote_page():
        # Use the firmware registry and the same confirmation checks as /api/command.
        from src.core.quick_commands import grouped_quick_commands
        remotes = []
        for d in device_manager.list_devices():
            if not d.connected:
                continue
            remotes.append({
                "port": d.port,
                "name": d.name,
                "firmware": d.firmware,
                "groups": grouped_quick_commands(d.firmware),
            })
        return render_template("remote.html", remotes=remotes, active="remote")

    @app.route("/device/<port>")
    @requires_auth
    def device_view_page(port: str):
        # The menu shares Qt's tree. Its leaves go through the usual command checks.
        import json as _json

        from src.core.device_menus import menu_tree
        device = device_manager.get_device(port)
        tree = menu_tree(device.firmware) if device else None
        # Escape markup characters so a menu label can't close the surrounding script tag.
        tree_json = "null"
        if tree is not None:
            tree_json = (_json.dumps(tree).replace("<", "\\u003c").replace(">", "\\u003e")
                         .replace("&", "\\u0026"))
        return render_template("device.html", port=port, device=device, tree=tree,
                               tree_json=tree_json, active="device")

    # Browsers can request the manifest and worker before sign-in. Keep both public files
    # free of secrets and authenticated data out of the cache. Serve the worker at the root
    # so its scope extends beyond /static/.

    @app.route("/manifest.webmanifest")
    @app.public("Browsers read install information before sign-in.")
    def web_manifest():
        resp = send_from_directory(_STATIC_DIR, "manifest.webmanifest")
        resp.headers["Content-Type"] = "application/manifest+json"
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.route("/sw.js")
    @app.public("Browsers check for service worker updates outside a session.")
    def service_worker():
        resp = send_from_directory(_STATIC_DIR, "sw.js")
        resp.headers["Content-Type"] = "text/javascript"
        resp.headers["Service-Worker-Allowed"] = "/"
        resp.headers["Cache-Control"] = "no-cache"  # Revalidate on every check for updates.
        return resp

    @app.route("/api/flash", methods=["POST"])
    @requires_auth
    @requires_csrf
    @gate_api.refusals
    def api_flash():
        # Share the command rate limit and check it before reading the body or touching
        # the board. Repeated flash requests can leave a board unable to boot.
        if not cmd_limiter.allow(_client_ip()):
            return jsonify({"error": "rate limited"}), 429
        data = _json_body()
        port = str(data.get("port", ""))
        profile_name = str(data.get("profile_id", ""))
        pre_backup = data.get("pre_backup", False)
        if not isinstance(pre_backup, bool):
            return jsonify({"error": "pre_backup must be true or false"}), 400
        if pre_backup:
            local_request("A pre-flash backup is requested")

        if not profile_name:
            return jsonify({"error": "profile_id is required"}), 400
        # Omitting the mode leaves the profile in control.
        mode = data.get("mode")
        if mode not in (None, "", "app", "full"):
            return jsonify({"error": "mode must be 'app' or 'full'"}), 400
        # An update offered from a version read goes only to the connection and the board read.
        read = None
        if "reading" in data:
            read = _reading_of(port, data["reading"])
            if read is None:
                return jsonify(_stale_read(port)), 409
        profile_path = profiles.get(profile_name)
        if not profile_path:
            return jsonify({"error": f"Unknown profile: {profile_name}"}), 404
        # Use the list's refusal reason before touching a port. Check only this build so
        # an unrelated profile can't block it. The build determines the backend, including
        # UF2 for some Meshtastic boards. Unproven firmware needs explicit consent.
        requested_variant = str(data.get("variant", "")).strip()
        (row,) = flash_badges.rows(paths={profile_name: profile_path}, build=requested_variant)
        selected_drive = data.get("uf2_drive")
        # Without a named drive the UF2 backend can choose the sole matching volume.
        if selected_drive or row.backend == "uf2":
            local_request("A UF2 bootloader drive is selected")
        if pre_backup and (row.backend != "esptool" or row.port == "none"):
            return jsonify({"error": "Pre-flash backup needs an esptool serial port."}), 400
        refused = flash_list_api.refusal(row, data.get("unproven"))
        if refused:
            return jsonify(refused), 409
        # If the tool finds its own board, leave any supplied port alone. It may
        # belong to another board in use.
        left_alone = ""
        if row.port == "none":
            left_alone, port = _named_port(data.get("port")), ""
        elif not port:
            return jsonify({"error": "port is required"}), 400
        elif not _known_port(port):
            return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400

        try:
            profile = flash_engine.load_profile(profile_path)
        except Exception as exc:  # noqa: BLE001 — a malformed profile must surface as a clean 400, not an opaque 500
            return jsonify({"error": f"Invalid firmware profile ({profile_path.name}): {exc}"}), 400
        # The engine checks the build against the detected chip. Without a selection
        # it uses a sole match or returns the choices. A UF2 build supplies the chip
        # that selects the copy backend.
        if requested_variant:
            profile.variant = requested_variant
            _backend, uf2_chip = flash_backends.backend_of(profile.raw, requested_variant)
            if uf2_chip:
                profile.chip = uf2_chip
        if mode:
            profile.flash_mode = mode
        if selected_drive:
            if not isinstance(selected_drive, str) or row.backend != "uf2":
                return jsonify({"error": "Choose a UF2 drive only for UF2 firmware."}), 400
            from dataclasses import replace
            profile = replace(profile, raw={**profile.raw, "uf2_selected_drive": selected_drive})
        # Each request has its own profile. The saved baud sets the default for this
        # flash only, subject to the engine's chip requirements.
        _saved_flash_baud = app_settings.load_settings().get("flash", {}).get("flash_baud")
        if _saved_flash_baud:
            profile.baud = int(_saved_flash_baud)
        # Two writers on one UART can brick the board. Refuse busy ports here and let
        # the engine guard against races after this check. Portless jobs lock by tool.
        held = port or flash_backends.held_as(row.backend)
        if flash_engine.is_port_busy(held):
            return jsonify({"error": flash_engine.busy_words(
                port, f"Port {port} is busy with another operation")
                if port else flash_backends.another_flash(row.backend)}), 409
        # Release the monitor before esptool opens the port. Windows holds an exclusive
        # handle. On POSIX the monitor could consume replies and corrupt the flash.
        # The connect and command routes also refuse busy ports. The flash is for the board
        # handed over here, the one a review named by its ``board`` where one did, and the
        # engine checks once it holds the port that it is still that board.
        # An update from a reading is handed over with the reading, which is used up: from the
        # connection read, to the board read, which the app knows as Marauder. A replacement
        # meanwhile is refused and left as it is.
        same = None
        board = data.get("board")
        if not board_api.board_named(board):
            return jsonify({"error": "board must name the board that was reviewed."}), 400
        if read is not None:
            if not port or not _use_reading(port, read):
                return jsonify(_stale_read(port)), 409
            same = _hand_over(port, board, reading=read)
            if same is None:
                return jsonify(_stale_read(port)), 409
        elif port:
            same = _hand_over(port, board)
            if same is None:
                return jsonify(board_api.board_changed(port)), 409
        # A row with a reason can only reach this point with explicit consent.
        _audit("flash", user=session.get("user"), port=port, profile=profile_name,
               **({"mode": mode} if mode else {}),
               **({"unproven": True} if row.reason else {}))

        # Use the engine's final verdict for a failed flash. A refusal before writing
        # carries its reason in the outcome.
        last_message = ""
        # Two requests can name the same port. Identify the flash and firmware on every event.
        flash_id = secrets.token_hex(4)
        which = {"port": port, "profile": profile_name, "flash": flash_id}
        # Use the tool's lock name for portless jobs. An empty port can match another card.
        heard = {**which, "port": held}

        def progress_cb(pct: int, msg: str) -> None:
            nonlocal last_message
            last_message = msg
            tell("flash_progress", {**heard, "percent": pct, "message": msg})

        def flash_thread() -> None:
            if left_alone:
                progress_cb(0, flash_backends.left_alone(row.backend, left_alone))
            options = {"pre_backup": True} if pre_backup else {}
            if same is not None:
                options["same_board"] = same
            outcome = flash_engine.flash_outcome(port, profile, progress_callback=progress_cb,
                                                 work_id=flash_id, **options)
            if outcome.busy:
                # A final flash_progress event would also end the running flash for
                # listeners that follow only the port.
                tell("flash_busy", {**heard, "message": last_message
                                    or "Another operation is running."})
                return
            failure = outcome.message or (
                last_message if last_message.startswith("Flash failed") else "Flash failed")
            tell(
                "flash_progress",
                {
                    **heard,
                    "percent": 100 if outcome.ok else 0,
                    "message": (outcome.message or "Flash complete") if outcome.ok else failure,
                    "done": True,
                    "success": outcome.ok,
                    # Keep write and verification results separate. A failed verification
                    # doesn't mean the board is unchanged.
                    "wrote": outcome.wrote,
                    "verified": outcome.verified,
                    "chip": outcome.chip,
                    "choose_from": list(outcome.choose_from),
                    "not_read": outcome.not_read,
                    "mode": outcome.mode,
                    "try_mode": outcome.try_mode,
                    "release": outcome.release,
                    "kept_copy": outcome.kept_copy,
                    "not_asked": outcome.not_asked,
                    "wait_until": outcome.wait_until,
                    "stopped": outcome.stopped,
                    **({"backup_name": outcome.backup_name} if outcome.backup_name else {}),
                },
            )

        _dispatch_board(flash_thread, f"flash on {port}" if port else f"flash with {row.label}",
                        kind="flash", target=port or row.label,
                        relation="on" if port else "with", job=flash_id)
        return jsonify({"status": "flashing", **which})

    @app.route("/api/variants")
    @requires_auth
    def api_variants():
        """Read-only GET /api/variants?profile=<name> needs no CSRF token. Return variants (name,
        label, chip, kept), fetched, problem, asked, not_asked and wait_until. The picker posts
        the chosen name as /api/flash's variant.

        A failed release lookup returns an empty list instead of a server error, leaving "No
        build chosen". Without a choice the flash uses the only build for the chip or returns
        the available builds and stops.
        """
        profile_name = str(request.args.get("profile", ""))
        if not profile_name:
            return jsonify({"error": "profile is required"}), 400
        profile_path = profiles.get(profile_name)
        if not profile_path:
            return jsonify({"error": f"Unknown profile: {profile_name}"}), 404
        try:
            profile = flash_engine.load_profile(profile_path)
        except Exception as exc:  # noqa: BLE001 — malformed profile -> clean 400, not opaque 500
            return jsonify({"error": f"Invalid firmware profile ({profile_path.name}): {exc}"}), 400
        listed = flash_engine.builds_of(profile)
        variants = [
            {"name": v.get("name", ""), "label": v.get("label", ""), "chip": v.get("chip", ""),
             "kept": v.get("kept", "")}
            for v in listed.builds
            if v.get("name")
        ]
        # An empty list can mean no choices or a failed lookup. For a cached list,
        # keep the original fetch time and explain why GitHub wasn't asked.
        reply = {"variants": variants, "fetched": listed.fetched,
                 "problem": listed.problem, "asked": listed.asked,
                 "not_asked": listed.not_asked, "wait_until": listed.wait_until}
        if profile.core_id == "marauder" and listed.release:
            reply["release"] = listed.release
        hidden = sum(build.get("older_builds", 0) for build in listed.builds)
        if hidden:
            noun = "build" if hidden == 1 else "builds"
            reply["note"] = f"Showing the newest build for each board. {hidden} older {noun} hidden."
        return jsonify(reply)

    from src.version import __version__

    def _field_health():
        try:
            from src.core.health_monitor import HealthMonitor

            return HealthMonitor.get_system_health()
        except Exception:
            return None

    make_field = field if field is not None else field_wiring.FieldContext
    field_ctx = make_field(
        requires_auth=requires_auth, requires_csrf=requires_csrf,
        requires_csrf_header=requires_csrf_header, audit=_audit,
        limited=lambda: not cmd_limiter.allow(_client_ip()), starting=_starting_stoppable_work,
        local_only=bool(host_shell_loopback), behind_proxy=bool(trusted_proxy_ips),
        load_settings=lambda: app_settings.load_settings(),
        patch_settings=lambda changes: app_settings.patch_settings(changes),
        device_manager=device_manager, event_bus=event_bus, ingestor=analyzer_ingestor,
        gps_tracker=_gps_tracker, health=_field_health, vault=node_provision.current_vault,
        work_dispatch=functools.partial(work.dispatch, kind="sdr"), app_version=__version__,
    )
    app.extensions["cc_field"] = field_ctx
    field_wiring.register_field_routes(app, field_ctx)
    map_cache_api.register(app, field_ctx)

    from src.ui.web.workspace.kit import providers

    providers.mount(app, field_ctx)

    # After the workspace's hooks, which answer an old address with the workspace. The workspace
    # judges its own addresses by role.
    @app.before_request
    def _judge_while_shut():
        # What goes on is let by before the session is read, so a shipped file's answer does not
        # vary by it.
        if (request.url_rule is None or request.blueprint == "workspace"
                or app.while_shut(request.endpoint) is not None):
            return None
        if not (session.get("authenticated") and _session_live()):
            request_ctx._cc_unjudged = True
            return None
        return _shut_answer()

    @app.route("/api/gps")
    @requires_auth
    def api_gps():
        """Return the current fix from connected devices streaming NMEA, or no fix. The Flock map
        polls to follow the operator. This only reads existing serial traffic and sends nothing.
        """
        return jsonify(_gps_tracker.snapshot())

    from src.core.device_manager import (
        FLIPPER_LINE_LOW,
        IDENTIFY_OVERTAKEN,
        Origin,
        PortGated,
        PortState,
        SendRefused,
        gate_is_sure,
        gate_refusal,
        gate_why,
        gates_refusal,
    )

    @app.route("/api/connect", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_connect():
        # A board present at startup may be missing from the registry. Register the
        # scanned device before opening the managed connection used by the terminal.
        data = _json_body()
        port = str(data.get("port", ""))
        if not port:
            return jsonify({"error": "port is required"}), 400
        # A second opener on esptool's UART can corrupt a flash and brick the board.
        if flash_engine.is_port_busy(port):
            return jsonify({"error": flash_engine.busy_words(
                port, f"Port {port} is busy with a flash operation")}), 409
        if device_manager.get_device(port) is None:
            match = next((d for d in device_manager.scan_ports() if d.port == port), None)
            if match is None:
                return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
            device_manager.add_device(match)
        try:
            # The connection default would ignore the saved serial baud.
            serial_baud = int(app_settings.load_settings().get("serial", {}).get("default_baud", 115200))
            _, already_owned = device_manager.connection_ownership(port, "web")
            device_manager.open_connection(port, baud=serial_baud, owner="web")
            device_manager.set_arrival_note(port, "")
        except PortInUse:
            return jsonify({"error": PortInUse.message}), 400
        except Exception:  # noqa: BLE001 — surface a clean 400; the OS/serial error text is logged, not leaked
            log.exception("web connect failed on %s", port)
            return jsonify({"error": f"Could not open a connection on {port}"}), 400
        # The map needs GPS updates even when no terminal is open.
        _feed_gps(port)
        # Listen first. A silent board may have printed its Dead Man's Switch prompt
        # before the port opened, and any line could count as a wrong password.
        # The device manager refuses automatic identification unless the user opted in.
        # Otherwise the user can request it through /api/device/identify.
        _, owned_at_open = device_manager.connection_ownership(port, "web")
        state = device_manager.listen(port)
        # No probe means nothing was written. A probe can leave the board unidentified
        # or count as a gate attempt. If the write outcome is unknown, sent stays None.
        probe = None
        if state is PortState.UNKNOWN:
            try:
                result = device_manager.identify(port, origin=Origin.IDENTIFY_ON_CONNECT)
            except SendRefused:
                pass  # No write if identification was disabled or the gate appeared.
            except Exception:  # noqa: BLE001 -- a connect must still succeed without it
                log.debug("web connect probe failed on %s", port, exc_info=True)
                probe = {"sent": None, "alive": False, "identified": False, "gated": False,
                         "stale": False}
            else:
                if result is not None:
                    probe = {"sent": result.sent, "alive": result.alive,
                             "identified": result.identified, "gated": result.gated,
                             "stale": result.stale, "firmware": result.firmware,
                             "note": result.note, "not_sure": result.not_sure,
                             "overtaken": result.note == IDENTIFY_OVERTAKEN}
            state = device_manager.port_state(port)
        _audit("device_connect", user=session.get("user"), port=port)
        # Listening and the optional probe can outlast the connection.
        connected, web_owned = device_manager.connection_ownership(port, "web")
        if not connected or (owned_at_open and not web_owned):
            # Dashboard and Devices display only the error text on a failed Connect.
            error = "The Web connection ended while opening the port."
            if probe is not None:
                if probe["sent"] is None:
                    error += " It is unknown whether an identification command was sent."
                elif probe["sent"] > 0:
                    error += (" An identification command was sent."
                              " It may count as a failed password attempt.")
                else:
                    error += " No identification command was sent."
            gate = _gate_body(port) if connected else None
            return jsonify(status="connected" if connected else "disconnected", port=port,
                           connected=connected, web_owned=web_owned, ownership="lost",
                           error=error, firmware="", identified=False,
                           state=PortState.GATED.value if gate else None, gate=gate, probe=probe), 409
        identified = state is PortState.IDENTIFIED
        ownership = "retained" if already_owned else "acquired"
        return jsonify(status="connected", port=port, connected=True, web_owned=web_owned,
                       ownership=ownership if web_owned else "unchanged",
                       firmware=_firmware_of(port) if identified else "",
                       identified=identified, state=state.value if state else None,
                       gate=_gate_body(port), probe=probe)

    @app.route("/api/device/identify", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_device_identify():
        """Ask a connected board what it runs. The person's own act: it types ``help`` into the
        board, and ``status`` once the board has answered. Only this makes a port identified, and
        only an identified port takes the app's own sends (routing rules).

        A port at its Dead Man's Switch prompt is refused like any other send. If the gate shows
        in answer to the probe, the reply says so: that line may have counted as an attempt."""
        if not cmd_limiter.allow(_client_ip()):
            return jsonify({"error": "rate limited"}), 429
        port = str(_json_body().get("port", ""))
        if not port:
            return jsonify({"error": "port is required"}), 400
        if not _known_port(port):
            return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
        if flash_engine.is_port_busy(port):
            return jsonify({"error": flash_engine.busy_words(
                port, f"Port {port} is busy with a flash operation")}), 409
        conn = device_manager.get_connection(port)
        if not conn or not conn.is_connected:
            return jsonify({"error": f"No active connection on {port}"}), 400
        try:
            result = device_manager.identify(port, origin=Origin.PERSON)
        except PortGated:
            status, body = _gated(port)
            return jsonify(body), status
        except SendRefused as refusal:
            return jsonify({"error": str(refusal)}), 400
        except Exception:
            log.exception("identify failed on %s", port)
            return jsonify({"error": "internal error identifying the board"}), 500
        if result is None:
            return jsonify({"error": f"No active connection on {port}"}), 400
        if result.stale:
            went_out = (" A command had already been sent to the board."
                        if result.sent else " No command had been sent yet.")
            reason = (result.note if result.note == IDENTIFY_OVERTAKEN else
                      f"The connection on {port}, or the firmware chosen for it, "
                      "changed while the board was being identified, so the answer was dropped.")
            return jsonify({"note": result.note, "sent": result.sent,
                            "overtaken": result.note == IDENTIFY_OVERTAKEN,
                            "error": reason + went_out}), 409
        _audit("device_identify", user=session.get("user"), port=port,
               identified=result.identified, gated=result.gated)
        if result.gated:
            return jsonify({
                "error": f"{port} answered from its Dead Man's Switch prompt. The command that "
                         "was sent may have counted as a failed attempt. Unlock the board "
                         "before sending anything else.",
                "gated": True, "gate": _gate_body(port)}), 409
        state = device_manager.port_state(port)
        selected = device_manager.get_device(port)
        return jsonify({"port": port, "identified": result.identified, "alive": result.alive,
                        "firmware": result.firmware, "banner": result.banner,
                        "selected_firmware": selected.firmware if selected else "",
                        "firmware_forced": selected.firmware_forced if selected else False,
                        "note": result.note, "proof_ended": result.proof_ended,
                        "not_sure": getattr(result, "not_sure", ""),
                        "state": state.value if state else None})

    @app.route("/api/remote-access")
    @requires_auth
    def api_remote_access():
        # A desktop user may never see the password printed at startup. Only show the
        # app-issued password to an authenticated local user. Never return CC_WEB_PASS
        # or write the password to disk or logs.
        host = request.host or ""
        port = host.rsplit(":", 1)[1] if ":" in host else ""
        lan_ip = ""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("10.255.255.255", 1))  # Pick the interface without sending packets.
                lan_ip = s.getsockname()[0]
            finally:
                s.close()
        except OSError:
            lan_ip = ""
        # Require both a loopback bind and a request made here. A proxy, tunnel or LAN
        # session mustn't turn a session cookie into a reusable password, especially
        # over cleartext HTTP.
        reveal = bool(host_shell_loopback) and gate_api.made_here(bool(trusted_proxy_ips))
        withheld = creds.generated_password is not None and not reveal
        return jsonify({
            "username": creds.username,
            "password": (creds.generated_password if reveal else None),
            "generated": creds.generated_password is not None,
            "revealed": reveal and creds.generated_password is not None,
            "message": (gate_api.only_here("The generated web password is shown",
                                           bool(trusted_proxy_ips), bool(host_shell_loopback))
                        if withheld else None),
            "source": getattr(creds, "source", "env"),
            "lan_ip": lan_ip,
            "port": port,
            # Don't advertise loopback as LAN access. A network bind alone can't show
            # whether the firewall permits access.
            "local_only": bool(host_shell_loopback),
        })

    @app.route("/api/web-password", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_web_password():
        """Set/change the web login password from the UI (no env vars). The caller is already
        authenticated, the request must be made at this computer, and it must carry the current
        password as ``current_password``: a session left open does not change the password by
        itself. The new password is hashed (scrypt) and saved owner-only, and takes effect
        immediately + on every future start. Optionally also renames the login user. Sending
        ``{"reset": true}`` deletes the saved password so CC reverts to CC_WEB_PASS or a one-time
        password on next start.

        A wrong current password counts as a failed sign-in does, and a locked sign-in refuses
        the change before the password is looked at. A request not made at this computer is
        refused before either, so a device on the network cannot reach that count from here."""
        if not gate_api.made_here(bool(trusted_proxy_ips)):
            return jsonify({"error": gate_api.only_here("The web login password is changed",
                                                        bool(trusted_proxy_ips))
                            + " Nothing was changed."}), 403
        from src.security import web_auth
        data = _json_body()
        ip = _client_ip()
        current = data.get("current_password")
        typed = isinstance(current, str) and bool(current)
        # A typed password takes its attempt before it is checked, as a sign-in does.
        try:
            lockout = web_lockout.take_attempt(ip) if typed else web_lockout.status(ip)
        except LockNotHeld:
            return jsonify({"error": web_lockout.NOT_COUNTED + " Nothing was changed."}), 503
        if lockout["locked"]:
            _audit_counted("web_password_refused", why="locked",
                           remaining=lockout["remaining_secs"])
            return jsonify({"error": "The web sign-in is locked after too many failed attempts. "
                                     f"Try again in {lockout['remaining_secs']}s. "
                                     "Nothing was changed."}), 429
        if not typed:
            return jsonify({"error": "Type the current web login password to change it. "
                                     "Nothing was changed."}), 403
        if not creds.verify(creds.username, current):
            _audit_counted("web_password_refused", user=session.get("user"), why="wrong")
            return jsonify({"error": "That is not the current web login password. "
                                     "Nothing was changed."}), 403
        web_lockout.record_success(ip)
        if bool(data.get("reset")):
            try:
                # Deletion and rotation share the writer lock. If deletion fails, all current
                # sessions must remain valid.
                removed, new_gen = web_auth.clear_and_rotate(creds)
            except OSError as exc:
                return jsonify({"error": f"could not clear the saved password: {exc}"}), 500
            # Keep this tab signed in with the generation returned by the clear. Its socket
            # is stale too. The tab must reconnect after receiving the updated cookie because
            # Socket.IO won't retry a server disconnect.
            session["cred_gen"] = new_gen
            _revoke_other_sessions()
            _audit("web_password_reset", user=session.get("user"))
            note = ("Signed out other sessions and open connections; this session stays active. The "
                    "current password stays in effect until you restart, when CC reverts to CC_WEB_PASS "
                    "or a one-time password.") if removed else \
                   ("No saved password was set — nothing to clear. Signed out other sessions and open "
                    "connections; this session stays active.")
            return jsonify({"ok": True, "reset": True, "removed": removed, "note": note})
        new_pw = str(data.get("new_password", ""))
        username = str(data.get("username", "") or creds.username).strip() or creds.username
        if len(new_pw) < web_auth.MIN_PASSWORD_LEN:
            return jsonify({"error": f"password must be at least {web_auth.MIN_PASSWORD_LEN} characters"}), 400
        try:
            # Publish the password and its generation together only after the save succeeds.
            # A failed write must leave the current login working.
            new_gen = web_auth.apply_web_password(creds, new_pw, username)
        except Exception as exc:  # noqa: BLE001 — surface the failure; do not change live credentials
            return jsonify({"error": f"could not save the password: {exc}"}), 500
        # Stamp this session with the generation from our write. A concurrent change may
        # already have superseded it, so the socket sweep checks the live generation.
        session["cred_gen"] = new_gen
        _revoke_other_sessions()
        _audit("web_password_set", user=session.get("user"), new_user=username)
        return jsonify({"ok": True, "username": username, "source": "saved"})

    @app.route("/api/disconnect", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_disconnect():
        data = _json_body()
        port = str(data.get("port", ""))
        if not port:
            return jsonify({"error": "port is required"}), 400
        if not _known_port(port):
            return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
        released = device_manager.close_connection(port, owner="web", clear_gate=True)
        _audit("device_disconnect", user=session.get("user"), port=port)
        connected, web_owned = device_manager.connection_ownership(port, "web")
        receipt = dict(status="connected" if connected else "disconnected", port=port,
                       connected=connected, web_owned=web_owned)
        if not released:
            return jsonify(**receipt, ownership="unchanged",
                           error="Web had no connection to release on this port."), 409
        return jsonify(**receipt, ownership="released")

    def _firmware_of(port: str) -> str:
        """The registered action identity of a port, or empty when none is known."""
        dev = device_manager.get_device(port) if port else None
        if dev is None:
            return ""
        return dev.firmware or resolve_protocol_name(dev.name) or ""

    def _not_marauder(port: str) -> dict:
        """The refusal of a version read on *port*, whose board the app does not know as a
        Marauder board. ``error`` is ``not_marauder`` and ``firmware`` what the app knows it
        as, or "" when it knows nothing of it."""
        firmware = _firmware_of(port)
        known = (f"The app knows the board on {port} as {firmware}, not Marauder" if firmware
                 else f"The app does not know which firmware the board on {port} runs")
        return {"error": "not_marauder", "firmware": firmware, "message": (
            f"{known}, so its version was not read. An update writes only to a board that runs "
            "Marauder.")}

    # The last version read on each port that a board answered as Marauder: the reading's token,
    # the connection it was read on and the generation of the board then. An update offered from
    # it is checked against all three, and the reading is used up as the board is handed over.
    _version_reads: dict[str, tuple[str, ConnectionBinding, int]] = {}
    _version_reads_lock = threading.Lock()

    def _stale_read(port: str) -> dict:
        """The refusal of an update offered from a version read, when the connection on *port*
        or the board the app knows there changed since the read. Nothing reached the board."""
        return {"error": "stale_read", "message": (
            f"The connection or the board on {port} changed after its version was read, so "
            "that reading is not the board's now. Nothing was written. Read the version again.")}

    def _unsent_version_read(port: str) -> dict:
        """The refusal of a version read whose connection or board changed before its line went
        to the board. Nothing was sent."""
        return {"error": "stale_read", "message": (
            f"The connection or the board on {port} changed as its version was to be read, so "
            "nothing was sent. Read the version again."),
            "disposition": WriteDisposition.DEFINITELY_NOT_WRITTEN}

    def _stale_version_read(port: str) -> dict:
        """The refusal of a version read whose connection or board changed while the reply was
        awaited. The read line was sent, so these words do not say nothing was written."""
        return {"error": "stale_read", "message": (
            f"The connection or the board on {port} changed while its version was read, so no "
            "version is given. Read the version again.")}

    def _reading_of(port: str, reading: object) -> tuple[str, ConnectionBinding, int] | None:
        """The last version read on *port* when *reading* names it, and the port still has the
        connection it was read on, to the board of the generation read that the app knows as
        Marauder; otherwise None."""
        with _version_reads_lock:
            held = _version_reads.get(port)
        if not (isinstance(reading, str) and held is not None
                and secrets.compare_digest(held[0], reading)):
            return None
        if (device_manager.bind(port) != held[1] or _firmware_of(port) != "marauder"
                or not device_manager.selection_is_current(port, held[2])):
            return None
        return held

    def _reading_holds(port: str, reading: object) -> bool:
        """Whether *reading* is the last version read on *port*, as :func:`_reading_of` says."""
        return _reading_of(port, reading) is not None

    def _reading_id(port: str, reading: str | None = None) -> str | None:
        """Let a page recognize its live reading without handing out the update permission."""
        with _version_reads_lock:
            held = _version_reads.get(port)
        if held is None or _reading_of(port, held[0] if reading is None else reading) is not held:
            return None
        return hashlib.sha256(held[0].encode()).hexdigest()

    app.extensions["cc_version_reading_id"] = _reading_id
    app.extensions["cc_version_reading_holds"] = _reading_holds

    def _use_reading(port: str, held: tuple[str, ConnectionBinding, int]) -> bool:
        """Use up the reading *held* of *port*: an update goes once from one reading. False when
        it is not the port's reading now, used by another update or replaced by a newer read."""
        with _version_reads_lock:
            if _version_reads.get(port) is not held:
                return False
            del _version_reads[port]
            return True

    def _board_name(device) -> str:
        from src.ui.web.workspace.kit.providers import board_id, firmware_target

        generation = device_manager.generation(device.port)
        if device_manager.get_device(device.port) is device:
            return board_id(device.port, generation)
        return firmware_target(device.port, generation, usb_identity(device))

    def _hand_over(port: str, board: int | str | None = None, *, reading=None):
        from src.ui.web.workspace.kit.providers import board_id, firmware_target

        target = device_manager.board_target(
            port, bound=reading[1] if reading else None, firmware="marauder" if reading else None)
        if target is None or (reading and target.generation != reading[2]):
            return None
        row = board_id(port, target.generation) if device_manager.get_device(port) else None
        if board not in (None, target.generation, row,
                         firmware_target(port, target.generation, target.usb)):
            return None
        return target if device_manager.hand_over(target) else None

    def _relayed_of(port: str) -> str:
        """What a person said runs on the board the LxveNode on *port* relays, or ""."""
        dev = device_manager.get_device(port) if port else None
        return dev.relays if dev is not None else ""

    def _danger_of(command: str, port: str) -> str:
        """The worse of today's firmware reading and the action identity's reading."""
        return safety.device_danger(command, device_manager.get_device(port) if port else None)

    def _change_of(command: str, port: str) -> str:
        """What a typed line changes on the board, for the question before it."""
        return safety.board_change(command, device_manager.get_device(port))

    # All device writes share these checks. Safety settings govern when a dangerous
    # command requires explicit confirmation. A board waiting at its Dead Man's Switch
    # prompt must never receive a command.

    def _confirmed(data: dict) -> bool:
        """A literal true under ``confirm``, or ``consent``, the Operate cards' name for it."""
        return data.get("confirm") is True or data.get("consent") is True

    def _needs_confirm(danger: str) -> bool:
        # The switches are read only for a line that can ask: the read waits for a write of the
        # settings file, and a typed stop must not.
        return bool(danger) and safety.confirmation_required(danger, app_settings.load_settings())

    def _confirm_body(danger: str, text: str, error: str, port: str = "") -> dict:
        """What is asked before *text* goes. For a board on *port* that must be armed before it
        attacks, its last word on its gate in this connection, and what the app knows of it."""
        body = {"error": error, "needs_confirm": True, "danger": danger,
                "label": safety.lab_only_warning_text(text, danger)}
        device = device_manager.get_device(port)
        if device is not None and arm_gate.supports_arm(device.relays or device.firmware):
            body["arm_state"] = device.arm_state
            words = arm_gate.before_attack(device, text, time.monotonic())
            if device.relays:
                if device.arm_state == "armed":
                    words = arm_gate.BEHIND_ARMED.format(port) + (" " + words if words else "")
                words = (words + " " if words else "") + arm_gate.NOT_TAKEN_BEHIND
            if words:
                body["label"] += "\n\n" + words
        return body

    def _command_reading(port: str, command: str, *, asks: bool = True) -> dict:
        """What ``/api/command`` reads of *command* on *port* before it writes anything: the
        danger class, whether it asks for confirmation under the current Safety settings, and,
        for a dangerous line or one that changes the board, the words its confirmation shows.
        Sends nothing. A caller that needs no *asks* reads no settings: it may hold the start
        lock, which some stops take."""
        danger = _danger_of(command, port)
        if danger:
            return {"danger": danger, "asks": asks and _needs_confirm(danger),
                    "label": _confirm_body(danger, command, "", port)["label"]}
        change = _change_of(command, port)
        if change:
            return {"danger": "",
                    "asks": asks and safety.asking(app_settings.load_settings()),
                    "change": change, "label": safety.change_text(command, change)}
        return {"danger": "", "asks": False}

    app.extensions["cc_command_reading"] = _command_reading

    def _gate_body(port: str) -> dict | None:
        """What a board waiting at its Dead Man's Switch prompt has said, for the unlock panel.
        ``erase_asked`` is true while it asks for its password to confirm an erase. The app
        sends it nothing then, the unlock included. ``sure`` is false for a possible gate: one
        that showed while the board ran something that prints what other devices send, or one
        the app has read no prompt of on the link as it is. ``why`` then says in words what
        the app knows and what a person can do, or that the board asks to confirm an erase.
        Else ``why`` is empty. The words name the port whose gate it is: for a node link, its
        gateway's."""
        gate = device_manager.gate(port)
        if gate is None:
            return None
        body = {"port": port, "prompt": gate.prompt, "notice": gate.notice,
                "attempts_left": gate.attempts_left, "erase_asked": gate.erase_asked,
                "sure": gate_is_sure(gate), "why": gate_why(gate)}
        if gate.relay:
            body["relay"] = True
        return body

    def _gated(port: str) -> tuple[int, dict]:
        watch = device_manager.gate(port)
        refusal = gate_refusal(watch) if watch else PortGated(port)
        return 409, {"error": str(refusal), "gated": True, "gate": _gate_body(port)}

    def _none_of_it_went(answer: tuple[int, dict]) -> tuple[int, dict]:
        """*answer* to a line held back before the port, saying that none of it went. Not said
        in ``_gated`` itself: a target action stopped at a gate may have sent lines before."""
        status, body = answer
        return status, {**body, "disposition": WriteDisposition.DEFINITELY_NOT_WRITTEN}

    def _send(port: str, command: str, confirmed: bool, *, origin: Origin = Origin.PERSON,
              bound: ConnectionBinding | None = None,
              unless: Callable[[], bool] | None = None,
              stopped: field_wiring.Stopped | None = None,
              before_write: BeforeWrite | None = None) -> tuple[int, dict]:
        """Gate and send one command. Returns the HTTP status and body for the caller to relay.
        Every body says under ``disposition`` how much of the line went to the port, as a
        ``WriteDisposition``: none of it, maybe some, or all of it. A sent command's body has a
        ``note`` when the board's command line was not open for it: a Flipper whose DTR line is
        low. A survey's line is sent as a step of the run a person started, and a broadcast's as
        a line to several boards (*origin*). A line *bound* to a connection is written on that
        connection or not at all, and not when *unless*, asked under the port's write lock right
        before the write, says so. A person's stopping line goes ahead of what waits for the
        port: a line asked for before a stop there, or before STOP ALL, is not sent after it.
        *stopped* says when a person's line, or the survey a step belongs to, was asked for."""
        if device_manager.gate(port) is not None:
            return _none_of_it_went(_gated(port))
        danger = _danger_of(command, port)
        if _needs_confirm(danger) and not confirmed:
            return _none_of_it_went((403, _confirm_body(
                danger, command, "This command is dangerous. Confirm it to send it.", port)))
        change = "" if danger or origin is not Origin.PERSON else _change_of(command, port)
        if change and not confirmed and safety.asking(app_settings.load_settings()):
            return _none_of_it_went((403, {
                "error": "Confirm the change to the board.", "needs_confirm": True, "danger": "",
                "change": change, "label": safety.change_text(command, change)}))
        held = ""
        ends = safety.ends_something(command)
        if ends and origin is Origin.PERSON:
            device_manager.stop_order.ask([port])
        asked = device_manager.stop_order.admit() if stopped is None else stopped

        def refuse_write() -> bool:
            nonlocal held
            if unless is not None and unless():
                return True
            if not ends:
                held = asked.refusal(port, "command")
            return bool(held)

        try:
            # Every path through here starts at a person's own request.
            check = {"before_write": before_write} if before_write is not None else {}
            check["unless"] = refuse_write
            presses = presses_in(command) if origin is Origin.PERSON else 0
            if presses:
                result = device_manager.send(port, Presses(presses), origin=origin, bound=bound,
                                             **check)
                if not result.delivered:
                    raise result.cause
                heard = result.line_open
            else:
                heard = device_manager.send_text(port, command, origin=origin, bound=bound, **check)
        except Exception as failure:
            end = failed_write(failure)
            # Report a gate refusal only if no bytes went out. Otherwise the write may
            # have reached the board.
            if isinstance(failure, PortGated) and end is not FailedWrite.MAY_HAVE_GONE:
                return _none_of_it_went(_gated(port))
            if end is FailedWrite.REFUSED:
                if held:
                    return 409, {"error": held,
                                 "disposition": WriteDisposition.DEFINITELY_NOT_WRITTEN}
                # Pre-write refusals identify the problem without exposing command text.
                return 400, {"error": str(failure),
                             "disposition": WriteDisposition.DEFINITELY_NOT_WRITTEN}
            log.exception("serial command failed on %s", port)
            if end is FailedWrite.NOT_WRITTEN:
                return 500, {"error": NOTHING_SENT.format(port=port),
                             "disposition": WriteDisposition.DEFINITELY_NOT_WRITTEN}
            return 502, {"status": "unknown", "port": port,
                         "error": SENT_NOT_KNOWN.format(port=port),
                         "disposition": WriteDisposition.DELIVERY_UNCERTAIN}
        # Record only after sending. A recorder fault mustn't invite the user to
        # repeat a command that already went out.
        try:
            if not presses and macro_recorder.record_command(command, port=port):
                socketio.emit("macro_recording", macro_recorder.recording_status())
        except Exception:
            log.exception("recording a command sent to %s failed", port)
        sent = {"status": "sent", "port": port, "command": command,
                "disposition": WriteDisposition.HOST_WRITE_COMPLETE}
        return 200, sent if heard else {**sent, "note": FLIPPER_LINE_LOW.format(port=port)}

    field_wiring.admitted_on_arrival(app, "api_command", "stopped", lambda: field_ctx.admit())

    @app.route("/api/command", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_command(*, stopped=field_wiring.not_admitted):
        if not cmd_limiter.allow(_client_ip()):
            return jsonify({"error": "rate limited"}), 429
        data = _json_body()
        port = str(data.get("port", ""))
        command = str(data.get("command", ""))
        if not safety.ends_something(command) and (refused := gate_api.refusal()):
            return refused

        if not port or not command:
            return jsonify({"error": "port and command are required"}), 400
        if len(command) > _MAX_COMMAND_LEN:
            return jsonify({"error": "command too long"}), 400
        if not _known_port(port):
            return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
        reads_version = data.get("read_version") is True
        if reads_version and command != "protocolinfo":
            return jsonify({"error": "Choose a connected Marauder board."}), 400
        if reads_version:
            with _version_reads_lock:
                _version_reads.pop(port, None)
        if reads_version and _firmware_of(port) != "marauder":
            # Before any other answer: the Firmware card offers an update only to a board the
            # app knows runs Marauder, and this one tells it the board is not known so.
            return jsonify(_not_marauder(port)), 400
        # A stray write to the UART during a flash can brick the board.
        if flash_engine.is_port_busy(port):
            return jsonify({"error": flash_engine.busy_words(
                port, f"Port {port} is busy with a flash operation")}), 409

        conn = device_manager.get_connection(port)
        if not conn or not conn.is_connected:
            return jsonify({"error": f"No active connection on {port}"}), 400
        # A reviewed line names the connection its review saw. It is written on that
        # connection or not at all, as the broadcast route writes a reviewed line.
        bound = None
        if "connection" in data:
            hub = app.config.get("cc_hub")
            number = data["connection"]
            bound = (hub.broadcast.binding(port, number)
                     if hub is not None and type(number) is int else None)
            if bound is None:
                return jsonify({"error": broadcast_api.CHANGED_BOARD,
                                "kind": broadcast_api.CHANGED_KIND,
                                "disposition": WriteDisposition.DEFINITELY_NOT_WRITTEN}), 409

        query = read_on = read_gen = None
        if reads_version:
            from src.protocols.marauder import VersionReply

            query = VersionReply(secrets.token_hex(16))
            command = query.command
            choice = device_manager.stop_selection(port)
            read_gen = choice.generation if choice is not None else None
            read_on = device_manager.bind(port)
            if (read_on is None or read_on.conn is not conn or read_gen is None
                    or bound not in (None, read_on)):
                return jsonify(_unsent_version_read(port)), 409
            conn.on_line(query.receive)
        moved = False

        def not_as_read() -> bool:
            """Whether the board on the port is no longer the one the version read was asked
            of. Asked under the port's write lock, so it reads the registry's lock alone."""
            nonlocal moved
            moved = (device_manager.generation(port) != read_gen
                     or _firmware_of(port) != "marauder")
            return moved

        stale = False
        try:
            # The read goes on the connection it was asked on, to the board read, or nowhere.
            status, body = _send(port, command, _confirmed(data), bound=read_on or bound,
                                 unless=not_as_read if query else None, stopped=stopped)
            if query and status != 200 and body.get(
                    "disposition") == WriteDisposition.DEFINITELY_NOT_WRITTEN and (
                    moved or device_manager.bind(port) != read_on):
                status, body = 409, _unsent_version_read(port)
            if status == 200 and query:
                version = query.wait(2.0)
                # A reply is the board's only while the port kept the connection and the board
                # the app knows as Marauder that the read was sent to.
                stale = (read_on is None or read_on.conn is not conn
                         or device_manager.bind(port) != read_on
                         or _firmware_of(port) != "marauder" or read_gen is None
                         or not device_manager.selection_is_current(port, read_gen))
                if not stale:
                    body["running"] = version
                # Only the board's own reply to this read names a reading an update can be
                # offered from. A silent board, or a line that is not that reply, names none.
                if not stale and version is not None:
                    body["reading"] = secrets.token_hex(16)
                    with _version_reads_lock:
                        _version_reads[port] = (body["reading"], read_on, read_gen)
        finally:
            if query:
                conn.remove_line_callback(query.receive)
        if status == 200:
            _audit_command("serial_command", command, user=session.get("user"), port=port)
        elif body.get("status") == "unknown":
            _audit_command("serial_command", [], user=session.get("user"), port=port,
                           not_known=[command])
        if stale:
            return jsonify(_stale_version_read(port)), 409
        return jsonify(body), status

    def _unlock_words(port: str, how: UnlockNotKnown) -> str:
        return UNLOCK_WORDS[how].format(port=port, most=MOST_WRONG)

    @app.route("/api/device/gate-unlock", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_gate_unlock():
        """Answer a board's Dead Man's Switch prompt. This is the one write a gated port accepts.

        The password goes to the board in a single line and nowhere else: not the log, not the
        audit trail, not the response. The audit record says only that an unlock was attempted on
        the port and whether the board reported success, or that the app cannot tell whether the
        password reached it.

        ``status`` is ``unlocked``, ``refused``, ``no-answer``, ``not-sure`` for a node port's
        printed answer, or ``erase-asked`` when the board took the line for a request to erase
        and now asks for the password to confirm it. A board already asking gets nothing: 409.
        A write that began and then failed, or a whole line whose answer the app failed to read,
        is ``unknown``, 502: the gate may have counted it, and the safety state says so for the
        port, as the device manager keeps it, until the board answers an unlock of it.
        ``reviewed`` is the gate's standing a person was shown, from ``standings`` of the safety
        state. Without one nothing is sent, 400, and nothing once the gate no longer stands so,
        409: the try a password can cost may have become the last.
        An unlock the board does not answer is ``no-answer``, and the safety state says it too
        once its connection ends before the board has answered."""
        if not cmd_limiter.allow(_client_ip()):
            return jsonify({"error": "rate limited"}), 429
        data = _json_body()
        port = str(data.get("port", ""))
        password = data.get("password")
        if not port or not isinstance(password, str) or not password:
            return jsonify({"error": "port and password are required"}), 400
        if len(password) > _MAX_COMMAND_LEN:
            return jsonify({"error": "password too long"}), 400
        if not _known_port(port):
            return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
        if flash_engine.is_port_busy(port):
            return jsonify({"error": flash_engine.busy_words(
                port, f"Port {port} is busy with a flash operation")}), 409
        reviewed = data.get("reviewed")
        if not isinstance(reviewed, str) or not reviewed:
            return jsonify({"error": "This unlock does not say which state of the gate was "
                                     "reviewed. Nothing was sent. Reload the page and review "
                                     "it again."}), 400
        from src.core.deadman_auth import UNLOCKED

        try:
            answer = device_manager.unlock_gate(port, password, reviewed=reviewed)
        except SendRefused as refusal:
            return jsonify({"error": str(refusal)}), 409
        except UnlockMayHaveCounted as broke:
            # Name the failure without its text or traceback, so nothing typed here reaches the log.
            log.error("gate unlock failed on %s (%s)", port, type(broke.__cause__).__name__)
            _audit("gate_unlock", user=session.get("user"), port=port, not_known=True)
            return jsonify({"status": "unknown", "error": _unlock_words(port, broke.how)}), 502
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, ValueError) and not hasattr(exc, "receipt"):
                # A refusal can quote the offending characters. Keep them out of the reply.
                # Transport errors carry a receipt for the write.
                return jsonify({"error": "The password has a character that cannot be sent to "
                                         "the board. Nothing was sent."}), 400
            log.error("gate unlock failed on %s (%s)", port, type(exc).__name__)
            # The device manager says when the line may have reached the gate. Else no byte went.
            return jsonify({"error": GATE_NOT_SENT.format(port=port)}), 500
        unlocked = answer == UNLOCKED
        _audit("gate_unlock", user=session.get("user"), port=port, unlocked=unlocked)
        return jsonify({"status": answer or "no-answer", "unlocked": unlocked,
                        "gate": _gate_body(port)})

    @app.route("/api/device/gate-unlock/dismiss", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_gate_unlock_dismiss():
        """A person puts aside what the safety state says of an unlock that its connection ended
        on before the board answered, having checked the board themselves. Nothing is written
        to a board, no gate is lifted, and what is said of an unlock that may have counted
        stays. The port need not be listed any more: its board may be unplugged."""
        port = _named_port(_json_body().get("port"))
        if not port:
            return jsonify({"error": "port is required"}), 400
        dismissed = device_manager.dismiss_unlock(port)
        if dismissed:
            socketio.emit("safety_changed")
        return jsonify({"port": port, "dismissed": dismissed})

    @app.route("/api/safety-state")
    @requires_auth
    def api_safety_state():
        """What the SAFE lamp and the unlock panel show. ``armed`` is true while an enabled rule
        can send a dangerous command on its own, a connected board says it is armed, the app
        saw an attack start on a connected board and not stop, or the app is not ``sure``.
        ``armed_boards`` lists the connected boards that say they are armed or wait for their
        arm code, ``still_running`` those attacks, which a disarm does not end, and
        ``not_known`` each board the app cannot be sure of, with why in words. ``gates`` lists
        the boards waiting at a Dead Man's Switch prompt, with what each printed, and
        ``unlocks_not_known`` each port whose last unlock may have reached its gate and counted,
        or was not answered before its connection ended, with what a person is told, whether
        or not the port is connected or gated now. ``can_dismiss`` marks the one a person can
        put aside. ``standings`` names how each of ``gates`` stands, for an unlock to say what
        it was reviewed on."""
        return jsonify(safety_state())

    def safety_state():
        armed_rules = _armed_rules()
        # Read before the gates: a gate that moves between the two then ends the review.
        standings = {d.port: device_manager.gate_standing(d.port)
                     for d in device_manager.list_devices()}
        gates = [gate for gate in (_gate_body(d.port) for d in device_manager.list_devices())
                 if gate is not None]
        boards = _lamp_boards()
        sure = not boards["not_known"]
        armed = (bool(armed_rules) or any(b["state"] == "armed" for b in boards["armed_boards"])
                 or bool(boards["still_running"]) or not sure)
        return {"armed": armed, "sure": sure, "armed_rules": armed_rules, "gates": gates,
                        "standings": {gate["port"]: standings.get(gate["port"], "")
                                      for gate in gates},
                        "unlocks_not_known": [
                            {"port": port, "words": _unlock_words(port, how),
                             **({"can_dismiss": True}
                                if how is UnlockNotKnown.NO_ANSWER else {})}
                            for port, how in device_manager.unlocks_not_known().items()],
                        **boards}

    app.extensions["cc_safety_state"] = safety_state
    app.extensions["cc_macro_recording"] = lambda: macro_recorder.is_recording
    app.extensions["cc_stoppable_jobs"] = lambda: flash_engine.stoppable_jobs()

    field_wiring.admitted_on_arrival(app, "api_broadcast", "stopped", lambda: field_ctx.admit())

    @app.route("/api/broadcast", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_broadcast(*, stopped=field_wiring.not_admitted):
        """OPERATE Broadcast fan-out: send ONE command to MANY connected ports at once, through the
        same gate and send as a single command. The danger is the worst the command has on any
        selected board, and a dangerous command needs consent:true (or confirm:true) unless the
        Safety settings turn asking off. One board at its Dead Man's Switch prompt stops the whole
        batch. A busy, disconnected or text-less board is skipped on its own and reported.

        ``connections`` may give, for every port, the number of the connection a review saw
        (``BroadcastEngine.connection``). A board on another connection is then skipped, and
        each line is written on its board's reviewed connection or not at all. ``checked`` may
        name boards the person checked that a review left out of *ports*: they get nothing, and
        one of them at its gate stops the whole batch as a board of *ports* would."""
        if not cmd_limiter.allow(_client_ip()):
            return jsonify({"error": "rate limited"}), 429
        data = _json_body()
        command = str(data.get("command", ""))
        ports = data.get("ports")
        if not safety.ends_something(command) and (refused := gate_api.refusal()):
            return refused

        if not command:
            return jsonify({"error": "command is required"}), 400
        if len(command) > _MAX_COMMAND_LEN:
            return jsonify({"error": "command too long"}), 400
        if not isinstance(ports, list) or not ports:
            return jsonify({"error": "ports must be a non-empty list"}), 400
        ports = [str(p) for p in ports]
        if len(ports) > 64:
            return jsonify({"error": "too many ports"}), 400
        connections = data.get("connections")
        if connections is not None and not (
                isinstance(connections, dict) and all(
                    type(connections.get(p)) is int for p in ports)):
            return jsonify({"error": "connections must number the connection of every port"}), 400
        also = broadcast_api.also_checked(data, ports)
        if also is None:
            return jsonify({"error": broadcast_api.CHECKED}), 400

        gated = [p for p in (*ports, *also) if device_manager.gate(p) is not None]
        if gated:
            gates = [_gate_body(port) for port in gated]
            return jsonify({
                "error": gates_refusal(list(zip(gated, gates)), "any device"),
                "gated": True, "ports": gated, "gates": gates,
            }), 409
        danger = safety.worst_of(*(_danger_of(command, p) for p in ports))
        offensive = bool(danger)
        if _needs_confirm(danger) and not _confirmed(data):
            return jsonify(_confirm_body(
                danger, command,
                "This command transmits. Confirm authorized use to broadcast it.")), 403
        if safety.ends_something(command):
            device_manager.stop_order.ask(ports)

        results = []
        sent = unknown = 0
        first = broadcast_api.FirstWrite((*ports, *also), _gate_body, "any device")
        known = _known_ports(ports)
        for port in ports:
            if port not in known:
                results.append({"port": port, "error": "unknown/unregistered port"})
                continue
            if flash_engine.is_port_busy(port):
                results.append({"port": port, "error": flash_engine.busy_words(
                    port, "busy with a flash operation")})
                continue
            conn = device_manager.get_connection(port)
            if not conn or not conn.is_connected:
                results.append({"port": port, "error": "no active connection"})
                continue
            bound = None
            if connections is not None:
                hub = app.config.get("cc_hub")
                bound = hub.broadcast.binding(port, connections[port]) if hub else None
                if bound is None:
                    results.append({"port": port, "status": "skipped",
                                    "kind": broadcast_api.CHANGED_KIND,
                                    "error": broadcast_api.CHANGED_BOARD})
                    continue
            # The batch was gated above on its worst danger, so each board's send is confirmed.
            status, body = _send(port, command, True, origin=Origin.BROADCAST, bound=bound,
                                 before_write=first, stopped=stopped)
            if first.refusal and not unknown:
                return jsonify(first.refusal), 409
            if status == 200:
                _audit_command("serial_broadcast", command, user=session.get("user"),
                               port=port, offensive=offensive)
                said = {"port": port, "status": "sent"}
                if "note" in body:
                    said["note"] = body["note"]
                results.append(said)
                sent += 1
            elif body.get("status") == "unknown":
                _audit_command("serial_broadcast", [], user=session.get("user"), port=port,
                               offensive=offensive, not_known=[command])
                results.append({"port": port, "status": "unknown", "error": body["error"]})
                unknown += 1
            else:
                results.append({"port": port, "error": body["error"]})

        receipt = {
            "command": command, "offensive": offensive, "sent": sent, "unknown": unknown,
            "failed": len(ports) - sent - unknown, "results": results,
        }
        if first.refusal:
            # An earlier write is uncertain, so the blanket refusal would overstate what we know.
            for key in ("gated", "ports", "gates"):
                receipt[key] = first.refusal[key]
        return jsonify(receipt)

    def _json_body() -> dict:
        # Treat non-object JSON as missing fields so callers can use the usual validation.
        data = request.get_json(force=True, silent=True)
        return data if isinstance(data, dict) else {}

    def _node_id_arg(data: dict) -> int:
        """Parse + range-check a node id (0–65535) from a request body, or raise ValueError."""
        raw = data.get("node_id")
        if isinstance(raw, bool) or not isinstance(raw, (int, str)):
            raise ValueError("node_id is required")
        try:
            nid = int(raw)
        except (TypeError, ValueError):
            raise ValueError("node_id must be an integer")
        if not (0 <= nid <= 65535):
            raise ValueError("node_id out of range (0–65535)")
        return nid

    def node_change(fields=lambda data: {}):
        """*fields* gives the view's keyword arguments from the body, or raises ValueError with
        the words of the refusal. It runs before the gate, so a mistake in a field is no attempt
        at it, and must judge nothing that takes the vault or a board to know."""
        def decorate(view):
            @gate_api.refusals
            @functools.wraps(view)
            def checked():
                local_request("Wireless node settings and links are changed")
                if not cmd_limiter.allow(_client_ip()):
                    return jsonify({"error": "rate limited"}), 429
                data = _json_body()
                try:
                    nid = _node_id_arg(data)
                    current = data.pop("current", None)
                    if current is not None and not isinstance(current, str):
                        raise ValueError("current must be text")
                    taken = fields(data)
                except ValueError as exc:
                    return jsonify({"error": str(exc)}), 400
                gate_api.proved({"current": current})
                return view(nid, **taken)

            return checked

        return decorate

    def _node_action(fn, expose: str | None = None):
        """Run a controller change. Only a boolean selected by *expose* can leave the controller
        result because provisioning data and NodeLink can hold keys. Show known key-free errors
        as in api_command and use a generic message otherwise. VaultLockedError prevents changes
        even if the UI allows them.
        """
        try:
            result = fn()
        except node_provision.VaultLockedError:
            return jsonify({"error": "vault is locked"}), 403
        except (AlreadyAttachedError, SendRefused) as exc:
            return jsonify({"error": str(exc)}), 409
        except (ValueError, node_provision.NodeProvisionError) as exc:
            # These errors contain only the node ID, role or port. Never expose key bytes.
            return jsonify({"error": str(exc)}), 400
        except Exception:
            log.exception("node action failed")
            return jsonify({"error": "internal error"}), 500
        payload = {"status": "ok", **nodes.readiness()}
        if expose is not None:
            payload[expose] = bool(result)  # Keep controller objects out of responses.
        return jsonify(payload)

    def _provision_fields(data: dict) -> dict:
        label = str(data.get("label", ""))
        if len(label) > _MAX_LABEL_LEN:
            raise ValueError("label too long")
        return {"role": str(data.get("role", "host")), "label": label}

    @app.route("/api/nodes/provision", methods=["POST"])
    @requires_auth
    @requires_csrf
    @node_change(_provision_fields)
    def api_nodes_provision(nid, role, label):
        _audit("node_provision", user=session.get("user"), node_id=nid, role=role)
        return _node_action(lambda: nodes.provision(nid, role=role, label=label))

    def _pair_fields(data: dict) -> dict:
        label = data.get("label", "")
        rotate = data.get("rotate", False)
        if not isinstance(label, str) or len(label) > _MAX_LABEL_LEN:
            raise ValueError("invalid label")
        if not isinstance(rotate, bool):
            raise ValueError("rotate must be a boolean")
        return {"label": label, "rotate": rotate}

    @app.route("/api/nodes/pair", methods=["POST"])
    @requires_auth
    @requires_csrf
    @node_change(_pair_fields)
    def api_nodes_pair(nid, label, rotate):
        if rotate:
            _audit("node_rotate", user=session.get("user"), node_id=nid, pairing=True)
        else:
            _audit("node_provision", user=session.get("user"), node_id=nid, role="host",
                   pairing=True)
        return _node_action(lambda: nodes.pair(nid, label=label, rotate=rotate))

    @app.route("/api/nodes/status", methods=["POST"])
    @requires_auth
    @requires_csrf
    @node_change()
    def api_nodes_request_status(nid):
        def record_status(port, failure):
            # The challenge belongs only on the sealed link.
            if failure is None:
                _audit_command("serial_command", "status?", user=session.get("user"),
                               port=port, node_id=nid)
            elif failed_write(failure) is FailedWrite.MAY_HAVE_GONE:
                _audit_command("serial_command", [], user=session.get("user"),
                               port=port, node_id=nid, not_known=["status?"])

        return _node_action(lambda: nodes.request_status(
            nid, busy=flash_engine.is_port_busy, on_write=record_status))

    @app.route("/api/nodes/rotate", methods=["POST"])
    @requires_auth
    @requires_csrf
    @node_change()
    def api_nodes_rotate(nid):
        _audit("node_rotate", user=session.get("user"), node_id=nid)
        return _node_action(lambda: nodes.rotate(nid))

    @app.route("/api/nodes/deprovision", methods=["POST"])
    @requires_auth
    @requires_csrf
    @node_change()
    def api_nodes_deprovision(nid):
        _audit("node_deprovision", user=session.get("user"), node_id=nid)
        return _node_action(lambda: nodes.deprovision(nid), expose="removed")

    def _attach_fields(data: dict) -> dict:
        port = str(data.get("gateway_port", ""))
        if not port:
            raise ValueError("gateway_port is required")
        return {"port": port}

    @app.route("/api/nodes/attach", methods=["POST"])
    @requires_auth
    @requires_csrf
    @node_change(_attach_fields)
    def api_nodes_attach(nid, port):
        _audit("node_attach", user=session.get("user"), node_id=nid, port=port)
        return _node_action(lambda: nodes.attach_via_port(nid, port))

    @app.route("/api/nodes/detach", methods=["POST"])
    @requires_auth
    @requires_csrf
    @node_change()
    def api_nodes_detach(nid):
        _audit("node_detach", user=session.get("user"), node_id=nid)
        return _node_action(lambda: nodes.detach(nid), expose="detached")

    @app.route("/api/devices")
    @requires_auth
    def api_devices():
        if request.args.get("ports") == "live":
            ports = _live_serial_ports()
            if ports is None:
                return jsonify({"error": "Could not list serial ports."}), 503
            return jsonify([{"port": port} for port in sorted(ports)])
        # The registry can miss boards that were plugged in before startup.
        rows = []
        for d in _devices_for_display():
            state = device_manager.port_state(d.port)
            # unknown, gated or identified for an open port. None when it is not connected.
            # A page names the board it showed with ``board`` when it starts work on it; a port
            # can also be named from a scan before registration.
            rows.append({
                **d.to_dict(),
                "board": _board_name(d),
                "port_state": state.value if state else None,
                "arrival_note": device_manager.arrival_note(d.port),
                "readiness": _device_readiness(d),
            })
        return jsonify(rows)

    @app.route("/api/targets")
    @requires_auth
    def api_targets():
        from src.core.field.security import parse_security

        rows = [t.to_dict() for t in target_pool.all()]
        for row in rows:
            if row["target_type"] == "ap":
                row["is_open"] = parse_security(row["encryption"]).is_open
        state = target_pool.state()
        response = jsonify(rows)
        response.headers["X-Targets-Dropped"] = str(state["dropped"])
        response.headers["X-Targets-Removed-Since-Cleared"] = str(int(state["removed_since_cleared"]))
        return response

    @app.route("/api/targets/state")
    @requires_auth
    def api_targets_state():
        """Target count and limit, whether the list is full, how many entries it dropped and the
        notice to show after a drop.
        """
        from src.core.cross_comm import targets_went

        state = target_pool.state()
        if (said := targets_went(state)) is not None:
            state["message"] = said
        return jsonify(state)

    @app.route("/api/targets/<path:key>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    def api_target_remove(key: str):
        """Remove one target from the list by its key, spelt as the list does or not."""
        removed = target_pool.remove(key)
        if removed is None:
            return jsonify({"error": f"There is no target {key}."}), 404
        _audit("target_removed", user=session.get("user"), key=removed.key)
        return jsonify({"removed": removed.key})

    @app.route("/api/ble-observations")
    @requires_auth
    def api_ble_observations():
        from src.core.target_ingest import reports_went

        hub = app.config.get("cc_hub")
        if hub is None:
            return jsonify({"available": False, "observations": []})
        state = hub.ingestor.ble_observations_state()
        if (said := reports_went(state)) is not None:
            state["message"] = said
        return jsonify({"available": True, **state})

    @app.route("/api/ble-observations/<observation_id>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    def api_ble_observation_remove(observation_id: str):
        hub = app.config.get("cc_hub")
        if hub is None or not hub.ingestor.remove_ble_observation(observation_id):
            return jsonify({"error": f"There is no BLE report {observation_id}."}), 404
        _audit("ble_report_removed", user=session.get("user"), observation_id=observation_id)
        return jsonify({"removed": observation_id})

    @app.route("/api/ble-observations/clear", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_ble_observations_clear():
        """Empty the BLE report list. The page asks the person first."""
        hub = app.config.get("cc_hub")
        n = hub.ingestor.clear_ble_observations() if hub is not None else 0
        _audit("ble_reports_cleared", user=session.get("user"), count=n)
        return jsonify({"status": "cleared", "count": n})

    @app.route("/api/targets/clear", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_targets_clear():
        # Clearing affects only scan results. The page asks for confirmation before sending.
        n = target_pool.clear()
        _audit("targets_clear", user=session.get("user"), count=n)
        return jsonify({"status": "cleared", "count": n})

    @app.route("/api/targets/export")
    @requires_auth
    def api_targets_export():
        from src.core.target_export import targets_to_csv

        csv_text = targets_to_csv(target_pool.all())
        return Response(
            csv_text,
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=cc-targets.csv"},
        )

    # Editing a saved macro never sends anything to a device.
    macro_catalog = MacroCatalog(macro_recorder)
    macro_api.register(
        app, catalog=macro_catalog, recorder=macro_recorder, requires_auth=requires_auth,
        requires_csrf=requires_csrf, requires_csrf_header=requires_csrf_header,
        json_body=_json_body, audit=_audit)

    @app.route("/api/macros/record/start", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_macros_record_start():
        """Begin turning the commands a person sends to one connected port into macro steps.
        Recording sends nothing itself: :func:`_send` hands it each command after the write."""
        port = str(_json_body().get("port", ""))
        conn = device_manager.get_connection(port) if port and _known_port(port) else None
        if conn is None or not conn.is_connected:
            return jsonify({"error": "invalid", "field": "port",
                            "message": "Choose a connected device to record from."}), 400
        try:
            macro_recorder.start_recording(port, protocol=_firmware_of(port))
        except RuntimeError:
            return jsonify({"error": "recording", "recording": macro_recorder.recording_status(),
                            "message": "A recording is already running. Stop it first."}), 409
        _audit("macro_record_start", user=session.get("user"), port=port)
        status = macro_recorder.recording_status()
        socketio.emit("macro_recording", status)  # Keep other tabs in sync.
        return jsonify({"recording": status})

    @app.route("/api/macros/record/stop", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_macros_record_stop():
        """Stop recording and hand back what was recorded as a macro that is not saved yet."""
        try:
            recorded = macro_recorder.stop_recording(name="")
        except RuntimeError:
            return jsonify({"error": "not_recording", "message": "No recording is running."}), 409
        socketio.emit("macro_recording", None)
        return jsonify({
            "macro": {"name": "", "description": "", "device_protocol": recorded.device_protocol,
                      "steps": [{"command": step.command, "delay_ms": step.delay_ms,
                                 "expected_response": ""} for step in recorded.steps]},
            "dropped": macro_recorder.recording_dropped,
        })

    # A STOP ALL that comes while a run is sent, checked and prepared keeps it from starting, and
    # once it plays only its own stop is read before a step. ``admit`` is looked up then and not
    # here: an app that plays no macro is made with a recorder that has none.
    field_wiring.admitted_on_arrival(app, "api_macros_run", "playback",
                                     lambda: macro_recorder.admit())
    field_wiring.admitted_on_arrival(app, "api_macros_run", "stopped", lambda: field_ctx.admit())

    @app.route("/api/macros/run", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_macros_run(*, playback, stopped=field_wiring.not_admitted):
        # Resolve all placeholders before classifying steps for the connected firmware.
        # The filled values can change the danger level. Playback uses the same send checks
        # as individual commands, including consent when required by the Safety settings.
        from src.core.macro_recorder import (
            REMOVED_STEP_MESSAGE,
            STOPPED_BEFORE_START,
            Macro,
            ReplyReader,
            has_removed_step,
            macro_danger,
            missing_variables,
            resolve_macro,
        )

        if not cmd_limiter.allow(_client_ip()):
            return jsonify({"error": "rate limited"}), 429
        data = _json_body()
        entry_id = data.get("id")
        name = str(data.get("name", ""))
        port = str(data.get("port", ""))
        variables = data.get("variables", {})
        speed = data.get("speed", 1.0)
        if type(speed) not in (int, float) or speed not in (0.25, 0.5, 1, 2, 4, 10):
            return jsonify({"error": "Choose a supported playback speed."}), 400
        if not isinstance(variables, dict) or not all(
                type(value) in (str, int, float) for value in variables.values()):
            return jsonify({"error": "variables must give each placeholder name its text"}), 400
        variables = {str(key): str(value) for key, value in variables.items()}
        if any(len(value) > _MAX_COMMAND_LEN for value in variables.values()):
            return jsonify({"error": "a placeholder value is too long"}), 400
        if not (name or entry_id) or not port:
            return jsonify({"error": "name and port are required"}), 400
        if not _known_port(port):
            return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
        if flash_engine.is_port_busy(port):
            return jsonify({"error": flash_engine.busy_words(
                port, f"Port {port} is busy with a flash operation")}), 409
        # The run is tied to the connection that is checked and judged here.
        bound = device_manager.bind(port)
        if bound is None:
            return jsonify({"error": f"No active connection on {port}"}), 400
        if entry_id:
            # Two macros can share a name. An id names one file.
            try:
                macro = Macro.from_dict(macro_catalog.get(entry_id)[1])
            except MacroNotFound:
                return jsonify({"error": "That macro no longer exists."}), 404
            except MacroLocked:
                return jsonify({"error": macro_api.LOCKED}), 423
            except MacroInvalid:
                return jsonify({"error": "Could not load that macro"}), 400
            name = macro.name
        else:
            match = next(
                (m for m in macro_recorder.list_saved_macros()
                 if m.get("name") == name and m.get("path")),
                None,
            )
            if not match:
                return jsonify({"error": f"Unknown macro: {name}"}), 404
            try:
                macro = macro_recorder.load_macro(match["path"])
            except Exception:
                log.exception("macro load failed")
                return jsonify({"error": "Could not load that macro"}), 400
        if device_manager.gate(port) is not None:
            status, body = _gated(port)
            return jsonify(body), status
        missing = missing_variables(macro, variables)
        if missing:
            return jsonify({
                "error": f"This macro needs a value for {', '.join(missing)} before it can run.",
                "missing": missing,
            }), 400
        resolved = resolve_macro(macro, variables)
        if has_removed_step(resolved):
            return jsonify({"error": REMOVED_STEP_MESSAGE}), 409
        firmware = _firmware_of(port)
        relayed = _relayed_of(port)
        danger = macro_danger(resolved, firmware, relayed)
        device = device_manager.get_device(port)
        if device is not None and firmware != device.firmware:
            danger = safety.worst_of(danger, macro_danger(resolved, device.firmware, relayed))
        offensive = bool(danger)
        if _needs_confirm(danger) and not _confirmed(data):
            return jsonify(_confirm_body(
                danger, " ; ".join(step.command for step in resolved.steps),
                "This macro transmits. Check “authorized use” to run it.")), 403

        def _progress(idx: int, total: int, msg: str) -> None:
            socketio.emit(
                "macro_progress", {"macro": name, "step": idx, "total": total, "message": msg}
            )

        request_thread = threading.get_ident()
        # Report steps sent while the board's command line was closed once, after playback.
        line_low: list[str] = []
        refused: list[str] = []
        begun = False

        def _complete(ok: bool, msg: str) -> None:
            # Playback reports from its own thread. A synchronous refusal is already in
            # the HTTP response, so don't emit a completion event for it.
            if threading.get_ident() != request_thread:
                said = f"{msg.rstrip('.')}. {line_low[0]}" if line_low else msg
                socketio.emit("macro_done", {"macro": name, "success": bool(ok), "message": said})
            else:
                refused.append(msg)

        # Listen only on the run's connection and only during playback. Without a line
        # stream, playback must report that the reply check couldn't run.
        listen = getattr(bound.conn, "on_line", None)
        replies = (ReplyReader() if listen is not None and any(
            step.expected_response.strip() for step in resolved.steps) else None)

        def _send_step(text: str) -> None:
            # The user authorized this connection. Stop if another board takes the same
            # port between steps. A step that waited for the port while STOP ALL was written
            # to it is not sent after it. A stop for this board alone keeps a run asked for
            # earlier from starting, and leaves one that plays to its own stop.
            nonlocal begun
            if replies is not None:
                replies.clear()

            def refuse_write() -> bool:
                return playback.stop_asked or (
                    not begun and not playback.sending_stops and stopped.on(port))

            heard = device_manager.send_text(port, text, origin=Origin.STEP, bound=bound,
                                             unless=refuse_write)
            begun = True
            if not heard:
                line_low[:] = [FLIPPER_LINE_LOW.format(port=port)]

        if stopped.on(port):
            return jsonify({"error": safety.STOPPED_BOARD.format(port, "macro")}), 409
        with _start_lock:
            if _closing.is_set():
                return _closing_answer()
            if replies is not None:
                listen(replies.feed)
            release_work = work.reserve(kind="macro")

            def _leave() -> None:
                if replies is not None:
                    bound.conn.remove_line_callback(replies.feed)
                release_work()

            try:
                started = macro_recorder.play(
                    macro,
                    send_command=_send_step,
                    variables=variables,
                    speed_multiplier=speed,
                    armed=True,  # the gate above is the confirmation the engine asks for
                    progress_callback=_progress,
                    complete_callback=_complete,
                    read_response=replies.read if replies is not None else None,
                    on_exit=_leave,
                    playback=playback,
                    port=port,
                    hold=lambda on_stop: device_manager.hold(port, bound, on_stop=on_stop),
                    firmware=firmware,
                )
            except Exception:
                log.exception("macro playback failed to start on %s", port)
                return jsonify({"error": "internal error starting playback"}), 500
        if not started and STOPPED_BEFORE_START in refused:
            return jsonify({"error": STOPPED_BEFORE_START}), 409
        if not started:
            return jsonify({"error": "Another macro is still playing. Stop it or wait for it to "
                                     "finish."}), 409
        _audit("macro_run", user=session.get("user"), macro=name, port=port, offensive=offensive)
        return jsonify({"status": "started", "macro": name, "offensive": offensive}), 202

    @app.route("/api/macros/stop", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_macros_stop():
        macro_recorder.stop_playback()
        return jsonify({"status": "stopping"})

    # Rules run without a person confirming each send. Dangerous rules need confirmation
    # both when added and when enabled. They start disabled. Only a confirmed rule can
    # send a dangerous command, and the router checks again after filling in target values.
    def _rule_danger(rule: Any) -> str:
        port = rule.device_port
        return _danger_of(rule.command_template, port)

    def _rule_to_dict(r: Any) -> dict:
        tt = r.target_type.value if getattr(r, "target_type", None) is not None else ""
        return {
            "name": r.name, "target_type": tt, "ssid_pattern": r.ssid_pattern,
            "min_rssi": r.min_rssi, "device_port": r.device_port,
            "command_template": r.command_template, "enabled": r.enabled,
            "offensive": bool(_rule_danger(r)),
        }

    def _armed_rules() -> list[str]:
        """Enabled rules that can send a dangerous command on their own right now."""
        if auto_router is None:
            return []
        armed = []
        for rule in auto_router.list_rules():
            danger = _rule_danger(rule)
            if rule.enabled and danger and (rule.confirmed or not _needs_confirm(danger)):
                armed.append(rule.name)
        return armed

    def _serial_room(port: str) -> str:
        return "serial:" + port

    def _rule_notice(port: str, words: str) -> None:
        socketio.emit("serial_output", {"port": port, "line": f"[{words}]", "app": True},
                      to=_serial_room(port))

    def _on_route_refused(_topic: str, payload: dict) -> None:
        _rule_notice(payload["port"], f"rule {payload['rule']!r} did not fire: {payload['reason']}")

    callbacks.register(lambda cb: event_bus.subscribe("route.refused", cb),
                       lambda cb: event_bus.unsubscribe("route.refused", cb), _on_route_refused)

    def _on_route_outcome(_topic: str, payload: dict) -> None:
        _rule_notice(payload["port"], payload["words"])

    for topic in ("route.fired", "route.uncertain"):
        callbacks.register(lambda cb, topic=topic: event_bus.subscribe(topic, cb),
                           lambda cb, topic=topic: event_bus.unsubscribe(topic, cb),
                           _on_route_outcome)

    @app.route("/api/rules")
    @requires_auth
    def api_rules():
        if auto_router is None:
            return jsonify([])
        return jsonify([_rule_to_dict(r) for r in auto_router.list_rules()])

    @app.route("/api/rules", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_rules_add():
        if auto_router is None:
            return jsonify({"error": "auto-routing not available"}), 503
        from src.core.cross_comm import RoutingRule
        from src.models.target import TargetType

        data = _json_body()
        name = str(data.get("name", "")).strip()
        command = str(data.get("command_template", "")).strip()
        port = str(data.get("device_port", "")).strip()
        if not name or not command or not port:
            return jsonify({"error": "name, command_template and device_port are required"}), 400
        danger = _danger_of(command, port)
        offensive = bool(danger)
        if _needs_confirm(danger) and not _confirmed(data):
            return jsonify(_confirm_body(
                danger, command,
                "This rule fires a dangerous command on its own. Confirm authorized use to add "
                "it. It stays disabled until you arm it. It fires at every matching target a "
                "connected board reports, and a device nearby can make a board report a target "
                "that is not there, with an address or a name it chose.")), 403
        tt_raw = str(data.get("target_type", "") or "")
        try:
            target_type = TargetType(tt_raw) if tt_raw else None
        except ValueError:
            return jsonify({"error": f"bad target_type: {tt_raw}"}), 400
        try:
            min_rssi = int(data.get("min_rssi", -100))
            cooldown = float(data.get("cooldown", 30.0))
        except (TypeError, ValueError):
            return jsonify({"error": "min_rssi/cooldown must be numbers"}), 400
        rule = RoutingRule(
            name=name, target_type=target_type, ssid_pattern=str(data.get("ssid_pattern", "")),
            min_rssi=min_rssi, device_port=port, command_template=command,
            enabled=(not offensive),
            cooldown=cooldown,
        )
        auto_router.add_rule(rule)
        _audit("rule_add", user=session.get("user"), name=name, offensive=offensive,
               enabled=rule.enabled)
        socketio.emit("safety_changed")
        return jsonify({"status": "added", "name": name, "offensive": offensive,
                        "enabled": rule.enabled}), 201

    @app.route("/api/rules/remove", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_rules_remove():
        if auto_router is None:
            return jsonify({"error": "auto-routing not available"}), 503
        name = str(_json_body().get("name", ""))
        ok = auto_router.remove_rule(name)
        _audit("rule_remove", user=session.get("user"), name=name, removed=ok)
        socketio.emit("safety_changed")
        return jsonify({"status": "removed" if ok else "not_found", "name": name})

    @app.route("/api/rules/toggle", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_rules_toggle():
        if auto_router is None:
            return jsonify({"error": "auto-routing not available"}), 503
        data = _json_body()
        name = str(data.get("name", ""))
        enabled = data.get("enabled") is True
        if enabled and (refused := gate_api.refusal()):
            return refused
        rule = next((r for r in auto_router.list_rules() if r.name == name), None)
        if rule is None:
            return jsonify({"error": f"Unknown rule: {name}"}), 404
        # Enabling a dangerous rule authorizes unattended sends.
        danger = _rule_danger(rule) if enabled else ""
        if _needs_confirm(danger) and not _confirmed(data):
            return jsonify(_confirm_body(
                danger, rule.command_template,
                "Arming a rule that fires a dangerous command needs authorized-use consent. "
                "It fires at every matching target a connected board reports, and a device nearby "
                "can make a board report a target that is not there, with an address or a name it "
                "chose.")), 403
        auto_router.remove_rule(name)
        rule.enabled = enabled
        rule.confirmed = bool(danger)
        auto_router.add_rule(rule)
        _audit("rule_toggle", user=session.get("user"), name=name, enabled=enabled)
        socketio.emit("safety_changed")
        return jsonify({"status": "ok", "name": name, "enabled": enabled})

    @app.route("/api/tails")
    @requires_auth
    def api_tails():
        """List BLE devices and clients meeting this viewer's minimum persistence, strongest first."""
        minimum = 0.5
        if "min_persistence" in request.args:
            minimum = request.args.get("min_persistence", type=float)
            if (len(request.args.getlist("min_persistence")) != 1
                    or minimum is None or not 0 <= minimum <= 1):
                return jsonify({"error": "Supply one min_persistence value from 0 to 1"}), 400
        try:
            hits = tail_tracker.tails(time.time(), min_persistence=minimum)
        except Exception:
            log.exception("tail read failed")
            hits = []
        return jsonify([
            {"device": h.device, "label": h.label, "persistence": round(h.persistence, 2),
             "windows": h.windows}
            for h in hits
        ])

    @app.route("/api/os/images")
    @requires_auth
    def api_os_images():
        """The flashable PC/USB OS catalog for the Software-OS tab (read-only metadata)."""
        from src.core import os_catalog

        try:
            return jsonify(os_catalog.list_images())
        except Exception:
            log.exception("os catalog read failed")
            return jsonify([])

    @app.route("/api/os/drives")
    @requires_auth
    @gate_api.refusals
    def api_os_drives():
        """Detected external drives for the Software OS picker, with fixed media marked."""
        local_request("External drives are listed")
        from src.core.backends import sd_backend

        try:
            drives = sd_backend.detect_sd_cards(lambda _l: None)
        except Exception:
            log.exception("removable drive scan failed")
            drives = []
        return jsonify([
            {"device": d.get("device", ""),
             "name": (f"{d.get('name', '')} (fixed external disk)" if d.get("fixed") is True
                      else f"{d.get('name', '')} (removability not known)"
                      if d.get("fixed") is None else d.get("name", "")),
             "size": d.get("size", 0), "bus": d.get("bus", "")}
            for d in drives
        ])

    from src.ui.web import os_api
    os_work = os_api.register(app, socketio, requires_auth=requires_auth,
                              requires_csrf=requires_csrf, body=_json_body,
                              local_only=bool(host_shell_loopback),
                              behind_proxy=bool(trusted_proxy_ips))
    app.extensions["cc_os_work"] = os_work

    @app.route("/api/channels")
    @requires_auth
    def api_channels():
        return jsonify(survey_channels(target_pool.all()))

    @app.route("/api/freshness")
    @requires_auth
    def api_freshness():
        return jsonify(summarize_freshness(target_pool.all()))

    @app.get("/api/health/inventory")
    @requires_auth
    def inventory_health():
        saved = app_settings.saved_serial_port()
        return jsonify(**accessories.inventory(device_manager, flash_engine),
                       startup=None if startup_port is None else _named_port(startup_port),
                       next_start=_named_port(saved), run_only=saved is None)

    @app.route("/api/health")
    @requires_auth
    def api_health():
        devices = _devices_for_display()
        # The shared status can show DONE while another port is still writing.
        # Keep controls disabled until every port is idle.
        active = flash_engine.active_ports()
        return jsonify(
            {
                "status": "ok",
                "device_count": len(devices),
                "connected_count": len([d for d in devices if d.connected]),
                "target_count": target_pool.count,
                "flash_status": "flashing" if active else flash_engine.status.value,
                "busy_ports": active,
                "held_ports": flash_engine.held_ports(),
            }
        )

    def _socket_authed() -> bool:
        # Check every event so a stale socket can't act while revocation is in progress.
        return bool(session.get("authenticated")) and _session_live()

    from src.ui.web.workspace.kit import status as workspace_status

    workspace_status.register_push(app, socketio, _socket_authed, _closing, callbacks)

    @socketio.on("connect", Handshake())
    def on_ws_connect(auth=None):
        """Reject any socket that is not from an authenticated session (current generation) with a valid
        CSRF/connection token. Returning False refuses the connection. A socket made at this
        computer joins :data:`crack_file_api.HERE`."""
        accepted = False
        try:
            if not _socket_authed():
                log.warning("Rejected unauthenticated WebSocket %s",
                            request_log.where(bool(trusted_proxy_ips)))
                _audit_counted("ws_reject_unauth")
                return False
            # A malformed handshake must still reach the CSRF refusal and audit path.
            if not isinstance(auth, dict):
                auth = {}
            if not csrf_valid(session.get("csrf"), auth.get("csrf")):
                log.warning("Rejected WebSocket with bad CSRF %s",
                            request_log.where(bool(trusted_proxy_ips)))
                _audit_counted("ws_reject_csrf")
                return False
            # Check again under the revocation lock. A password change during the handshake
            # could otherwise let a stale socket register after the sweep.
            with _sids_lock:
                if not _session_live():
                    log.warning("Rejected WebSocket whose generation rotated mid-connect (%s)",
                                request_log.where(bool(trusted_proxy_ips)))
                    _audit_counted("ws_reject_stale_gen")
                    return False
                # No disconnect callback comes for a page that left as its handshake ended.
                for left in [sid for sid in _connected_sids if socketio.gone(sid)]:
                    del _connected_sids[left]
                _connected_sids[request.sid] = session["cred_gen"], _sign_in_name()
            socketio.take(request.sid)
            if gate_api.made_here(bool(trusted_proxy_ips)):
                join_room(crack_file_api.HERE)
            else:
                join_room(tool_lines.ELSEWHERE)
            # Disconnect can finish between the lookup and insertion of either room.
            # Refusal makes Socket.IO remove any membership added after cleanup.
            if socketio.gone(request.sid):
                return False
            # A password change or a sign-out since the check above took this socket off the list.
            with _sids_lock:
                if request.sid not in _connected_sids:
                    return False
            log.info("WebSocket client authenticated %s", request_log.where(bool(trusted_proxy_ips)))
            log.debug("WebSocket client authenticated as %s", session.get("user"))
            accepted = True
            return True
        except Exception:
            # Flask-SocketIO retries an uncaught TypeError without the connection token.
            if socketio.gone(request.sid):
                log.debug("Socket closed during sign-in", exc_info=True)
            else:
                log.exception("WebSocket sign-in failed")
            return False
        finally:
            # A refused connection has no disconnect callback.
            if not accepted:
                with _sids_lock:
                    _connected_sids.pop(request.sid, None)

    # Keep one callback per port and remember the connection it belongs to. Concurrent
    # subscribers can otherwise install two callbacks and lose the handle to one of them,
    # duplicating every serial line. Reconnects need the original connection to detach it.
    _serial_subs: dict = {}
    _serial_subs_lock = threading.Lock()
    # A port's lines go only to the sockets in its room: those whose last subscription to it
    # was taken. The newest ``ask`` each socket gave for each port, kept so a subscription and
    # a let-go, which Socket.IO can handle out of order, act in the order the page asked.
    _serial_asks: dict[str, dict[str, int]] = {}

    def _serial_ask_is_newest(port: str, data: dict) -> bool:
        """Whether this socket's request for *port* is newer than every other it made for
        that port. A request with no ``ask`` always is. A socket's first 64 port names are
        kept. Called under ``_serial_subs_lock``."""
        ask = data.get("ask")
        if type(ask) is not int:
            return True
        if socketio.gone(request.sid):
            return False
        seen = _serial_asks.setdefault(request.sid, {})
        if port in seen and ask <= seen[port]:
            return False
        if port in seen or len(seen) < 64:
            seen[port] = ask
        return True

    def _serial_refused(port: str, data: dict, line: str, reason: str) -> dict:
        """Answer a subscription that was not taken. The socket follows *port* no more: the
        page says it is not following it, and no line of the board reaches it until a later
        subscription is taken. The app's own words come with ``app`` set, which no board line
        has."""
        with _serial_subs_lock:
            if _serial_ask_is_newest(port, data):
                leave_room(_serial_room(port))
        emit("serial_output", {"port": port, "line": line, "app": True})
        return {"port": port, "following": False, "reason": reason}

    @socketio.on("subscribe_serial", SignedIn(), lapsed={"following": False, "reason": "signed-out"})
    def on_subscribe_serial(data: dict) -> dict:
        """Follow a port's serial lines. A client that asks for an acknowledgement learns
        whether it is following the port; the app's lines in brackets come with ``app`` set,
        and a board can print the same words. ``ask``, a number that grows with each request
        of the socket, orders this subscription and the socket's let-go of the port."""
        if not isinstance(data, dict):
            data = {}
        port = str(data.get("port", ""))
        # Both clients discard lines without a port, including rate-limit notices.
        if not cmd_limiter.allow(_client_ip()):
            return _serial_refused(port, data, "[Rate limited]", "limited")
        if not _known_port(port):
            return _serial_refused(port, data, f"[Unknown port {port}]", "unknown")
        # A reconnect between lookup and registration could strand the callback on
        # the old connection. Take the subscription lock before the device manager
        # lock here and in the reconnect hook.
        subscribed = False
        with _serial_subs_lock:
            if not _serial_ask_is_newest(port, data):
                return {"port": port, "following": False, "reason": "stale"}
            conn = device_manager.get_connection(port)
            if conn is None or not conn.is_connected:
                leave_room(_serial_room(port))
            else:
                prev = _serial_subs.get(port)
                if prev is not None:
                    prev_cb, prev_conn = prev
                    # The previous callback may belong to a replaced connection.
                    if prev_conn is not None:
                        prev_conn.remove_line_callback(prev_cb)
                    conn.remove_line_callback(prev_cb)
                def terminal_event(event: str | WithheldLine, p: str = port) -> None:
                    room = _serial_room(p)
                    if isinstance(event, WithheldLine):
                        socketio.emit("serial_notice", {"port": p, "message": event.message},
                                      to=room)
                    else:
                        socketio.emit("serial_output", {"port": p, "line": event}, to=room)

                cb = callbacks.guard(terminal_event)
                _serial_subs[port] = (cb, conn)
                getattr(conn, "on_terminal_line", conn.on_line)(cb)
                join_room(_serial_room(port))
                subscribed = True
        if subscribed:
            emit("serial_output", {"port": port, "line": f"[Subscribed to {port}]", "app": True})
            return {"port": port, "following": True}
        emit("serial_output", {"port": port, "line": f"[Not connected to {port}]", "app": True})
        return {"port": port, "following": False, "reason": "not-connected"}

    @socketio.on("unsubscribe_serial", Ends("following a board's lines"))
    def on_unsubscribe_serial(data: dict) -> dict:
        """Stop following a port's lines on this socket, as a page does when it lets the board
        go. Never limited. An older let-go than the socket's last subscription to the port
        changes nothing."""
        if not isinstance(data, dict):
            data = {}
        port = str(data.get("port", ""))
        with _serial_subs_lock:
            if not _serial_ask_is_newest(port, data):
                return {"port": port, "stale": True}
            leave_room(_serial_room(port))
        return {"port": port, "following": False}

    def _reconcile_serial_on_open(port: str, _conn: Any) -> None:
        """Move an active serial subscription to the port's current connection on open_connection
        or attach_connection. A quick reconnect can replace it between polls, so the page may
        never see a disconnect and resubscribe.

        Read get_connection under the lock. A delayed or out-of-order notice may name a stale
        _conn. Detach the old callback and bind once to the current connection for this port
        only, so lines are neither duplicated nor delivered under another port. A repeat notice
        for the same connection does nothing.
        """
        with _serial_subs_lock:
            current = device_manager.get_connection(port)
            if current is None or not current.is_connected:
                return
            prev = _serial_subs.get(port)
            if prev is not None and current is not prev[1]:
                cb, prev_conn = prev
                if prev_conn is not None:
                    prev_conn.remove_line_callback(cb)
                current.remove_line_callback(cb)
                _serial_subs[port] = (cb, current)
                getattr(current, "on_terminal_line", current.on_line)(cb)
        # A socket refused while the link was down is outside the serial room.
        if current is _conn:
            socketio.emit("serial_open", {"port": port})

    callbacks.register(device_manager.on_connection_opened,
                       device_manager.remove_connection_opened_callback, _reconcile_serial_on_open)

    @socketio.on("send_command", SignedIn(), admits=lambda: field_ctx.admit())
    def on_send_command(data: dict, *, stopped: field_wiring.Stopped) -> None:
        if not isinstance(data, dict):
            data = {}
        port = str(data.get("port", ""))

        def feedback(line: str) -> None:
            emit("serial_output", {"port": port, "line": line, "app": True})

        if not cmd_limiter.allow(_client_ip()):
            feedback("[Rate limited]")
            return
        command = str(data.get("command", ""))
        if not safety.ends_something(command) and (closed := gate_api.shut()):
            feedback(f"[{closed.says()}]")
            return
        # Writing an empty command still sends a line terminator to the board.
        if not command:
            feedback("[Empty command ignored]")
            return
        if len(command) > _MAX_COMMAND_LEN:
            feedback("[Command too long]")
            return
        if not _known_port(port):
            feedback(f"[Unknown port {port}]")
            return
        # A terminal write during a flash can brick the board.
        if flash_engine.is_port_busy(port):
            busy = flash_engine.busy_words(port, f"Port {port} is busy with a flash")
            feedback(f"[{busy}]")
            return
        conn = device_manager.get_connection(port)
        if not (conn and conn.is_connected):
            feedback(f"[Not connected to {port}]")
            return
        # Sockets have no HTTP status code. Send a separate event so the page can
        # ask for confirmation and resubmit through the same checks as /api/command.
        status, body = _send(port, command, _confirmed(data), stopped=stopped)
        if status == 200:
            _audit_command("serial_command_ws", command, user=session.get("user"), port=port)
            feedback(f"> {command}")
            if "note" in body:
                feedback(f"[{body['note']}]")
        elif body.get("status") == "unknown":
            _audit_command("serial_command_ws", [], user=session.get("user"), port=port,
                           not_known=[command])
            feedback(f"[{body['error']}]")
        elif body.get("needs_confirm"):
            emit("confirm_required", {"port": port, "command": command,
                                      "danger": body["danger"], "label": body["label"]})
        else:
            feedback(f"[{body['error']}]")

    # Register no shell handlers on LAN binds or without explicit loopback opt-in.
    # Each socket owns at most one shell. Close it on disconnect and apply the same
    # authentication, rate limits and auditing as for serial commands.
    if host_shell_enabled:
        # sid -> the socket's one shell: its session, and for a shell the workspace opened, the
        # binding told to that socket alone and the sign-in that confirmed the open.
        _host_shells: dict[str, SimpleNamespace] = {}
        # A send that finds its page gone runs the disconnect on the sending thread, and that takes
        # _sids_lock and closes the shell. So this lock can be taken again and comes before
        # _sids_lock, and nothing is sent while _sids_lock is held.
        _host_shells_lock = threading.RLock()
        _host_shell_starting: set[str] = set()
        _host_shell_close_requested: set[str] = set()

        def _close_host_shell(sid: str, expected_session=None) -> None:
            with _host_shells_lock:
                shell = _host_shells.get(sid)
                if shell is None or (expected_session is not None
                                     and shell.session is not expected_session):
                    return
                sess = shell.session
                _host_shell_close_requested.add(sid)
                if sid in _host_shell_starting:
                    return  # A pending close belongs to the in-flight start.
            sess.kill()
            with _host_shells_lock:
                if _host_shells.get(sid) is shell:
                    del _host_shells[sid]
                    _host_shell_close_requested.discard(sid)

        def _over(sess: host_shell.HostShellSession) -> dict:
            """What a status that a shell is no longer open says of its process."""
            return {"open": False, **({"running": True} if sess.is_alive else {})}

        def _tell_page(sid: str, shell: SimpleNamespace, event: str, data: dict) -> None:
            """Send *sid* what its shell says. Nothing marks a shell with no binding, so it is heard
            only while it is the socket's shell: the check and the send are one step."""
            if shell.binding:
                socketio.emit(event, data, to=sid)
                return
            with _host_shells_lock:
                if _host_shells.get(sid) is shell:
                    socketio.emit(event, data, to=sid)

        def _register_host_shell(sid: str, binding: str = "", owner: tuple = ()) -> None:
            """Give *sid* a shell that is about to start. Called under _host_shells_lock and
            _sids_lock, so a disconnect that arrives during the start finds it."""
            named = {"bindingId": binding} if binding else {}

            def said(text: str) -> None:
                _tell_page(sid, shell, "host_shell_output", {"text": text, **named})

            def ended(code: int | None) -> None:
                # The entry stays, so an event cannot give the socket a second shell with nothing to
                # mark it. A program that the first one started may still have the output open.
                with _host_shells_lock:
                    shell.ended = True
                try:
                    sess.kill()
                except Exception:  # noqa: BLE001 -- the page is told of the end all the same
                    log.exception("The host shell's process outlived its output")
                over = _over(sess)
                words = host_shell.exit_words(code, over="running" not in over)
                # The words carry no binding: a page that has one is told by the status. One that
                # has none would offer to reopen the shell, and could not tell the two apart.
                _tell_page(sid, shell, "host_shell_output", {"text": words})
                if binding:
                    _tell_page(sid, shell, "host_shell_status", {**over, "code": code, **named})

            sess = host_shell.HostShellSession(said, on_exit=ended)
            shell = SimpleNamespace(session=sess, binding=binding, owner=owner, ended=False)
            _host_shells[sid] = shell
            _host_shell_starting.add(sid)

        def _start_host_shell(sid: str) -> str:
            """Start the shell registered for *sid*. Gives "open", or "ended" for one that started
            and ended or was closed at once. "closing" and "cancelled" say that nothing was started.
            """
            shell = _host_shells[sid]
            sess = shell.session
            came = "cancelled"
            try:
                _audit("host_shell_open", user=session.get("user"))
                with _starting_stoppable_work() as admitted:
                    with _host_shells_lock:
                        wanted = sid not in _host_shell_close_requested
                    if not admitted:
                        came = "closing"
                    elif wanted:
                        sess.start()
                        came = "open"
            except BaseException as original:
                with _host_shells_lock:
                    _host_shell_starting.discard(sid)
                try:
                    _close_host_shell(sid, expected_session=sess)
                except BaseException as cleanup_error:
                    raise original from cleanup_error
                raise
            with _host_shells_lock:
                _host_shell_starting.discard(sid)
                asked = sid in _host_shell_close_requested
                if came == "open" and not asked and not shell.binding:
                    _tell_page(sid, shell, "host_shell_status", {"open": True})
                if came == "open" and (asked or shell.ended):
                    came = "ended"
            if came == "ended" and not asked:
                sess.kill()  # It stays the socket's shell, and its last words are still heard.
            elif came != "open":
                _close_host_shell(sid, expected_session=sess)
            return came

        def _shell_asked_here() -> None:
            behind_proxy = bool(trusted_proxy_ips)
            if not gate_api.made_here(behind_proxy):
                abort(403, description=gate_api.only_here("The host shell opens", behind_proxy))

        def _shell_owner(signed_in=session) -> tuple:
            return tuple(signed_in.get(key) for key in ("user", "cred_gen", "csrf"))

        def _socket_of_this_sign_in(sid: str) -> bool:
            """A page names its socket. The name is taken only for a live socket whose handshake
            was made by the request's own sign-in. Called under _sids_lock."""
            environ = socketio.server.get_environ(sid)
            if (environ is None or not socketio.taken(sid) or socketio.gone(sid)
                    or not csrf_valid(_connected_sids.get(sid, ("", None))[0], session.get("cred_gen"))):
                return False
            handshake = app.request_class(environ, populate_request=False)
            return _shell_owner(app.session_interface.open_session(app, handshake)) == _shell_owner()

        def _running_shell(sid: str) -> SimpleNamespace | None:
            """The socket's shell while it starts or runs. Called under _host_shells_lock."""
            shell = _host_shells.get(sid)
            up = shell is not None and not shell.ended and (
                sid in _host_shell_starting or shell.session.is_alive)
            return shell if up else None

        def _own_shell(binding: str) -> SimpleNamespace | None:
            """The running shell *binding* names, for the sign-in that opened it."""
            with _host_shells_lock, _sids_lock:
                for sid, shell in _host_shells.items():
                    if binding and shell.binding == binding:
                        ours = (shell.owner == _shell_owner() and not shell.ended
                                and shell.session.is_alive
                                and sid not in _host_shell_close_requested
                                and _socket_of_this_sign_in(sid))
                        return shell if ours else None
            return None

        connection_changed = "This page's connection changed. Nothing was started."

        def seat_host_shell(socket: str) -> str:
            _shell_asked_here()
            with _host_shells_lock, _sids_lock:
                if not _socket_of_this_sign_in(socket):
                    abort(409, description=connection_changed)
                shell = _running_shell(socket)
                return shell.binding if shell is not None else ""

        def host_shell_state(binding: str) -> bool:
            _shell_asked_here()
            return _own_shell(binding) is not None

        def open_host_shell(socket: str, replaces: str, open_id: str) -> bool:
            """Open a shell on *socket*, which is told *open_id*, the opener's own name for this
            act. False if the shell started and ended or was closed at once."""
            _shell_asked_here()
            with _host_shells_lock, _sids_lock:
                if not _socket_of_this_sign_in(socket):
                    abort(409, description=connection_changed)
                old = _running_shell(socket)
                # A shell with no binding was opened outside this review, which did not name it.
                if ("" if old is None else old.binding or None) != replaces:
                    abort(409, description="The shell on this page changed. Nothing was started.")
                held = _host_shells.get(socket)
            if held is not None:
                try:
                    _close_host_shell(socket, expected_session=held.session)
                except Exception:  # noqa: BLE001 -- the shell that would not end stays the socket's
                    log.exception("The running host shell did not end")
                    with _host_shells_lock:
                        _host_shell_close_requested.discard(socket)
                    abort(409, description="The running shell did not end. Nothing was started.")
            binding = secrets.token_urlsafe(12)
            with _host_shells_lock, _sids_lock:
                if not _socket_of_this_sign_in(socket) or socket in _host_shells:
                    abort(409, description=connection_changed)
                _register_host_shell(socket, binding, _shell_owner())
                sess = _host_shells[socket].session
            # Told before the start: the page draws only the output of a binding it was given.
            socketio.emit("host_shell_status",
                          {"open": True, "bindingId": binding, "openId": open_id}, to=socket)
            came = None
            try:
                came = _start_host_shell(socket)
            finally:
                if came != "open":
                    socketio.emit("host_shell_status", {**_over(sess), "bindingId": binding},
                                  to=socket)
            if came == "closing":
                abort(503, description="Cyber Controller is closing. Nothing was started.")
            if came == "cancelled":
                abort(409, description="The shell was closed before it started. Nothing was started.")
            return came == "open"

        def host_shell_line(binding: str, line: str) -> host_shell.Wrote:
            _shell_asked_here()
            shell = _own_shell(binding)
            if shell is None:
                return host_shell.Wrote.CLOSED
            _audit_counted("host_shell_input", user=session.get("user"))
            # The page can leave while the audit is written or an earlier line is.
            return shell.session.send_line(line, still=lambda: _own_shell(binding) is shell)

        app.extensions["cc_host_shell"] = SimpleNamespace(
            seat=seat_host_shell, state=host_shell_state, open=open_host_shell,
            line=host_shell_line)

        def _say_shut(sid: str) -> None:
            """Tell *sid* that its shell is closed, unless it has one: this answer can be late, and
            would then be taken for the end of the next shell."""
            with _host_shells_lock:
                if sid not in _host_shells:
                    socketio.emit("host_shell_status", {"open": False}, to=sid)

        def _no_shell_while_shut(words: str) -> None:
            emit("host_shell_output", {"text": f"[{words}]\r\n"})

        def _none_opened_while_shut(words: str) -> None:
            _no_shell_while_shut(words)
            _say_shut(request.sid)

        @socketio.on("host_shell_open", SignedIn(), shut=_none_opened_while_shut)
        def on_host_shell_open(_data=None) -> None:
            if not gate_api.made_here(bool(trusted_proxy_ips)):
                refused = gate_api.only_here("The host shell opens", bool(trusted_proxy_ips))
                emit("host_shell_output", {"text": f"[{refused} No shell was started.]\r\n"})
                emit("host_shell_status", {"open": False})
                return
            sid = request.sid
            with _host_shells_lock:
                with _sids_lock:
                    if sid not in _connected_sids:
                        return
                    held = _host_shells.get(sid)
                    if held is None:
                        _register_host_shell(sid)
                if held is not None:
                    # A shell the workspace opened is not this event's to use, and one that has
                    # ended is not followed by another.
                    emit("host_shell_status", {"open": not (
                        held.binding or held.ended or sid in _host_shell_close_requested)})
                    return
            if _start_host_shell(sid) != "open":
                _say_shut(sid)

        @socketio.on("host_shell_input", SignedIn(), shut=_no_shell_while_shut)
        def on_host_shell_input(data=None) -> None:
            if not cmd_limiter.allow(_client_ip()):
                emit("host_shell_output", {"text": "[rate limited]\r\n"})
                return
            if not isinstance(data, dict):
                data = {}
            text = str(data.get("data", ""))
            if len(text) > _MAX_COMMAND_LEN:
                emit("host_shell_output", {"text": "[input too long]\r\n"})
                return
            with _host_shells_lock:
                shell = _host_shells.get(request.sid)
            # A shell with a binding takes only the lines that were reviewed.
            if shell is None or shell.binding or shell.ended:
                emit("host_shell_output", {"text": "[host shell not open]\r\n"})
                return
            _audit_counted("host_shell_input", user=session.get("user"))
            if shell.session.write(text) is host_shell.Wrote.CLOSED:
                emit("host_shell_output", {"text": "[host shell not open]\r\n"})

        @socketio.on("host_shell_resize", SignedIn())
        def on_host_shell_resize(data=None) -> None:
            if not isinstance(data, dict):
                data = {}
            with _host_shells_lock:
                shell = _host_shells.get(request.sid)
            if shell is not None:
                try:
                    shell.session.resize(int(data.get("cols", 80)), int(data.get("rows", 24)))
                except (TypeError, ValueError):
                    pass

        @socketio.on("host_shell_close", Ends("this socket's own terminal"))
        def on_host_shell_close(_data=None) -> None:
            _close_host_shell(request.sid)
            _say_shut(request.sid)

    # Flask-SocketIO keeps one handler per event. A separate shell disconnect handler
    # would replace the session cleanup that every bind needs.
    @socketio.on("disconnect", Farewell())
    def on_ws_disconnect() -> None:
        sid = request.sid
        if not socketio.gone(sid):
            return
        with _sids_lock:
            _connected_sids.pop(sid, None)
        # Socket.IO takes the socket out of every port's room as it goes.
        with _serial_subs_lock:
            _serial_asks.pop(sid, None)
        if host_shell_enabled:
            _close_host_shell(sid)

    engine_connect = socketio.server.eio.handlers.get("connect")
    if engine_connect is not None:
        socketio.server.eio.handlers["connect"] = callbacks.guard(engine_connect, closed_result=False)

    def _each(steps: Iterable[Callable[[], object]]) -> list[Exception]:
        failed = []
        for step in steps:
            try:
                step()
            except Exception as error:  # noqa: BLE001 -- later steps still own resources
                failed.append(error)
        return failed

    def _stop_cancellable_work() -> None:
        failed = _each((_stop_crack, macro_recorder.stop_playback, _tool_job_registry.cancel_all,
                        recon_service.cancel_all, field_ctx.stop_all, flash_engine.cancel_all))
        if failed:
            raise ExceptionGroup("not all running work could be told to stop: "
                                 + ", ".join(map(str, failed)), failed)

    def _begin_close() -> None:
        callbacks.fence()
        _desktop_bootstrap.invalidate()
        # A request admitted before the fence may still be on its way to starting work.
        with _start_lock:
            _closing.set()
        if "cc_staged" in app.extensions:
            app.extensions["cc_staged"].revoke(stop=True)
        os_work.begin_close()
        _stop_cancellable_work()

    def _close_limit(deadline=None):
        """What is left of the close wait, asked before each step. It starts now, or ends at
        *deadline*."""
        if deadline is None:
            deadline = time.monotonic() + server_lifecycle.FLASH_WAIT_SECONDS

        # Within one tick of the clock the subtraction can round to just above the limit.
        def left(most=server_lifecycle.FLASH_WAIT_SECONDS):
            return max(0.0, min(most, deadline - time.monotonic()))

        return left

    # Set when End asks work to stop: the limit runs from then for all that it leaves running.
    end_deadline = None

    def _finish_close() -> None:
        nonlocal end_deadline
        # A retry after a failed close is given a limit of its own.
        left, end_deadline = _close_limit(end_deadline), None

        def logged(step, message):
            for error in _each((step,)):
                log.error(message, exc_info=error)

        def remove_serial(port):
            callback, conn = _serial_subs[port]
            conn.remove_line_callback(callback)
            del _serial_subs[port]

        def remove_gps(ident):
            conn, feed = _gps_connections[ident]
            conn.remove_line_callback(feed)
            del _gps_connections[ident]

        # An active request can still be writing firmware after the listener closes.
        logged(lambda: os_work.wait_for_close(left()), "OS write close wait ended")
        failed = _each((lambda: callbacks.close(timeout=left()),))

        # A polling client may never return for the close sentinel.
        engine = socketio.server.eio
        failed.extend(_each(functools.partial(client.close, wait=False,
                                               reason=engine.reason.SERVER_DISCONNECT)
                            for client in tuple(engine.sockets.values())))
        failed.extend(_each((engine.sockets.clear,)))
        # Engine.IO leaves its stop event set but drops the handle after joining.
        if engine.service_task_handle is not None:
            failed.extend(_each((socketio.server.shutdown,)))

        # A handler may have started work after the first stop.
        failed.extend(_each((_stop_cancellable_work,
                             lambda: work.close(left(server_lifecycle.STOP_WAIT_SECONDS), left()),
                             lambda: flash_engine.wait_for_writes(left()))))
        logged(lambda: field_ctx.close_all(), "Some field services could not close")
        logged(lambda: recon_service.close(), "the scans that could not be saved were not tried at close")

        if host_shell_enabled:
            with _host_shells_lock:
                sessions = tuple(_host_shells)
            failed.extend(_each(functools.partial(_close_host_shell, sid) for sid in sessions))
        with _serial_subs_lock:
            failed.extend(_each(functools.partial(remove_serial, port) for port in tuple(_serial_subs)))
        with _gps_connections_lock:
            failed.extend(_each(functools.partial(remove_gps, key) for key in tuple(_gps_connections)))

        if len(failed) == 1:
            raise failed[0]
        if failed:
            raise ExceptionGroup("web cleanup failed: " + ", ".join(map(str, failed)), failed)

    def _close_work():
        return (server_lifecycle.tracked_board_work(work, flash_engine)
                + server_lifecycle.os_close_work(os_work))

    def _wait_for_safe_close():
        left = _close_limit()
        os_work.wait_for_close(left())
        work.close(left(server_lifecycle.STOP_WAIT_SECONDS), left())
        flash_engine.wait_for_close(left())

    def _stop_for_explicit_close(reviewed):
        nonlocal end_deadline
        end_deadline = time.monotonic() + server_lifecycle.FLASH_WAIT_SECONDS
        failed = _each((lambda: flash_engine.stop_for_close(reviewed), os_work.begin_close))
        if failed:
            raise ExceptionGroup("some work could not be asked to stop", failed)

    close_hold = server_lifecycle.DesktopCloseHold(
        _close_work, _begin_close, os_work.stop_checking_for_close,
        wait=_wait_for_safe_close, stop_now=_stop_for_explicit_close)
    app.extensions["cc_close_hold"] = close_hold

    from src.ui.web.upkeep import Upkeep

    app.extensions["cc_upkeep"] = Upkeep(availability.checker if availability is not None else None,
                                        close_hold)

    def _desktop_close_only(*, window=False, ending=False):
        fallback = app.extensions.get("cc_fallback_close")
        if fallback is not None:
            role = app.extensions["cc_fallback_role"]()
            if role is None:
                abort(404)
            if ending and role != "operator":
                abort(403)
        elif window:
            if not close_hold.has_window or not gate_api.made_here(bool(trusted_proxy_ips)):
                abort(404)
        elif desktop_token is None:
            abort(404)

    def _close_answer(action):
        fallback = app.extensions.get("cc_fallback_close")
        if fallback is not None:
            if not fallback.begin_reply():
                abort(404)

            @after_this_request
            def finish(response):
                response.call_on_close(fallback.finish_reply)
                return response

        answer = action()
        return jsonify({"may_close": answer.may_close,
                        "work": [vars(item) for item in answer.work],
                        "error": answer.error, "requested": answer.requested,
                        "waiting": answer.waiting})

    @app.route("/api/desktop-close/status", methods=["POST"])
    @requires_auth
    @requires_csrf
    def desktop_close_status():
        _desktop_close_only()
        return _close_answer(close_hold.status)

    @app.route("/api/desktop-close/request", methods=["POST"])
    @requires_auth
    @requires_csrf
    def desktop_close_request():
        _desktop_close_only(window=True)
        return _close_answer(close_hold.quit)

    @app.route("/api/desktop-close/when-safe", methods=["POST"])
    @requires_auth
    @requires_csrf
    def desktop_close_when_safe():
        _desktop_close_only(window=True)
        return _close_answer(close_hold.close_when_safe)

    @app.route("/api/desktop-close/dismiss", methods=["POST"])
    @requires_auth
    @requires_csrf
    def desktop_close_dismiss():
        _desktop_close_only()
        return _close_answer(close_hold.dismiss)

    @app.route("/api/desktop-close/end-now", methods=["POST"])
    @requires_auth
    @requires_csrf
    def desktop_close_end_now():
        body = _json_body()
        _desktop_close_only(window=True, ending=True)
        if body.get("confirm") != "end-this-work":
            return jsonify({"error": "confirm the work that may be left incomplete"}), 400
        reviewed = server_lifecycle.reviewed_writes(body.get("work"))
        return _close_answer(lambda: close_hold.end_now(reviewed))

    app.extensions["cc_begin_close"] = _begin_close
    app.extensions["cc_finish_close"] = _finish_close
    app.after_request(note_page)
    app.end_setup(socketio)
    return app, socketio


def _compute_allowed_origins(host: str, port: int) -> list[str]:
    """Build the explicit CORS/WebSocket origin allowlist for this bind."""
    origins: set[str] = set()
    for h in ("127.0.0.1", "localhost"):
        origins.add(f"http://{h}:{port}")
        origins.add(f"https://{h}:{port}")
    if host in ("::1", "::"):
        # Include the bracketed IPv6 loopback origin. Otherwise sign-in succeeds but
        # the browser can't establish a live connection.
        origins.add(f"http://[::1]:{port}")
        origins.add(f"https://[::1]:{port}")
    hosts: list[str] = []
    if host in ("0.0.0.0", "::"):
        # On a wildcard bind, LAN browsers send the machine's address as the origin.
        # Include its local addresses so Engine.IO accepts the handshake.
        try:
            import socket as _socket
            name = _socket.gethostname()
            try:
                hosts.extend(_socket.gethostbyname_ex(name)[2])
            except Exception:  # noqa: BLE001
                pass
            try:
                hosts.extend(info[4][0] for info in _socket.getaddrinfo(name, None))
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass
    elif host not in ("127.0.0.1", "localhost", "::1"):
        hosts.append(host)
    for h in hosts:
        if not h or h in ("127.0.0.1", "::1", "localhost"):
            continue
        hh = f"[{h}]" if ":" in h else h
        origins.add(f"http://{hh}:{port}")
        origins.add(f"https://{hh}:{port}")
    for extra in os.environ.get("CC_WEB_ORIGINS", "").split(","):
        if extra.strip():
            origins.add(extra.strip())
    return sorted(origins)


def _build_web_runtime(device_manager, flash_engine, event_bus, target_pool, *,
                       host, port, audit, desktop_token):
    """Construct owned app/hub resources and roll back incomplete assembly."""
    from src.config import settings as app_settings
    from src.core.ble_history_policy import decide_ble_history_policy
    from src.core.cross_comm_hub import CrossCommHub
    from src.core.install import captures_dir, config_dir
    from src.core.update_checker import UpdateChecker
    from src.ui.web.ble_history_runtime import BleHistoryRuntime
    from src.ui.web.server_lifecycle import close_preserving_primary
    from src.ui.web.update_runtime import UpdateAvailability, WebRuntimeCleanup
    from src.ui.web.workspace.kit import development
    from src.version import __version__

    callbacks = CallbackScope()
    # BLE storage is opt-in. Take one policy snapshot per run so settings edits can't
    # switch journals mid-run. Start the sink before the hub admits any subscriptions.
    from src.security.win_acl import secure_dir
    decision = decide_ble_history_policy(app_settings.load_settings())
    history_path = None
    if decision.selected == "persistent":
        history_path = str(config_dir() / "ble-history")
        try:
            secured = secure_dir(history_path).applied
            if os.name != "nt":
                os.chmod(history_path, 0o700)
                secured = True
        except OSError:
            secured = False
        if not secured:
            history_path = None
    history = BleHistoryRuntime(decision, persist_path=history_path)
    # The capture library is user data. Load it on startup and save every change.
    hub = CrossCommHub(device_manager, event_bus, target_pool,
                       captures_persist_path=str(captures_dir() / "captures.json"), defer=True,
                       busy=flash_engine.is_port_busy)
    owner = WebRuntimeCleanup(callbacks, hub, history=history)
    try:
        history.start()
        hub.initialize(journal=history.sink)
        owner.checker = UpdateChecker(
            __version__, enabled=app_settings.load_settings()["updates"]["enabled"])
        app, socketio = create_app(
            device_manager, flash_engine, event_bus, target_pool,
            audit=audit, allowed_origins=_compute_allowed_origins(host, port),
            trusted_proxies=[p for p in os.environ.get("CC_WEB_TRUSTED_PROXIES", "").split(",") if p.strip()],
            desktop_token=desktop_token, capture_store=hub.captures,
            host_shell_loopback=host in ("127.0.0.1", "localhost", "::1"),
            auto_router=hub.router, sensing_model=hub.sensing, lifecycle=callbacks,
            availability=UpdateAvailability(owner.checker), ble_history=history,
            analyzer_ingestor=getattr(hub, "ingestor", None),
            observed=getattr(hub, "store", None),
        )
        app.config["cc_hub"] = hub
        # The running app's build decides which GUI opens.
        app.config[development.BUILD] = development.build()
        owner.attach_app(app)
        if not owner.checker.start():
            raise RuntimeError("update availability worker did not start")
    except BaseException as original:
        close_preserving_primary(owner, original)
        raise
    return app, socketio, owner


def create_desktop_server(device_manager, flash_engine, event_bus, target_pool, *,
                          audit=None, port=0, desktop_token=None, workspace_host="browser"):
    """Build a local server. Only the launcher can identify a native window."""
    from src.ui.web.server_lifecycle import OwnedWebServer

    host = workspace_host if workspace_host in ("qtwebengine", "webview") else "browser"

    def build(port):
        app, _socketio, runtime = _build_web_runtime(
            device_manager, flash_engine, event_bus, target_pool,
            host="127.0.0.1", port=port, audit=audit, desktop_token=desktop_token,
        )
        app.extensions["cc_workspace_host"] = host
        return app, runtime

    return OwnedWebServer(build, port=port)


def launch_web(
    device_manager: DeviceManager,
    flash_engine: FlashEngine,
    event_bus: EventBus,
    target_pool: TargetPool,
    *,
    host: str = "127.0.0.1",
    port: int = 5000,
    audit: Any = None,
    desktop_token: str | DesktopBootstrap | None = None,
    ready: Any = None,
    desktop_fallback: bool = False,
) -> int:
    """Serve the web remote on 127.0.0.1 by default. A non-local bind requires CC_WEB_ALLOW_LAN=1.
    TLS via CC_WEB_CERT/CC_WEB_KEY is strongly recommended for LAN exposure.

    The caller may supply *ready* with a serving(url) method. Call it once from this server's
    first service_actions with the bound URL. This proves our listener is serving, independent
    of other processes, without importing the caller's module.
    """
    is_local = host in LOOPBACK_HOSTS
    if (desktop_token is not None or desktop_fallback) and not is_local:
        log.error("Desktop bootstrap credentials require a loopback-only bind.")
        return 2
    if not is_local and os.environ.get("CC_WEB_ALLOW_LAN") != "1":
        log.error(
            "Refusing to bind the web remote to %s (non-local). The web UI controls "
            "attack hardware — only expose it deliberately. Set CC_WEB_ALLOW_LAN=1 to "
            "opt in, and provide TLS via CC_WEB_CERT/CC_WEB_KEY.",
            host,
        )
        return 2

    def build(bound_port: int):
        app, _socketio, _runtime = _build_web_runtime(
            device_manager, flash_engine, event_bus, target_pool,
            host=host, port=bound_port, audit=audit, desktop_token=desktop_token,
        )
        if desktop_fallback and desktop_token is not None:
            from src.ui.web.server_lifecycle import FallbackClose

            app.extensions["cc_fallback_close"] = FallbackClose()
        return app

    return _serve_web_runtime(build, host, port, is_local, ready)


def _ready_url(scheme: str, host: str, port: int) -> str:
    """Browser URL with the bound port, loopback for wildcards and brackets for IPv6."""
    if host in ("0.0.0.0", ""):
        display = "127.0.0.1"
    elif host in ("::", "::0"):
        display = "[::1]"
    elif ":" in host:
        display = f"[{host}]"
    else:
        display = host
    return f"{scheme}://{display}:{port}"


def _serve_owned(build, host, port, scheme, ssl_args, ready):
    """Bind first. build(port) fixes Socket.IO origins and returns the app. With --port 0 only the
    socket knows the port. A bind failure raises before the build.

    Serve on this thread. Only this server's first service_actions signals readiness, never an
    external listener or HTTP response. Publish the bound URL through ready.serving before
    setting the event.

    On exit or failure the main thread closes the listener before the app runtime. Preserve the
    first process-control failure and retain any owner still needing cleanup.
    """
    from werkzeug.serving import make_server

    from src.ui.web.server_lifecycle import close_preserving_primary, raise_cleanup_failure

    class _ListenerCleanup:
        def __init__(self):
            self.server = None
            self._closed = False
            self._close_lock = threading.Lock()

        def close(self):
            try:
                with self._close_lock:
                    if self._closed:
                        return
                    if self.server is not None:
                        self.server.server_close()
                    self._closed = True
            except BaseException as error:
                raise_cleanup_failure(self, (error,), "web listener cleanup did not complete")

    owner = _ListenerCleanup()
    runtime = None
    fallback = None
    try:
        try:
            ssl_context = (ssl_args["certfile"], ssl_args["keyfile"]) if ssl_args else None
            try:
                # No request is taken before serve_forever, by which time the real app is in place.
                owner.server = make_server(host, port, lambda environ, start_response: (),
                                           threaded=True, ssl_context=ssl_context)
            except SystemExit:
                # Werkzeug prints a failed bind to stderr and exits the process. Raise it, so the
                # launcher can log it and tell the user.
                raise OSError(
                    f"The web server could not listen on {host} port {port}. Another program may "
                    "be using that port. Close it or start with a different --port.") from None
            server = owner.server
            app = build(server.server_port)
            runtime = app.config["cc_runtime_cleanup"]
            if isinstance(app, Flask):
                fallback = app.extensions.get("cc_fallback_close")
                if fallback is not None:
                    app.extensions["cc_close_hold"].on_fallback_safe(fallback.safe.set)
            server.app = app
            url = _ready_url(scheme, host, server.server_port)
            log.info("Starting web UI on %s (bind %s, origins=%s)", url, host,
                     _compute_allowed_origins(host, server.server_port))
            if ready is not None or fallback is not None:
                page_served = getattr(ready, "page_served", None)
                if page_served is not None and isinstance(app, Flask):
                    app.extensions["cc_page_served"] = page_served

                original_service_actions = server.service_actions
                signalled = False

                def service_actions():   # Assigned to the instance, so it receives no self.
                    nonlocal signalled
                    if ready is not None and not signalled:
                        signalled = True
                        ready.serving(url)   # Publish the URL before waking waiters.
                    original_service_actions()
                    if drain is not None:
                        drain()
                    if fallback is not None and fallback.take_shutdown():
                        # shutdown waits for this very loop to return.
                        threading.Thread(target=server.shutdown, name="cc-browser-quit").start()

                drain = getattr(ready, "drain", None)
                server.service_actions = service_actions
            server.serve_forever()
        finally:
            if fallback is not None:
                fallback.disarm()
            close_preserving_primary(owner, sys.exc_info()[1])
    finally:
        if runtime is not None:
            close_preserving_primary(runtime, sys.exc_info()[1])
    return 0


def _serve_web_runtime(build, host, port, is_local, ready=None):
    ssl_args: dict[str, Any] = {}
    certfile = os.environ.get("CC_WEB_CERT")
    keyfile = os.environ.get("CC_WEB_KEY")
    if certfile and keyfile:
        ssl_args["certfile"] = certfile
        ssl_args["keyfile"] = keyfile
        log.info("Web remote TLS enabled (cert=%s)", certfile)
    elif not is_local:
        log.warning("Binding to %s WITHOUT TLS — credentials/serial output are in cleartext.", host)

    scheme = "https" if ssl_args else "http"
    # Threaded Socket.IO uses Werkzeug's development server here. Its single process
    # and request parser aren't hardened for hostile traffic. Keep it on loopback behind
    # a TLS proxy unless the user explicitly accepts the risk on a trusted LAN.
    if not is_local and os.environ.get("CC_WEB_ALLOW_DEV_SERVER") != "1":
        log.error(
            "Refusing to serve the web remote to %s on the Werkzeug DEV server. It is not "
            "hardened for hostile exposure (single-process, weak request parsing), and the web UI "
            "drives attack hardware. Put a hardened TLS-terminating reverse proxy in front (and "
            "keep the bind on localhost), or set CC_WEB_ALLOW_DEV_SERVER=1 to accept the risk on a "
            "trusted/isolated LAN.",
            host,
        )
        return 3
    return _serve_owned(build, host, port, scheme, ssl_args, ready)
