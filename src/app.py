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

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(_RedactingFormatter(_LOG_FORMAT, datefmt=_LOG_DATE))
    root.addHandler(console)

    # In-memory ring buffer so Help ▸ Report a Bug can attach recent logs (redacted). Session-only.
    try:
        from src.core.diagnostics import install_ring_handler

        install_ring_handler()
    except Exception:  # noqa: BLE001 — diagnostics capture must never block startup
        pass

    # A bad log path must not prevent startup. Report it once through the console and ring
    # buffer.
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
    # Seed missing starter macros once. Never replace a user macro or restore one the user
    # deleted.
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
    """Treat SIGTERM and Windows Ctrl+Break as Ctrl+C so service stops and kill drain
    work and close ports before exit. Use only around loops that handle SIGINT. If
    Python never gets to run the handler, the signal is lost.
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
    """Always restore the incoming Ctrl+C handler on exit. On Windows, pywebview
    redirects SIGINT to a flag polled by a window timer. If the window fails to open,
    that handler would swallow the next interface's interrupts, including forwarded
    SIGTERM.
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
        # A windowed build has no console to show the URL. Open a browser once the server is
        # ready.
        ready = LaunchReady()
        bootstrap = None
        if not open_browser:
            log.info("Started with --no-browser, so no browser is opened.")
        elif not has_display():
            log.info("No display in this session, so no browser is opened.")
        else:
            sign_in = ""
            if host in LOOPBACK_HOSTS:
                # Use the same one-time sign-in as the desktop window. On a fresh install the
                # password goes to a console the packaged app lacks.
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
    """Show the web UI in a loopback-only desktop window with no LAN listener.

    pywebview uses WebView2 on Windows and WebKitGTK on Linux, avoiding a bundled
    browser on ARM and x86. Fall back to self-contained QtWebEngine if the system
    webview is unavailable. Set CC_DESKTOP_SHELL to pywebview or qtweb to force a
    choice.
    """
    import importlib.util
    import os

    from src.ui.web.server_lifecycle import DesktopCleanupError
    shell = os.environ.get("CC_DESKTOP_SHELL", "").strip().lower()
    if shell == "qtweb":
        return _launch_desktop_qt(dm, fe, bus, pool, vault, health, macro, audit)

    # A missing pywebview returns 1. A failed backend raises from webview.start(). Both need a
    # fallback.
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
    # Fall back to the browser if neither native shell opens. Windowed builds have no console to
    # explain a silent exit.
    log.warning("No native desktop window shell available; falling back to the browser UI.")
    if no_engine:
        _tell_user(NO_WEBVIEW2)
    return _launch_web(dm, fe, bus, pool, vault, health, macro, audit=audit)


def _launch_desktop_qt(dm, fe, bus, pool, vault=None, health=None, macro=None, audit=None) -> int:
    """Show the same loopback-only UI in PyQt with bundled Chromium and no LAN listener.
    Used when pywebview is unavailable or CC_DESKTOP_SHELL=qtweb.
    """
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
    """Only this server's serving loop can signal readiness. A failed bind or an
    unrelated listener cannot. Publish and log the actual URL before setting the event
    so waiters see it and users can open it manually even without a browser helper.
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
    """Report a launch refusal or fallback on stderr. Packaged builds have no console,
    so also show a message box when possible, including the log path if supplied. Wait
    for dismissal.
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
    """Choose from the environment before importing Qt. Return (ui, message) with "web"
    if a window must be avoided or None for the chooser. Explain an override in message,
    otherwise None.

    Don't probe displays, sockets or plugins. An installed plugin may fail to load or
    connect. Source installs keep the chooser on any display. The frozen bundle needs
    X11 or XWayland for xcb, so Wayland alone gets the browser. QT_QPA_PLATFORM can be
    inherited and cannot supply a missing display or plugin. Only --ui requests a
    specific interface.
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



# Keep this name in sync with src.core.relaunch_args.TOKEN_ENV. Even builds without that module
# must scrub the token.
_RELAUNCH_TOKEN_ENV = "CC_RELAUNCH_TOKEN"


def _relaunch_failure(reason: str, detail: str = "") -> int:
    """Report an unusable marked handoff on stderr and exit nonzero before logging
    starts. Record the failed update for the next launch. Never fall back to an ordinary
    launch.
    """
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
    """Always remove the Windows update token from the environment first so children
    cannot inherit it. Restore saved arguments only for a frozen Windows launch with no
    arguments and no explicit argv. Otherwise keep the original arguments. Return None
    for ordinary startup or a nonzero exit code for an unusable marked handoff.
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
        # Unexpected handoff errors must still produce a launcher diagnostic without a
        # traceback.
        return _relaunch_failure("error", f"{type(exc).__name__}: {exc}")
    # Both argparse and QApplication read sys.argv. They need the same restored arguments.
    sys.argv = [sys.argv[0], *restored]
    return None


def _run_bundled_esptool(arguments: list[str]) -> int:
    """Match the esptool CLI on ordinary failures such as an unresponsive board or
    invalid image. Catch the exception from esptool.main, print "A fatal error occurred:
    ..." and exit 2. An uncaught traceback in a packaged build opens a dialog that
    blocks the flash until dismissed.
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
    # Restore arguments and scrub the token before any code can read sys.argv or spawn a child.
    _handoff = _relaunch_handoff(argv)
    if _handoff is not None:
        return _handoff
    # In a frozen build sys.executable points to this app. The GUI launches a second copy to run
    # esptool, so dispatch it before the single-instance lock can reject the child.
    _argv = sys.argv[1:] if argv is None else argv
    # This packaging check uses an inert fixture. Keep it ahead of install reconciliation and
    # the access gate so it never touches operator settings or starts devices or servers.
    if _argv == ["--_smoke-startup"]:
        from src.ui.packaged_smoke import run
        return run()
    if _argv and _argv[0] == "--_run-esptool":
        # Windowed builds set Python's stdout and stderr to None. A progress print can then
        # raise OSError and mask the connection result. Bind them to the pipe from
        # flash_core._run_stream or use devnull if a descriptor is missing. Keep the shared
        # descriptors open on cleanup.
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

    # Dead Man's Switch setup runs on the host without the UI.
    if args.deadman_setup:
        from src.core.suicide_setup import run_cli
        return run_cli()

    from src.security import access_gate as _ag
    from src.security import physical_key as _pk
    # Changing or clearing an existing gate requires its current factors. Otherwise a startup
    # flag could reset the gate and skip the brute-force and duress checks. Initial setup and
    # read-only status need no unlock. Keep every non-clear mutation here so the corrupt-file
    # check covers the same flags.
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
            # An unreadable gate is still configured even though is_configured() returns False.
            # enforce() has no password to check. Only --clear-gate alone may proceed. It
            # requires the vault unlock if a vault exists and resets the file otherwise. Reject
            # combined changes because they run before clear.
            if _non_clear_gate_mutation:
                print("Locked: the access gate's settings cannot be read. Run --recover-gate to "
                      "rebuild them from a password, a key or a recovery code that opens the "
                      "encrypted vault. --clear-gate, on its own, removes the gate instead, "
                      "once it is given what opens the vault.", file=sys.stderr)
                return 1  # Scripts must see a failure when the change is blocked.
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

    # Writing Tails replaces the contents of the USB drive.
    if args.flash_tails:
        from src.core.tails import run_flash_cli as _flash_tails
        return _flash_tails(target=args.target, image=args.tails_image,
                            sha256=args.tails_sha256, sig=args.tails_sig, assume_yes=args.yes)

    if args.list_os:
        from src.core.os_catalog import list_catalog_cli
        return list_catalog_cli()
    if args.flash_os:
        from src.core.os_catalog import run_os_flash_cli
        return run_os_flash_cli(args.flash_os, target=args.target, image=args.os_image,
                                sig=args.os_sig, assume_yes=args.yes, offline=args.offline)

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

        # One-shot commands can run alongside the app. Lock only after unlock so a pending
        # prompt cannot block another launch.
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
