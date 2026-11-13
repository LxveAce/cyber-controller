"""Cyber Controller — main entry point.

Usage:
    cyber-controller [--ui desktop|web] [--log-level DEBUG|INFO|WARNING|ERROR]
    cyber-controller --ui web [--host 0.0.0.0] [--port 5000]

Parses CLI arguments, initialises logging, and launches the selected UI.
"""

from __future__ import annotations

import argparse
import atexit
import contextlib
import logging
import logging.handlers
import multiprocessing
import os
import re
import signal
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

from src.core.display import can_show_windows, has_display

log = logging.getLogger("cyber-controller")

_UI_CHOICES = ("desktop", "web")
# Older --ui values still work so existing shortcuts and docs don't break; they normalize to the two
# current modes with a one-line deprecation notice. The old widget GUIs (qt/tk/tui) map to "desktop".
_UI_LEGACY = {"qt": "desktop", "qtweb": "desktop", "webview": "desktop", "gui": "desktop",
              "tk": "web", "tui": "web"}
_LOG_FORMAT = "%(asctime)s  %(levelname)-8s  %(name)s  %(message)s"
_LOG_DATE = "%H:%M:%S"
_LOG_FILE_BYTES = 1024 * 1024
_LOG_FILE_BACKUPS = 3
# The web server logs every request line. Two query values in those lines are live credentials:
# the one-time sign-in token and the Socket.IO session id.
_URL_SECRET = re.compile(r"""\b((?:token|sid)=)[^&\s"']+""")
# It also colours them for a terminal. In a file the colour codes are noise.
_TERMINAL_COLOUR = re.compile(r"\x1b\[[0-9;]*m")


# ── CLI ──────────────────────────────────────────────────────────────

def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="cyber-controller",
        description="Cyberdeck-oriented all-in-one security hardware controller.",
    )
    parser.add_argument(
        "--ui",
        choices=(*_UI_CHOICES, *_UI_LEGACY),
        metavar="{desktop,web}",
        default=None,
        help="Interface to launch: 'desktop' (a native window) or 'web' (served for a browser). "
             "If omitted, a launcher dialog asks which one.",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Logging verbosity (default: INFO).",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="Path of the log file (default: logs/cyber-controller.log in the user data folder).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Web UI bind address (default: 127.0.0.1 — local only). "
             "Use 0.0.0.0 for LAN ONLY with CC_WEB_ALLOW_LAN=1 (TLS recommended).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=5000,
        help="Web UI port (default: 5000).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="With --ui web: serve and open no browser. Sign in with the web user and password. "
             "Use --port 0 to let the system pick a free port; the log names the address.",
    )
    parser.add_argument(
        "--deadman-setup",
        action="store_true",
        help="Run the Dead Man's Switch password & duress setup (host-side provisioning) and exit. "
             "Collects a boot password (hashed host-side, never stored) + arm/wipe config and bakes "
             "the guardcfg bundle. Owner-only defensive use.",
    )
    parser.add_argument(
        "--create-physical-key",
        action="store_true",
        help="Provision a USB stick as a physical unlock key, then exit. Owner-only defensive use.",
    )
    parser.add_argument(
        "--key-drive",
        default=None,
        help="USB target path for --create-physical-key (skip the interactive drive picker).",
    )
    parser.add_argument(
        "--set-admin-password",
        action="store_true",
        help="Set the access-gate admin password (stored as a salted scrypt verifier), then exit.",
    )
    parser.add_argument(
        "--gate-policy",
        choices=("both", "either", "password", "key"),
        default=None,
        help="Set the access-gate policy (both = password AND key; either = OR), then exit.",
    )
    parser.add_argument(
        "--gate-status",
        action="store_true",
        help="Print the access-gate configuration and exit.",
    )
    parser.add_argument(
        "--clear-gate",
        action="store_true",
        help="Remove the access gate (admin password + physical key), then exit.",
    )
    parser.add_argument(
        "--recover-gate",
        action="store_true",
        help="Rebuild an access-gate configuration that cannot be read, from the admin password, "
             "the recovery code or an inserted key that opens the encrypted vault, then exit.",
    )
    parser.add_argument(
        "--reset-after-wipe",
        action="store_true",
        help="Start this copy fresh after its duress wipe ran: destroy what the wipe left, if "
             "anything, and remove its mark. Then exit.",
    )
    parser.add_argument(
        "--new-recovery-code",
        action="store_true",
        help="Make a recovery code for the access gate and show it once, then exit. Typed at the "
             "unlock prompt, it stands in for a forgotten password or a lost key.",
    )
    parser.add_argument(
        "--remove-recovery-code",
        action="store_true",
        help="Make the access gate accept no recovery code any more, then exit.",
    )
    parser.add_argument(
        "--flash-tails",
        action="store_true",
        help="Flash the Tails OS (amnesiac live OS) image to a removable USB, then exit. Destructive.",
    )
    parser.add_argument("--tails-image", default=None, help="Path to a local Tails .img to flash (recommended: download + verify from tails.net first).")
    parser.add_argument("--tails-sha256", default=None, help="Expected SHA-256 of the Tails image (from the official checksum).")
    parser.add_argument("--tails-sig", default=None, help="Path to the detached OpenPGP .sig to verify against the Tails signing key (needs gpg).")
    parser.add_argument("--target", default=None, help="Target removable device for --flash-tails / --flash-os (e.g. \\\\.\\PhysicalDrive2 or /dev/sdX); skips the picker.")
    parser.add_argument("--yes", action="store_true", help="Skip the destructive-write confirmation prompt (use with care).")
    # Software-OS catalog (Kali / Tails / Arch / ... to USB)
    parser.add_argument("--list-os", action="store_true", help="List the flashable PC/USB operating systems in the catalog, then exit.")
    parser.add_argument("--flash-os", default=None, metavar="ID", help="Flash a catalog OS (e.g. kali, tails, arch) to a removable USB, then exit. Destructive.")
    parser.add_argument("--os-image", default=None, help="Path to a local OS image (.iso/.img) for --flash-os (skips download).")
    parser.add_argument("--os-sig", default=None, help="Path to a detached OpenPGP .sig for --flash-os (image_sig OSes).")
    parser.add_argument("--offline", action="store_true", help="For --flash-os: use the bundled (pinned) version instead of resolving the latest online.")
    parser.add_argument("--verify-backup", default=None, metavar="PATH", help="Re-hash a firmware backup .bin against its .meta sidecar and report whether it's intact, then exit.")
    parser.add_argument("--list-backups", nargs="?", const="", default=None, metavar="DIR", help="List firmware backups (.bin + .meta) in DIR, or the default backups folder if DIR is omitted, then exit.")
    parser.add_argument("--wardrive-summary", default=None, metavar="CSV", help="Print headline stats (networks, encryption mix, bands, channels, RSSI) for a WiGLE wardrive CSV, then exit.")
    parser.add_argument("--wardrive-plan", default=None, metavar="CSV", help="Print a channel-coverage plan (per-channel network yield, the coverage curve, and the top-N busiest-channel assignment) for a WiGLE wardrive CSV, then exit.")
    parser.add_argument("--wardrive-plan-nodes", type=int, default=3, metavar="N", help="How many simultaneous radios/nodes --wardrive-plan should assign to the busiest channels (default 3).")
    parser.add_argument("--wardrive-kml", default=None, metavar="CSV", help="Convert a WiGLE wardrive CSV to KML (Google Earth) on stdout, then exit.")
    parser.add_argument("--wardrive-gpx", default=None, metavar="CSV", help="Convert a WiGLE wardrive CSV to GPX 1.1 waypoints on stdout, then exit.")
    parser.add_argument("--wardrive-geojson", default=None, metavar="CSV", help="Convert a WiGLE wardrive CSV to a GeoJSON FeatureCollection on stdout, then exit.")
    parser.add_argument("--antenna", default=None, metavar="FREQ", help="Antenna length calculator: print full/half/quarter/etc element lengths (metric + imperial) for a frequency (e.g. 433, 433MHz, 2.4GHz), then exit.")
    parser.add_argument("--antenna-unit", default="mhz", help="Unit for a bare --antenna number: hz/khz/mhz/ghz (default mhz). Ignored when the value carries its own unit.")
    parser.add_argument("--antenna-vf", type=float, default=1.0, metavar="VF", help="Velocity factor for --antenna: 1.0 = free-space/theoretical; ~0.95 for a real bare wire; a coax's own VF (RG-58 ~0.66) for a stub.")
    parser.add_argument("--check-firmware-updates", action="store_true", help="Check GitHub for newer releases of your cached firmware (one call per cached profile), print any updates, then exit.")
    parser.add_argument("--mission", default=None, metavar="FILE", help="Dry-run a mission JSON: print the ordered schedule + any SAFE/ARMED refusals, then exit (no device I/O). Send with: python -m src.core.mission_runner FILE --execute.")
    return parser.parse_args(argv)


# ── Logging ──────────────────────────────────────────────────────────

class _RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return _URL_SECRET.sub(r"\1<redacted>", super().format(record))


class _FileFormatter(_RedactingFormatter):
    def format(self, record: logging.LogRecord) -> str:
        return _TERMINAL_COLOUR.sub("", super().format(record))


def _default_log_file() -> Path:
    return Path.home() / ".cyber-controller" / "logs" / "cyber-controller.log"


def _setup_logging(level: str, log_file: str | None = None) -> logging.Handler | None:
    """Attach the console, ring and file handlers. Returns the file handler, or None when there
    is no log file."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level, logging.INFO))

    # Console handler
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(_RedactingFormatter(_LOG_FORMAT, datefmt=_LOG_DATE))
    root.addHandler(console)

    # In-memory ring buffer so Help ▸ Report a Bug can attach recent logs (redacted). Session-only.
    try:
        from src.core.diagnostics import install_ring_handler

        install_ring_handler()
    except Exception:  # noqa: BLE001 — diagnostics capture must never block startup
        pass

    # The log file. It is a diagnostic sink, so a path the process cannot create (its
    # parent is a regular file, it is itself a directory, its drive does not exist, or Python
    # rejects the name) is reported once through the console and ring handlers above and startup
    # continues without it; it must never end the launch in a traceback.
    if log_file:
        try:
            path = Path(log_file)
            path.parent.mkdir(parents=True, exist_ok=True)
            fh = logging.handlers.RotatingFileHandler(
                str(path), maxBytes=_LOG_FILE_BYTES, backupCount=_LOG_FILE_BACKUPS,
                encoding="utf-8")
        except (OSError, ValueError) as exc:
            log.warning("log file %s could not be opened (%s); logging to the console only",
                        log_file, exc)
            return None
        # A file outlives the day it was written on, so its lines carry the date as well.
        fh.setFormatter(_FileFormatter(_LOG_FORMAT))
        root.addHandler(fh)
        return fh
    return None


# ── Core bootstrapping ──────────────────────────────────────────────

def _firmware_vault():
    """The firmware cache on the folder saved in settings, or on the default folder when that one
    cannot be created. A drive that is no longer there must not keep the app from starting."""
    from src.core.firmware_vault import FirmwareVault, configured_vault_dir

    stored = configured_vault_dir()
    try:
        return FirmwareVault(stored)
    except (OSError, ValueError) as exc:
        vault = FirmwareVault()
        log.warning("The firmware folder %s cannot be used (%s). Using %s for this run; choose "
                    "another folder in Settings.", stored, exc, vault.vault_dir)
        return vault


def _bootstrap():
    """Create shared core objects used by every UI."""
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.core.health_monitor import HealthMonitor
    from src.core.macro_recorder import MacroRecorder
    from src.security import audit_trail

    dm = DeviceManager()
    fe = FlashEngine()
    bus = EventBus()
    pool = TargetPool(bus)
    vault = _firmware_vault()
    health = HealthMonitor()
    macro = MacroRecorder()
    # Ship with starter macros: seed the bundled cc_*.json builtins on first run so the list is not
    # empty. Idempotent + never clobbers a user macro; a builtin the user deletes is not re-seeded.
    try:
        seeded = macro.seed_default_macros()
        if seeded:
            log.info("Seeded %d starter macro(s) into the macros dir", len(seeded))
    except Exception:
        log.debug("Starter-macro seeding skipped", exc_info=True)
    # The activity log: owner-only, hash-chained, and the same file the access gate wrote to a
    # moment ago. The counts it still holds when the app closes are written then.
    audit = audit_trail.app_trail()
    audit.record("app_start", {})
    atexit.register(audit.flush)

    dm.start_hotplug()
    atexit.register(dm.shutdown)

    return dm, fe, bus, pool, vault, health, macro, audit


# ── UI launchers ─────────────────────────────────────────────────────
# Two modes only: "desktop" (a native window over the reform web UI) and "web" (served for a browser).
# The old widget interfaces (PyQt Classic, Tkinter, Textual) were retired from the launcher.

@contextlib.contextmanager
def _termination_as_interrupt():
    """Deliver SIGTERM, and Ctrl+Break on Windows, as Ctrl+C while the body runs.

    Their default action ends the process on the spot: nothing is drained and no port is closed.
    As an interrupt, a service stop or a plain ``kill`` takes the shutdown path Ctrl+C takes.
    Use it only around a loop that answers SIGINT. Under a loop that gives Python no chance to
    run a handler, the signal would be ignored instead.
    """
    previous = {}
    for name in ("SIGTERM", "SIGBREAK"):
        signum = getattr(signal, name, None)
        if signum is not None:
            previous[signum] = signal.signal(
                signum, lambda *_: signal.raise_signal(signal.SIGINT))
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


@contextlib.contextmanager
def _ctrl_c_handed_back():
    """Put back the Ctrl+C handler the body found, however the body ends.

    A window toolkit takes SIGINT for its own loop when it starts: pywebview's Windows backend
    installs a handler that only sets a flag for a timer of its window. If the window then fails
    to open, that handler stays. The next interface would get its interrupts, and its SIGTERM,
    which is passed on as an interrupt, delivered to a window that no longer exists.
    """
    previous = signal.getsignal(signal.SIGINT)
    try:
        yield
    finally:
        if previous is not None:  # None: set from outside Python, and cannot be put back from here
            signal.signal(signal.SIGINT, previous)


def _launch_web(dm, fe, bus, pool, vault=None, health=None, macro=None,
                host="127.0.0.1", port=5000, audit=None, open_browser=True) -> int:
    log.info("Launching Flask web remote UI")
    try:
        from src.security.desktop_bootstrap import LOOPBACK_HOSTS, DesktopBootstrap
        from src.ui.web.app import launch_web
        # The web UI has no window of its own — it serves a browser. In a packaged --windowed build
        # there's no console to show the URL, so a user who picked "Web Remote" from the launcher would
        # see nothing. Open the default browser once the server we start reports that it is serving.
        ready = LaunchReady()
        bootstrap = None
        if not open_browser:
            log.info("Started with --no-browser, so no browser is opened.")
        elif not has_display():
            log.info("No display in this session, so no browser is opened.")
        else:
            sign_in = ""
            if host in LOOPBACK_HOSTS:
                # The browser on this computer is signed in the way the desktop window is: by a
                # token that works once. Without it a fresh install asks for a password that was
                # only ever printed to a console the packaged build does not have.
                bootstrap = DesktopBootstrap()
                sign_in = f"/desktop-auth?token={quote(bootstrap.rotate(), safe='')}"
            _open_browser_when_ready(ready, host, port, sign_in)
        with _termination_as_interrupt():
            return launch_web(dm, fe, bus, pool, host=host, port=port, audit=audit,
                              desktop_token=bootstrap, ready=ready)
    except ImportError as exc:
        log.exception("Browser UI startup import failed (module: %s)",
                      exc.name or "unspecified; see traceback")
        return 1


NO_WEBVIEW2 = (
    "Cyber Controller could not open its own window, because this computer does not have "
    "Microsoft's WebView2 runtime. The workspace opens in your browser instead.\n\n"
    "To get the window, install the WebView2 runtime from "
    "https://developer.microsoft.com/microsoft-edge/webview2/ and start Cyber Controller again.")


def _launch_desktop(dm, fe, bus, pool, vault=None, health=None, macro=None, audit=None) -> int:
    """The "Normal GUI": a native desktop window over the reform web UI. Loopback-only, no LAN listener.

    Renders through the platform's own webview via pywebview (WebView2 on Windows, WebKitGTK on Linux),
    so it runs the same on Windows and Linux, ARM and x86, without bundling a browser. Where a system
    webview isn't available it falls back to the QtWebEngine shell (heavier, but self-contained). Force
    one path with CC_DESKTOP_SHELL=pywebview|qtweb."""
    import importlib.util
    import os

    from src.ui.web.server_lifecycle import DesktopCleanupError
    shell = os.environ.get("CC_DESKTOP_SHELL", "").strip().lower()
    if shell == "qtweb":
        return _launch_desktop_qt(dm, fe, bus, pool, vault, health, macro, audit)

    # Prefer the system webview (pywebview). It can fail two ways that must BOTH fall through: it isn't
    # installed (desktop.launch_desktop returns 1, it doesn't raise), or its platform backend fails at
    # runtime (no WebKit2GTK / no $DISPLAY on Linux → an exception from webview.start()). Handle both.
    no_engine = False
    if importlib.util.find_spec("webview") is not None:
        log.info("Launching the desktop window (system webview via pywebview) over the reform UI")
        try:
            from src.ui.web.desktop import NO_ENGINE, launch_desktop
            # A pywebview window answers SIGINT by closing, so the signals can be passed on.
            with _ctrl_c_handed_back(), _termination_as_interrupt():
                rc = launch_desktop(dm, fe, bus, pool, audit=audit)
            if rc == 0:
                return rc
            no_engine = rc == NO_ENGINE
            log.warning("The system-webview shell did not start (rc=%s)", rc)
        except DesktopCleanupError:
            # A second backend would duplicate the old listener or callback owners.
            raise
        except Exception as exc:  # noqa: BLE001 — any backend failure should fall back, not crash
            log.warning("The system-webview shell failed (%s): %s",
                        type(exc).__name__, exc, exc_info=True)
    else:
        log.info("pywebview is not installed; trying the QtWebEngine desktop window")

    if shell == "pywebview":
        log.error("The selected pywebview shell could not start; see the preceding diagnostic. "
                  "Run --ui web to try the browser interface.")
        return 1

    if importlib.util.find_spec("PyQt5") is None:
        # No Qt here, as in the Windows build. Its window is not tried, and nothing is logged as
        # a failure of something that was never there.
        log.info("Qt is not installed, so the Qt desktop window is not tried.")
        rc = 1
    else:
        try:
            with _ctrl_c_handed_back():
                rc = _launch_desktop_qt(dm, fe, bus, pool, vault, health, macro, audit)
        except DesktopCleanupError:
            # The Qt runtime did not stop. A browser runtime beside it would duplicate it.
            raise
        except Exception as exc:  # noqa: BLE001 -- the browser is still worth trying
            # An ordinary error means the Qt shell cleaned up after itself before it raised.
            log.warning("The Qt desktop window failed (%s): %s", type(exc).__name__, exc,
                        exc_info=True)
            rc = 1
    if rc == 0:
        return rc
    # No native window shell could open at all (no system webview, and QtWebEngine isn't bundled). Never
    # leave a --windowed build dead with no window and no message — fall back to the browser UI so the
    # app always lands somewhere usable.
    log.warning("No native desktop window shell available; falling back to the browser UI.")
    if no_engine:
        # The app was started as a window and comes up as a tab. Say why, once, before it does.
        _tell_user(NO_WEBVIEW2)
    return _launch_web(dm, fe, bus, pool, vault, health, macro, audit=audit)


def _launch_desktop_qt(dm, fe, bus, pool, vault=None, health=None, macro=None, audit=None) -> int:
    """QtWebEngine fallback for the desktop window — a PyQt app rendering the same reform HTML/CSS.
    Loopback-only, no LAN listener. Self-contained (bundles Chromium) for platforms with no system
    webview; used automatically when pywebview isn't available, or via CC_DESKTOP_SHELL=qtweb."""
    log.info("Launching the desktop window (PyQt/QtWebEngine) over the reform UI")
    try:
        from src.ui.web.desktop_qt import launch_desktop_qt
        return launch_desktop_qt(dm, fe, bus, pool, audit=audit)
    except ImportError as exc:
        log.exception("Qt desktop UI startup import failed (module: %s)",
                      exc.name or "unspecified; see traceback")
        return 1


_BROWSER_READY_SECONDS = 15.0


class LaunchReady:
    """Readiness of the web server this process starts, reported from inside its own serving loop.

    The server publishes the URL it actually serves, logs it, and then sets the event, so a
    waiter that sees the event always sees the URL, and the log carries the real URL for a manual
    open whether or not a browser helper is running. Nothing outside this process can set it: a
    bind failure or an unrelated listener on the port never produces readiness.
    """

    def __init__(self) -> None:
        self.event = threading.Event()
        self.url: str | None = None

    def serving(self, url: str) -> None:
        self.url = url
        log.info("Web remote serving at %s", url)
        self.event.set()


def _open_browser_when_ready(ready: LaunchReady, host: str, port: int, path: str = "", *,
                             opener=None, wait: float = _BROWSER_READY_SECONDS,
                             clock=time.monotonic):
    """Open the default browser once the server reports serving, in a daemon thread so it never
    blocks the server. Opens nothing when no report arrives within the deadline or arrives late.
    Returns the helper thread, or None when the helper itself could not start; the server still
    runs. Readiness means the owned serving loop was reached, not that a page rendered. Before
    readiness only the bind configuration is logged; the usable URL is the one the server
    reports, never a guess from host and port (a guess is wrong for TLS and IPv6 binds).

    ``path`` is appended to the reported URL for the browser only. It carries the one-time
    sign-in token, so it is never logged."""

    def _go() -> None:
        import webbrowser

        deadline = clock() + wait
        signalled = ready.event.wait(max(0.0, deadline - clock()))
        if not signalled or clock() > deadline or not ready.url:
            log.warning("Web remote did not report serving within %gs; not opening a browser. "
                        "Check the server log above.", wait)
            return
        try:
            (opener or webbrowser.open)(ready.url + path)
        except Exception as exc:  # noqa: BLE001 — no usable browser is not a server failure
            log.warning("Browser did not open (%s); open %s yourself.", exc, ready.url)

    log.info("Web remote bind configuration: host %s, port %s; the usable URL is logged when "
             "the server reports serving.", host, port)
    try:
        helper = threading.Thread(target=_go, name="open-web-browser", daemon=True)
        helper.start()
    except Exception as exc:  # noqa: BLE001 — the browser helper is optional; the server is not
        log.warning("Browser helper could not start (%s); no browser will open. Open the URL from "
                    "the 'Web remote serving at' line yourself.", exc)
        return None
    return helper


_LAUNCHERS = {
    "desktop": _launch_desktop,
    "web": _launch_web,
}


# ── Main ─────────────────────────────────────────────────────────────

def _acquire_instance_lock():
    """Prevent multiple instances on Windows via named mutex."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.CreateMutexW(None, False, "CyberController_SingleInstance")
        if ctypes.windll.kernel32.GetLastError() == 183:
            return False
    return True


_MB_ICONWARNING = 0x30
_MB_SETFOREGROUND = 0x10000
_MB_YESNO = 0x4
_MB_DEFBUTTON2 = 0x100
_IDYES = 6


def _message_box(text: str) -> None:
    """Show *text* in a message box and wait until it is dismissed."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "Cyber Controller",
                                         _MB_ICONWARNING | _MB_SETFOREGROUND)
        return
    from PyQt5.QtWidgets import QApplication, QMessageBox
    qt_app = QApplication.instance() or QApplication(sys.argv)
    QMessageBox.warning(qt_app.activeWindow(), "Cyber Controller", text)


def _ask_box(text: str) -> bool:
    """Ask *text* in a box with Yes and No. No is the button that Enter presses. True for Yes."""
    if sys.platform == "win32":
        import ctypes
        return ctypes.windll.user32.MessageBoxW(
            None, text, "Cyber Controller",
            _MB_YESNO | _MB_ICONWARNING | _MB_DEFBUTTON2 | _MB_SETFOREGROUND) == _IDYES
    from PyQt5.QtWidgets import QApplication, QMessageBox
    qt_app = QApplication.instance() or QApplication(sys.argv)
    return QMessageBox.question(qt_app.activeWindow(), "Cyber Controller", text,
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes


def _offer_fresh_start(gate, ui: str) -> bool | None:
    """On a wiped copy with a screen, ask whether to start fresh, and do it on a yes.

    A packaged build has no terminal to run --reset-after-wipe in, so the refused start asks.
    True when the copy was started fresh and the gate let the launch through. False when the
    answer was no, or when something the wipe left could not be destroyed, which is said here.
    None when there was nothing to ask or nobody to ask.
    """
    question = gate.fresh_start_question()
    if not question or not can_show_windows():
        return None
    try:
        if not _ask_box(question):
            return False
    except Exception:  # noqa: BLE001 (no box, so the refusal is told the usual way)
        log.debug("The question could not be asked", exc_info=True)
        return None
    remaining = gate.start_fresh()
    if remaining:
        _tell_user(f"{len(remaining)} protected file(s) could not be destroyed, so this copy "
                   "stays shut:\n" + "\n".join(str(file) for file in remaining))
        return False
    return gate.enforce(ui)


def _tell_user(text: str, log_file: str | None = None) -> None:
    """Say what the person has to know about this launch, where they will see it: why it is
    not going ahead, or why it goes ahead in another form than the one asked for.

    The text always goes to stderr. A packaged build has no console, so when a window can be
    shown it is also put in a message box, with the log file to look at when one is given. The
    box is answered before this returns.
    """
    if log_file:
        text = f"{text}\n\nLog file: {log_file}"
    print(text, file=sys.stderr)
    if can_show_windows():
        try:
            _message_box(text)
        except Exception:  # noqa: BLE001 (stderr and the log already carry the message)
            log.debug("The message box could not be shown", exc_info=True)


def _run_mission_cli(path: str) -> int:
    """Dry-run a mission JSON from the app entry point: load it, plan it, and print the ordered
    schedule (what each step would send, any SAFE/ARMED refusals, the timeline). No device I/O —
    delegates to `src.core.mission_runner`'s CLI in its safe dry-run default. Actually sending over
    connected devices is `python -m src.core.mission_runner MISSION.json --execute`."""
    from src.core.mission_runner import main as mission_main
    try:
        return mission_main([path])
    except (OSError, ValueError) as exc:  # missing file / bad JSON / invalid mission
        print(f"could not run mission {path!r}: {exc}")
        return 1


_PACKAGED_WINDOW_NOTE = ("the packaged window requires X11 or XWayland (xcb); no Wayland platform "
                         "support is claimed")


def _default_ui(*, platform=None, frozen=None, environ=None):
    """Decide the default UI before anything from Qt is imported.

    Returns ``(ui, message)``: ``ui`` is ``"web"`` when this process must not try a window, or
    None to run the chooser; ``message`` explains a non-default decision, or is None. Only the
    environment is consulted: no plugin file, socket or display is probed, because a plugin
    file's presence proves neither that it loads nor that a compositor accepts it. Source
    installs keep the chooser on any display; only the frozen bundle, whose window requires X11
    or XWayland (xcb), routes a Wayland-only session to the browser. QT_QPA_PLATFORM does not
    change that: it can be inherited from a launcher and is not a --ui request, and neither
    xcb without an X display nor a platform the bundle does not ship can open the window.
    """
    platform = sys.platform if platform is None else platform
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    environ = os.environ if environ is None else environ
    if not platform.startswith("linux"):
        return None, None
    display = environ.get("DISPLAY")
    wayland = environ.get("WAYLAND_DISPLAY")
    if not display and not wayland:
        return "web", "No graphical display; defaulting to --ui web"
    if frozen and wayland and not display:
        override = (environ.get("QT_QPA_PLATFORM") or "").strip()
        named = f" (QT_QPA_PLATFORM={override} is set and left unchanged)" if override else ""
        return "web", (
            f"Wayland session without X11 (DISPLAY unset){named}; {_PACKAGED_WINDOW_NOTE}; "
            "defaulting to --ui web (set DISPLAY for XWayland, or pass --ui desktop to try "
            "the window anyway)")
    return None, None


def _window_caveat(*, platform=None, frozen=None, environ=None):
    """Warning for an explicitly requested desktop window on a frozen Linux Wayland-only
    session: the request is honoured and the limit is stated. None when there is nothing to
    say."""
    platform = sys.platform if platform is None else platform
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    environ = os.environ if environ is None else environ
    if (platform.startswith("linux") and frozen and environ.get("WAYLAND_DISPLAY")
            and not environ.get("DISPLAY")):
        override = (environ.get("QT_QPA_PLATFORM") or "").strip()
        named = f" (QT_QPA_PLATFORM={override} is set and left unchanged)" if override else ""
        return (
            f"Desktop window requested on a Wayland session without X11 (DISPLAY unset){named}; "
            f"{_PACKAGED_WINDOW_NOTE}, so the window may fail to open; use --ui web if it does not")
    return None


# ── Windows self-update relaunch handoff ────────────────────────────────────────────────────

# The environment variable the swap helper's child carries. Its value is agreed with
# src.core.relaunch_args.TOKEN_ENV (the module owns the token format, the sidecar path and its
# bounds); the name is repeated here so the token is scrubbed even on a build without that module.
_RELAUNCH_TOKEN_ENV = "CC_RELAUNCH_TOKEN"


def _relaunch_failure(reason: str, detail: str = "") -> int:
    """A marked relaunch handoff that cannot be honoured is a finite startup failure, reported the
    way the other refusals raised before logging is configured are (a stderr line and a nonzero
    exit) plus the existing failed-update breadcrumb, so the next ordinary launch surfaces it.
    Never a silent default launch."""
    message = f"update relaunch could not restore your launch settings ({reason})"
    if detail and detail != reason:
        message += f": {detail}"
    message += ". Start the app again with your usual options."
    try:
        if sys.stderr is not None:
            print(message, file=sys.stderr)
    except OSError:
        pass
    try:
        from src.core import self_update
        with open(self_update.failed_update_marker(sys.executable), "w", encoding="ascii",
                  errors="replace") as fh:
            fh.write(message)
    except OSError:
        log.debug("relaunch failure breadcrumb not written", exc_info=True)
    return 1


def _relaunch_handoff(argv: list[str] | None) -> int | None:
    """Consume a Windows self-update relaunch handoff, if this launch carries one.

    The token is removed from this process's own environment FIRST and unconditionally, so no
    child of this process (the bundled esptool, the smoke fixture) can inherit it. The saved
    arguments are restored only on the intended launch shape: a frozen Windows build started with
    no arguments at all and no explicit ``argv``; every other launch keeps exactly what it was
    started with, token or not. Returns None for ordinary startup (restored or not), or a nonzero
    exit code for a marked handoff that cannot be honoured.
    """
    token = os.environ.pop(_RELAUNCH_TOKEN_ENV, None)
    if token is None:
        return None
    intended = (argv is None and not sys.argv[1:] and bool(getattr(sys, "frozen", False))
                and sys.platform == "win32")
    if not intended:
        return None
    try:
        from src.core import relaunch_args
    except ImportError:
        return _relaunch_failure("unavailable", "this build has no relaunch handoff support")
    try:
        restored = relaunch_args.consume_sidecar(sys.executable, token)
    except relaunch_args.RelaunchArgsError as exc:
        return _relaunch_failure(getattr(exc, "reason", "error"), str(exc))
    except Exception as exc:
        # Outside the module's error contract (a defect, an unexpected payload): still the same
        # finite diagnostic, never a traceback out of the launcher on a marked handoff.
        return _relaunch_failure("error", f"{type(exc).__name__}: {exc}")
    # One normalisation: argparse reads sys.argv when argv is None, and the Qt entry points
    # construct QApplication(sys.argv), so every reader sees the same restored arguments.
    sys.argv = [sys.argv[0], *restored]
    return None


def _run_bundled_esptool(arguments: list[str]) -> int:
    """Run the esptool this build carries the way the ``esptool`` command runs it.

    ``esptool.main`` raises on an ordinary failure: a board that does not answer, a file that is
    not an image. The ``esptool`` command catches that, prints "A fatal error occurred: ..." and
    exits 2. Called bare, the error left this process as a traceback, and a packaged build shows
    a traceback in a dialog and waits for a click: a failed flash never came back.
    """
    import esptool
    as_the_command_does = getattr(esptool, "_main", None)
    kept = sys.argv
    sys.argv = [sys.argv[0], *arguments]
    try:
        if as_the_command_does is None:
            return esptool.main(arguments) or 0
        as_the_command_does()
        return 0
    except SystemExit as stop:
        if stop.code is None or isinstance(stop.code, int):
            return stop.code or 0
        print(stop.code, flush=True)
        return 1
    except BaseException as error:  # noqa: BLE001 (nothing may leave here as a traceback)
        print(f"\nA fatal error occurred: {type(error).__name__}: {error}", flush=True)
        return 2
    finally:
        sys.argv = kept


def main(argv: list[str] | None = None) -> int:
    # Windows self-update relaunch handoff: scrub the token and restore the saved arguments, or
    # refuse finitely, before anything else can spawn a child or read sys.argv.
    _handoff = _relaunch_handoff(argv)
    if _handoff is not None:
        return _handoff
    # Frozen-build esptool dispatcher. In a PyInstaller build sys.executable is CyberController.exe, so
    # flash_core routes every esptool op back to this binary as `--_run-esptool <args>`. Run the BUNDLED
    # esptool in-process and exit. This MUST precede the single-instance lock — the esptool "subprocess"
    # is a child of the running GUI, and the lock would otherwise abort it as a duplicate instance.
    _argv = sys.argv[1:] if argv is None else argv
    # Frozen packaging diagnostic only: an inert fixture, never the device/server bootstrap or
    # operator configuration. This must run before install reconciliation and the access gate.
    if _argv == ["--_smoke-startup"]:
        from src.ui.packaged_smoke import run
        return run()
    if _argv and _argv[0] == "--_run-esptool":
        # A frozen WINDOWED build (PyInstaller --noconsole) has sys.stdout/stderr = None, so esptool's
        # progress print(".", flush=True) / print("") raises `OSError: [Errno 22] Invalid argument` and
        # CRASHES the flash before it can report the real connect result — the owner hit exactly this
        # (esptool "Invalid head of packet" was masked by the OSError). flash_core._run_stream launches us
        # with a piped stdout, so fd 1/2 are valid at the OS level; rebind Python's streams onto them so
        # esptool's output reaches that pipe (and the GUI log). Fall back to devnull if a fd isn't usable
        # (e.g. launched with neither a console nor a pipe). closefd=False so the process-exit gc doesn't
        # close the shared fd out from under the parent's pipe.
        import os
        for _fd, _name in ((1, "stdout"), (2, "stderr")):
            _s = getattr(sys, _name, None)
            try:
                if _s is None:
                    raise OSError
                _s.write("")
                _s.flush()
            except Exception:
                try:
                    setattr(sys, _name, os.fdopen(_fd, "w", encoding="utf-8",
                                                  errors="replace", closefd=False))
                except OSError:
                    setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))
        return _run_bundled_esptool(_argv[1:])

    args = _parse_args(argv)
    log_handler = _setup_logging(args.log_level, args.log_file or str(_default_log_file()))
    try:
        return _start(args, log_handler.baseFilename if log_handler else None)
    finally:
        # The run is over. Release the file so nothing holds it open once main() has returned.
        if log_handler is not None:
            logging.getLogger().removeHandler(log_handler)
            log_handler.close()


def _start(args: argparse.Namespace, log_file: str | None) -> int:
    """Everything after argument parsing and logging: the one-shot commands, then the interface.
    ``log_file`` is the file this run logs to, named in the message when a launch fails."""
    # Smart install: reconcile the persistent config (~/.cyber-controller) against this version —
    # migrate-on-upgrade (silent), record the version, and flag a downgrade so the GUI can prompt to
    # keep or back-up-and-start-fresh. Safe + silent for headless/CLI flows.
    try:
        from src.core import install
        install.reconcile()
    except Exception:
        log.debug("install reconcile skipped", exc_info=True)

    # Dead Man's Switch password & duress setup is a standalone host-side flow — no UI bootstrap.
    if args.deadman_setup:
        from src.core.suicide_setup import run_cli
        return run_cli()

    # Access-gate management (standalone) — run the requested action and exit.
    from src.security import access_gate as _ag
    from src.security import physical_key as _pk
    # Boot-attack resistance: mutating an ALREADY-configured gate (add a key, change the password,
    # change policy, or clear it) must first PASS the existing gate. Otherwise `--clear-gate` /
    # `--set-admin-password` would be a pre-auth startup bypass — an attacker could reset/disable the
    # gate without knowing the current factor(s). First-time setup (no gate yet) needs no auth; the
    # read-only `--gate-status` never does. (The vault itself stays fail-closed regardless, but this
    # also protects the gate as an access control and prevents skipping the brute-force/duress logic.)
    # A "gate mutation" is any subcommand that changes the gate. Split out the non-clear mutations so the
    # corrupt-config block below derives from the SAME set (never a hand-copied duplicate that could drift):
    # add a new mutation flag here and it flows into both the "any mutation?" gate and the corrupt block.
    _other_gate_change = (args.create_physical_key or args.set_admin_password
                          or args.gate_policy or args.clear_gate or args.new_recovery_code
                          or args.remove_recovery_code)
    if args.reset_after_wipe:
        # It runs with no unlock: a wiped copy has nothing left to unlock with. It does
        # nothing to a copy that was not wiped.
        if _other_gate_change or args.recover_gate:
            print("--reset-after-wipe runs on its own.", file=sys.stderr)
            return 1
        return _ag.reset_after_wipe_cli()
    if args.recover_gate:
        # It runs with no unlock, because it is for a gate file that cannot be read. What it
        # asks for instead is a factor that opens the vault, and it refuses any other state.
        if _other_gate_change:
            print("--recover-gate runs on its own.", file=sys.stderr)
            return 1
        return _ag.recover_cli()
    _non_clear_gate_mutation = (
        args.create_physical_key or args.set_admin_password or args.gate_policy
        or args.new_recovery_code or args.remove_recovery_code
    )
    _gate_mutation = _non_clear_gate_mutation or args.clear_gate
    if _gate_mutation:
        if _pk.wiped() is not None:
            # No factor is left, and that is not a gate that lets a change through unasked.
            print(_ag.WIPED_NO_CHANGE, file=sys.stderr)
            return 1
        if _pk.config_is_corrupt():
            # A gate file that is there and cannot be read is a gate that is set and cannot be
            # passed, never an absent one. is_configured() is False for it, so asking only that
            # would let a change of the gate run with no unlock. enforce() has nothing to check a
            # password against, so no change runs here, with one exception: --clear-gate on its
            # own. It asks for what opens the vault and removes the gate only then, and with no
            # vault there is nothing behind the gate and it resets the file. The dispatch below
            # runs the other changes before --clear-gate, so one passed along with it is refused
            # here too.
            if _non_clear_gate_mutation:
                print("Locked: the access gate's settings cannot be read. Run --recover-gate to "
                      "rebuild them from a password, a key or a recovery code that opens the "
                      "encrypted vault. --clear-gate, on its own, removes the gate instead, "
                      "once it is given what opens the vault.", file=sys.stderr)
                return 1  # nonzero: the mutation was BLOCKED — a script checking $? must not read it as done
            # else: only --clear-gate was requested — fall through to it (no enforce()).
        elif _pk.is_configured():
            if not _ag.enforce("console"):
                print("Access denied — authenticate to modify the access gate.", file=sys.stderr)
                return 1  # nonzero: the mutation was BLOCKED — a script checking $? must not read it as done
    if args.gate_status:
        return _ag.status_cli()
    if args.create_physical_key:
        return _ag.create_key_cli(args.key_drive)
    if args.set_admin_password:
        return _ag.set_password_cli()
    if args.gate_policy:
        return _ag.set_policy_cli(args.gate_policy)
    if args.new_recovery_code:
        return _ag.recovery_code_cli()
    if args.remove_recovery_code:
        return _ag.remove_recovery_code_cli()
    if args.clear_gate:
        return _ag.clear_cli()

    # Flash Tails OS to a USB (standalone, destructive) — run and exit.
    if args.flash_tails:
        from src.core.tails import run_flash_cli as _flash_tails
        return _flash_tails(target=args.target, image=args.tails_image,
                            sha256=args.tails_sha256, sig=args.tails_sig, assume_yes=args.yes)

    # Software-OS catalog (Kali / Tails / Arch / ...) — list or flash, then exit.
    if args.list_os:
        from src.core.os_catalog import list_catalog_cli
        return list_catalog_cli()
    if args.flash_os:
        from src.core.os_catalog import run_os_flash_cli
        return run_os_flash_cli(args.flash_os, target=args.target, image=args.os_image,
                                sig=args.os_sig, assume_yes=args.yes, offline=args.offline)

    # Firmware-backup integrity check (read-only) — re-hash a .bin against its .meta sidecar, then exit.
    if args.verify_backup:
        from src.core.backup import verify_backup_cli
        return verify_backup_cli(args.verify_backup)
    if args.list_backups is not None:  # "" (flag, no dir) -> default folder; a value -> that folder
        from src.core.backup import list_backups_cli
        return list_backups_cli(args.list_backups or None)
    if args.wardrive_summary:
        from src.core.wardrive import wardrive_summary_cli
        return wardrive_summary_cli(args.wardrive_summary)
    if args.wardrive_plan:
        from src.core.wardrive_planner import wardrive_plan_cli
        return wardrive_plan_cli(args.wardrive_plan, args.wardrive_plan_nodes)
    if args.wardrive_kml:
        from src.core.wardrive import wardrive_export_cli
        return wardrive_export_cli(args.wardrive_kml, "kml")
    if args.wardrive_gpx:
        from src.core.wardrive import wardrive_export_cli
        return wardrive_export_cli(args.wardrive_gpx, "gpx")
    if args.wardrive_geojson:
        from src.core.wardrive import wardrive_export_cli
        return wardrive_export_cli(args.wardrive_geojson, "geojson")
    if args.antenna:
        from src.core.antenna_calc import antenna_cli
        return antenna_cli(args.antenna, args.antenna_unit, args.antenna_vf)
    if args.check_firmware_updates:
        from src.core.firmware_vault import check_updates_cli
        return check_updates_cli()
    if args.mission:
        return _run_mission_cli(args.mission)

    # Explicit --ui modes skip the chooser, so dismiss the extraction overlay here before
    # either the chooser or an access-gate dialog can be covered by its always-on-top window.
    from src.core.splash import close_splash
    close_splash()

    # Qt aborts the process (not a catchable Python exception) when no display is usable, so the
    # default UI is decided from the environment alone, before the chooser is imported.
    if args.ui is None:
        ui, why = _default_ui()
        if ui:
            log.info(why)
            args.ui = ui
        else:
            if why:
                log.warning(why)
            try:
                from src.ui.dialogs import select_ui
                args.ui = select_ui()
            except Exception:
                log.warning("Launcher dialog unavailable; defaulting to --ui web")
                args.ui = "web"
            if args.ui == "quit":
                log.info("The interface chooser was closed; nothing was started.")
                return 0

    # Accept older --ui names (qt/qtweb/webview/tk/tui) but run them as one of the two current modes.
    if args.ui in _UI_LEGACY:
        mapped = _UI_LEGACY[args.ui]
        log.warning("--ui %s is retired; launching '%s' instead", args.ui, mapped)
        args.ui = mapped
    if args.ui == "desktop":
        caveat = _window_caveat()
        if caveat:
            log.warning(caveat)

    log.info("Cyber Controller starting — ui=%s", args.ui)

    try:
        # Access gate (physical key / admin password). Fail-closed: a denied/cancelled gate exits
        # before any device bootstrap. A no-op when no gate is configured.
        from src.security import access_gate as _gate
        if not _gate.enforce(args.ui):
            fresh = _offer_fresh_start(_gate, args.ui)
            if fresh is not True:
                log.warning("Access denied — exiting.")
                if fresh is None:   # after a no, the box that asked has said it all
                    _tell_user(_gate.why_refused()
                               or "Access denied. Cyber Controller did not start.", log_file)
                return 1  # nonzero: a fail-closed exit must never report success

        # The lock guards only the interactive launch, never the one-shot commands above: those
        # are run from a terminal while the app is open. It is taken after the gate, so a launch
        # still waiting at its unlock prompt cannot turn later launches away.
        if not _acquire_instance_lock():
            log.warning("Cyber Controller is already running; this launch is exiting.")
            _tell_user("Cyber Controller is already running.")
            return 1

        dm, fe, bus, pool, vault, health, macro, audit = _bootstrap()
    except Exception as exc:
        log.exception("Cyber Controller could not start")
        _tell_user(f"Cyber Controller could not start: {str(exc) or type(exc).__name__}", log_file)
        return 1

    launcher = _LAUNCHERS.get(args.ui)
    if launcher is None:
        log.error("Unknown UI backend: %s", args.ui)
        return 1

    code = 1
    try:
        if args.ui == "web":
            code = launcher(dm, fe, bus, pool, vault, health, macro,
                            host=args.host, port=args.port, audit=audit,
                            open_browser=not args.no_browser)
        else:
            code = launcher(dm, fe, bus, pool, vault, health, macro, audit=audit)
    except KeyboardInterrupt:
        log.info("Interrupted — shutting down")
        code = 0
    except Exception as exc:
        log.exception("Fatal error in UI")
        _tell_user("Cyber Controller stopped because of an error: "
                   f"{str(exc) or type(exc).__name__}", log_file)
        code = 1
    finally:
        try:
            dm.shutdown()
        except KeyboardInterrupt:
            # Do not retry an interrupted lifecycle operation here. The existing atexit
            # registration remains available; do not claim every connection has been closed.
            log.warning("Shutdown interrupted; cleanup may be incomplete.")
            if code == 0:
                code = 130

    log.info("Cyber Controller exited (code=%d)", code)
    return code


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
