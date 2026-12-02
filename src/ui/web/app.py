"""Flask web remote — phone-friendly interface for headless Cyber Controller.

Security posture (hardened — see SECURITY findings remediation):
    * Binds 127.0.0.1 by DEFAULT. Exposing to a LAN requires CC_WEB_ALLOW_LAN=1
      (and TLS is strongly recommended via CC_WEB_CERT / CC_WEB_KEY).
    * NO usable default credentials — a strong one-time password is generated and
      printed if CC_WEB_PASS is unset. Credentials are verified in constant time.
    * The SocketIO layer is AUTHENTICATED: the connect handler rejects any socket
      whose session is not authenticated or whose CSRF/connection token is wrong,
      and every event re-checks auth and validates the target port. (Previously the
      socket handlers were completely unauthenticated — anyone on the network could
      drive attached attack hardware.)
    * cors_allowed_origins is an explicit allowlist (never '*').
    * CSRF token required on state-changing POSTs and on the socket handshake.
    * Per-IP rate limiting on auth and on command/flash actions.
    * Stable, file-persisted (0600) secret key so signed sessions survive restarts.
    * Strict security headers + Secure/HttpOnly/SameSite=Strict session cookie.
    * Optional shared AuditTrail records every flash, command, and auth event.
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
from collections.abc import Callable, Collection, Sequence
from pathlib import Path
from typing import Any

from flask import (
    Flask,
    Response,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
)
from flask_socketio import SocketIO, emit

from src.config import settings as app_settings
from src.core import flash_backends, flash_badges, host_shell, node_provision, tool_process
from src.core.channel_survey import survey_channels
from src.core.command_secrets import lines_without_secrets
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import CRACK_SCRATCH_FOLDER, FlashEngine
from src.core.lifecycle import CallbackScope, ScopeClosedError, dispatch_owned
from src.core.macro_catalog import MacroCatalog, MacroInvalid, MacroLocked, MacroNotFound
from src.core.nodes_controller import NodesController
from src.core.resources import resource_path
from src.core.target_freshness import summarize_freshness
from src.protocols import resolve_protocol_name
from src.security import web_lockout
from src.security.audit_trail import AuditTrail
from src.security.desktop_bootstrap import LOOPBACK_HOSTS, BootstrapResult, DesktopBootstrap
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
    diagnostics_api,
    downloads_api,
    firmware_files_api,
    flash_list_api,
    gate_api,
    help_api,
    logs_api,
    macro_api,
    map_cache_api,
    mesh_api,
    recon_api,
    recon_boards,
    request_log,
    ruview_api,
)

log = logging.getLogger(__name__)

# Resolve bundled web assets via resource_path (sys._MEIPASS-aware), NOT Path(__file__): in the frozen
# build __file__ points into a MEIPASS path that was never populated, so Flask would raise
# TemplateNotFound (HTTP 500) on every page and 404 every /static asset. build.py bundles both dirs.
_TEMPLATE_DIR = resource_path("src", "ui", "web", "templates")
_STATIC_DIR = resource_path("src", "ui", "web", "static")
_MAPS_DIR = resource_path("src", "config", "maps")


def _world_outline_response(maps_dir: "Path | None" = None):
    """Serve the bundled world outline (Natural Earth 1:110m country/coastline) as
    application/geo+json. Reads only the fixed bundled asset via resource_path -- no request
    path/provider, no network, no write. A missing asset returns a recoverable 503 JSON, never
    a fabricated success. ``maps_dir`` is an internal test seam, never request-derived.
    """
    directory = Path(maps_dir) if maps_dir is not None else _MAPS_DIR
    if not (directory / "world_110m.geojson").is_file():
        return jsonify({"error": "world outline is currently unavailable"}), 503
    return send_from_directory(directory, "world_110m.geojson", mimetype="application/geo+json")


_MAX_CONTENT_LENGTH = 256 * 1024  # cap request bodies (no giant uploads)
_MAX_COMMAND_LEN = 256
_MAX_LABEL_LEN = 64


def _named_port(value: object) -> str:
    """The port a request names, or "" where it names none. A port is named by a text that is one
    printed line of the length of a label, with the blanks at its ends taken off. A line end, a tab
    or another control character in it, or a text past that length, is no name: it would write
    lines of its own into a flash log that every page listens to."""
    if not isinstance(value, str):
        return ""
    name = value.strip()
    return name if len(name) <= _MAX_LABEL_LEN and name.isprintable() else ""


def _load_profiles() -> dict[str, Path]:
    """Firmware profile names and paths, as the firmware list has them."""
    return flash_badges.profiles()


def _flash_rows(installed=None, profiles=None) -> dict[str, list]:
    """The firmware list of the core (``flash_badges.rows``), in the shape the workspace page
    reads: ``flashable`` and ``unavailable``, each row ``Row.as_dict()`` in the list's order, and
    ``cats``, the groups either uses. *installed* and *profiles* are handed on to the list."""
    listing = flash_badges.rows(installed, profiles)
    return {
        "flashable": [row.as_dict() for row in listing if not row.reason],
        "unavailable": [row.as_dict() for row in listing if row.reason],
        "cats": flash_badges.categories(listing),
    }


def _resolve_client_ip(remote_addr: str | None, forwarded_for: str,
                       trusted_proxy_ips: frozenset[str]) -> str:
    """Resolve the real client IP for rate-limiting + audit — proxy-aware but spoof-resistant (W2).

    With no trusted proxies (the default), returns ``remote_addr`` unchanged: behind a reverse proxy
    that collapses every client to the proxy IP, but that is SAFE (one shared bucket / audit id)
    versus trusting a client-forgeable header. When the direct peer IS a trusted proxy, walk
    X-Forwarded-For from the RIGHT skipping trusted-proxy hops and return the first non-trusted
    address — the real client. A client can only forge the LEFT (earlier) XFF entries, which we
    never reach past a trusted-proxy chain, so it cannot spoof its IP as long as each trusted proxy
    appends the peer it saw.

    Pure function (no Flask request/globals) so the spoofing scenarios are directly unit-testable.
    """
    peer = remote_addr or "unknown"
    if peer not in trusted_proxy_ips:
        return peer  # direct/untrusted peer — NEVER trust an XFF header it could have forged
    for hop in reversed([h.strip() for h in forwarded_for.split(",") if h.strip()]):
        if hop not in trusted_proxy_ips:
            return hop
    return peer  # XFF absent or all-trusted-proxy hops -> fall back to the proxy itself


def _prints_from_air(hub: Any, port: str) -> "tuple[str, ...] | None":
    """What the hub's ingestor knows of *port*: the names of what its board showed running that
    prints what other devices send, an empty tuple when it is known that nothing such runs, None
    when not known. With no hub nothing is known, so no position is taken as sure.
    """
    ingestor = getattr(hub, "ingestor", None)
    return None if ingestor is None else ingestor.prints_from_air(port)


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
) -> tuple[Flask, SocketIO]:
    """Create and configure the hardened Flask application and SocketIO instance.

    ``availability`` is an explicitly owned manual update service. Embeddings must inject and close
    their own service; an absent service leaves version reads usable and check requests unavailable.
    This factory never creates or starts a checker on behalf of a request.

    ``clock`` is what the limits on sign-ins and on requests count their windows by, and
    ``None`` is the monotonic clock. A test that holds a limit passes its own, so that the limit
    does not wait on how fast the machine is.

    ``capture_store`` (optional): the shared CaptureStore from the cross-comm spine. Threaded so
    the CRACK captures surface can read it once wired; ``None`` keeps every existing caller (and
    the tests) unchanged.

    ``desktop_token`` (loopback desktop shell only): a one-time secret or an in-process
    DesktopBootstrap holder whose owner issues the secret. When set, the
    ``/desktop-auth?token=`` route consumes it once to establish a session WITHOUT credentials in the
    URL — a browser refuses relative fetch() from a ``user:pass@host`` document, so the desktop window
    must reach a clean URL. It is inert (404) for the LAN ``--ui web`` server, which never sets it, so
    this is not a network auth bypass. A holder made by a desktop shell also carries the web login
    for this server, so the shell does not have to put it in the environment."""

    app = Flask(
        __name__,
        template_folder=str(_TEMPLATE_DIR),
        static_folder=str(_STATIC_DIR),
    )
    callbacks = lifecycle if lifecycle is not None else CallbackScope()
    analyzers = analysis_api.AnalyzerState(now=clock or time.monotonic)
    app.extensions["cc_analyzers"] = analyzers
    if analyzer_ingestor is not None:
        analyzers.attach(analyzer_ingestor, callbacks)
    from src.ui.web import server_lifecycle

    work = server_lifecycle.WorkTracker()
    app.extensions["cc_runtime_work"] = work
    # A crack, a macro and a tool install can be stopped, and closing stops them. Each of them
    # starts under this lock, and close begins under it. So work that started first is stopped
    # by the close, and a request that was admitted earlier cannot start any afterwards.
    _start_lock = threading.Lock()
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
        g._cc_runtime_lease = lease

    @app.teardown_request
    def _leave_runtime_request(_error):
        lease = g.pop("_cc_runtime_lease", None)
        if lease is not None:
            lease.__exit__(None, None, None)
    # Stable, persisted secret key (0600) so signed sessions survive restarts.
    app.secret_key = load_or_create_secret_key()
    tls_enabled = bool(os.environ.get("CC_WEB_CERT") and os.environ.get("CC_WEB_KEY"))
    # SESSION_COOKIE_SECURE marks the session cookie Secure so it never rides a plaintext hop. It
    # is auto-set when THIS process terminates TLS (local cert+key). Behind a TLS-terminating
    # reverse proxy the app speaks plain HTTP locally, so the auto-detect wrongly leaves it OFF.
    # An operator can set CC_WEB_COOKIE_SECURE=1 to force it on for that deployment (an env var,
    # never a client-forgeable header, so no spoofable downgrade). =0 forces it off (bare-HTTP
    # LAN/testing); unset falls back to the local-TLS auto-detect.
    _cookie_secure_env = os.environ.get("CC_WEB_COOKIE_SECURE")
    cookie_secure = tls_enabled if _cookie_secure_env is None else _cookie_secure_env == "1"
    app.config.update(
        MAX_CONTENT_LENGTH=_MAX_CONTENT_LENGTH,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=cookie_secure,
    )

    # Explicit CORS allowlist — NEVER '*'. Empty list => same-origin only.
    origins = allowed_origins if allowed_origins is not None else []
    socketio = SocketIO(app, async_mode="threading", cors_allowed_origins=origins)
    profiles = _load_profiles()

    # The shell that starts this server hands over the holder it owns, so the token it issued is
    # the one consumed here. A plain string gets an equivalent single-use holder of its own.
    _desktop_bootstrap = (desktop_token if isinstance(desktop_token, DesktopBootstrap)
                          else DesktopBootstrap(desktop_token))

    creds, _generated = resolve_web_credentials(log, _desktop_bootstrap.credential)
    login_limiter = RateLimiter(max_events=8, window_seconds=60.0, clock=clock)
    cmd_limiter = RateLimiter(max_events=60, window_seconds=10.0, clock=clock)

    # Expose the live credentials object to trusted IN-PROCESS callers (tests fabricating an authenticated
    # session need the current generation). Never serialized, never a route — no network attack surface.
    app.extensions["cc_web_credentials"] = creds

    # ── Session revocation: per-connection generation tracking ────────────────────────────────────────
    # A session cookie is authentic only while the generation it was stamped with equals the live
    # credential's current generation (creds.generation). The generation is process-lifetime and rotates
    # on a password change/clear, so changing/clearing the web password — or simply restarting — revokes
    # every existing cookie. Each authenticated socket is tracked as sid -> the generation it presented at
    # connect, so a rotation can ACTIVELY disconnect stale sockets: a passive serial subscriber or a live
    # host PTY never re-hits a per-event auth check, so per-event enforcement alone can't stop them.
    _connected_sids: dict[str, str] = {}
    _sids_lock = threading.Lock()

    def _session_generation_ok() -> bool:
        """True iff the current request's session carries the live credential generation."""
        return csrf_valid(creds.generation, session.get("cred_gen"))

    def _revoke_other_sessions() -> None:
        """Disconnect every tracked socket whose generation no longer matches the CURRENT live credential
        generation. The live value (creds.generation) is read UNDER _sids_lock — never a caller-captured
        token — so a genuinely-later change/clear that already advanced the generation is respected: this
        sweep keeps that newer session's socket and drops only the ones carrying a superseded generation.
        (Sweeping against the caller's own returned generation was wrong: an earlier change that paused
        before its sweep would disconnect a newer change's current socket.) The connect handler registers
        new sids under this same lock only after re-checking creds.generation, so registration and this
        sweep are serialized — a socket accepted for the live generation is never swept, and one whose
        generation was superseded is always swept. The acting operator's own socket carries the old
        generation and IS dropped here; the acting tab explicitly reconnects with its re-stamped cookie
        (see recoverSocketAfterAuthChange in reform.js — Socket.IO does NOT auto-reconnect after a
        server-initiated disconnect)."""
        with _sids_lock:
            live_generation = creds.generation
            stale = [sid for sid, gen in _connected_sids.items()
                     if not csrf_valid(live_generation, gen)]
            for sid in stale:
                _connected_sids.pop(sid, None)
        for sid in stale:
            try:
                socketio.server.disconnect(sid, namespace="/")
            except Exception:  # noqa: BLE001 — a sid already gone is fine; keep sweeping the rest
                log.debug("disconnect of stale socket %s failed (already gone?)", sid)

    # Host-shell envelope (C2). Decided ONCE, here, from the bind's loopback-ness + the env opt-ins. When it
    # is not enabled the host_shell_* socket handlers below are never even DEFINED (not merely refused), and
    # the /api/host-shell probe reports the honest reason so the UI hides the Local tab. RCE by nature, so it
    # stays off unless CC_WEB_HOST_SHELL=1 AND the server is loopback AND not LAN-exposed (CC_WEB_ALLOW_LAN).
    host_shell_enabled, host_shell_reason = host_shell.availability_from_env(is_loopback=host_shell_loopback)
    if host_shell_enabled:
        log.info("Host shell ENABLED (loopback, opt-in) — a console onto this machine is exposed on the UI")

    # W1.1(web): the key-free wireless-node manager. Same UI-agnostic controller the Qt/tk tabs use; its
    # default vault getter reads the gate-sealed vault, so the keys never reach this process' request path.
    # Injectable so tests can drive locked/unlocked states without a real gate.
    nodes = nodes_controller if nodes_controller is not None else NodesController(device_manager)

    # One recorder for the process so its one-playback-at-a-time guard spans requests (a fresh
    # instance per request would let concurrent /api/macros/run calls both play). Injectable for tests;
    # defaults to the real MacroRecorder. Used by the macros list + run routes below.
    if macro_recorder is None:
        from src.core.macro_recorder import MacroRecorder

        macro_recorder = MacroRecorder()

    # Tail/follower detection: a persistence scorer fed from the shared pool's BLE + client
    # discoveries (APs excluded — a stationary AP isn't a tail). Injectable for tests. Read via
    # /api/tails; it stays empty until a personal device reappears across time windows (awareness-
    # only, never acts). Wall-clock-free — the caller passes time.time().
    if tail_tracker is None:
        from src.core.tail_detect import PersistenceTracker

        tail_tracker = PersistenceTracker()

    # L-2: the web remote drives attack hardware; auth/flash/serial events must be auditable.
    # The normal launch path threads a durable AuditTrail through, but an embedder using the
    # create_app default would silently get no audit — warn so that's never a silent gap.
    if audit is None:
        log.warning(
            "Web remote created without an audit sink — auth/flash/serial events will NOT be "
            "recorded. Pass audit=AuditTrail(persist_path=...) for a durable forensic trail."
        )

    # ── Helpers ─────────────────────────────────────────────────────

    # Reverse-proxy IPs whose X-Forwarded-For we trust. EMPTY by default (no proxy trusted) so
    # remote_addr is used verbatim — the SAME behavior as before. Blindly trusting XFF would be a
    # regression: any client could send X-Forwarded-For: <anything> to get a fresh rate-limit bucket
    # (defeating the login/cmd limiter) and forge its audit identity. Only when the DIRECT peer is a
    # configured trusted proxy do we consult XFF. Sourced from CC_WEB_TRUSTED_PROXIES.
    trusted_proxy_ips = frozenset(p.strip() for p in (trusted_proxies or ()) if p.strip())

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
        # One per-request nonce, shared by the template render (context processor) and the CSP
        # header (after_request) via the request-scoped ``g`` (L-4).
        nonce = getattr(g, "_csp_nonce", None)
        if nonce is None:
            nonce = secrets.token_urlsafe(16)
            g._csp_nonce = nonce
        return nonce

    def requires_auth(f):
        @functools.wraps(f)
        def decorated(*args, **kwargs):
            if session.get("authenticated"):
                if _session_generation_ok():
                    _ensure_csrf()
                    return f(*args, **kwargs)
                # The credential's generation moved (password changed/cleared, or the process
                # restarted) since this cookie was issued: it is no longer authenticated. Drop the
                # stale session and fall through to the Basic-auth challenge. The request carries no
                # Authorization header (just a cookie), so the fall-through returns a clean 401 and does
                # NOT drive the shared lockout (only a PRESENTED wrong credential counts, below).
                session.clear()
            ip = _client_ip()
            if not login_limiter.allow(ip):
                _audit_counted("web_auth_ratelimited")
                return Response("Too many attempts. Try again later.\n", 429)
            # The per-IP limiter above is kept in memory and starts again with the server, so
            # on its own it lets a program that restarts the server go on guessing. The count
            # below is kept in a file. It is the web login's own: failed sign-ins here do not
            # lock the unlock at the machine, and the access gate's failures do not lock this.
            lockout = web_lockout.status()
            if lockout["locked"]:
                _audit_counted("web_auth_locked", remaining=lockout["remaining_secs"])
                return Response(
                    f"Locked: too many failed attempts. Try again in {lockout['remaining_secs']}s.\n",
                    429,
                )
            auth = request.authorization
            # Verify AND read the generation from the SAME credential snapshot: a concurrent password
            # change can then never let the old password verify while a new generation is stamped (or
            # vice-versa). A None result means the credential did not verify.
            login_generation = creds.verify_generation(auth.username, auth.password) if auth else None
            if auth and login_generation is not None:
                web_lockout.record_success()
                # M-3: rotate the session + CSRF token at the auth boundary so any token an
                # attacker could have observed or seeded *pre-auth* is invalidated (session
                # fixation defense-in-depth — parity with the rest of the auth code).
                session.clear()
                session["authenticated"] = True
                session["user"] = auth.username
                session["csrf"] = new_csrf_token()
                session["cred_gen"] = login_generation
                _audit("web_auth_ok", user=auth.username)
                return f(*args, **kwargs)
            # Only a name and password that were presented and wrong are counted. A request with
            # no Authorization header is the browser's ordinary first step, or a link followed
            # from another site, and counting those would let anyone lock the login without a
            # single guess.
            if auth:
                web_lockout.record_failure()
            # What was typed as the name is recorded only when it is the name. Anything else may
            # be a password typed into the wrong box.
            named = bool(auth) and hmac.compare_digest(
                (auth.username or "").encode("utf-8"), creds.username.encode("utf-8"))
            _audit_counted("web_auth_fail", user=(creds.username if named else None),
                           presented=bool(auth))
            return Response(
                "Authentication required.\n",
                401,
                {"WWW-Authenticate": 'Basic realm="Cyber Controller"'},
            )

        return decorated

    def requires_csrf(f):
        @functools.wraps(f)
        def decorated(*args, **kwargs):
            token = request.headers.get("X-CSRF-Token")
            if not token:
                # _json_body() coerces a non-dict body (e.g. `[1]`) to {} so `.get("_csrf")` returns
                # None -> a clean 403, instead of AttributeError -> an ungraceful 500.
                token = _json_body().get("_csrf")
            if not csrf_valid(session.get("csrf"), token):
                _audit_counted("web_csrf_fail", path=request.path)
                abort(403)
            return f(*args, **kwargs)

        return decorated

    def requires_csrf_header(f):
        """CSRF for routes that read a RAW request body: validates ONLY the ``X-CSRF-Token`` header and never
        falls back to ``_json_body()`` (unlike ``requires_csrf``), so a missing/invalid token is rejected
        before the body is ever read or parsed. Same token mechanism; other callers keep ``requires_csrf`` and
        its body fallback unchanged."""
        @functools.wraps(f)
        def decorated(*args, **kwargs):
            if not csrf_valid(session.get("csrf"), request.headers.get("X-CSRF-Token")):
                _audit_counted("web_csrf_fail", path=request.path)
                abort(403)
            return f(*args, **kwargs)

        return decorated

    # ── Recon: scans run by the user's own Nmap or by the built-in scanner ────────────────────
    # A scan's thread is started through the work tracker, so closing the app knows a scan is
    # running and can name it. *recon* builds the service from that thread starter. Tests pass
    # one with stand-in engines.
    def _start_scan_thread(run, label):
        work.dispatch(
            lambda body: threading.Thread(target=body, name="recon-scan", daemon=True).start(),
            run, label)

    if recon is None:
        def recon(start_thread):
            from src.core import install
            from src.core.recon.scan_store import ScanStore
            from src.core.recon.service import ReconService

            return ReconService(ScanStore(install.recon_dir() / "scans"), start_thread=start_thread)

    recon_service = recon(_start_scan_thread)
    # A radio job sends through _send, the one gated send for every path, which is defined
    # further down and is there by the time anything can ask for it.
    recon_service.attach_boards(recon_boards.AppBoards(
        device_manager, lambda port, command: _send(port, command, False, origin=Origin.STEP),
        lambda: app.config.get("cc_hub")))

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
        starting=_starting_stoppable_work, local_only=bool(host_shell_loopback))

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

    def _dispatch_board(run, label, *, kind, target, relation="on"):
        with _start_lock:
            if _closing.is_set():
                abort(503)
            return work.dispatch(
                lambda go: threading.Thread(target=go, daemon=True).start(), run, label,
                must_finish=True, kind=kind, target=target, relation=relation)

    board_api.register(
        app, engine=flash_engine, emit=lambda event, payload: socketio.emit(event, payload),
        requires_auth=requires_auth, requires_csrf=requires_csrf, body=lambda: _json_body(),
        audit=_audit, load_settings=lambda: app_settings.load_settings(),
        limited=lambda: not cmd_limiter.allow(_client_ip()),
        known_port=lambda port: _known_port(port),
        release_port=lambda port: device_manager.close_connection(port),
        dispatch=_dispatch_board,
        local_only=bool(host_shell_loopback), behind_proxy=bool(trusted_proxy_ips))

    flash_list_api.register(app, requires_auth=requires_auth, profiles=profiles)

    diagnostics_api.register(
        app, requires_auth=requires_auth, requires_csrf=requires_csrf, audit=_audit,
        limited=lambda: not cmd_limiter.allow(_client_ip()),
        local_only=bool(host_shell_loopback), behind_proxy=bool(trusted_proxy_ips),
        gather=functools.partial(
            diagnostics_api.gathered, targets=target_pool.all,
            captures=capture_store.all if capture_store is not None else list,
            held_apart=capture_store.rows_held_apart if capture_store is not None else list,
            devices=device_manager.list_devices, credentials=creds,
            settings_file=app_settings.SETTINGS_PATH, environ=os.environ,
            ui="desktop" if desktop_token is not None else "web"))

    # What a board can do to a target. The hub is put on the app after it is made.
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
        danger_of=lambda line, port: _danger_of(line, port))

    # What the board an LxveNode relays runs, as a person says it.
    from src.ui.web import relay_api
    relay_api.register(
        app, hub=lambda: app.config.get("cc_hub"), requires_auth=requires_auth,
        requires_csrf=requires_csrf, body=lambda: _json_body(),
        known_port=lambda port: _known_port(port))

    # One intent to every capable board, each sent its own firmware's lines.
    from src.ui.web import broadcast_api
    broadcast_api.register(
        app, hub=lambda: app.config.get("cc_hub"), requires_auth=requires_auth,
        requires_csrf=requires_csrf, body=lambda: _json_body(), audit_command=_audit_command,
        limited=lambda: not cmd_limiter.allow(_client_ip()),
        known_ports=lambda ports: _known_ports(ports),
        load_settings=lambda: app_settings.load_settings(),
        confirmed=lambda data: _confirmed(data),
        confirm_body=lambda danger, text, error: _confirm_body(danger, text, error),
        gate_body=lambda port: _gate_body(port))

    # The arm gate of a board whose firmware gates its attacks. The lamp and the consent of a
    # send read it too.
    from src.core import arm_gate
    from src.ui.web import arm_api
    arm_api.register(
        app, dm=device_manager, requires_auth=requires_auth, requires_csrf=requires_csrf,
        body=lambda: _json_body(), audit=_audit,
        limited=lambda: not cmd_limiter.allow(_client_ip()),
        known_port=lambda port: _known_port(port), busy=flash_engine.is_port_busy,
        gated=lambda port: _gated(port))

    # Pages ask the SAFE lamp's state again when a board's word or the end of its connection
    # moves it. Time alone moves only its ages, and is owed no event.
    lamp_told: dict = {}
    lamp_lock = threading.Lock()

    def _lamp_boards() -> dict:
        # A board whose port went away may still be sending, so what was kept of it is named.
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

    def _watch_link(_port: str, conn) -> None:
        # A close forgets the board's word only after its link has said it ended, so this says
        # so whatever the end moved.
        conn.on_state_change(callbacks.guard(lambda _state: socketio.emit("safety_changed")))

    callbacks.register(device_manager.on_connection_opened,
                       device_manager.remove_connection_opened_callback, _watch_link)
    callbacks.register(lambda cb: event_bus.subscribe(arm_gate.SAID, cb),
                       lambda cb: event_bus.unsubscribe(arm_gate.SAID, cb),
                       lambda _topic, _payload: _lamp_moved())

    from src.core import mesh_messages

    # One message list for the app. It hears the hub's decoded text until the app closes.
    heard = mesh_api.register(
        app, hub=lambda: app.config.get("cc_hub"), requires_auth=requires_auth,
        requires_csrf=requires_csrf, now=time.time, store=mesh_messages.MeshMessages(),
        device_manager=device_manager, emit=lambda event, payload: socketio.emit(event, payload),
        body=lambda: _json_body(), audit=_audit,
        limited=lambda: not cmd_limiter.allow(_client_ip()),
        known_port=lambda port: _known_port(port))
    callbacks.register(lambda cb: event_bus.subscribe("mesh.text", cb),
                       lambda cb: event_bus.unsubscribe("mesh.text", cb), heard)

    # A sink that only takes records (a test's stand-in) is no log that can be shown.
    activity_api.register(
        app, requires_auth=requires_auth, requires_csrf=requires_csrf,
        trail=audit if isinstance(audit, AuditTrail) else None,
        local_only=bool(host_shell_loopback), behind_proxy=bool(trusted_proxy_ips))

    logs_api.register(app, requires_auth=requires_auth, requires_csrf=requires_csrf, audit=_audit)

    # ── async "Get tools" job service (owner-bound, polling) ──────────────────────────────────────────
    # One shared registry per app instance; a process-local HMAC key so the owner discriminator never
    # leaves this process and is not derivable from anything a client sends.
    from src.core import tool_jobs as _tool_jobs
    _tool_job_registry = _tool_jobs.JobRegistry()
    _tool_job_owner_key = secrets.token_bytes(32)
    _TOOL_JOB_OWNER_DOMAIN = b"cc.tooljobs.owner.v1"

    def _tool_job_owner() -> "str | None":
        """An opaque owner discriminator bound to THIS authenticated session (its CSRF token) and the
        credential generation it was stamped with, via HMAC over a process-local key. A page refresh with
        the same cookie keeps ownership; a separate login (new CSRF token) or a rotated generation does not.
        Never derived from the request body; returns None if the session isn't valid so the route 401s. The
        raw CSRF/key never leave this process — only the digest enters the registry."""
        csrf_token = session.get("csrf")
        cred_gen = session.get("cred_gen")
        if not isinstance(csrf_token, str) or not csrf_token or not _session_generation_ok():
            return None
        msg = json.dumps([_TOOL_JOB_OWNER_DOMAIN.decode(), csrf_token, str(cred_gen)]).encode("utf-8")
        return hmac.new(_tool_job_owner_key, msg, hashlib.sha256).hexdigest()

    def _make_enable_worker(pack, lease):
        """Build the job worker for a bundled enable: it BORROWS the queue-time destination lease, streams
        log lines to the job, bridges the registry's JobCancelled at the commit boundary to the bundle
        layer's ToolCancelled (B1), and maps the typed EnableOutcome back to the registry's contract —
        cancelled -> JobCancelled, failed -> a plain error (=> FAILED), succeeded -> the typed envelope."""
        from src.core import tool_bundle

        def worker(emit, should_cancel, begin_commit):
            def on_line(line):
                emit("", None, None, str(line))   # a log line; phase/counters left unchanged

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
        """Build the job worker for an async tool DOWNLOAD over the accepted staged transaction: BORROWS the
        queue-time lease, streams log lines + byte progress (phase 'download', completed/total bytes), bridges
        JobCancelled -> ToolCancelled at the commit boundary (B1), and maps the outcome — ToolCancelled ->
        JobCancelled (cancelled), RuntimeError -> FAILED, success -> the download envelope. install_tool
        verifies with the spec's integrity anchor (sha256 > sha1 > size), so verification_method names what
        ACTUALLY ran — never 'sha256' for a size-only check."""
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
        """The names of *ports* that are a registered device port OR a live, currently-present
        serial port. The system's ports are listed once, and only when a name is not registered.

        The Flash page dropdown is built from a LIVE ``scan_ports()`` enumeration, but a device that was
        already plugged in when the server started is NEVER hot-plug-registered (HotPlugMonitor seeds it
        into its ``_known_ports`` set without ``add_device``-ing it), so the registry alone would reject
        the very port the user just selected — /api/flash would 400 every visible port. We therefore
        also accept any port present in a fresh scan (the same source the page renders from). This still
        rejects a port that does not physically exist, so it is not an accept-all gate.
        """
        named = set(ports)
        known = named & {d.port for d in device_manager.list_devices()}
        if known == named:
            return known
        return known | (named & {d.port for d in device_manager.scan_ports()})

    def _devices_for_display() -> list:
        """Registered devices, merged with any live-scanned port not yet in the registry.

        A device already plugged in at startup is never hot-plug-registered, so the raw registry is
        empty and /devices reads 'No devices detected' even with hardware attached — leaving the user no
        way to open a connection (and, downstream, the whole serial-command surface unreachable). Showing
        the live-scanned ports too gives every present device a Connect action. A registered entry (which
        carries live connection state) always wins over the fresh scan Device for the same port.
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
        # CSP (L-4): script-src uses a per-request nonce instead of 'unsafe-inline', so the inline
        # <script> blocks (each tagged nonce="{{ csp_nonce }}") run while ANY injected/inline
        # script without the nonce is blocked — a real backstop behind the textContent rendering,
        # and the reason all former inline on*= handlers were moved into nonce'd scripts. A
        # browser that honors the nonce ignores 'unsafe-inline' entirely. style-src keeps
        # 'unsafe-inline' (no script execution there; styles are static/Jinja-escaped).
        nonce = _csp_nonce()
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            # No external script origin: the Socket.IO client is vendored + served same-origin, so
            # script-src is now 'self' + the per-request nonce only (cdnjs removed — tighter, and the
            # web remote no longer breaks offline or if a CDN is compromised).
            f"script-src 'self' 'nonce-{nonce}'; "
            "style-src 'self' 'unsafe-inline'; "
            "connect-src 'self' ws: wss:; "
            "img-src 'self' data:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
            # The page posts only to itself, so a form that markup ever slipped in cannot send
            # what a person types to another host.
            "form-action 'self'"
        )
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    # ── Event bus wiring ────────────────────────────────────────────

    def _observe_tail(payload: dict) -> None:
        # Feed tail/follower detection from personal/mobile discoveries only (BLE + client stations);
        # a stationary AP is never a tail. Awareness-only — observe() just records a sighting.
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
        socketio.emit("target_discovered", payload)
        _observe_tail(payload)

    def _on_target_updated(_topic: str, payload: dict) -> None:
        # A RE-SIGHTING (target.updated) is exactly what tail detection needs — a device seen across time
        # windows. Observing only target.added gave at most one sighting per device, so the tracker (which
        # needs a device across >=2 of the last 4 windows) could never flag a follower.
        _observe_tail(payload)

    def _on_device_connected(device) -> None:
        socketio.emit("device_connected", device.to_dict())

    def _on_device_disconnected(device) -> None:
        socketio.emit("device_disconnected", device.to_dict())

    callbacks.register(lambda cb: event_bus.subscribe("target.added", cb),
                       lambda cb: event_bus.unsubscribe("target.added", cb), _on_target_added)
    callbacks.register(lambda cb: event_bus.subscribe("target.updated", cb),
                       lambda cb: event_bus.unsubscribe("target.updated", cb), _on_target_updated)
    callbacks.register(device_manager.on_device_connected,
                       device_manager.remove_device_connected_callback, _on_device_connected)
    callbacks.register(device_manager.on_device_disconnected,
                       device_manager.remove_device_disconnected_callback, _on_device_disconnected)

    # ── Page routes ─────────────────────────────────────────────────

    @app.route("/")
    @requires_auth
    def index():
        return redirect("/reform")

    def _gauge_ctx() -> dict[str, Any]:
        """Server-render seed for the reform Dashboard's System Health gauges. The reform.js poller
        refreshes the same fields every 5s from /api/system-health; this is just the first paint so
        the page is never momentarily blank."""
        from src.core.health_monitor import HealthMonitor

        def _color(v: float | None, invert: bool = False) -> str:
            # High is bad for CPU/RAM/disk; for battery it's inverted (a full battery is good).
            if v is None:
                return "var(--dim)"
            bad = (100 - v) if invert else v
            if bad < 60:
                return "var(--green)"
            if bad < 85:
                return "var(--yellow)"
            return "var(--red)"

        s = HealthMonitor.get_system_health()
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
            "gps": s.get("gps_fix", False),
        }

    def _selected_caps(dev: Any) -> list[str]:
        """The connected device's self-reported runtime capabilities, upper-cased for the cap chips
        (WIFI/BLE/GPS/SD…). Empty until the firmware speaks a device_info — honest, not invented."""
        if dev is None:
            return []
        caps = getattr(dev, "runtime_capabilities", None) or ()
        return sorted(str(c).upper() for c in caps)

    def _selected_detail(dev: Any) -> str:
        """One identity/telemetry line for the Selected Device card — board/chip · fw · ui · ops ·
        heap, present keys only. Mirrors the Qt Operate tab's formatter so both read identically."""
        if dev is None:
            return ""
        t = getattr(dev, "telemetry", {}) or {}
        parts: list[str] = []
        ident = "/".join(str(t[k]) for k in ("board", "chip") if t.get(k))
        if not ident:
            ident = getattr(dev, "detected_chip", "") or ""
        if ident:
            parts.append(ident)
        if t.get("fw"):
            parts.append(f"fw {t['fw']}")
        if t.get("ui"):
            parts.append(f"ui {t['ui']}")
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
    def desktop_auth():
        # A forwarded header never turns a remote peer into the local desktop. launch_web also
        # refuses any non-loopback bind carrying a bootstrap holder, including an opted-in LAN bind.
        if not gate_api.from_loopback():
            abort(404)
        result = _desktop_bootstrap.consume(str(request.args.get("token", "")))
        if result is BootstrapResult.ABSENT:
            abort(404)  # inert for the LAN web server — never a network auth bypass
        if result is not BootstrapResult.CONSUMED:
            _audit_counted("desktop_auth_fail")
            abort(403)
        session.clear()
        session["authenticated"] = True
        session["user"] = "cc-desktop"
        session["csrf"] = new_csrf_token()
        # Stamp the live generation so this bootstrap session is revoked by a later password change/clear
        # and does not survive a restart — the one-time token is already consumed, so this is not a
        # reusable bypass. A restart mints a new token AND a new generation, forcing a fresh bootstrap.
        session["cred_gen"] = creds.generation
        _audit("desktop_auth_ok")
        return redirect("/reform")

    @app.route("/reform")
    @requires_auth
    def reform_page():
        # Ace's approved mockup, served from CC's own core (GUI-stack pivot, Phase-1 proof). The
        # DEVICE Dashboard is wired to live data here; the other surfaces render the mockup as a
        # design preview and get the same wiring in the Phase-2 port.
        devices = _devices_for_display()
        selected = next((d for d in devices if d.connected), None)
        stored = app_settings.load_settings()
        return render_template(
            "reform.html",
            devices=devices,
            device_count=len(devices),
            selected=selected,
            sel_caps=_selected_caps(selected),
            sel_detail=_selected_detail(selected),
            targets=[t.to_dict() for t in target_pool.all()],
            target_count=target_pool.count,
            sys=_gauge_ctx(),
            flash=_flash_rows(profiles=profiles),
            simple_depth=stored["interface"]["mode"] == "simple",
            first_run_due=safety.needs_first_run_disclaimer(stored),
            first_run_text=safety.legal_disclaimer_text(),
            ui="desktop" if desktop_token is not None else "web",
        )

    @app.route("/api/system-health")
    @requires_auth
    def api_system_health():
        from src.core.health_monitor import HealthMonitor

        return jsonify(HealthMonitor.get_system_health())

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
        except ValueError as exc:  # invalid bbox range from the query builder — clean 400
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
        """Antenna length calculator — pure math, no device I/O, transmits nothing. GET ?freq=433MHz (or
        ?freq=433&unit=mhz), optional ?vf=0.95 velocity factor. Returns wavelength + element lengths
        (full/5-8/half/quarter/eighth) in metric + imperial. Ready for a GUI card; UI layout comes later."""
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
        """Bundled offline world outline as application/geo+json. Coarse orientation only:
        no streets, navigation, or location. Delegates to the read-only bundled-asset helper."""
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
        """Normalize a locally-selected AntiHunter ``incidents.jsonl`` upload into the accepted default-redacted
        report. Header-only CSRF (never reads the body to find a token). Reads only the request BYTES (never a
        client path), bounded to a route-specific 2 MiB via a raw ``wsgi.input`` read that does NOT widen the
        global request cap and never touches ``request.get_data``/``.stream``/``.data``/``.form``. The declared
        length is parsed from the raw ``CONTENT_LENGTH`` (an invalid/negative declaration -> 411, not a
        framework-normalized 0). Returns the ``export_bytes`` projection with ``no-store``. Sends nothing,
        persists nothing, touches no device."""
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
        """Summarize pasted SigMF ``.sigmf-meta`` text for the Offline Data view. Header-only CSRF (never
        reads the body to find a token). Reads only the request BYTES (never a client path), bounded to the
        accepted parser's 262144-byte cap via a raw ``wsgi.input`` read that does not widen the global
        request cap and never touches ``request.get_data``/``.stream``/``.data``/``.form``. The declared
        length is parsed from the raw ``CONTENT_LENGTH`` (invalid/negative -> 411). Runs the accepted
        ``summarize_sigmf_metadata`` on the bounded bytes and returns its JSON result with ``no-store``.
        Sends nothing, persists nothing, opens no file, touches no device."""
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
        """One CACHED offline raster tile as its content-sniffed PNG/JPEG; 204 uncached, 404 unknown
        provider, 400 out-of-range coordinate, 502 unusable cached content. Read-only, no
        network."""
        return map_cache_api.tile_response(provider, z, x, y)

    @app.route("/api/analyzers")
    @requires_auth
    def api_analyzers():
        return jsonify(analyzers.snapshot())

    @app.route("/api/ble-history")
    @requires_auth
    def api_ble_history():
        """Bounded, read-only view of the in-memory BLE-history journal (opt-in
        ``ble_history.mode=memory``; default disabled, never on disk). GET only, authenticated,
        never cached. Reads the journal only -- never starting, flushing, closing, clearing, or
        exporting it, and never turning a row into a Target/action. Query: ``?cursor=<opaque>``
        and ``?limit=<1..256>``; a duplicate or unknown query param is a 400 before any journal
        access. Outcomes map to 200 (rows / disabled), 400 (bad cursor or limit), 410 (a cursor
        of an earlier run: the app started again or the history was cleared since), 503
        (unavailable/unsupported-persistent/start-failed/missing)."""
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

    @app.route("/api/nodes-status")
    @requires_auth
    def api_nodes_status():
        """Provisioned-node status for the reform Mesh card. Fails CLOSED: a locked/unreadable vault
        returns unlocked=false with no rows, and list_rows() is already key-redacted, so no key byte
        can reach the response on any path."""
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
            # Per-tool status for the "Get tools" panel: present?/where-from/can CC fetch it/how-to.
            "availability": [
                {"tool": a.tool, "present": a.present, "source": a.source,
                 "can_autofetch": a.can_autofetch, "guidance": a.guidance}
                for a in tool_availability()
            ],
            # Bundled encrypted packs — the DESIGN path (offline, no unreliable vendor fetch). Enable
            # unpacks one into the tools dir; on Windows that dir needs a one-time Defender exclusion
            # (below) or the extracted PUA binary is re-quarantined.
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
            # R2: another op (e.g. a queued async job) holds this destination — a 409 conflict, not a 502.
            return jsonify({"ok": False, "tool": tool,
                            "error": "an install for this tool is already running"}), 409
        except Exception as exc:  # noqa: BLE001 — surface the honest failure to the panel, install nothing
            return jsonify({"ok": False, "tool": tool, "error": str(exc), "log": log_lines}), 502
        return jsonify({"ok": True, "tool": tool, "path": exe, "log": log_lines})

    @app.route("/api/qflipper")
    @requires_auth
    def api_qflipper():
        """qFlipper availability for the Flipper card: is the headless CLI present (and where from),
        is a GUI installed, and the control ops CC can drive. CC provisions qFlipper on demand rather
        than bundling the 65 MB Qt app into the installer."""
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
        """Provision qFlipper (download the official portable build, verify SHA-256, extract) into CC's
        tools dir. Windows-only auto-provision; elsewhere it returns the honest install guidance. This
        is the user's explicit consent to the ~65 MB download — nothing is fetched without this click."""
        from src.core import qflipper_tool
        _audit("qflipper_install", user=session.get("user"))
        log_lines: list[str] = []
        try:
            cli = qflipper_tool.provision_qflipper(on_line=lambda line: log_lines.append(str(line)))
        except Exception as exc:  # noqa: BLE001 — surface the honest failure, install nothing
            return jsonify({"ok": False, "error": str(exc), "log": log_lines}), 502
        return jsonify({"ok": True, "cli": cli, "log": log_lines})

    @app.route("/api/qflipper/control", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_qflipper_control():
        """Run one qFlipper-cli device-management op on a connected Flipper: update (official firmware),
        backup / restore (internal storage), erase, wipe. Destructive ops (erase/wipe, and update which
        overwrites custom firmware) require ``confirm: true``. qFlipper-cli finds the Flipper over USB
        itself, so no COM port is passed. Never reports success on a no-op."""
        from src.core import flash_core, qflipper_tool
        data = _json_body()
        op = str(data.get("op", "")).strip()
        meta = qflipper_tool.CONTROL_OPS.get(op)
        if meta is None:
            return jsonify({"error": f"unknown qFlipper op: {op or '(none)'}"}), 400
        tools = qflipper_tool.find_qflipper()
        if not tools.cli:
            return jsonify({"error": "qFlipper-cli not installed — use Get qFlipper first"}), 409
        needs_confirm = meta["destructive"] or op == "update"
        if needs_confirm and data.get("confirm") is not True:
            return jsonify({"error": "confirm required", "needs_confirm": True,
                            "warning": meta["help"]}), 428
        cli = tools.cli
        if op == "update":
            argv = qflipper_tool.build_official_update_argv(cli, str(data.get("channel") or "release"))
        elif op in ("backup", "restore"):
            path = str(data.get("path") or "").strip()
            if not path:
                return jsonify({"error": f"{op} needs a folder path"}), 400
            argv = (qflipper_tool.build_backup_argv(cli, path) if op == "backup"
                    else qflipper_tool.build_restore_argv(cli, path))
        elif op == "erase":
            argv = qflipper_tool.build_erase_argv(cli)
        else:  # wipe
            argv = qflipper_tool.build_wipe_argv(cli)
        _audit("qflipper_control", user=session.get("user"), op=op)
        log_lines: list[str] = []
        said: list[str] = []

        def capture(line: str) -> None:
            said.append(line)
            log_lines.append(str(line))

        run = flash_core.stream_result(flash_core._run_stream(argv, capture, result=True), said)
        outcome = flash_core.tool_ended(run.code, cli, seen_gone=run.seen_gone)
        if not outcome.ok:
            log_lines.append(f"[error] {outcome.message}")
        return jsonify({"ok": outcome.ok, "op": op, "rc": run.code, "log": log_lines})

    @app.route("/api/rayhunter")
    @requires_auth
    def api_rayhunter():
        """Orbic RC400L / rayhunter status for the Cellular card: whether CC has the installer, whether
        the daemon is reachable + running (via its :8080 API), and whether a subnet collision is in the
        way. rayhunter is a headless daemon — nothing shows on the Orbic's own screen; capture also needs
        a (deactivated) SIM."""
        from src.core.backends import adb_backend
        admin_ip = request.args.get("admin_ip", "192.168.1.1")
        if not adb_backend._valid_ipv4(admin_ip):
            return jsonify({"error": "admin_ip must be an IPv4 address"}), 400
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
    def api_rayhunter_install():
        """Install rayhunter on the Orbic RC400L via the official network installer (provisioning it
        first if needed). Auth+CSRF gated; the admin password is used but never logged. This modifies
        the hotspot (installs a daemon + reboots) — the caller submitting it is the authorization."""
        from src.core.backends import adb_backend
        data = _json_body()
        pw = str(data.get("admin_password", ""))
        if not pw:
            return jsonify({"error": "admin_password is required (the Orbic's WiFi/admin password)"}), 400
        admin_ip = str(data.get("admin_ip") or "192.168.1.1")
        if not adb_backend._valid_ipv4(admin_ip):
            return jsonify({"error": "admin_ip must be an IPv4 address"}), 400
        admin_user = str(data.get("admin_username") or "admin")
        # Warn (don't block) on the subnet collision that makes the install hit the wrong 192.168.1.1.
        conflict = adb_backend.orbic_subnet_conflict(admin_ip)
        _audit("rayhunter_install", user=session.get("user"), admin_ip=admin_ip)  # never the password
        log_lines: list[str] = []
        if conflict.get("conflict"):
            log_lines.append(
                "[warn] another network shares the Orbic's subnet (" + ", ".join(
                    conflict.get("other_ifaces") or [])
                + "); if the install can't log in, disconnect it or run CC as administrator.")
        rc = adb_backend.install_orbic_network(
            pw, lambda ln: log_lines.append(str(ln)), admin_ip=admin_ip, admin_username=admin_user)
        return jsonify({"ok": rc == 0, "rc": rc, "conflict": conflict, "log": log_lines})

    @app.route("/api/rayhunter/snapshot")
    @requires_auth
    def api_rayhunter_snapshot():
        """Read-only Rayhunter live snapshot (Phase 1): the three honest indicators — transport, recording
        state, version/storage/battery — read from a running daemon at a validated local address. Never
        an arbitrary URL; no redirects; bounded reads. A reachable daemon is NOT a 'safe' verdict, and
        warning counts (Phase 2) come from a parsed report, not from this."""
        from src.core import rayhunter_monitor
        admin_ip = request.args.get("admin_ip", "192.168.1.1")
        from src.core.backends import adb_backend
        if not adb_backend._valid_ipv4(admin_ip):
            return jsonify({"error": "admin_ip must be an IPv4 address"}), 400
        stats = rayhunter_monitor.fetch_json(admin_ip, "/api/system-stats")
        manifest = rayhunter_monitor.fetch_json(admin_ip, "/api/qmdl-manifest")
        analysis = rayhunter_monitor.fetch_json(admin_ip, "/api/analysis")
        return jsonify(rayhunter_monitor.build_snapshot(stats, manifest, analysis))

    def _rayhunter_report(admin_ip, name):
        """Shared: validate address, fetch the manifest, fetch+parse the named report. Returns
        (parsed, manifest, error_response_or_None)."""
        from src.core import rayhunter_monitor
        from src.core.backends import adb_backend
        if not adb_backend._valid_ipv4(admin_ip):
            return None, None, (jsonify({"error": "admin_ip must be an IPv4 address"}), 400)
        if not name or not rayhunter_monitor._valid_report_name(name):
            return None, None, (jsonify({"error": "invalid report name"}), 400)
        manifest = rayhunter_monitor.fetch_json(admin_ip, "/api/qmdl-manifest")
        parsed = rayhunter_monitor.fetch_report(admin_ip, name, manifest=manifest)
        if parsed is None:
            return None, manifest, (jsonify({"error": "report unavailable (unreachable, unknown name, "
                                             "or over budget)"}), 502)
        return parsed, manifest, None

    @app.route("/api/rayhunter/report")
    @requires_auth
    def api_rayhunter_report():
        """Read-only: fetch + parse ONE analysis report by name (validated against the manifest). Returns
        the bounded summary + events; warning counts come from the parsed rows, honestly labeled."""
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
        from datetime import datetime, timezone

        from src.core import rayhunter_monitor
        from src.version import __version__
        admin_ip = request.args.get("admin_ip", "192.168.1.1")
        name = request.args.get("name", "")
        detailed = request.args.get("detailed", "").lower() in ("1", "true", "yes")
        parsed, _manifest, err = _rayhunter_report(admin_ip, name)
        if err:
            return err
        stats = rayhunter_monitor.fetch_json(admin_ip, "/api/system-stats")
        snapshot = rayhunter_monitor.build_snapshot(stats, _manifest, None)
        exported_at = datetime.now(timezone.utc).isoformat()
        export = rayhunter_monitor.build_report_export(
            snapshot, parsed, cc_version=__version__, exported_at=exported_at,
            selected_recording=name, include_detailed=detailed)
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
            # R2: an async job (or another op) holds this destination — report the conflict as 409, not a 500.
            return jsonify({"ok": False, "error": "an install for this tool is already running"}), 409
        # 200 even on a non-fatal enable failure (e.g. Defender quarantine): the honest message is the
        # point of the panel, so the UI shows it via .then rather than losing it in a reject.
        return jsonify({"ok": ok, "tool": pack.tool, "message": msg, "log": log_lines})

    # ── async Get-tools job routes (owner-bound, polling; consumed by tool_jobs_client.js) ────────────
    # The sync routes above stay during the additive UI transition. Async paths reserve the destination
    # admission at QUEUE time and release it via the registry finalizer on every terminal outcome.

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
            lease = tool_bundle.acquire_destination(dest)     # admission held from queue time
        except tool_bundle.DestinationBusy:
            return jsonify({"error": "an install for this tool is already running"}), 409
        # R-DL5-P: parity with the install route — every fallible post-acquisition step (_audit, worker
        # construction, the runtime reservation, and registry dispatch) runs under cleanup ownership, and the
        # finally gates on the registry's explicit ownership token rather than on 'did start() return'. Once
        # start() registers the job (carrying finish_job), the finalizer owns cleanup on EVERY exit — including
        # a re-raised control exception from an already-entered worker (R-DL6) — so releasing here would
        # double-free. Only a JobConflict / a failure before registration leaves the lease for us to release.
        ownership = _tool_jobs.DispatchOwnership()
        release_work = None
        try:
            _audit("crack_enable_bundled_async", user=session.get("user"), tool=pack.tool)
            worker = _make_enable_worker(pack, lease)
            release_work = work.reserve(f"{pack.tool} enable")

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
        """Start an async tool DOWNLOAD+install job over the staged transaction. 202 {job_id}; 400 unknown or
        non-auto-installable tool; 422 unsupported archive shape (e.g. .7z); 409 destination busy; 503 launch
        failure. Reserves runtime work at queue time; one idempotent finalizer releases BOTH the destination
        admission and the runtime reservation on every terminal outcome — same ownership as bundled enable."""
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
        # R-DL5/R-DL6: EVERY fallible step after acquiring the destination — _audit, worker construction and
        # the runtime reservation — is inside cleanup ownership, so a control exception from any of them (not
        # just registry dispatch) releases the not-yet-transferred admission + reservation. The finally gates
        # on the registry's explicit ownership token, NOT on 'did start() return': once start() has registered
        # the job (carrying finish_job), the job's finalizer owns cleanup on EVERY exit — including a re-raised
        # control exception from an already-ENTERED worker (R-DL6) and a not-entered launch failure start()
        # finalized itself. Releasing here in those cases would double-free an entered worker's resources.
        ownership = _tool_jobs.DispatchOwnership()
        release_work = None
        try:
            _audit("crack_install_tool_async", user=session.get("user"), tool=tool)
            worker = _make_install_worker(spec, lease)
            release_work = work.reserve(f"{spec.tool} install")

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
                # The registry never took ownership of finish_job (a JobConflict, or a failure before the job
                # was registered). Release what we acquired here — a control exception re-raises through this
                # finally after the release, so it can't strand the destination or the runtime work.
                if release_work is not None:
                    release_work()
                tool_bundle.release_destination(lease)
        return jsonify({"job_id": job_id}), 202

    @app.route("/api/crack/job/<job_id>", methods=["GET"])
    @requires_auth
    def api_crack_job_status(job_id):
        """Owner-scoped job snapshot. 200 the snapshot (log trimmed to the client's 200-line window); 404
        for an unknown or foreign job (indistinguishable)."""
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
        """Owner-scoped result via one atomic status+result snapshot (so a prune can't split them). 404
        unknown/foreign; 409 owned-but-not-succeeded (finite state in body); 200 the typed envelope, or the
        explicit metadata-unavailable fallback when a completed op's metadata couldn't be retained."""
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
        # succeeded, but the envelope was dropped by the registry's bounding — preserve the success honestly
        return jsonify({"state": "succeeded", "result_status": "unavailable",
                        "error_code": "result_metadata_unavailable"}), 200

    @app.route("/api/crack/job/<job_id>/cancel", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_crack_job_cancel(job_id):
        """Request cooperative cancellation. 200 {cancel_requested}: true = the flag was set on a still-
        cancellable job (NOT proof it stopped — status must reach cancelled); false = too late. 404 unknown/
        foreign."""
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
        for raw in paths[:64]:   # bound the work; a real BYO set is a handful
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
        is shown on this loopback UI only once a capture has actually been cracked."""
        if capture_store is None:
            return jsonify({"captures": []})

        def _hhmm(dt: Any) -> str:
            try:
                return dt.strftime("%H:%M")
            except Exception:  # noqa: BLE001 — a bad/absent timestamp just renders blank
                return ""

        from src.core import crack_pipeline
        out = []
        for c in capture_store.all():
            # "crackable from here" = an inline line the cracker reads. The board's path is
            # the board's words: asking this computer about it can sign the person in to a
            # host it names.
            crackable = bool(crack_pipeline.hashline_from_capture(c))
            out.append({
                "key": c.key,
                "ssid": c.ssid or "",
                "bssid": c.bssid or "",
                "type": "PMKID" if c.capture_type == "pmkid" else "handshake",
                "source": c.device_source or "",
                "captured": _hhmm(c.captured_at),
                "crack_status": c.crack_status,
                "password": c.password if c.crack_status == "cracked" else "",
                # A recovered key that is not text: its bytes in hex, and "password" is empty.
                "password_hex": c.password_hex if c.crack_status == "cracked" else "",
                # The network the key was recovered for: the capture's name may be another.
                "cracked_ssid": c.cracked_ssid if c.crack_status == "cracked" else "",
                # Other recovered keys kept beside it, each with the network name of its row.
                "other_keys": capture_store.other_keys(c.key),
                "crackable": crackable,
            })
        return jsonify({"captures": out, **capture_store.state()})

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
        # A delete that was not saved is back when the app starts again: the answer says so.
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
        # Route every string cell through the SAME formula-injection-safe field encoder the target/
        # wardrive CSV exporters use (OWASP CSV Injection): an attacker controls the SSID, so a
        # value like ``=HYPERLINK(...)`` must be neutralized before it opens in a spreadsheet.
        # _csv_field also does comma/quote/newline quoting, so rows are built by join (not writer)
        # to avoid double-quoting — mirrors src/core/target_export.py.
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
    @requires_auth
    @requires_csrf
    def api_wardrive_upload():
        """Upload a WigleWifi CSV the operator already has on disk to WiGLE. The survey itself still needs a
        connected GPS device (there's no web survey backend), so this is the "I already exported a CSV, send
        it" path — not a live survey. Credential-gated: nothing leaves the box until a WiGLE token is set in
        Settings, and the target is wardrive_upload's one fixed HTTPS endpoint (no user-supplied URL, so it's
        not an SSRF surface). Neither the token nor the file bytes are ever echoed back — only WiGLE's
        transid/message."""
        from src.core import wardrive_upload
        data = _json_body()
        path = str(data.get("path", "")).strip()
        if not path:
            return jsonify({"error": "path is required — pick a WiGLE CSV first"}), 400
        if not os.path.isfile(path):
            return jsonify({"error": "that file doesn't exist (or isn't a file)"}), 400
        token = str(app_settings.load_settings().get("uploads", {}).get("wigle_token", "")).strip()
        if not wardrive_upload.is_configured(token):
            return jsonify({"error": "no WiGLE token set — add it in Settings ▸ Wardrive uploads first"}), 400
        _audit("wardrive_upload", user=session.get("user"))
        try:
            res = wardrive_upload.upload_csv(path, token, provider="wigle",
                                             donate=bool(data.get("donate", False)))
        except wardrive_upload.UploadError as exc:
            # The message is WiGLE's own rejection / an offline/credential error — safe to show, no secret in it.
            return jsonify({"ok": False, "error": str(exc)}), 502
        return jsonify({"ok": True, "transid": res.get("transid", ""),
                        "message": res.get("message", "uploaded")})

    # One crack at a time. The flag is read by the worker's should_stop and guarded by the lock; a UI can
    # only ever have one run in flight (409 otherwise), so we don't track per-run identity.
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
        untouched; this recovers a key the operator affirms they own or are authorized to test."""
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
        # A crack runs from the inline line only, written to a file of its own. The board's
        # path is the board's words: asking this computer about it can sign the person in to
        # a host it names.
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
            # The capture is looked up again under the lock a delete takes: one deleted since
            # the lookup above is not cracked.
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
                # Dispatch on the chosen backend. native = CC's pure-Python cracker (cooperative
                # stop); hashcat is an external engine (killed on stop via on_proc).
                if engine == "hashcat":
                    tools = crack_pipeline.detect_tools()
                    res = crack_pipeline.run_hashcat(hash_file, wordlist, _emit, tools=tools,
                                                     on_proc=_register_proc)
                else:  # native (default)
                    res = crack_pipeline.run_native(
                        hash_file, wordlist, _emit, bssid=rec.bssid,
                        should_stop=lambda: _crack_run["stop"])
                tree_seen_gone = res.tree_seen_gone
                if not tree_seen_gone:
                    res = crack_pipeline.with_retained_hash_file(res, hash_file)
                if res.cracked:
                    capture_store.mark_cracked(key, res.password, res.detail, wordlist,
                                               password_hex=res.password_hex, ssid=res.ssid)
                    shown = crack_pipeline.recovered_key_text(res.password, res.password_hex)
                    _emit(f"RECOVERED -> {res.ssid or rec.ssid}: {shown}")
                    socketio.emit("crack_done", {"cracked": True, "key": key,
                                                 "ssid": res.ssid or rec.ssid, "password": res.password,
                                                 "password_hex": res.password_hex,
                                                 "detail": res.detail})
                else:
                    _emit(f"[done] {res.detail or 'key not in wordlist'}")
                    socketio.emit("crack_done", {"cracked": False, "key": key, "detail": res.detail})
            except Exception as exc:  # noqa: BLE001 — surface honestly to the log, never fake a result
                _emit(f"[error] {exc}")
                socketio.emit("crack_done", {"cracked": False, "key": key, "detail": str(exc)})

        release_work = work.reserve("crack")

        def _end_crack() -> None:
            # Once when the worker ends, or when it could not be started: either way the next
            # crack can start. An unseen tool tree may still be reading the line's file.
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

    @app.route("/api/gate-status")
    @requires_auth
    def api_gate_status():
        """The access gate's state for the SETTINGS card: what the command line prints, from the
        same function. It holds no password, key or verifier byte. A state that cannot be read
        is an error here, never a gate that looks unconfigured."""
        from src.security import access_gate
        try:
            state = access_gate.gate_state()
        except Exception:
            log.exception("gate-status read failed")
            return jsonify({"error": "The access gate's state could not be read."}), 503
        return jsonify({**state, "configured": state["state"] == "configured"})

    # ── SETTINGS: live read + owner write-back to the real settings store ──
    # The reform SETTINGS surface reads and writes ~/.cyber-controller/settings.json via the same
    # src.config.settings store the desktop app uses (deep-merge + atomic 0600 write). Secrets never
    # cross the wire in the clear: the WiGLE token is exposed ONLY as a "set" boolean, and a write
    # skips the token unless the client sends a real new value (not the masked placeholder).
    from src.core import safety

    _SETTINGS_BAUDS = (9600, 115200, 230400, 460800, 921600)
    _SERIAL_BAUDS = (9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600)

    def _settings_public(s: dict) -> dict:
        """A secret-free projection of the settings the reform surface shows."""
        return {
            "serial": {"default_baud": s["serial"]["default_baud"]},
            "flash": {"flash_baud": s["flash"]["flash_baud"]},
            "interface": {"mode": s["interface"]["mode"],
                          "theme": s["interface"]["theme"]},
            "updates": {"enabled": s["updates"]["enabled"]},
            "safety": {
                "confirm_dangerous": s["safety"]["confirm_dangerous"],
                "suppress_all_warnings": s["safety"]["suppress_all_warnings"],
                "identify_on_connect": s["safety"].get("identify_on_connect") is True,
            },
            "security": {"secure_container": s["security"]["secure_container"]},
            "vault": {"dir": s["vault"]["dir"]},
            # secret → boolean only; the token value itself never leaves the host.
            "uploads": {"wigle_token_set": bool(s["uploads"]["wigle_token"])},
        }

    def _with_problem(body: dict, *, changed: bool = False) -> dict:
        """*body*, with what a person is told when the settings could not be read or opened."""
        problem = app_settings.problem()
        if problem:
            body["problem"] = problem
            if changed and not app_settings.last_change_written():
                body["run_only"] = True
        return body

    @app.route("/api/settings")
    @requires_auth
    def api_settings_get():
        """Live settings for the reform SETTINGS surface (secret-free). GET only, no mutation."""
        return jsonify(_with_problem(
            {"ok": True, "settings": _settings_public(app_settings.load_settings())}))

    @app.route("/api/settings", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_settings_post():
        """Owner write-back for the reform SETTINGS surface. Whitelists + validates each
        field, merges onto the current settings, then persists atomically. ``{"reset": true}``
        restores defaults. Out-of-range values 400 (nothing saved); unknown keys are not applied.
        These are the owner's own preferences — the safety toggles set confirm-friction, they do NOT
        weaken safety.py's command classification (which stays label/warn-only, never blocked)."""
        data = _json_body()

        def _follow_auto_check(committed: dict) -> None:
            if availability is not None:
                availability.checker.set_enabled(committed["updates"]["enabled"])

        if data.get("reset") is True:
            # The authorized-use notice is shown once. Restoring defaults is not a reason to show it
            # again, and it must not accept the notice for a user who has not seen it.
            kept = {safety.KEY_DISCLAIMER_ACK:
                    not safety.needs_first_run_disclaimer(app_settings.load_settings())}
            try:
                committed = app_settings.patch_settings(kept, reset=True)
            except Exception:
                log.exception("settings reset failed")
                return jsonify({"ok": False, "errors": ["write_failed"]}), 500
            _follow_auto_check(committed)
            _audit("web_settings_reset")
            return jsonify(_with_problem({"ok": True, "reset": True,
                                          "settings": _settings_public(committed)}, changed=True))

        from src.core.firmware_vault import vault_dir_problem

        # A stored value the page does not list (a baud set by hand or by an older build) is sent
        # back unchanged with every save, so the value already stored is always acceptable.
        stored = app_settings.load_settings()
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
            # flash_baud is tri-state: absent (leave stored), explicit Auto (null / "auto"  -> None, use
            # the firmware's own baud), or a concrete allowed baud (an operator override). A bad number
            # 400s like any other field. This is why it can't use _apply_int, which treats null as absent.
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

        _apply_int("serial", "default_baud", (*_SERIAL_BAUDS, stored["serial"]["default_baud"]))
        _apply_flash_baud()
        interface = _sec("interface")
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
        _apply_bool("security", "secure_container")

        vdir = _sec("vault").get("dir")
        if isinstance(vdir, str):
            # An unusable folder stops the next start, so a new one is checked before it is stored.
            if vdir.strip() != stored["vault"]["dir"]:
                vault_problem = vault_dir_problem(vdir)
            if vault_problem is None:
                _put("vault", "dir", vdir.strip())
            else:
                errors.append("vault.dir")
        elif vdir is not None:
            vault_problem = "The firmware vault folder must be text."
            errors.append("vault.dir")

        tok = _sec("uploads").get("wigle_token")
        if isinstance(tok, str):
            stripped = tok.strip()
            # A body of only bullet/star chars is the masked placeholder — keep the stored token.
            if stripped and set(stripped) <= {"•", "*", "·"}:
                pass
            else:
                _put("uploads", "wigle_token", stripped)

        if errors:
            body = {"ok": False, "errors": errors}
            if vault_problem is not None:
                body["error"] = vault_problem
            elif "interface.theme" in errors:
                body["error"] = "Only Dark is available as a theme."
            return jsonify(body), 400

        try:
            committed = app_settings.patch_settings(changes)
        except Exception:
            log.exception("settings write failed")
            return jsonify({"ok": False, "errors": ["write_failed"]}), 500
        _follow_auto_check(committed)
        _audit("web_settings_saved")
        return jsonify(_with_problem({"ok": True, "settings": _settings_public(committed)},
                                     changed=True))

    @app.route("/api/first-run", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_first_run_acknowledge():
        """Record that the user accepted the notice, in the setting the desktop window used."""
        app_settings.patch_settings({safety.KEY_DISCLAIMER_ACK: True})
        _audit("first_run_acknowledged", user=session.get("user"))
        return jsonify(_with_problem({"due": False}, changed=True))

    @app.route("/api/version")
    @requires_auth
    def api_version():
        """Running build version for the reform SETTINGS ▸ Updates card, with the result of the
        last update check that finished in this run (the one at start, or a manual one), or
        null. GET only, no network: it reads what the checker already has."""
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
        # Only the compatibility request retains the established sparse bookkeeping side effect.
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

    @app.route("/api/sensing")
    @requires_auth
    def api_sensing():
        """Wi-Fi CSI sensing rollup for a future Sense view: per-node presence/motion/confidence
        + a room-occupied summary, from the shared SensingModel (fed by a connected sensing node).
        Read-only, passive — CC authors no RF and a sensed person is NEVER a scan target. Reports
        only the PROVEN tier (presence + motion) on commodity 2.4 GHz Wi-Fi CSI.

        ``not_taken`` lists, newest first, the ports whose reading was not taken because it did
        not come over a sealed node link, each with when and why; ``not_taken_dropped`` says how
        many older ones went from that list."""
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
        """Whether the host-shell console is available on this bind, so the reform TERMINAL surface can show
        or hide its 'Local (host shell)' tab. Reports ONLY the enabled boolean + the honest reason — no host
        data. The actual shell lives behind the gated socket handlers, which don't exist unless enabled."""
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
        # Only what the flash route takes from this page, which never sends the word that a row
        # no board has shown is meant: the route refuses every other row with a reason.
        offered = [row.name for row in flash_badges.rows(paths=profiles) if not row.reason]
        return render_template("flash.html", ports=ports, profiles=offered)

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
        # Fail CLOSED server-side: if the vault is locked (or any read error) render the notice and NEVER the
        # table. list_rows() is already key-redacted, so no key byte can reach the response even on this path.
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
        # Touch-first quick-command home (MB). Buttons fire the SAME guarded /api/command path; flagged
        # commands are LABELLED (never blocked) and confirmed client-side. Commands come from the real
        # per-firmware protocol registries via quick_commands — no phantom commands.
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
        # Web Device View (MB P3): render the firmware's reconstructed on-screen menu (the SAME MenuNode tree
        # the Qt Device View uses, via src.core.device_menus) as a navigable screen. Leaves fire the EXISTING
        # guarded /api/command; flagged commands are labelled + confirmed client-side (label-never-block).
        import json as _json

        from src.core.device_menus import menu_tree
        device = device_manager.get_device(port)
        tree = menu_tree(device.firmware) if device else None
        # Escape <,>,& so the JSON embedded in a <script> tag can never break out (defense-in-depth; the menu
        # data is developer-authored, but never trust a serialized blob inside markup).
        tree_json = "null"
        if tree is not None:
            tree_json = (_json.dumps(tree).replace("<", "\\u003c").replace(">", "\\u003e")
                         .replace("&", "\\u0026"))
        return render_template("device.html", port=port, device=device, tree=tree,
                               tree_json=tree_json, active="device")

    # ── PWA shell (MB cluster: installable LAN wireless remote) ─────
    # manifest + service worker are PUBLIC (carry no secrets) so the browser can read them before auth
    # completes — standard PWA practice. The SW is served from the ORIGIN ROOT (a /static/ worker could
    # only control /static/) with Service-Worker-Allowed so its scope is the whole app, and it is
    # structurally forbidden from caching authenticated data (see static/sw.js).

    @app.route("/manifest.webmanifest")
    def web_manifest():
        resp = send_from_directory(_STATIC_DIR, "manifest.webmanifest")
        resp.headers["Content-Type"] = "application/manifest+json"
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.route("/sw.js")
    def service_worker():
        resp = send_from_directory(_STATIC_DIR, "sw.js")
        resp.headers["Content-Type"] = "text/javascript"
        resp.headers["Service-Worker-Allowed"] = "/"   # allow root scope despite the /sw.js path
        resp.headers["Cache-Control"] = "no-cache"      # always revalidate so SW updates land
        return resp

    # ── API routes ──────────────────────────────────────────────────

    @app.route("/api/flash", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_flash():
        # Per-IP rate limit (shared with /api/command, per the module docstring). Flashing is the
        # most dangerous verb -- it can brick a board -- so an unbounded /api/flash was the worst
        # gap: a scripted caller could hammer it. Checked first, before any body parse or board op.
        if not cmd_limiter.allow(_client_ip()):
            return jsonify({"error": "rate limited"}), 429
        data = _json_body()
        port = str(data.get("port", ""))
        profile_name = str(data.get("profile_id", ""))

        if not profile_name:
            return jsonify({"error": "profile_id is required"}), 400
        # The app alone, or the app with the files the board starts from. With no mode named the
        # flash is what the profile says.
        mode = data.get("mode")
        if mode not in (None, "", "app", "full"):
            return jsonify({"error": "mode must be 'app' or 'full'"}), 400
        profile_path = profiles.get(profile_name)
        if not profile_path:
            return jsonify({"error": f"Unknown profile: {profile_name}"}), 404
        # What the list does not offer is refused in the list's own words, so the page and a
        # script read the same reason, and before any port: it can never be flashed on one. A
        # firmware no board has shown yet goes on with the request's word. Only this firmware's
        # row is made, so another profile's file never stands in the way. The row is of the
        # backend the named build reaches: a Meshtastic build for a UF2 board is a UF2 copy.
        requested_variant = str(data.get("variant", "")).strip()
        (row,) = flash_badges.rows(paths={profile_name: profile_path}, build=requested_variant)
        refused = flash_list_api.refusal(row, data.get("unproven"))
        if refused:
            return jsonify(refused), 409
        # A tool that finds its board itself needs no port. One named all the same is not looked
        # up, held or closed, since it may be another board's at work, and the flash says so
        # where a port was named.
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
        # The build the caller chose, by name. The engine holds it against the builds for the chip
        # the board says it is, and refuses one that is not among them. With none chosen the engine
        # takes the only build for that chip, and where there are several it ends the flash and
        # sends them back in the final event, for the card to offer. A build for a UF2 board
        # names the board's chip, which sends the engine to its UF2 copy.
        if requested_variant:
            profile.variant = requested_variant
            _backend, uf2_chip = flash_backends.backend_of(profile.raw, requested_variant)
            if uf2_chip:
                profile.chip = uf2_chip
        if mode:
            profile.flash_mode = mode
        # Apply the saved flash baud (Settings) to THIS freshly-loaded profile so a user's explicit choice
        # (e.g. a slower 115200 for a flaky cable) reaches the flash boundary instead of being ignored in
        # favor of the profile default (F03). The profile instance is per-flash, so this mutates nothing
        # shared. The engine still owns per-chip requirements; this is the operator's effective default.
        _saved_flash_baud = app_settings.load_settings().get("flash", {}).get("flash_baud")
        if _saved_flash_baud:
            profile.baud = int(_saved_flash_baud)
        # Reject fast if the port is already mid flash/backup/erase — a second esptool on the same UART
        # can brick the board. (The engine's per-port guard is the hard backstop against the TOCTOU
        # window; this 409 is the clean API answer so a scripted caller doesn't kick off a doomed thread.)
        # A flash with no port is held under its tool, so that two through one tool do not run.
        held = port or flash_backends.held_as(row.backend)
        if flash_engine.is_port_busy(held):
            return jsonify({"error": flash_engine.busy_words(
                port, f"Port {port} is busy with another operation")
                if port else flash_backends.another_flash(row.backend)}), 409
        # A row with a reason that got here went on by the request's word: no board has shown it.
        _audit("flash", user=session.get("user"), port=port, profile=profile_name,
               **({"mode": mode} if mode else {}),
               **({"unproven": True} if row.reason else {}))

        # Free the UART before esptool takes it. A web-opened monitor connection (/api/connect, /terminal)
        # still holds this port: on Windows the handle is exclusive so esptool's open fails with
        # "Access is denied" and the flash dies with no hint to disconnect; on POSIX the reader thread and
        # esptool read the same tty concurrently and corrupt the flash. Force-release any managed
        # connection (no owner) so the port is clear before flashing. (The /api/connect + /api/command
        # busy-guards below stop a client from re-grabbing it mid-flash.)
        if port:
            device_manager.close_connection(port)

        # A failed flash ends with the engine's own verdict line (for example the size mismatch that
        # predicts a board will not boot), so the final event repeats it as the reason. A flash the
        # engine refused before it wrote gives its reason in the outcome.
        last_message = ""
        # Every event of this flash says which firmware and which flash it belongs to. The port
        # alone does not: two requests can name one port, and a page shows many firmwares.
        flash_id = secrets.token_hex(4)
        which = {"port": port, "profile": profile_name, "flash": flash_id}
        # The events name the port the flash holds. A flash with no port names what it is held
        # under, never an empty port, which a card that follows a port would take for its own.
        heard = {**which, "port": held}

        def progress_cb(pct: int, msg: str) -> None:
            nonlocal last_message
            last_message = msg
            socketio.emit("flash_progress", {**heard, "percent": pct, "message": msg})

        def flash_thread() -> None:
            if left_alone:
                progress_cb(0, flash_backends.left_alone(row.backend, left_alone))
            outcome = flash_engine.flash_outcome(port, profile, progress_callback=progress_cb,
                                                 work_id=flash_id)
            if outcome.busy:
                # The port is held by a flash that is still running. It has its own ending to
                # come, and every listener on the port would take a final event here for it.
                # The line that says the port is busy has gone out as progress.
                return
            failure = outcome.message or (
                last_message if last_message.startswith("Flash failed") else "Flash failed")
            socketio.emit(
                "flash_progress",
                {
                    **heard,
                    "percent": 100 if outcome.ok else 0,
                    "message": (outcome.message or "Flash complete") if outcome.ok else failure,
                    "done": True,
                    "success": outcome.ok,
                    # For the card's last line: whether anything was written, whether esptool
                    # verified it, the chip that was found, and the builds for that chip when
                    # one of them has to be chosen first. And why the board could not be
                    # read, when that is what ended the flash: "no answer", "no port",
                    # "no tool", "unknown chip", "not read", "ended" or "cancelled". The
                    # mode a firmware of parts was flashed or refused in, and the other mode
                    # where that one gets past the refusal. The release that was written, when
                    # the copy was kept where it is a kept copy, why GitHub was not asked and
                    # until when it takes no more requests.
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
                },
            )

        _dispatch_board(flash_thread, f"flash on {port}" if port else f"flash with {row.label}",
                        kind="flash", target=port or row.label,
                        relation="on" if port else "with")
        return jsonify({"status": "flashing", **which})

    @app.route("/api/variants")
    @requires_auth
    def api_variants():
        """List the selectable firmware variants for a profile so the flash page can offer a board
        picker. GET /api/variants?profile=<name> ->
        {"variants": [{"name","label","chip","kept"}], "fetched": bool, "problem": str,
        "asked": str, "not_asked": str, "wait_until": str}.

        A read-only companion to the /api/flash `variant` field: the picker's chosen name is
        POSTed straight back as that field. Never 500s — list_variants() swallows an offline/API-error
        release fetch and returns [], so the picker stays at "No build chosen". A flash with no
        build chosen takes the only build for the board's chip, or ends and sends back the builds
        there are for it. GET, so no CSRF (it mutates nothing)."""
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
        # An empty list has two meanings, and "fetched" tells them apart: a firmware with no
        # builds to choose from, and a list that could not be had, with the reason. "asked" is
        # when GitHub gave the list, and a list it gave earlier comes with a problem that says
        # why GitHub was not asked. "kept" is the release of a build's copy kept here.
        return jsonify({"variants": variants, "fetched": listed.fetched,
                        "problem": listed.problem, "asked": listed.asked,
                        "not_asked": listed.not_asked, "wait_until": listed.wait_until})

    # Live GPS position — one tracker fed by every connection's serial stream with its port
    # (see /api/connect), read by /api/gps so the Flock map can follow the operator's own
    # location instead of a typed bbox.
    from src.core.gps_tracker import GpsTracker

    _gps_tracker = GpsTracker(lambda port: _prints_from_air(app.config.get("cc_hub"), port))
    _gps_connections: dict[int, tuple[Any, Callable[[str], None]]] = {}
    _gps_connections_lock = threading.Lock()

    @app.route("/api/gps")
    @requires_auth
    def api_gps():
        """The current GPS fix from any connected device streaming NMEA, or an honest no-fix.

        Read-only: it reflects serial the device already sends; CC drives no device and transmits
        nothing here. The Flock GPS-follow map polls this to recenter as the operator moves.
        """
        return jsonify(_gps_tracker.snapshot())

    from src.core.device_manager import (
        FLIPPER_LINE_LOW,
        RELAY_ERASE,
        RELAY_GATE,
        Origin,
        PortGated,
        PortState,
        SendRefused,
    )

    @app.route("/api/connect", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_connect():
        # Open a managed serial connection so the command surface (/api/command, subscribe_serial,
        # send_command) can actually reach the device. Without this route get_connection(port) is always
        # None — the web remote could never talk to a real board. Registers the scanned Device first (a
        # port present at startup is not yet in the registry), then opens the link.
        data = _json_body()
        port = str(data.get("port", ""))
        if not port:
            return jsonify({"error": "port is required"}), 400
        # Refuse to open a serial connection on a port that is mid-flash: esptool owns the UART and a
        # second opener would contend with it (brick risk). 409 mirrors /api/flash's own busy answer.
        if flash_engine.is_port_busy(port):
            return jsonify({"error": flash_engine.busy_words(
                port, f"Port {port} is busy with a flash operation")}), 409
        if device_manager.get_device(port) is None:
            match = next((d for d in device_manager.scan_ports() if d.port == port), None)
            if match is None:
                return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
            device_manager.add_device(match)
        try:
            # Apply the saved serial baud (Settings) at the connect boundary — the default arg silently
            # forced 115200 and ignored a saved 9600 (F03).
            serial_baud = int(app_settings.load_settings().get("serial", {}).get("default_baud", 115200))
            device_manager.open_connection(port, baud=serial_baud, owner="web")
        except Exception:  # noqa: BLE001 — surface a clean 400; the OS/serial error text is logged, not leaked
            log.exception("web connect failed on %s", port)
            return jsonify({"error": f"Could not open a connection on {port}"}), 400
        # Feed the GPS tracker from this device's serial (independent of any terminal subscription), so a
        # connected GPS-capable board updates the Flock follow map even with no terminal open. Idempotent.
        conn = device_manager.get_connection(port)
        if conn is not None and hasattr(conn, "on_line"):
            with _gps_connections_lock:
                earlier = _gps_connections.pop(id(conn), None)
                if earlier is not None:
                    conn.remove_line_callback(earlier[1])  # remove only this app's registration
                feed = callbacks.guard(functools.partial(_gps_tracker.update, port=port))
                _gps_connections[id(conn)] = (conn, feed)
                conn.on_line(feed)
        # Connect listens. The board gets its settle time to show a Dead Man's Switch prompt and
        # nothing is written: a gate that printed its prompt before the port opened is silent,
        # and a line typed into it can count as a wrong password. Finding out what the board
        # runs is the person's own step (/api/device/identify), unless they turned on "Identify
        # boards as soon as they connect". The device manager refuses the probe when that is off.
        state = device_manager.listen(port)
        # What the connect itself wrote to the board, so the page never has to guess. None: no
        # probe ran and nothing was written. A board can be probed and still be unknown, or turn
        # out to be at its gate, and then the probe line may have counted as an attempt. "sent"
        # is None when the probe failed in a way that leaves what it wrote unknown.
        probe = None
        if state is PortState.UNKNOWN:
            try:
                result = device_manager.identify(port, origin=Origin.IDENTIFY_ON_CONNECT)
            except SendRefused:
                pass  # the setting is off, or the gate showed. Nothing was written
            except Exception:  # noqa: BLE001 -- a connect must still succeed without it
                log.debug("web connect probe failed on %s", port, exc_info=True)
                probe = {"sent": None, "alive": False, "identified": False, "gated": False,
                         "stale": False}
            else:
                if result is not None:
                    probe = {"sent": result.sent, "alive": result.alive,
                             "identified": result.identified, "gated": result.gated,
                             "stale": result.stale}
            state = device_manager.port_state(port)
        identified = state is PortState.IDENTIFIED
        _audit("device_connect", user=session.get("user"), port=port)
        return jsonify({"status": "connected", "port": port,
                        "firmware": _firmware_of(port) if identified else "",
                        "identified": identified, "state": state.value if state else None,
                        "gate": _gate_body(port), "probe": probe})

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
            return jsonify({"error": f"The connection on {port}, or the firmware chosen for it, "
                                     "changed while the board was being identified, so the "
                                     "answer was dropped." + went_out}), 409
        _audit("device_identify", user=session.get("user"), port=port,
               identified=result.identified, gated=result.gated)
        if result.gated:
            return jsonify({
                "error": f"{port} answered from its Dead Man's Switch prompt. The command that "
                         "was sent may have counted as a failed attempt. Unlock the board "
                         "before sending anything else.",
                "gated": True, "gate": _gate_body(port)}), 409
        state = device_manager.port_state(port)
        return jsonify({"port": port, "identified": result.identified, "alive": result.alive,
                        "firmware": result.firmware, "banner": result.banner,
                        "state": state.value if state else None})

    @app.route("/api/remote-access")
    @requires_auth
    def api_remote_access():
        # Reveal the CURRENT web credentials to an ALREADY-authenticated operator so they can open this UI
        # from a phone / another PC on the same network. The desktop window auto-auths via a token URL and
        # never needs this; it's for the "what's the password?" case where a windowed build swallowed the
        # one-time stderr print. Only a GENERATED password is echoed — a user-set CC_WEB_PASS is never
        # returned (the owner chose it and we don't store it). Auth-gated: an unauthenticated client learns
        # nothing. Never written to disk or logs.
        host = request.host or ""
        port = host.rsplit(":", 1)[1] if ":" in host else ""
        lan_ip = ""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("10.255.255.255", 1))  # no packets sent; just picks the outbound interface
                lan_ip = s.getsockname()[0]
            finally:
                s.close()
        except OSError:
            lan_ip = ""
        # Only reveal the generated password when the server is bound to LOOPBACK (the desktop deployment) —
        # which is exactly the use case: the operator on THIS machine reads it here to type on their phone.
        # If the server is LAN-exposed, never echo it: over the network it's a reusable credential handed to
        # anyone who got one session, and without TLS it's cleartext on the wire. host_shell_loopback carries
        # the bind's loopback-ness (set by the launcher).
        reveal = bool(host_shell_loopback)
        return jsonify({
            "username": creds.username,
            "password": (creds.generated_password if reveal else None),
            "generated": creds.generated_password is not None,
            "revealed": reveal and creds.generated_password is not None,
            "source": getattr(creds, "source", "env"),
            "lan_ip": lan_ip,
            "port": port,
            # AUD-1: the desktop default binds LOOPBACK. Expose that so the UI doesn't advertise the LAN
            # address as reachable from another device when nothing is listening on it. This says only "this
            # server is bound local-only" — NOT that a network bind is reachable through an interface/firewall
            # (so it's local_only, not a connectivity claim).
            "local_only": bool(host_shell_loopback),
        })

    @app.route("/api/web-password", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_web_password():
        """Set/change the web login password from the UI (no env vars). The caller is already
        authenticated, which authorizes the change; the new password is hashed (scrypt) and saved
        owner-only, and takes effect immediately + on every future start. Optionally also renames the
        login user. Sending ``{"reset": true}`` deletes the saved password so CC reverts to CC_WEB_PASS
        or a one-time password on next start."""
        from src.security import web_auth
        data = _json_body()
        if bool(data.get("reset")):
            try:
                # Delete the saved password AND rotate the live generation under the writer lock: a real
                # delete failure raises before any rotation, so it revokes nothing and is reported truthfully.
                removed, new_gen = web_auth.clear_and_rotate(creds)
            except OSError as exc:  # a real delete failure must NOT report success
                return jsonify({"error": f"could not clear the saved password: {exc}"}), 500
            # Keep THIS operator signed in: re-stamp the acting session with the exact generation this
            # clear returned (the response carries the updated signed cookie). Then drop every socket whose
            # generation is not the live one. The acting tab's own socket is dropped too; the tab explicitly
            # reconnects once its cookie is updated (Socket.IO does not auto-reconnect a server disconnect).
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
            # Persist FIRST, publish to the live server only on success — a failed save leaves the
            # current password (and its generation) working rather than half-changing it. Returns the new
            # generation, minted before the disk write and published atomically with the credential.
            new_gen = web_auth.apply_web_password(creds, new_pw, username)
        except Exception as exc:  # noqa: BLE001 — surface the failure; do not change live credentials
            return jsonify({"error": f"could not save the password: {exc}"}), 500
        # Keep the acting operator signed in with the EXACT generation just published (captured under the
        # writer lock), so a genuinely-later concurrent change deterministically supersedes this one; then
        # sweep every socket whose generation is not the live one. If a later change already superseded
        # this one, the sweep reads that newer live generation and leaves the newer session's socket alone.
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
        device_manager.close_connection(port, owner="web", clear_gate=True)
        _audit("device_disconnect", user=session.get("user"), port=port)
        return jsonify({"status": "disconnected", "port": port})

    def _firmware_of(port: str) -> str:
        """The registered action identity of a port, or empty when none is known."""
        dev = device_manager.get_device(port) if port else None
        if dev is None:
            return ""
        return dev.firmware or resolve_protocol_name(dev.name) or ""

    def _relayed_of(port: str) -> str:
        """What a person said runs on the board the LxveNode on *port* relays, or ""."""
        dev = device_manager.get_device(port) if port else None
        return dev.relays if dev is not None else ""

    def _danger_of(command: str, port: str) -> str:
        """The worse of today's firmware reading and the action identity's reading."""
        dev = device_manager.get_device(port) if port else None
        firmware = dev.firmware if dev is not None else ""
        relayed = dev.relays if dev is not None else ""
        today = safety.command_danger(command, firmware, relayed)
        aligned = _firmware_of(port)
        return (today if aligned == firmware else safety.worst_of(
            today, safety.command_danger(command, aligned, relayed)))

    # ── One gate and one send for every path that writes to a device ──
    # Dangerous commands are kept and labelled, never removed. The server asks for a confirmation
    # the client must send back as a literal true, and the two Safety settings decide whether it
    # asks at all. A board waiting at its Dead Man's Switch prompt takes no command from any path.

    def _confirmed(data: dict) -> bool:
        """A literal true under ``confirm``, or ``consent``, the Operate cards' name for it."""
        return data.get("confirm") is True or data.get("consent") is True

    def _needs_confirm(danger: str) -> bool:
        return safety.confirmation_required(danger, app_settings.load_settings())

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

    def _gate_body(port: str) -> dict | None:
        """What a board waiting at its Dead Man's Switch prompt has said, for the unlock panel.
        ``erase_asked`` is true while it asks for its password to confirm an erase. The app
        sends it nothing then, the unlock included. ``sure`` is false when the gate showed
        while the board ran something that prints what other devices send, and ``why`` then
        says so in words, or that it asks to confirm an erase. Else ``why`` is empty. The words
        name the port whose gate it is: for a node link, its gateway's."""
        gate = device_manager.gate(port)
        if gate is None:
            return None
        body = {"port": port, "prompt": gate.prompt, "notice": gate.notice,
                "attempts_left": gate.attempts_left, "erase_asked": gate.erase_asked,
                "sure": gate.sure,
                "why": ((RELAY_ERASE if gate.erase_asked else RELAY_GATE).format(port=gate.port)
                        if gate.relay else
                        str(PortGated(gate.port, erase_asked=gate.erase_asked, doubt=gate.doubt))
                        if gate.doubt else "")}
        if gate.relay:
            body["relay"] = True
        return body

    def _gated(port: str) -> tuple[int, dict]:
        watch = device_manager.gate(port)
        refusal = PortGated(watch.port if watch else port,
                            erase_asked=bool(watch and watch.erase_asked),
                            doubt=watch.doubt if watch else (), relay=bool(watch and watch.relay))
        return 409, {"error": str(refusal), "gated": True, "gate": _gate_body(port)}

    def _send(port: str, command: str, confirmed: bool, *,
              origin: Origin = Origin.PERSON) -> tuple[int, dict]:
        """Gate and send one command. Returns the HTTP status and body for the caller to relay.
        A sent command's body has a ``note`` when the board's command line was not open for
        it: a Flipper whose DTR line is low. A survey's line is sent as a step of the run a
        person started, and a broadcast's as a line to several boards (*origin*)."""
        if device_manager.gate(port) is not None:
            return _gated(port)
        danger = _danger_of(command, port)
        if _needs_confirm(danger) and not confirmed:
            return 403, _confirm_body(
                danger, command, "This command is dangerous. Confirm it to send it.", port)
        try:
            # Every path through here starts at a person's own request.
            heard = device_manager.send_text(port, command, origin=origin)
        except PortGated:
            return _gated(port)
        except (SendRefused, ValueError) as refusal:
            # A control character in the command, no live connection, or no text channel. The
            # message names the reason and carries nothing sensitive.
            return 400, {"error": str(refusal)}
        except Exception:
            log.exception("serial command failed on %s", port)
            return 500, {"error": "internal error sending command"}
        # A recording takes what a person sent to its port, once it is on the wire. A fault
        # here must not report the command unsent and invite a second send of it.
        try:
            if macro_recorder.record_command(command, port=port):
                socketio.emit("macro_recording", macro_recorder.recording_status())
        except Exception:
            log.exception("recording a command sent to %s failed", port)
        sent = {"status": "sent", "port": port, "command": command}
        return 200, sent if heard else {**sent, "note": FLIPPER_LINE_LOW.format(port=port)}

    @app.route("/api/command", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_command():
        if not cmd_limiter.allow(_client_ip()):
            return jsonify({"error": "rate limited"}), 429
        data = _json_body()
        port = str(data.get("port", ""))
        command = str(data.get("command", ""))

        if not port or not command:
            return jsonify({"error": "port and command are required"}), 400
        if len(command) > _MAX_COMMAND_LEN:
            return jsonify({"error": "command too long"}), 400
        if not _known_port(port):
            return jsonify({"error": f"Unknown/unregistered port: {port}"}), 400
        # Never push operator bytes onto a UART that esptool is mid-flash on — a stray write during the
        # flash can brick the board. 409, consistent with /api/flash and /api/connect.
        if flash_engine.is_port_busy(port):
            return jsonify({"error": flash_engine.busy_words(
                port, f"Port {port} is busy with a flash operation")}), 409

        conn = device_manager.get_connection(port)
        if not conn or not conn.is_connected:
            return jsonify({"error": f"No active connection on {port}"}), 400

        status, body = _send(port, command, _confirmed(data))
        if status == 200:
            _audit_command("serial_command", command, user=session.get("user"), port=port)
        return jsonify(body), status

    @app.route("/api/device/gate-unlock", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_gate_unlock():
        """Answer a board's Dead Man's Switch prompt. This is the one write a gated port accepts.

        The password goes to the board in a single line and nowhere else: not the log, not the
        audit trail, not the response. The audit record says only that an unlock was attempted on
        the port and whether the board reported success.

        ``status`` is ``unlocked``, ``refused``, ``no-answer``, ``not-sure`` for a node port's
        printed answer, or ``erase-asked`` when the board took the line for a request to erase
        and now asks for the password to confirm it. A board already asking gets nothing: 409."""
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
        from src.core.deadman_auth import UNLOCKED

        try:
            answer = device_manager.unlock_gate(port, password)
        except SendRefused as refusal:
            return jsonify({"error": str(refusal)}), 409
        except ValueError:
            # The serial layer's message describes the offending characters. Say less.
            return jsonify({"error": "The password has a character that cannot be sent to the "
                                     "board. Nothing was sent."}), 400
        except Exception as exc:  # noqa: BLE001
            # Name the failure without its text or traceback, so nothing typed here reaches the log.
            log.error("gate unlock failed on %s (%s)", port, type(exc).__name__)
            return jsonify({"error": "internal error sending the unlock"}), 500
        unlocked = answer == UNLOCKED
        _audit("gate_unlock", user=session.get("user"), port=port, unlocked=unlocked)
        return jsonify({"status": answer or "no-answer", "unlocked": unlocked,
                        "gate": _gate_body(port)})

    @app.route("/api/safety-state")
    @requires_auth
    def api_safety_state():
        """What the SAFE lamp and the unlock panel show. ``armed`` is true while an enabled rule
        can send a dangerous command on its own, a connected board says it is armed, the app
        saw an attack start on a connected board and not stop, or the app is not ``sure``.
        ``armed_boards`` lists the connected boards that say they are armed or wait for their
        arm code, ``still_running`` those attacks, which a disarm does not end, and
        ``not_known`` each board the app cannot be sure of, with why in words. ``gates`` lists
        the boards waiting at a Dead Man's Switch prompt, with what each printed."""
        armed_rules = _armed_rules()
        gates = [gate for gate in (_gate_body(d.port) for d in device_manager.list_devices())
                 if gate is not None]
        boards = _lamp_boards()
        sure = not boards["not_known"]
        armed = (bool(armed_rules) or any(b["state"] == "armed" for b in boards["armed_boards"])
                 or bool(boards["still_running"]) or not sure)
        return jsonify({"armed": armed, "sure": sure, "armed_rules": armed_rules, "gates": gates,
                        **boards})

    @app.route("/api/broadcast", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_broadcast():
        """OPERATE Broadcast fan-out: send ONE command to MANY connected ports at once, through the
        same gate and send as a single command. The danger is the worst the command has on any
        selected board, and a dangerous command needs consent:true (or confirm:true) unless the
        Safety settings turn asking off. One board at its Dead Man's Switch prompt stops the whole
        batch. A busy, disconnected or text-less board is skipped on its own and reported."""
        if not cmd_limiter.allow(_client_ip()):
            return jsonify({"error": "rate limited"}), 429
        data = _json_body()
        command = str(data.get("command", ""))
        ports = data.get("ports")

        if not command:
            return jsonify({"error": "command is required"}), 400
        if len(command) > _MAX_COMMAND_LEN:
            return jsonify({"error": "command too long"}), 400
        if not isinstance(ports, list) or not ports:
            return jsonify({"error": "ports must be a non-empty list"}), 400
        ports = [str(p) for p in ports]
        if len(ports) > 64:
            return jsonify({"error": "too many ports"}), 400

        observed_gates = [(p, device_manager.gate(p)) for p in ports]
        gated = [p for p, gate in observed_gates if gate is not None]
        if gated:
            relay_gated = any(gate is not None and gate.relay for _, gate in observed_gates)
            words = (f"{', '.join(gated)} printed a Dead Man's Switch gate line. A nearby device "
                     "could have written it on a node's port, so the app cannot be sure whether "
                     "the far board is waiting there. Nothing was sent to any device. Check the "
                     "board itself or leave that port out." if relay_gated else
                     f"{', '.join(gated)} is waiting at its Dead Man's Switch prompt. Nothing "
                     "was sent to any device. Unlock it or leave it out.")
            return jsonify({
                "error": words,
                "gated": True, "ports": gated, "gates": [_gate_body(port) for port in gated],
            }), 409
        danger = safety.worst_of(*(_danger_of(command, p) for p in ports))
        offensive = bool(danger)
        if _needs_confirm(danger) and not _confirmed(data):
            return jsonify(_confirm_body(
                danger, command,
                "This command transmits. Confirm authorized use to broadcast it.")), 403

        results = []
        sent = 0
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
            # The batch was gated above on its worst danger, so each board's send is confirmed.
            status, body = _send(port, command, True, origin=Origin.BROADCAST)
            if status == 200:
                _audit_command("serial_broadcast", command, user=session.get("user"),
                               port=port, offensive=offensive)
                said = {"port": port, "status": "sent"}
                if "note" in body:
                    said["note"] = body["note"]
                results.append(said)
                sent += 1
            else:
                results.append({"port": port, "error": body["error"]})

        return jsonify({
            "command": command, "offensive": offensive,
            "sent": sent, "failed": len(ports) - sent, "results": results,
        })

    # ── Node mutations (W1.1) — CSRF+auth-gated, delegate to the controller ──

    def _json_body() -> dict:
        # force=True parses even without a JSON content-type; coerce ANY non-object body (a bare scalar/array
        # like `5` or `[1,2]`) to {} so the routes' `.get(...)` can't AttributeError into an ungraceful 500.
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

    def _node_action(fn, expose: str | None = None):
        """Run a controller mutation and map results to JSON. The controller's return value (a provisioning
        dict / NodeLink) is NEVER serialized — only an explicit boolean via *expose* — so no key material can
        leak. Known, key-free errors surface their text (api_command idiom); everything else is genericized.
        A locked vault makes the controller raise VaultLockedError, so mutations fail CLOSED regardless of UI."""
        try:
            result = fn()
        except node_provision.VaultLockedError:
            return jsonify({"error": "vault is locked"}), 403
        except (ValueError, node_provision.NodeProvisionError) as exc:
            # These messages are f-strings over node_id/role/port — never key bytes. Safe to surface.
            return jsonify({"error": str(exc)}), 400
        except Exception:
            log.exception("node action failed")
            return jsonify({"error": "internal error"}), 500
        payload = {"status": "ok", **nodes.readiness()}
        if expose is not None:
            payload[expose] = bool(result)   # only ever a bool, never a controller object
        return jsonify(payload)

    @app.route("/api/nodes/provision", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_nodes_provision():
        data = _json_body()
        try:
            nid = _node_id_arg(data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        role = str(data.get("role", "host"))
        label = str(data.get("label", ""))
        if len(label) > _MAX_LABEL_LEN:   # enforce the template's 64-char intent server-side too
            return jsonify({"error": "label too long"}), 400
        _audit("node_provision", user=session.get("user"), node_id=nid, role=role)
        return _node_action(lambda: nodes.provision(nid, role=role, label=label))

    @app.route("/api/nodes/rotate", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_nodes_rotate():
        data = _json_body()
        try:
            nid = _node_id_arg(data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        _audit("node_rotate", user=session.get("user"), node_id=nid)
        return _node_action(lambda: nodes.rotate(nid))

    @app.route("/api/nodes/deprovision", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_nodes_deprovision():
        data = _json_body()
        try:
            nid = _node_id_arg(data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        _audit("node_deprovision", user=session.get("user"), node_id=nid)
        return _node_action(lambda: nodes.deprovision(nid), expose="removed")

    @app.route("/api/nodes/attach", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_nodes_attach():
        data = _json_body()
        try:
            nid = _node_id_arg(data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        port = str(data.get("gateway_port", ""))
        if not port:
            return jsonify({"error": "gateway_port is required"}), 400
        _audit("node_attach", user=session.get("user"), node_id=nid, port=port)
        return _node_action(lambda: nodes.attach_via_port(nid, port))

    @app.route("/api/nodes/detach", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_nodes_detach():
        data = _json_body()
        try:
            nid = _node_id_arg(data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        _audit("node_detach", user=session.get("user"), node_id=nid)
        return _node_action(lambda: nodes.detach(nid), expose="detached")

    @app.route("/api/devices")
    @requires_auth
    def api_devices():
        # Merged live scan (see dashboard): count/list what's physically attached, not just the registry,
        # so a board present before server start isn't reported as absent.
        rows = []
        for d in _devices_for_display():
            state = device_manager.port_state(d.port)
            # unknown, gated or identified for an open port. None when it is not connected.
            rows.append({**d.to_dict(), "port_state": state.value if state else None})
        return jsonify(rows)

    @app.route("/api/targets")
    @requires_auth
    def api_targets():
        return jsonify([t.to_dict() for t in target_pool.all()])

    @app.route("/api/targets/state")
    @requires_auth
    def api_targets_state():
        """What the target list is: its count, its limit, how many went because it was full and
        whether it is full, with the words to show once some went."""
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
        """Remove one BLE report from the list by its id."""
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
        # Clear the shared target pool (the operator's own scan results; re-populated by scanning).
        # Not destructive to hardware; a client-side confirm guards accidental clicks.
        n = target_pool.clear()
        _audit("targets_clear", user=session.get("user"), count=n)
        return jsonify({"status": "cleared", "count": n})

    @app.route("/api/targets/export")
    @requires_auth
    def api_targets_export():
        # Download the live target pool as a WiGLE-style CSV (read-only; same rows shown in the UI).
        from src.core.target_export import targets_to_csv

        csv_text = targets_to_csv(target_pool.all())
        return Response(
            csv_text,
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=cc-targets.csv"},
        )

    # The saved macros as a resource: list, read, create, replace, delete. The routes below
    # are the ones that write to a device.
    macro_catalog = MacroCatalog(macro_recorder)
    macro_api.register(
        app, catalog=macro_catalog, recorder=macro_recorder, requires_auth=requires_auth,
        requires_csrf=requires_csrf, json_body=_json_body, audit=_audit)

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
        socketio.emit("macro_recording", status)  # every open tab shows it, not only this one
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

    @app.route("/api/macros/run", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_macros_run():
        # Play a saved macro on a CONNECTED device, through the same gate and send as a single
        # command. The macro is named by its id, or by its name for a caller that has only that.
        # Nothing is sent until every {{PLACEHOLDER}} has a value (400 names the missing ones).
        # The steps are classified with their values filled in, for the firmware of the port
        # they will run on, and a dangerous macro needs consent:true unless the Safety settings
        # turn asking off. "started" is answered only when playback started.
        from src.core.macro_recorder import (
            Macro,
            ReplyReader,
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
        # A step that went while the board's command line was not open is told once, at the end.
        line_low: list[str] = []

        def _complete(ok: bool, msg: str) -> None:
            # Playback reports from its own thread. A call on this one means play() declined, and
            # the HTTP answer already says so: no "done" event for a run that never started.
            if threading.get_ident() != request_thread:
                said = f"{msg.rstrip('.')}. {line_low[0]}" if line_low else msg
                socketio.emit("macro_done", {"macro": name, "success": bool(ok), "message": said})

        # A step that expects a reply is checked against what the board prints after it. The
        # reader listens on the connection the run is bound to, for the length of the run. A
        # link with no line stream gets none, and playback then reports the check as not made.
        listen = getattr(bound.conn, "on_line", None)
        replies = (ReplyReader() if listen is not None and any(
            step.expected_response.strip() for step in resolved.steps) else None)

        def _send_step(text: str) -> None:
            # The person started this macro on this connection, so every step of it is a step
            # of theirs and goes to this connection. If the board is swapped for another on the
            # same port before a later step, that step is refused and the run ends.
            if replies is not None:
                replies.clear()
            if not device_manager.send_text(port, text, origin=Origin.STEP, bound=bound):
                line_low[:] = [FLIPPER_LINE_LOW.format(port=port)]

        with _start_lock:
            if _closing.is_set():
                return _closing_answer()
            if replies is not None:
                listen(replies.feed)
            release_work = work.reserve()

            def _leave() -> None:
                if replies is not None:
                    bound.conn.remove_line_callback(replies.feed)
                release_work()

            try:
                started = macro_recorder.play(
                    macro,
                    send_command=_send_step,
                    variables=variables,
                    armed=True,  # the gate above is the confirmation the engine asks for
                    progress_callback=_progress,
                    complete_callback=_complete,
                    read_response=replies.read if replies is not None else None,
                    on_exit=_leave,
                )
            except Exception:
                log.exception("macro playback failed to start on %s", port)
                return jsonify({"error": "internal error starting playback"}), 500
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

    # ── Cross-Comm auto-routing rules — offensive-automation, doubly gated ──
    # A rule auto-fires its command on a matching target with NO human in the loop per shot. So a
    # dangerous rule passes the same gate as a typed command twice: once to be added, and it lands
    # DISABLED, then again to be enabled (the arm). Arming marks the rule confirmed, and only a
    # confirmed rule may send a dangerous command when it fires (AutoRouter judges the command
    # again with the target's values filled in). Recon rules add + enable freely.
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

    def _on_route_refused(_topic: str, payload: dict) -> None:
        # A rule that did not fire says so where the operator is watching that board.
        socketio.emit("serial_output", {
            "port": payload["port"],
            "line": f"[rule {payload['rule']!r} did not fire: {payload['reason']}]"})

    callbacks.register(lambda cb: event_bus.subscribe("route.refused", cb),
                       lambda cb: event_bus.unsubscribe("route.refused", cb), _on_route_refused)

    def _on_route_outcome(_topic: str, payload: dict) -> None:
        socketio.emit("serial_output", {
            "port": payload["port"], "line": f"[{payload['words']}]"})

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
            enabled=(not offensive),  # offensive rules land DISABLED — never auto-fire on add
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
        rule = next((r for r in auto_router.list_rules() if r.name == name), None)
        if rule is None:
            return jsonify({"error": f"Unknown rule: {name}"}), 404
        # Arming (enabling) a dangerous rule is the gated act: from then on it fires on its own.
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
        """Follower/tail detection: personal devices (BLE/clients) that keep reappearing across
        recent time windows, strongest-first. Awareness-only — it flags, never acts. Empty until a
        device actually reappears; wall-clock-free scorer (we pass time.time())."""
        try:
            hits = tail_tracker.tails(time.time(), min_persistence=0.5)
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
    def api_os_drives():
        """Detected external drives for the Software OS picker, with fixed media marked."""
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
        # Passive read-only channel-occupancy survey over the live pool (clear-2.4 GHz picker).
        return jsonify(survey_channels(target_pool.all()))

    @app.route("/api/freshness")
    @requires_auth
    def api_freshness():
        # Passive read-only staleness summary — how many targets are live vs stale left-overs.
        return jsonify(summarize_freshness(target_pool.all()))

    @app.route("/api/health")
    @requires_auth
    def api_health():
        devices = _devices_for_display()
        # The engine's scalar status is a single shared field; with parallel multi-board flashing a
        # finished op sets it to DONE while another port is still writing. Report per-port truth: while
        # any port is busy, never surface a terminal status (a poller would re-enable controls mid-flash).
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

    # ── SocketIO events (AUTHENTICATED) ─────────────────────────────

    def _socket_authed() -> bool:
        # Both the authenticated flag AND the live generation: every per-event handler calls this, so a
        # generation rotation (password change/clear or restart) closes every FUTURE event on an
        # already-open socket the instant it happens, and refuses new connects below.
        return bool(session.get("authenticated")) and _session_generation_ok()

    @socketio.on("connect")
    def on_ws_connect(auth=None):
        """Reject any socket that is not from an authenticated session (current generation) with a valid
        CSRF/connection token. Returning False refuses the connection."""
        if not _socket_authed():
            log.warning("Rejected unauthenticated WebSocket %s",
                        request_log.where(bool(trusted_proxy_ips)))
            _audit_counted("ws_reject_unauth")
            return False
        # Coerce a non-dict handshake `auth` (client-controlled: could be a JSON string/array/number) to {}
        # so the CSRF read below can't AttributeError past the clean refuse-and-audit path — mirrors the
        # isinstance guard in on_subscribe_serial / on_send_command. `auth or {}` only handles falsy.
        if not isinstance(auth, dict):
            auth = {}
        if not csrf_valid(session.get("csrf"), auth.get("csrf")):
            log.warning("Rejected WebSocket with bad CSRF %s",
                        request_log.where(bool(trusted_proxy_ips)))
            _audit_counted("ws_reject_csrf")
            return False
        # Register this sid so a later rotation can actively disconnect it. Re-check the generation UNDER
        # the same lock the revoke sweep uses, against the CURRENT live value: if a rotation raced ahead of
        # this handshake (creds.generation already moved), refuse rather than register a socket the sweep
        # may have already passed — this closes the registration-vs-rotation race in both orderings.
        sess_gen = session.get("cred_gen")
        with _sids_lock:
            if not csrf_valid(creds.generation, sess_gen):
                log.warning("Rejected WebSocket whose generation rotated mid-connect (%s)",
                            request_log.where(bool(trusted_proxy_ips)))
                _audit_counted("ws_reject_stale_gen")
                return False
            _connected_sids[request.sid] = sess_gen
        log.info("WebSocket client authenticated %s", request_log.where(bool(trusted_proxy_ips)))
        log.debug("WebSocket client authenticated as %s", session.get("user"))
        return True

    # One fan-out callback per port (audit M-1): without this, every subscribe_serial registered a
    # NEW on_line callback that was never removed, so K subscribes => K emits per serial line
    # (callback leak + self-amplifying DoS). We keep exactly one callback per port.
    #
    # SocketIO runs with async_mode="threading", so two authenticated clients subscribing to the SAME
    # port execute this handler concurrently in separate threads. The check-then-act below (read prev,
    # remove_line_callback, on_line, store) must be atomic per the shared map: without the lock, two
    # threads can both see the same/None prev, both call conn.on_line(cb), and the last writer wins the
    # store — orphaning the earlier callback on the SerialConnection with no way to ever remove it,
    # re-introducing the exact untracked-callback leak this map exists to prevent.
    # port -> (emit_cb, bound_connection). Tracking the connection the callback is bound TO lets a
    # connection swap re-bind delivery to the new object (see _reconcile_serial_on_open) and lets a
    # re-subscribe detach the callback from the exact connection it was on.
    _serial_subs: dict = {}
    _serial_subs_lock = threading.Lock()

    @socketio.on("subscribe_serial")
    def on_subscribe_serial(data: dict) -> None:
        if not _socket_authed():
            return
        # Coerce any non-object payload (a bare scalar/array) to {} — mirrors _json_body() on the HTTP
        # twin so .get() below can't AttributeError on e.g. a list. `data or {}` only handles falsy.
        if not isinstance(data, dict):
            data = {}
        port = str(data.get("port", ""))
        # Route a rate-limit refusal to the request's OWN port (a portless line is dropped by both
        # clients): normalized here, after the auth check and before any subscription work. The
        # limiter, its ordering and the rejection return are unchanged — only the port field.
        if not cmd_limiter.allow(_client_ip()):  # subscribe is now rate-limited too
            emit("serial_output", {"port": port, "line": "[Rate limited]"})
            return
        if not _known_port(port):
            emit("serial_output", {"port": port, "line": f"[Unknown port {port}]"})
            return
        # Resolve the current connection AND (re)bind atomically under the subscription lock. Fetching the
        # connection outside the lock is a TOCTOU: a managed reconnect (the lifecycle hook below) could
        # replace the connection between the lookup and the bind, so the handler would re-bind delivery onto
        # the already-replaced object — the new connection then emits nothing while the dead one keeps its
        # callback. get_connection takes the DeviceManager lock; the hook likewise takes the subscription
        # lock first and only then the DM lock (never the reverse), so this ordering cannot invert.
        subscribed = False
        with _serial_subs_lock:
            conn = device_manager.get_connection(port)
            if conn is not None and conn.is_connected:
                prev = _serial_subs.get(port)
                if prev is not None:
                    prev_cb, prev_conn = prev
                    # Detach the prior callback from the connection it was actually bound to (which may be a
                    # replaced/older object), not just the current one — no orphaned callback survives.
                    if prev_conn is not None:
                        prev_conn.remove_line_callback(prev_cb)
                    conn.remove_line_callback(prev_cb)
                cb = callbacks.guard(
                    lambda line, p=port: socketio.emit("serial_output", {"port": p, "line": line}))
                _serial_subs[port] = (cb, conn)
                conn.on_line(cb)
                subscribed = True
        if subscribed:
            emit("serial_output", {"port": port, "line": f"[Subscribed to {port}]"})
        else:
            emit("serial_output", {"port": port, "line": f"[Not connected to {port}]"})

    def _reconcile_serial_on_open(port: str, _conn: Any) -> None:
        """Follow the connection lifecycle: when the DeviceManager announces a connection change for a port
        that has an active serial subscription, re-attach that subscription's callback to the port's CURRENT
        connection. This covers a fast disconnect+reconnect where the connection object is replaced but the
        frontend never sampled a "disconnected" poll (so the client-side transition re-subscribe can't fire)
        — delivery follows the managed connection instead of dying on the replaced object. Fires for every
        real replacement path (``open_connection`` rebuild + ``attach_connection`` injected link).

        The bind target is re-read from ``get_connection`` inside the lock, NOT the ``_conn`` announced by
        this callback: a delayed or out-of-order open notification must not pin delivery to a connection that
        is already stale by the time we run. Idempotent and isolation-safe — the callback is removed from the
        previously-bound connection and bound exactly once to the current one, so repeated replacements never
        duplicate lines and one port's stream can never surface under another; a re-announce of the
        already-bound connection is a no-op."""
        with _serial_subs_lock:
            prev = _serial_subs.get(port)
            if prev is None:
                return
            cb, prev_conn = prev
            current = device_manager.get_connection(port)
            if current is None or current is prev_conn:
                return  # nothing live to move onto, or the callback is already on the current connection
            if prev_conn is not None:
                prev_conn.remove_line_callback(cb)  # drop the binding on the replaced object
            current.remove_line_callback(cb)        # guard against a double-bind on the current object
            _serial_subs[port] = (cb, current)
            current.on_line(cb)

    callbacks.register(device_manager.on_connection_opened,
                       device_manager.remove_connection_opened_callback, _reconcile_serial_on_open)

    @socketio.on("send_command")
    def on_send_command(data: dict) -> None:
        if not _socket_authed():
            return
        # Coerce any non-object payload (a bare scalar/array) to {} — mirrors _json_body() on the HTTP
        # twin so .get() below can't AttributeError on e.g. a list. `data or {}` only handles falsy.
        if not isinstance(data, dict):
            data = {}
        port = str(data.get("port", ""))
        # Route a rate-limit refusal to the request's OWN port (a portless line is dropped by both
        # clients): normalized here, after the auth check and before any command work. The limiter,
        # its ordering and the rejection return are unchanged — only the port field.
        if not cmd_limiter.allow(_client_ip()):
            emit("serial_output", {"port": port, "line": "[Rate limited]"})
            return
        command = str(data.get("command", ""))
        # Reject an empty command, mirroring the /api/command HTTP twin (which 400s on
        # `not command`). Without this the WS path fell through to conn.write(""), which appends
        # the line terminator and transmits a bare newline to the attached device — an unvalidated
        # no-op byte onto attack hardware that the HTTP sink refuses. Keep the two sinks symmetric.
        if not command:
            emit("serial_output", {"port": port, "line": "[Empty command ignored]"})
            return
        if len(command) > _MAX_COMMAND_LEN:
            emit("serial_output", {"port": port, "line": "[Command too long]"})
            return
        if not _known_port(port):
            emit("serial_output", {"port": port, "line": f"[Unknown port {port}]"})
            return
        # Never push operator bytes onto a UART esptool is mid-flash on — a stray write can
        # brick the board. Mirrors the /api/command 409 guard; /terminal needs the same shield.
        if flash_engine.is_port_busy(port):
            busy = flash_engine.busy_words(port, f"Port {port} is busy with a flash")
            emit("serial_output", {"port": port, "line": f"[{busy}]"})
            return
        conn = device_manager.get_connection(port)
        if not (conn and conn.is_connected):
            emit("serial_output", {"port": port, "line": f"[Not connected to {port}]"})
            return
        # The same gate and send as /api/command. A socket has no status code, so a dangerous
        # command comes back as its own event for the page to confirm and resend.
        status, body = _send(port, command, _confirmed(data))
        if status == 200:
            _audit_command("serial_command_ws", command, user=session.get("user"), port=port)
            emit("serial_output", {"port": port, "line": f"> {command}"})
            if "note" in body:
                emit("serial_output", {"port": port, "line": f"[{body['note']}]"})
        elif body.get("needs_confirm"):
            emit("confirm_required", {"port": port, "command": command,
                                      "danger": body["danger"], "label": body["label"]})
        elif status == 500:
            emit("serial_output", {"port": port, "line": "[Error sending command]"})
        else:
            emit("serial_output", {"port": port, "line": f"[{body['error']}]"})

    # ── Host shell (opt-in, loopback-only, never LAN) ─────────────────────────────────────────────────
    # These handlers are DEFINED ONLY when the envelope said enabled. On a LAN bind, or without the
    # CC_WEB_HOST_SHELL opt-in, they do not exist at all — a client cannot conjure a host shell into being
    # by emitting the event, because there is nothing listening. Each socket (sid) owns at most one shell,
    # torn down on close or disconnect. Auth + rate-limit + audit mirror the serial send_command path.
    if host_shell_enabled:
        _host_shells: dict = {}          # sid -> HostShellSession
        _host_shells_lock = threading.Lock()
        _host_shell_starting: set[str] = set()
        _host_shell_close_requested: set[str] = set()

        def _close_host_shell(sid: str, expected_session=None) -> None:
            with _host_shells_lock:
                sess = _host_shells.get(sid)
                if sess is None or (expected_session is not None and sess is not expected_session):
                    return
                _host_shell_close_requested.add(sid)
                if sid in _host_shell_starting:
                    return  # start's completion owns the pending close; never forget an in-flight start
            if sess is not None:
                sess.kill()
                with _host_shells_lock:
                    if _host_shells.get(sid) is sess:
                        del _host_shells[sid]
                        _host_shell_close_requested.discard(sid)

        @socketio.on("host_shell_open")
        def on_host_shell_open(_data=None) -> None:
            if not _socket_authed():
                return
            sid = request.sid
            with _sids_lock:
                if sid not in _connected_sids:
                    return
                with _host_shells_lock:
                    if sid in _host_shells:
                        emit("host_shell_status", {"open": sid not in _host_shell_close_requested})
                        return
                    # Register before starting, and retain ownership if disconnect arrives during start.
                    sess = host_shell.HostShellSession(
                        lambda text, s=sid: socketio.emit("host_shell_output", {"text": text}, to=s))
                    _host_shells[sid] = sess
                    _host_shell_starting.add(sid)
            try:
                _audit("host_shell_open", user=session.get("user"))
                with _host_shells_lock:
                    should_start = sid not in _host_shell_close_requested
                if should_start:
                    sess.start()
            except BaseException as original:
                with _host_shells_lock:
                    _host_shell_starting.discard(sid)
                try:
                    _close_host_shell(sid, expected_session=sess)
                except BaseException as cleanup_error:
                    raise original from cleanup_error
                raise
            else:
                with _host_shells_lock:
                    _host_shell_starting.discard(sid)
                    should_close = sid in _host_shell_close_requested
                if should_close:
                    _close_host_shell(sid, expected_session=sess)
                emit("host_shell_status", {"open": not should_close})

        @socketio.on("host_shell_input")
        def on_host_shell_input(data=None) -> None:
            if not _socket_authed():
                return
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
                sess = _host_shells.get(request.sid)
            if sess is None:
                emit("host_shell_output", {"text": "[host shell not open]\r\n"})
                return
            _audit_counted("host_shell_input", user=session.get("user"))
            sess.write(text)

        @socketio.on("host_shell_resize")
        def on_host_shell_resize(data=None) -> None:
            if not _socket_authed():
                return
            if not isinstance(data, dict):
                data = {}
            with _host_shells_lock:
                sess = _host_shells.get(request.sid)
            if sess is not None:
                try:
                    sess.resize(int(data.get("cols", 80)), int(data.get("rows", 24)))
                except (TypeError, ValueError):
                    pass

        @socketio.on("host_shell_close")
        def on_host_shell_close(_data=None) -> None:
            _close_host_shell(request.sid)
            emit("host_shell_status", {"open": False})

    # ONE unified disconnect handler (Flask-SocketIO allows a single handler per event): de-register the
    # sid from generation tracking AND, when host-shell is enabled, tear down that sid's PTY. Defined
    # unconditionally so socket bookkeeping is cleaned up on every bind, not only when host-shell is on —
    # a second @socketio.on("disconnect") would have silently replaced this one.
    @socketio.on("disconnect")
    def on_ws_disconnect() -> None:
        sid = request.sid
        with _sids_lock:
            _connected_sids.pop(sid, None)
        if host_shell_enabled:
            # Never leak a live shell process when the socket goes away.
            _close_host_shell(sid)

    # Socket.IO handlers run outside Flask's request callbacks. Fence those callbacks too;
    # a closing connect handler must explicitly refuse, because None would accept a connection.
    for event, handler in tuple(socketio.server.handlers.get("/", {}).items()):
        if event != "disconnect":
            socketio.server.handlers["/"][event] = callbacks.guard(
                handler, closed_result=False if event == "connect" else None)
    engine_connect = socketio.server.eio.handlers.get("connect")
    if engine_connect is not None:
        socketio.server.eio.handlers["connect"] = callbacks.guard(engine_connect, closed_result=False)

    def _stop_cancellable_work() -> None:
        """Tell the crack, the macro, the tool installs, the scans and the work on the boards
        that does not write to stop. Each is told whatever happened to the others, and what
        failed is raised together afterwards."""
        failed = []
        for stop in (_stop_crack, macro_recorder.stop_playback, _tool_job_registry.cancel_all,
                     recon_service.cancel_all, flash_engine.cancel_all):
            try:
                stop()
            except Exception as error:  # noqa: BLE001 -- the other stops still have to be sent
                failed.append(error)
        if failed:
            raise ExceptionGroup("not all running work could be told to stop", failed)

    def _begin_close() -> None:
        callbacks.fence()
        _desktop_bootstrap.invalidate()
        # A request admitted before the fence may still be on its way to starting work.
        with _start_lock:
            _closing.set()
        os_work.begin_close()
        _stop_cancellable_work()

    def _finish_close() -> None:
        # The owned listener is already closed. Allow admitted actions to finish before disconnecting
        # their clients and removing observers; no request or socket callback can start new work.
        # A request still in progress can itself be writing to a device (a qFlipper update runs
        # inside its request), so it gets the same ceiling as a flash.
        try:
            os_work.wait_for_close(server_lifecycle.FLASH_WAIT_SECONDS)
        except TimeoutError as exc:
            log.error("OS write close wait ended: %s", exc)
        callbacks.close(timeout=server_lifecycle.FLASH_WAIT_SECONDS)
        # Engine.IO disconnect() waits for queue.join(). A polling client may leave a close
        # sentinel queued, so desktop teardown must not depend on another client request.
        engine = socketio.server.eio
        for client in tuple(engine.sockets.values()):
            client.close(wait=False, reason=engine.reason.SERVER_DISCONNECT)
        engine.sockets.clear()
        socketio.server.shutdown()

        # Admitted requests/Socket.IO handlers have finished, so no new background job can appear.
        # Stop again all the same: it costs nothing when the first stop reached everything.
        try:
            _stop_cancellable_work()
        finally:
            # The wait is bounded, so it runs even when a stop could not be sent, and names what
            # is still running. A flash is left to complete instead of tearing down its connection.
            try:
                work.close(server_lifecycle.STOP_WAIT_SECONDS, server_lifecycle.FLASH_WAIT_SECONDS)
            finally:
                try:
                    recon_service.close()
                except Exception:  # noqa: BLE001 -- the rest of the close still has to run
                    log.exception("the scans that could not be saved were not tried at close")
        if host_shell_enabled:
            with _host_shells_lock:
                sessions = tuple(_host_shells)
            for sid in sessions:
                _close_host_shell(sid)
        with _serial_subs_lock:
            for port, (callback, conn) in tuple(_serial_subs.items()):
                conn.remove_line_callback(callback)
                del _serial_subs[port]
        with _gps_connections_lock:
            for ident, (conn, feed) in tuple(_gps_connections.items()):
                conn.remove_line_callback(feed)
                del _gps_connections[ident]

    def _close_work():
        return (server_lifecycle.tracked_board_work(work, flash_engine)
                + server_lifecycle.os_close_work(os_work))

    def _wait_for_safe_close():
        deadline = time.monotonic() + server_lifecycle.FLASH_WAIT_SECONDS
        os_work.wait_for_close(server_lifecycle.FLASH_WAIT_SECONDS)
        work.close(server_lifecycle.STOP_WAIT_SECONDS, max(0, deadline - time.monotonic()))
        flash_engine.wait_for_close(max(0, deadline - time.monotonic()))

    def _stop_for_explicit_close():
        failed = []
        for row in flash_engine.close_work():
            if row["over"]:
                continue
            try:
                flash_engine.cancel(row["port"], meant=True)
            except Exception as exc:
                failed.append(exc)
        try:
            os_work.begin_close()
        except Exception as exc:
            failed.append(exc)
        if failed:
            raise ExceptionGroup("some work could not be asked to stop", failed)

    close_hold = server_lifecycle.DesktopCloseHold(
        _close_work, _begin_close, os_work.stop_checking_for_close,
        wait=_wait_for_safe_close, stop_now=_stop_for_explicit_close)
    app.extensions["cc_close_hold"] = close_hold

    def _desktop_close_only():
        if desktop_token is None:
            abort(404)

    def _close_answer(answer):
        return jsonify({"may_close": answer.may_close,
                        "work": [vars(item) for item in answer.work],
                        "error": answer.error, "requested": answer.requested,
                        "waiting": answer.waiting})

    @app.route("/api/desktop-close/status", methods=["POST"])
    @requires_auth
    @requires_csrf
    def desktop_close_status():
        _desktop_close_only()
        return _close_answer(close_hold.status())

    @app.route("/api/desktop-close/when-safe", methods=["POST"])
    @requires_auth
    @requires_csrf
    def desktop_close_when_safe():
        _desktop_close_only()
        return _close_answer(close_hold.close_when_safe())

    @app.route("/api/desktop-close/dismiss", methods=["POST"])
    @requires_auth
    @requires_csrf
    def desktop_close_dismiss():
        _desktop_close_only()
        return _close_answer(close_hold.dismiss())

    @app.route("/api/desktop-close/end-now", methods=["POST"])
    @requires_auth
    @requires_csrf
    def desktop_close_end_now():
        _desktop_close_only()
        if _json_body().get("confirm") != "end-this-work":
            return jsonify({"error": "confirm the work that may be left incomplete"}), 400
        return _close_answer(close_hold.end_now())

    app.extensions["cc_begin_close"] = _begin_close
    app.extensions["cc_finish_close"] = _finish_close
    return app, socketio


def _compute_allowed_origins(host: str, port: int) -> list[str]:
    """Build the explicit CORS/WebSocket origin allowlist for this bind."""
    origins: set[str] = set()
    for h in ("127.0.0.1", "localhost"):
        origins.add(f"http://{h}:{port}")
        origins.add(f"https://{h}:{port}")
    if host in ("::1", "::"):
        # An IPv6 bind is reached on this computer as http://[::1]:<port>, and that is the Origin
        # the browser sends. Without it the sign-in works and every live update is refused.
        origins.add(f"http://[::1]:{port}")
        origins.add(f"https://[::1]:{port}")
    hosts: list[str] = []
    if host in ("0.0.0.0", "::"):
        # Wildcard bind: a LAN client's Origin header is the server's REAL LAN IP, which is neither
        # localhost nor "0.0.0.0". Without adding it, engineio rejects the Socket.IO handshake and every
        # real-time feature silently dies. Enumerate the machine's own addresses (best-effort).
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
        hh = f"[{h}]" if ":" in h else h  # bracket IPv6 literals in a URL origin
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
    from src.core.install import captures_dir
    from src.core.update_checker import UpdateChecker
    from src.ui.web.ble_history_runtime import BleHistoryRuntime
    from src.ui.web.server_lifecycle import close_preserving_primary
    from src.ui.web.update_runtime import UpdateAvailability, WebRuntimeCleanup
    from src.version import __version__

    callbacks = CallbackScope()
    # One settings snapshot fixes this runtime's BLE-history policy for its whole lifetime (restart
    # to change; a later /api/settings edit never swaps the sink or relabels the run). Default
    # disabled; memory is opt-in and never touches disk. The hub is deferred so the started memory
    # sink can be injected BEFORE any subscription is admitted that could submit into it.
    history = BleHistoryRuntime(decide_ble_history_policy(app_settings.load_settings()))
    # The capture library (handshakes, PMKIDs, recovered keys) is user data. Give the store its
    # file so it is loaded at start and rewritten after every change.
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
        )
        app.config["cc_hub"] = hub
        owner.attach_app(app)
        if not owner.checker.start():
            raise RuntimeError("update availability worker did not start")
    except BaseException as original:
        close_preserving_primary(owner, original)
        raise
    return app, socketio, owner.begin_close, owner.close


def create_desktop_server(device_manager, flash_engine, event_bus, target_pool, *,
                          audit=None, desktop_token=None):
    """Build an owned local server; its assigned port is used for the exact origin allowlist."""
    from src.ui.web.server_lifecycle import OwnedWebServer

    def build(port):
        app, _socketio, begin_close, finish_close = _build_web_runtime(
            device_manager, flash_engine, event_bus, target_pool,
            host="127.0.0.1", port=port, audit=audit, desktop_token=desktop_token,
        )
        return app, begin_close, finish_close

    return OwnedWebServer(build)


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
) -> int:
    """Create and run the hardened Flask web remote UI.

    Defaults to binding 127.0.0.1. Binding to a non-local address requires the
    explicit opt-in CC_WEB_ALLOW_LAN=1 (and TLS via CC_WEB_CERT/CC_WEB_KEY is
    strongly recommended for LAN exposure).

    ``ready`` (optional): a caller-owned readiness signal with a ``serving(url)`` method. When
    given, ``serving(url)`` is called exactly once from the server's own first
    ``service_actions``, which proves THIS process's listener is serving (never an external
    port), with ``url`` derived from the real bound address. It is duck-typed and never imported,
    so there is no dependency on the caller module.
    """
    is_local = host in LOOPBACK_HOSTS
    if desktop_token is not None and not is_local:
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
        app, _socketio, _begin_close, _finish_close = _build_web_runtime(
            device_manager, flash_engine, event_bus, target_pool,
            host=host, port=bound_port, audit=audit, desktop_token=desktop_token,
        )
        return app

    return _serve_web_runtime(build, host, port, is_local, ready)


def _ready_url(scheme: str, host: str, port: int) -> str:
    """The URL a browser should open, from the REAL bind: wildcard/IPv6 display host + the actual
    bound port. Never a guess — the port comes from the server that actually bound."""
    if host in ("0.0.0.0", ""):
        display = "127.0.0.1"
    elif host in ("::", "::0"):
        display = "[::1]"
    elif ":" in host:            # an IPv6 literal
        display = f"[{host}]"
    else:
        display = host
    return f"{scheme}://{display}:{port}"


def _serve_owned(build, host, port, scheme, ssl_args, ready):
    """Bind the listener, build the app for the port that was bound, and serve on this thread.

    The listener comes first because the Socket.IO origin allowlist is fixed when the app is built:
    with ``--port 0`` only the bound socket knows the real port. ``build(port)`` returns the app.

    Readiness fires from the server's own first ``service_actions`` (the OwnedWebServer pattern), so
    no external listener or HTTP response can signal it, and a bind failure raises before anything
    is built. The URL is derived from the real bound port and published through ``ready.serving``
    before the event is set. One main-thread owner: on normal exit and on any failure the listener
    is closed first and the app's runtime second. Cleanup preserves the first process-control
    failure and retains any unresolved owner."""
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
            server.app = app
            url = _ready_url(scheme, host, server.server_port)
            log.info("Starting web UI on %s (bind %s, origins=%s)", url, host,
                     _compute_allowed_origins(host, server.server_port))
            if ready is not None:
                original_service_actions = server.service_actions
                signalled = False

                def service_actions():   # an instance attribute, so it takes no self
                    nonlocal signalled
                    if not signalled:
                        signalled = True
                        ready.serving(url)   # publish the URL, then set the event, exactly once
                    original_service_actions()

                server.service_actions = service_actions
            server.serve_forever()
        finally:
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
    # This app runs SocketIO in threading mode (async_mode="threading" at construction) for
    # stability with the serial/threading-heavy core — so it serves on the Werkzeug DEV server,
    # which is explicitly not hardened for hostile exposure (single-process, weak request
    # parsing). We must never *silently* serve LAN traffic on it: for a non-local bind, require
    # either a fronting reverse proxy (the recommended path) or an extra explicit opt-in
    # (CC_WEB_ALLOW_DEV_SERVER=1) acknowledging the risk. Localhost is unchanged.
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
