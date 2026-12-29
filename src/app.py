"""Cyber Controller entry point for the desktop, web and terminal interfaces."""

from __future__ import annotations

import argparse
import atexit
import contextlib
import importlib.util
import io
import logging
import multiprocessing
import os
import queue
import signal
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from src.core import log_files
from src.core.diagnostics import LogLineFormatter, install_ring_handler, note_log_file
from src.core.display import can_show_windows, has_display
from src.core.storage import paths

log = logging.getLogger("cyber-controller")

_UI_CHOICES = ("desktop", "web", "terminal")
LAUNCH_MODES = {
    "ask": "Ask each time",
    "desktop": "Desktop",
    "web": "Browser",
    "server": "Server only",
    "terminal": "Serial console",
}
# Older --ui values still work so existing shortcuts and docs don't break.
_UI_LEGACY = {"qt": "desktop", "qtweb": "desktop", "webview": "desktop", "gui": "desktop",
              "tk": "web", "tui": "terminal"}
_LOG_FORMAT = "%(asctime)s  %(levelname)-8s  %(name)s  %(message)s"
_LOG_DATE = "%H:%M:%S"


@dataclass(frozen=True)
class _Command:
    dest: str
    writes: str = ""

    @property
    def flag(self) -> str:
        return "--" + self.dest.replace("_", "-")


_GATE = "changes the access gate"
_DRIVE = "writes a drive"
_COMMANDS: tuple[_Command, ...] = (
    _Command("prepare_flash"),
    _Command("deadman_setup"),
    _Command("reset_after_wipe", _GATE),
    _Command("recover_gate", _GATE),
    _Command("gate_status"),
    _Command("create_physical_key", _GATE),
    _Command("set_admin_password", _GATE),
    _Command("gate_policy", _GATE),
    _Command("new_recovery_code", _GATE),
    _Command("remove_recovery_code", _GATE),
    _Command("clear_gate", _GATE),
    _Command("flash_tails", _DRIVE),
    _Command("list_os"),
    _Command("flash_os", _DRIVE),
    _Command("verify_backup"),
    _Command("list_backups"),
    _Command("wardrive_summary"),
    _Command("wardrive_plan"),
    _Command("wardrive_kml"),
    _Command("wardrive_gpx"),
    _Command("wardrive_geojson"),
    _Command("antenna"),
    _Command("check_firmware_updates"),
    _Command("mission"),
)


def _typed(args: argparse.Namespace) -> list[_Command]:
    typed = []
    for command in _COMMANDS:
        value = getattr(args, command.dest, None)
        if value is not None and value is not False:
            typed.append(command)
    return typed


def _refused_together(args: argparse.Namespace) -> str:
    typed = _typed(args)
    writers = [cmd for cmd in typed if cmd.writes]
    if len(typed) < 2 or not writers:
        return ""
    first = writers[0]
    others = writers[1:] + [cmd for cmd in typed if not cmd.writes]
    names = ", ".join(cmd.flag for cmd in others)
    return (f"{first.flag} runs on its own, because it {first.writes}. It was typed with "
            f"{names}. Nothing was done. Type each command on its own line.")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cyber-controller",
        description="Cyberdeck-oriented all-in-one security hardware controller.",
    )
    parser.add_argument(
        "--ui",
        choices=(*_UI_CHOICES, *_UI_LEGACY),
        metavar="{desktop,web,terminal}",
        default=None,
        help="Interface to launch: 'desktop' (a native window), 'web' (served for a browser), "
             "or 'terminal' (an interactive console). "
             "With no launch options, use the choice saved in Settings / Help or ask at startup.",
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
        help="Web UI bind address (default: 127.0.0.1, local only). "
             "Use 0.0.0.0 for LAN ONLY with CC_WEB_ALLOW_LAN=1 (TLS recommended).",
    )
    parser.add_argument(
        "--port",
        type=int,
        help="Port for the desktop or web UI (default: free for desktop, 5000 for web).",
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
             "the guardcfg bundle after a full review and explicit confirmation. "
             "Owner-only defensive use.",
    )
    parser.add_argument(
        "--prepare-flash",
        action="store_true",
        help="Review whether Dead Man's Switch provisioning is needed before flashing. "
             "Provisioning creates a host bundle and does not flash a board.",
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
    return parser


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    return _parser().parse_args(argv)


def _default_log_file() -> Path:
    return Path(log_files.folder()) / log_files.NAME


def _setup_logging(level: str, log_file: str | None = None) -> logging.Handler | None:
    """Attach the console, ring and file handlers. Returns the file handler, or None when there
    is no log file."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level, logging.INFO))

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(LogLineFormatter(_LOG_FORMAT, datefmt=_LOG_DATE, colour=True))
    root.addHandler(console)

    # In-memory ring buffer so Help ▸ Report a Bug can attach recent logs (redacted). Session-only.
    install_ring_handler()

    # A bad log path must not prevent startup. Report it once through the console and ring
    # buffer.
    if log_file:
        try:
            path = Path(log_file)
            path.parent.mkdir(parents=True, exist_ok=True)
            fh = log_files.KeptLogHandler(str(path), log_files.FILE_BYTES, log_files.FILES,
                                          encoding="utf-8")
        except (OSError, ValueError) as exc:
            log.warning("log file %s could not be opened (%s); logging to the console only",
                        log_file, exc)
            return None
        if fh.full:
            log.warning(log_files.full_words(fh.files, fh.file_bytes))
        # A file outlives the day it was written on, so its lines carry the date as well.
        fh.setFormatter(LogLineFormatter(_LOG_FORMAT))
        root.addHandler(fh)
        note_log_file(path, fh)
        return fh
    return None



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

    return dm, fe, bus, pool, health, macro, audit


# Desktop and web share a workspace. The terminal uses the managed serial path directly.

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


def _launch_web(dm, fe, bus, pool, health=None, macro=None,
                host="127.0.0.1", port=5000, audit=None, open_browser=True,
                desktop_fallback=False) -> int:
    log.info("Launching Flask web remote UI")
    try:
        from src.security.desktop_bootstrap import LOOPBACK_HOSTS, DesktopBootstrap
        from src.ui.web.app import launch_web
        # A windowed build has no console to show the URL. Open a browser once the server is
        # ready.
        ready = LaunchReady(desktop_fallback=desktop_fallback)
        bootstrap = None
        if not open_browser:
            log.info("Started with --no-browser, so no browser is opened.")
        elif not has_display():
            ready.no_display = True
        else:
            sign_in = ""
            if host in LOOPBACK_HOSTS:
                # Use the same one-time sign-in as the desktop window. On a fresh install the
                # password goes to a console the packaged app lacks.
                bootstrap = DesktopBootstrap(lifetime=60)
                ready.bootstrap = bootstrap
                sign_in = ready.sign_in_path()
            _open_browser_when_ready(ready, host, port, sign_in)
        try:
            with _termination_as_interrupt():
                return launch_web(dm, fe, bus, pool, host=host, port=port, audit=audit,
                                  desktop_token=bootstrap, ready=ready,
                                  desktop_fallback=desktop_fallback)
        finally:
            if not ready.url:
                ready.cancelled = True
                ready.event.set()
    except ImportError as exc:
        log.exception(log_files.LAUNCH_ERRORS["browser_import"].message,
                      exc.name or "unspecified; see traceback")
        return 1


NO_WEBVIEW2 = (
    "Cyber Controller could not open its own window, because this computer does not have "
    "Microsoft's WebView2 runtime. The workspace opens in your browser instead.\n\n"
    "To get the window, install the WebView2 runtime from "
    "https://developer.microsoft.com/microsoft-edge/webview2/ and start Cyber Controller again.")
FORCED_MSHTML = (
    "Cyber Controller could not open its own window because PYWEBVIEW_GUI=mshtml selected the "
    "Internet Explorer engine. That engine cannot show the workspace, so it opens in your browser "
    "instead. Remove PYWEBVIEW_GUI=mshtml to let the app choose a supported window engine.")


NO_WINDOW = "Cyber Controller could not open a desktop window. Opening the workspace in your browser."
TERMINAL_ADVICE = (
    "\n\nAfter work finishes, press Ctrl+C in the starting terminal or use System Monitor’s "
    "Terminate (SIGTERM) for Cyber Controller, since closing the tab leaves it running.")
EXIT_ADVICE = (
    "\n\nUse File > Quit in the tab that signs in automatically. Closing the tab leaves the app "
    "running. If Quit is unavailable, wait for work to finish, then press Ctrl+C in the starting "
    "terminal or use System Monitor’s Terminate (SIGTERM) for Cyber Controller.")


def _launch_desktop(dm, fe, bus, pool, health=None, macro=None, audit=None, *, port=0) -> int:
    """Try each usable engine once. An explicit shell never hands off to another."""
    from src.ui.web.server_lifecycle import DesktopCleanupError

    shell = os.environ.get("CC_DESKTOP_SHELL", "").strip().lower()
    # Qt can abort in application setup before Python can report a missing display.
    if sys.platform.startswith("linux") and not has_display() and shell not in ("qtweb", "pywebview"):
        return _launch_web(dm, fe, bus, pool, health, macro, audit=audit, port=port,
                           desktop_fallback=True)
    declines = []
    no_engine = False
    rc = 1
    try:
        from src.ui.web.desktop_engine import UNSUPPORTED_QT
    except ImportError:
        UNSUPPORTED_QT = None
        declines.append("The desktop renderer check is unavailable.")
    if not declines and shell != "qtweb" and importlib.util.find_spec("webview") is not None:
        log.info("Launching the desktop window (system webview via pywebview) over the reform UI")
        try:
            from src.ui.web.desktop import NO_ENGINE, launch_desktop
            with _ctrl_c_handed_back(), _termination_as_interrupt():
                rc = launch_desktop(dm, fe, bus, pool, audit=audit, port=port,
                                    on_decline=declines.append)
            if rc == 0:
                return rc
            no_engine = rc == NO_ENGINE
            log.warning(log_files.LAUNCH_WARNINGS["webview_not_started"].message, rc)
        except DesktopCleanupError:
            raise
        except Exception as exc:
            # A backend can put the complete sign-in address in its exception.
            log.warning(log_files.LAUNCH_WARNINGS["webview_failed"].message, type(exc).__name__)

    if not declines and shell != "pywebview" and rc != UNSUPPORTED_QT:
        if shell != "qtweb" and importlib.util.find_spec("PyQt5") is None:
            log.info("Qt is not installed, so the Qt desktop window is not tried.")
        else:
            try:
                with _ctrl_c_handed_back():
                    rc = _launch_desktop_qt(dm, fe, bus, pool, health, macro, audit,
                                            port=port, on_decline=declines.append)
                if rc == 0:
                    return rc
            except DesktopCleanupError:
                raise
            except Exception as exc:
                log.warning(log_files.LAUNCH_WARNINGS["qt_window_failed"].message,
                            type(exc).__name__)
                rc = 1

    if shell in ("qtweb", "pywebview"):
        message = declines[0] if declines else f"The selected {shell} shell could not start."
        if no_engine:
            message = ("Remove PYWEBVIEW_GUI=mshtml to use a supported window engine."
                       if os.environ.get("PYWEBVIEW_GUI", "").strip().lower() == "mshtml"
                       else "Install Microsoft's WebView2 runtime to use the desktop window.")
        if "--ui web" not in message:
            message += " Run Cyber Controller with --ui web to open the workspace in your browser."
        if shell == "pywebview":
            log.error(log_files.LAUNCH_ERRORS["pywebview"].message)
        else:
            log.error("%s", message)
        _tell_user(message)
        return rc if shell == "qtweb" else 1

    message = NO_WINDOW
    if no_engine:
        forced = os.environ.get("PYWEBVIEW_GUI", "").strip().lower() == "mshtml"
        message = FORCED_MSHTML if forced else NO_WEBVIEW2
    if declines:
        message = declines[0] + " " + (message if no_engine else "Opening the workspace in your browser.")
    log.warning(log_files.LAUNCH_WARNINGS["no_window_shell"].message)
    if has_display():
        _tell_user(message + EXIT_ADVICE)
    elif declines:
        log.warning("%s", declines[0])
    return _launch_web(dm, fe, bus, pool, health, macro, audit=audit, port=port,
                       desktop_fallback=True)


def _launch_desktop_qt(dm, fe, bus, pool, health=None, macro=None, audit=None, *,
                       port=0, on_decline=None) -> int:
    """Show the same loopback-only UI in PyQt with bundled Chromium and no LAN listener.
    Used when pywebview is unavailable or CC_DESKTOP_SHELL=qtweb.
    """
    log.info("Launching the desktop window (PyQt/QtWebEngine) over the reform UI")
    try:
        from src.ui.web.desktop_qt import launch_desktop_qt
        return launch_desktop_qt(dm, fe, bus, pool, audit=audit, port=port, on_decline=on_decline)
    except ImportError as exc:
        log.exception(log_files.LAUNCH_ERRORS["qt_import"].message,
                      exc.name or "unspecified; see traceback")
        return 1


_BROWSER_READY_SECONDS = 15.0


_OPEN_SECONDS = 5.0
_MANUAL_LOGIN = (
    "Sign in with your configured web user and password or the generated password "
    "printed in the starting terminal. If you have no terminal, restart Cyber Controller "
    "from a terminal with --ui web.")
_HELPER_FAILED = "Browser helper could not start."


class LaunchReady:
    """The serving owner publishes its address and handles notices on its own thread."""

    def __init__(self, *, desktop_fallback=False) -> None:
        self.event = threading.Event()
        self.page_served = threading.Event()
        self.url: str | None = None
        self.cancelled = False
        self.bootstrap = None
        self.retried = False
        self.no_display = False
        self.notices = queue.SimpleQueue()
        self.advice = TERMINAL_ADVICE if desktop_fallback else ""

    def serving(self, url: str) -> None:
        self.url = url
        log.info("Web remote serving at %s", url)
        self.event.set()
        if self.no_display:
            reason = "No display in this session, so no browser is opened."
            log.info("%s Open the serving address above manually.%s", reason, TERMINAL_ADVICE)
            if sys.stderr is not None:
                print(f"{reason} Open {url} manually.{TERMINAL_ADVICE}", file=sys.stderr)

    def sign_in_path(self):
        return f"/desktop-auth?token={quote(self.bootstrap.rotate(), safe='')}"

    def failed(self, reason, error_type=None):
        if self.bootstrap:
            self.bootstrap.invalidate()
        # Home status recognizes the log prefix and withholds the detail in parentheses.
        if self.page_served.is_set():
            return
        detail = error_type or reason.removesuffix(".")
        if self.url:
            log.warning(log_files.LAUNCH_WARNINGS["browser_not_opened"].message, detail,
                        f" Open {self.url} manually.")
        else:
            explanation = f" {reason}" if error_type else ""
            text = log_files.LAUNCH_WARNINGS["browser_not_opened"].message % (
                detail,
                f"{explanation} Look for the 'Web remote serving at' line in the log.{self.advice}",
            )
            log.warning("%s", text)
            if sys.stderr is not None:
                print(text, file=sys.stderr)
        self.notices.put(reason)

    def drain(self):
        if not self.url:
            return
        try:
            reason = self.notices.get_nowait()
        except queue.Empty:
            return
        if self.page_served.is_set():
            return
        text = (f"Close this message, then open {self.url} manually. "
                f"Browser did not open. {reason} {_MANUAL_LOGIN}")
        if self.bootstrap and not self.retried and sys.stderr is None and can_show_windows():
            self.retried = True
            try:
                if _ask_box(text + self.advice + "\n\nRetry one-time sign-in now?"):
                    _open_browser_when_ready(self, None, None, self.sign_in_path())
                return
            except Exception:
                log.warning("Could not show the browser retry prompt.")
        _tell_user(text + self.advice)


def _open_system_browser(url):
    if sys.platform.startswith("linux") and getattr(sys, "frozen", False):
        import subprocess

        from src.core.external_env import external_env
        child = external_env(os.environ, platform=sys.platform, frozen=True)
        # Some desktops keep xdg-open alive until the browser closes. This worker
        # reaps it even after the separate five-second wait has ended.
        result = subprocess.run(["xdg-open", url], env=child,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        return result.returncode == 0
    import webbrowser
    return webbrowser.open(url)


def _open_browser_when_ready(ready: LaunchReady, host: str | None, port: int | None,
                             path: str = "", *, opener=None, wait: float = _BROWSER_READY_SECONDS,
                             clock=time.monotonic):
    """Wait off the serving thread. Only the opener sees the one-time sign-in path."""
    deadline = clock() + wait

    def go():
        signalled = ready.event.wait(max(0.0, deadline - clock()))
        if ready.cancelled:
            return
        if not signalled or clock() >= deadline or not ready.url:
            ready.failed(f"The server did not report serving within {wait:g}s.")
            return
        end = clock() + _OPEN_SECONDS
        outcome = queue.Queue()

        def open_url():
            if clock() >= end:
                outcome.put((_HELPER_FAILED, None))
                return
            try:
                url = ready.url + path
                ok = opener(url) if opener is not None else _open_system_browser(url)
            except Exception as exc:
                # Child diagnostics and exception messages can contain the sign-in path.
                reason = ("No browser opener was found." if isinstance(exc, FileNotFoundError)
                          else "The browser opener failed.")
                outcome.put((reason, type(exc).__name__))
            else:
                reason = None if ok is True else "The system did not confirm a browser launch."
                outcome.put((reason, None))

        try:
            threading.Thread(target=open_url, name="browser-opener", daemon=True).start()
        except Exception as exc:
            ready.failed(_HELPER_FAILED, type(exc).__name__)
            return
        try:
            reason, error_type = outcome.get(timeout=max(0.0, end - clock()))
        except queue.Empty:
            log.info("If no page appeared, open %s manually.", ready.url)
            return
        if reason:
            ready.failed(reason, error_type)

    if host is not None:
        log.info("Web remote bind configuration: host %s, port %s; the usable URL is logged when "
                 "the server reports serving.", host, port)
    try:
        helper = threading.Thread(target=go, name="open-web-browser", daemon=True)
        helper.start()
    except Exception as exc:
        ready.failed(_HELPER_FAILED, type(exc).__name__)
        return None
    return helper


def _launch_terminal(dm, fe, bus, pool, health=None, macro=None, audit=None) -> int:
    from src.ui.terminal import run

    return run(dm, fe)


_LAUNCHERS = {
    "desktop": _launch_desktop,
    "web": _launch_web,
    "terminal": _launch_terminal,
}



def _acquire_instance_lock() -> bool:
    """Refuse only a live holder for this account and data folder."""
    import stat

    from src.core.kept_files import _lock_once

    try:
        if os.name == "nt":
            import ctypes

            from src.security.win_acl import _current_user_sid

            # The Windows smoke checks use this signal across all data folders.
            ctypes.windll.kernel32.CreateMutexW(None, False, "CyberController_SingleInstance")
            account = _current_user_sid()
            if not account:
                raise OSError("account unavailable")
        else:
            account = str(os.geteuid())

        folder = paths.root()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(folder / f".instance-{account}.lock", flags, 0o600)
        with contextlib.ExitStack() as cleanup:
            cleanup.callback(os.close, fd)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or (
                os.name != "nt" and (info.st_uid != os.geteuid() or info.st_mode & 0o077)
            ):
                raise OSError("unsafe lock file")
            held = _lock_once(fd)
            if held is None:
                raise OSError("locking unavailable")
            if held:
                # Never unlink it. Another start could lock a replacement while we still run.
                release = cleanup.pop_all().close
                atexit.register(release)
                if hasattr(os, "register_at_fork"):
                    os.register_at_fork(after_in_child=release)
            return held
    except OSError as exc:
        log.warning("Cannot lock the data folder (%s). Another copy may start.",
                    exc.strerror or str(exc))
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
    from PyQt5.QtWidgets import QApplication

    from src.ui.qtshell.plain_text import warn
    qt_app = QApplication.instance() or QApplication(sys.argv)
    warn(qt_app.activeWindow(), "Cyber Controller", text)


def _ask_box(text: str) -> bool:
    """Ask *text* in a box with Yes and No. No is the button that Enter presses. True for Yes."""
    if sys.platform == "win32":
        import ctypes
        return ctypes.windll.user32.MessageBoxW(
            None, text, "Cyber Controller",
            _MB_YESNO | _MB_ICONWARNING | _MB_DEFBUTTON2 | _MB_SETFOREGROUND) == _IDYES
    from PyQt5.QtWidgets import QApplication, QMessageBox

    from src.ui.qtshell.plain_text import ask
    qt_app = QApplication.instance() or QApplication(sys.argv)
    return ask(qt_app.activeWindow(), "Cyber Controller", text,
               QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes


def _offer_recovery(gate, ui: str) -> bool | None:
    """A repair restores the prompt. Only the normal unlock can start the workspace."""
    if ui == "terminal" or not can_show_windows():
        return None
    from src.security.gate_admin import Refused
    try:
        repaired = gate.recover_gui(_ask_box)
    except Refused as refused:
        _tell_user(str(refused))
        return False
    except Exception:  # do not echo errors from secret entry into a launch notice
        _tell_user("Could not complete access gate recovery. The workspace is still locked.")
        return False
    if repaired is None:
        return _offer_fresh_start(gate, ui)
    if not repaired:
        return False
    if not gate.enforce(ui):
        _tell_user(gate.why_refused() or "The gate was rebuilt. Restart to unlock the vault.")
        return False
    if gate.get_current_vault() is None:
        _tell_user("The rebuilt gate opened, but the vault could not be read. "
                   "Check for a matching backup of the vault header and encrypted data.")
        return False
    return True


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


def _interactive_console() -> bool:
    try:
        return all(stream is not None and stream.isatty() for stream in (sys.stdin, sys.stdout))
    except (AttributeError, OSError, ValueError):
        return False


def _desktop_engine_available() -> bool:
    shell = os.environ.get("CC_DESKTOP_SHELL", "").strip().lower()
    try:
        if shell != "qtweb" and importlib.util.find_spec("webview") is not None:
            return True
        return shell != "pywebview" and importlib.util.find_spec("PyQt5.QtWebEngineWidgets") is not None
    except (ImportError, ValueError):
        return False


def launch_limit(mode: str) -> str:
    """Explain why a mode cannot be saved or reused on this computer."""
    if mode not in LAUNCH_MODES:
        return "Choose a listed launch mode."
    if mode in ("server", "terminal") and getattr(sys, "frozen", False):
        return "The windowed package cannot start this way by default. Use Desktop or Browser."
    if mode == "terminal" and not _interactive_console():
        return "Start the app from an interactive console with input and output."
    if mode == "web" and not has_display():
        return "Opening a browser needs a display."
    if mode == "desktop":
        if not can_show_windows():
            return "Desktop needs a compatible display."
        if not _desktop_engine_available():
            return "No compatible desktop engine was found. Try Browser."
    return ""


def saved_launch(settings: dict) -> str:
    choice = settings["interface"].get("launch")
    return choice if isinstance(choice, str) and choice in LAUNCH_MODES else "ask"


def _apply_saved_launch(args: argparse.Namespace) -> None:
    if args.ui is not None or args.no_browser or args.host != "127.0.0.1" or args.port is not None:
        return
    from src.config.settings import load_settings

    mode = saved_launch(load_settings())
    if mode == "ask":
        return
    reason = launch_limit(mode)
    if reason:
        log.warning("Saved launch mode unavailable. %s Using normal startup.", reason)
        return
    args.ui = "web" if mode == "server" else mode
    args.no_browser = mode == "server"


def _default_ui(*, platform=None, frozen=None, environ=None):
    """Choose from the environment before importing Qt. Return (ui, message) with "web"
    if a window must be avoided or None for the chooser. Explain an override in message,
    otherwise None.

    Don't probe displays, sockets or plugins. An installed plugin may fail to load or
    connect. Source installs keep the chooser on any display. The frozen bundle needs
    X11 or XWayland for xcb, so Wayland alone gets the browser. QT_QPA_PLATFORM can be
    inherited and cannot supply a missing display or plugin.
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


def _launch_notice(ui: str | None, text: str, log_file: str | None = None) -> None:
    if ui in ("terminal", "tui"):
        if log_file:
            text = f"{text}\n\nLog file: {log_file}"
        print(text, file=sys.stderr)
    else:
        _tell_user(text, log_file)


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


def _plain_output() -> None:
    """A character the terminal's or the pipe's encoding lacks is written as an escape and
    never ends a command in a traceback. Standard error does this already."""
    out = sys.stdout
    if isinstance(out, io.TextIOWrapper):
        out.reconfigure(errors="backslashreplace")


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
    if len(_argv) == 2 and _argv[0] == "--_probe-qt" and _argv[1] in ("pyqt5", "qtpy"):
        from src.ui.web.desktop_engine import run_probe
        return run_probe(_argv[1])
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

    _plain_output()
    args = _parse_args(argv)
    refusal = _refused_together(args)
    if refusal:
        print(refusal, file=sys.stderr)
        return 1
    try:
        default_log_file = str(_default_log_file())
        chosen = paths.chosen_root()
        if chosen is not None:
            from src.core import install
            install.take_folder(chosen)
    except (paths.RootRefused, paths.HomeUnknown) as error:
        _tell_user(str(error))
        return 2
    log_handler = _setup_logging(args.log_level, args.log_file or default_log_file)
    try:
        return _start(args, log_handler.baseFilename if log_handler else None)
    finally:
        if log_handler is not None:
            logging.getLogger().removeHandler(log_handler)
            log_handler.close()


def _start(args: argparse.Namespace, log_file: str | None) -> int:
    """Everything after argument parsing and logging: the one-shot commands, then the interface.
    ``log_file`` is the file this run logs to, named in the message when a launch fails."""
    # Reconcile persistent state before any command or interface uses it.
    try:
        from src.core import install
        outcome = install.reconcile()
        if outcome in ("downgrade", "unknown", "record_failed"):
            _launch_notice(getattr(args, "ui", None), install.snapshot().warning, log_file)
    except Exception:
        log.debug("install reconcile skipped", exc_info=True)

    if getattr(args, "prepare_flash", False):
        if args.deadman_setup:
            print("Choose --prepare-flash or --deadman-setup, not both.", file=sys.stderr)
            return 2
        try:
            choice = input("Prepare Dead Man's Switch setup before flashing? [yes/no/cancel]: ").strip().lower()
        except EOFError:
            choice = "cancel"
        if choice == "cancel":
            print("Flash preparation cancelled. Nothing was written.")
            return 2
        if choice == "no":
            print("Ordinary flash selected. No setup bundle was created and no board was flashed.")
            return 0
        if choice != "yes":
            print("Choose yes, no or cancel. Nothing was written.", file=sys.stderr)
            return 2
        from src.core.suicide_setup import run_cli
        result = run_cli()
        if result == 0:
            print("Setup bundle prepared. Review a complete bundle before any board flash.")
        return result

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
    if args.reset_after_wipe:
        # It runs with no unlock: a wiped copy has nothing left to unlock with. It does
        # nothing to a copy that was not wiped.
        return _ag.reset_after_wipe_cli()
    if args.recover_gate:
        # It runs with no unlock, because it is for a gate file that cannot be read. What it
        # asks for instead is a factor that opens the vault, and it refuses any other state.
        return _ag.recover_cli()
    _non_clear_gate_mutation = (
        args.create_physical_key or args.set_admin_password or args.gate_policy
        or args.new_recovery_code or args.remove_recovery_code
    )
    _gate_mutation = _non_clear_gate_mutation or args.clear_gate
    if _gate_mutation:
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
            if _pk.config_held():
                print(f"The access gate was NOT removed. {_pk.NotRead.WORDS}", file=sys.stderr)
                return 2
        elif _pk.wiped() is not None:
            # No factor is left, and that is not a gate that lets a change through unasked.
            # Asked after the file was read: a mark that cannot be read is no mark.
            print(_ag.WIPED_NO_CHANGE, file=sys.stderr)
            return 1
        elif _pk.is_configured():
            if not _ag.enforce("console"):
                print("Access denied: authenticate to modify the access gate.", file=sys.stderr)
                return 1  # Scripts must see a failure when the change is blocked.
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

    _apply_saved_launch(args)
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
                log.warning(log_files.LAUNCH_WARNINGS["launcher_dialog"].message)
                args.ui = "web"
            if args.ui == "quit":
                log.info("The interface chooser was closed; nothing was started.")
                return 0

    # Accept older --ui names while keeping the original terminal path browser-free.
    if args.ui in _UI_LEGACY:
        mapped = _UI_LEGACY[args.ui]
        log.warning("--ui %s is retired; launching '%s' instead", args.ui, mapped)
        args.ui = mapped
    if args.ui == "terminal" and not _interactive_console():
        print("The terminal interface needs an interactive console.", file=sys.stderr)
        return 1
    if args.ui == "desktop":
        caveat = _window_caveat()
        if caveat:
            log.warning(caveat)

    log.info("Cyber Controller starting — ui=%s", args.ui)

    try:
        # Access gate (physical key / admin password). Fail-closed: a denied/cancelled gate exits
        # before any device bootstrap. A no-op when no gate is configured.
        from src.security import access_gate as _gate
        if not _gate.enforce("console" if args.ui == "terminal" else args.ui):
            recovered = _offer_recovery(_gate, args.ui)
            if recovered is not True:
                log.warning("Access denied — exiting.")
                if recovered is None:
                    _launch_notice(args.ui, _gate.why_refused()
                                   or "Access denied. Cyber Controller did not start.", log_file)
                return 1  # nonzero: a fail-closed exit must never report success

        # One-shot commands can run alongside the app. Lock only after unlock so a pending
        # prompt cannot block another launch.
        if not _acquire_instance_lock():
            log.warning("Cyber Controller is already running; this launch is exiting.")
            _launch_notice(args.ui, "Cyber Controller is already running.")
            return 1

        dm, fe, bus, pool, health, macro, audit = _bootstrap()
    except Exception as exc:
        message = log_files.LAUNCH_ERRORS["bootstrap"].message
        log.exception(message)
        _launch_notice(args.ui, f"{message}: {str(exc) or type(exc).__name__}", log_file)
        return 1

    launcher = _LAUNCHERS.get(args.ui)
    if launcher is None:
        log.error(log_files.LAUNCH_ERRORS["unknown_ui"].message, args.ui)
        return 1

    code = 1
    try:
        if args.ui == "web":
            code = launcher(dm, fe, bus, pool, health, macro,
                            host=args.host, port=5000 if args.port is None else args.port, audit=audit,
                            open_browser=not args.no_browser)
        elif args.ui == "desktop":
            code = launcher(dm, fe, bus, pool, health, macro, audit=audit,
                            port=0 if args.port is None else args.port)
        else:
            code = launcher(dm, fe, bus, pool, health, macro, audit=audit)
    except KeyboardInterrupt:
        log.info("Interrupted — shutting down")
        code = 0
    except Exception as exc:
        log.exception(log_files.LAUNCH_ERRORS["fatal_ui"].message)
        _launch_notice(args.ui, "Cyber Controller stopped because of an error: "
                       f"{str(exc) or type(exc).__name__}", log_file)
        code = 1
    finally:
        try:
            dm.shutdown()
        except KeyboardInterrupt:
            # Do not retry an interrupted lifecycle operation here. The existing atexit
            # registration remains available; do not claim every connection has been closed.
            log.warning(log_files.LAUNCH_WARNINGS["shutdown_interrupted"].message)
            if code == 0:
                code = 130

    log.info("Cyber Controller exited (code=%d)", code)
    return code


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
