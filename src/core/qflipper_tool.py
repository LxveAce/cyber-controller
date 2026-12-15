r"""Find qFlipper for Flipper Zero flashing and control. To avoid bundling a roughly 65 MB GUI
with every download, use an installed copy or provision the official portable build in
``~/.cyber-controller/tools/qflipper/`` on demand.

Verified ``qFlipper-cli`` (1.3.3) interface::

    firmware <file.dfu>          flash Core1 firmware from a raw DFU
    core2radio <bin>             flash Core2 radio stack
    core2fus <bin> <addr>        flash Core2 Firmware Update Service
    backup <dir> / restore <dir> internal storage backup / restore
    erase                        erase internal storage
    wipe                         wipe entire MCU flash
    (no subcommand)              Update/Repair on the selected --update-channel
    -c, --update-channel <ch>    release | release-candidate | development
    -d, --debug-level <0|1|2>    log verbosity

Custom .tgz bundles contain firmware.dfu, radio.bin, resources.ths, update.fuf and
updater.bin. The CLI installs only Core1 firmware.dfu. SD resources require the on-device
updater or GUI. Report a core-only install.

Verify the vendor SHA-256 and check that the extracted CLI launches. Any failure raises and
installs nothing. Arguments follow CLI help. Hardware validation remains pending. Directory
scans, argument construction and bundle inspection require no network.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tarfile
import tempfile
import threading
import urllib.request
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Iterator, NamedTuple, Optional

from . import flash_core, tool_process

Line = Callable[[str], None]

log = logging.getLogger(__name__)

#: The name of the folder a package's firmware is taken out into for a flash, before what
#: ``tempfile`` adds. It is one of the names of the folders of flashes
#: (``flash_engine._SCRATCH_NAMES``), so that one that is left is removed a day later.
PACKAGE_FOLDER = "cc-flipper-fw-"

#: The Flipper update server index. Lists every qFlipper channel + per-target download + SHA-256.
_DIRECTORY_URL = "https://update.flipperzero.one/qFlipper/directory.json"

#: Use the pinned Windows portable build only if the official index is unavailable or unreadable.
_FALLBACK_WIN_PORTABLE = (
    "https://update.flipperzero.one/builds/qFlipper/1.3.3/qFlipper-64bit-1.3.3.zip",
    "2dd15a98dc516eabb3d3ca711dd57c19df54ae5520247cfd362546188ad42809",
    "1.3.3",
)

#: Pre-verification byte ceiling for the portable download (the 1.3.3 zip is ~65 MB).
_DOWNLOAD_HARD_CAP_BYTES = 256 * 1024**2  # 256 MiB

# One run of qFlipper-cli on a Flipper at a time, for the whole app. It is handed no port and
# finds the Flipper itself, so two runs started at once may go to one Flipper, and what two of
# them do there is not known. The hold is the program's own and no file, so a program that
# ended holds nothing. _RUNNING names the run that holds it, and is "" when none does.
_RUNNING = ""
_RUNNING_LOCK = threading.Lock()


class FlipperBusy(Exception):
    """Another run of qFlipper-cli holds the Flipper. The words name that run."""

    def __init__(self, running: str):
        super().__init__(f"A {running} is running on the Flipper. Wait for it to end, then "
                         "try again.")


@contextmanager
def the_flipper(run: str) -> Iterator[None]:
    """Hold the Flipper for *run*, a run of qFlipper-cli named in a person's words, while the
    block runs. It is taken without waiting: where another run holds it, ``FlipperBusy`` is
    raised and nothing is held. It is let go on every way out of the block."""
    global _RUNNING
    with _RUNNING_LOCK:
        if _RUNNING:
            raise FlipperBusy(_RUNNING)
        _RUNNING = run
    try:
        yield
    finally:
        with _RUNNING_LOCK:
            _RUNNING = ""


def default_qflipper_dir() -> str:
    """Where a CC-provisioned qFlipper lives. Honors ``CC_QFLIPPER_DIR``; else
    ``~/.cyber-controller/tools/qflipper`` (parallel to the crack-tools dir; user-writable, no admin,
    survives app reinstalls)."""
    env = os.environ.get("CC_QFLIPPER_DIR")
    if env:
        return env
    return os.path.join(os.path.expanduser("~"), ".cyber-controller", "tools", "qflipper")


#: Prefer the headless CLI to avoid a popup during flashing. Keep the GUI for file-picker
#: installs.
_CLI_NAMES = ("qFlipper-cli.exe", "qFlipper-cli", "qflipper-cli")
_GUI_NAMES = ("qFlipper.exe", "qFlipper", "qflipper")

_STD_INSTALL_DIRS = (
    r"C:\Program Files\qFlipper",
    r"C:\Program Files (x86)\qFlipper",
    "/usr/bin",
    "/usr/local/bin",
    "/Applications/qFlipper.app/Contents/MacOS",
)


@dataclass(frozen=True)
class QFlipperTools:
    """Resolved qFlipper executables. ``cli`` drives headless flashing/control; ``gui`` is the
    fallback for a full custom-firmware install (Install-from-file, which applies SD resources)."""

    cli: Optional[str]
    gui: Optional[str]
    source: str  # "env" | "provisioned" | "PATH" | "installed"

    @property
    def present(self) -> bool:
        return bool(self.cli or self.gui)


def _first_existing(directory: str, names: tuple[str, ...]) -> Optional[str]:
    """First of *names* that exists directly in *directory* or one subdir down (a provisioned
    portable unzips into ``qflipper/<version>/``). Returns an absolute path or None."""
    if not os.path.isdir(directory):
        return None
    for name in names:
        direct = os.path.join(directory, name)
        if os.path.isfile(direct):
            return direct
    for entry in sorted(os.listdir(directory)):
        if entry.startswith("."):
            continue  # skip in-progress staging dirs (.stage-*) and backups (.old-*)
        sub = os.path.join(directory, entry)
        if os.path.isdir(sub):
            for name in names:
                p = os.path.join(sub, name)
                if os.path.isfile(p):
                    return p
    return None


def find_qflipper(directory: Optional[str] = None) -> QFlipperTools:
    """Locate qFlipper without touching the network. Search order, most-specific first:
    ``CC_QFLIPPER`` (an explicit exe) → CC's provisioned tools dir → PATH → standard install dirs.
    Always prefers ``qFlipper-cli`` (headless) but also records the GUI path when found."""
    env = os.environ.get("CC_QFLIPPER")
    gui_only: Optional[QFlipperTools] = None
    if env and os.path.isfile(env):
        base = os.path.basename(env).lower()
        if "cli" in base:
            return QFlipperTools(cli=env, gui=None, source="env")
        gui_only = QFlipperTools(cli=None, gui=env, source="env")

    directory = directory or default_qflipper_dir()
    cli = _first_existing(directory, _CLI_NAMES)
    gui = _first_existing(directory, _GUI_NAMES)
    if cli:
        return QFlipperTools(cli=cli, gui=gui or (gui_only.gui if gui_only else None),
                             source="provisioned")
    if gui and gui_only is None:
        gui_only = QFlipperTools(cli=None, gui=gui, source="provisioned")

    path_cli = next((shutil.which(n) for n in _CLI_NAMES if shutil.which(n)), None)
    path_gui = next((shutil.which(n) for n in _GUI_NAMES if shutil.which(n)), None)
    if path_cli:
        return QFlipperTools(cli=path_cli, gui=path_gui or (gui_only.gui if gui_only else None),
                             source="PATH")
    if path_gui and gui_only is None:
        gui_only = QFlipperTools(cli=None, gui=path_gui, source="PATH")

    for d in _STD_INSTALL_DIRS:
        c = _first_existing(d, _CLI_NAMES)
        g = _first_existing(d, _GUI_NAMES)
        if c:
            return QFlipperTools(cli=c, gui=g or (gui_only.gui if gui_only else None),
                                 source="installed")
        if g and gui_only is None:
            gui_only = QFlipperTools(cli=None, gui=g, source="installed")
    return gui_only or QFlipperTools(cli=None, gui=None, source="")


def build_firmware_argv(cli: str, dfu_path: str, debug: int = 1) -> list[str]:
    """Flash a raw Core1 DFU headlessly with qFlipper-cli firmware."""
    return [cli, "-d", str(debug), "firmware", dfu_path]


def build_official_update_argv(cli: str, channel: str = "release", debug: int = 1) -> list[str]:
    """Update or repair without a file. qFlipper-cli fetches official firmware for the release,
    release-candidate or development channel from the Flipper update server.
    """
    return [cli, "-d", str(debug), "--update-channel", channel]


def build_backup_argv(cli: str, backup_dir: str, debug: int = 1) -> list[str]:
    return [cli, "-d", str(debug), "backup", backup_dir]


def build_restore_argv(cli: str, backup_dir: str, debug: int = 1) -> list[str]:
    return [cli, "-d", str(debug), "restore", backup_dir]


def build_erase_argv(cli: str, debug: int = 1) -> list[str]:
    """Erase internal storage (keeps firmware)."""
    return [cli, "-d", str(debug), "erase"]


def build_wipe_argv(cli: str, debug: int = 1) -> list[str]:
    """Wipe the entire MCU flash — destructive; leaves the Flipper needing a firmware reinstall."""
    return [cli, "-d", str(debug), "wipe"]


#: qFlipper-cli control operations CC can offer, with a one-line meaning + whether it's destructive.
CONTROL_OPS: dict[str, dict] = {
    "update": {"label": "Update/Repair (official firmware)", "destructive": False,
               "help": "Install the latest official Flipper firmware from the update server."},
    "backup": {"label": "Backup internal storage", "destructive": False,
               "help": "Save the Flipper's internal memory to a folder on this PC."},
    "restore": {"label": "Restore internal storage", "destructive": True,
                "help": "Writes the backup in the folder you name onto the Flipper's internal "
                        "storage. Files the Flipper holds now can be written over."},
    "erase": {"label": "Erase internal storage", "destructive": True,
              "help": "Erase internal storage (keeps firmware). Back up first."},
    "wipe": {"label": "Wipe MCU flash", "destructive": True,
             "help": "Wipe the entire MCU flash. The Flipper will need a firmware reinstall after."},
}


#: Member basename of the Core1 firmware inside a Flipper web-update .tgz bundle.
_BUNDLE_FIRMWARE = "firmware.dfu"


def extract_firmware_dfu(tgz_path: str, dest_dir: str) -> str:
    """Extract ``firmware.dfu`` from a Flipper web-update ``.tgz`` bundle into *dest_dir* and return
    its path. Guards against path traversal. Raises RuntimeError if the bundle has no firmware.dfu
    (e.g. a scripts/SDK archive was passed instead of a firmware update package)."""
    os.makedirs(dest_dir, exist_ok=True)
    with tarfile.open(tgz_path) as tar:
        member = next(
            (m for m in tar.getmembers()
             if m.isfile() and os.path.basename(m.name) == _BUNDLE_FIRMWARE), None)
        if member is None:
            names = ", ".join(os.path.basename(m.name) for m in tar.getmembers() if m.isfile())
            raise RuntimeError(
                f"no {_BUNDLE_FIRMWARE} in the update bundle (found: {names or 'nothing'}). "
                "This is not a Flipper firmware-update package.")
        dest = os.path.join(dest_dir, _BUNDLE_FIRMWARE)
        # Path-traversal guard: stream the member out ourselves to a fixed name inside dest_dir.
        if not os.path.realpath(dest).startswith(os.path.realpath(dest_dir) + os.sep):
            raise RuntimeError("unsafe extract path")
        extracted = tar.extractfile(member)
        if extracted is None:
            raise RuntimeError(f"could not read {_BUNDLE_FIRMWARE} from the bundle")
        with extracted, open(dest, "wb") as out:
            shutil.copyfileobj(extracted, out)
    return dest


def bundle_has_resources(tgz_path: str) -> bool:
    """True if the bundle carries an SD ``resources.*`` blob the CLI cannot install (so the flash path
    can warn that a CLI install is core-firmware-only)."""
    try:
        with tarfile.open(tgz_path) as tar:
            return any(os.path.basename(m.name).startswith("resources.")
                       for m in tar.getmembers() if m.isfile())
    except (tarfile.TarError, OSError):
        return False


def _sha256_file(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def _windows_portable_from_index(data: dict) -> Optional[tuple[str, str, str]]:
    """Pull (url, sha256, version) for the release-channel windows/amd64 portable build from a parsed
    directory.json. Returns None if the shape isn't what we expect."""
    for ch in data.get("channels", []):
        if ch.get("id") != "release" or not ch.get("versions"):
            continue
        ver = ch["versions"][0]
        for f in ver.get("files", []):
            if f.get("target") == "windows/amd64" and f.get("type") == "portable":
                if f.get("url") and f.get("sha256"):
                    return (f["url"], f["sha256"], str(ver.get("version", "")))
    return None


def _resolve_portable(on_line: Line, *, timeout: float) -> tuple[str, str, str]:
    """Resolve the current release windows portable (url, sha256, version) from the live index, or
    fall back to the pinned build if the index is unreachable/misshaped."""
    try:
        req = urllib.request.Request(
            _DIRECTORY_URL, headers={"User-Agent": "cyber-controller-qflipper-provision"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        found = _windows_portable_from_index(data)
        if found:
            return found
        on_line("[qflipper] update index had no release/windows/portable entry — using pinned build")
    except Exception as exc:  # noqa: BLE001 — offline / changed index is non-fatal; pinned fallback
        on_line(f"[qflipper] could not read the update index ({exc}) — using pinned build")
    return _FALLBACK_WIN_PORTABLE


def _stream_capped(resp, out) -> None:
    written = 0
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        written += len(chunk)
        if written > _DOWNLOAD_HARD_CAP_BYTES:
            raise RuntimeError("qFlipper download exceeded the size ceiling — aborting")
        out.write(chunk)


def _launches(cli: str) -> bool:
    unseen = False

    def heard(line: str) -> None:
        nonlocal unseen
        if isinstance(line, tool_process.RunnerNotice) and tool_process.NOT_SEEN_END in line:
            unseen = True

    with tool_process.off_the_port():
        code = tool_process.run([cli, "--version"], heard, echo=f"$ {cli} --version",
                                name=os.path.basename(cli), silence=15, whole=15)
    return not isinstance(code, tool_process.Cut) and not unseen


def can_provision() -> bool:
    """Whether :func:`provision_qflipper` can fetch qFlipper on this computer. The portable bundle
    it fetches is for Windows only."""
    return os.name == "nt"


def provision_qflipper(on_line: Optional[Line] = None, *, directory: Optional[str] = None,
                       timeout: float = 240.0) -> str:
    """Return the installed qFlipper-cli path. Only call this after the user consented to the
    download. Provision the official Windows amd64 zip. Linux and macOS raise with install
    guidance. Check the vendor SHA-256, extract the CLI and verify it launches. On failure
    remove the partial tree and raise.
    """
    log: Line = on_line or (lambda *_a: None)
    if not can_provision():
        raise RuntimeError(
            "CC auto-provisions qFlipper only on Windows (the portable bundle is windows/amd64). "
            "Install qFlipper from https://flipperzero.one/update and CC will find it on PATH.")

    directory = directory or default_qflipper_dir()
    os.makedirs(directory, exist_ok=True)
    url, sha256, version = _resolve_portable(log, timeout=timeout)
    dest = os.path.join(directory, version or "release")
    log(f"[qflipper] downloading qFlipper {version or ''} portable…")

    # Stage privately so a failed download, invalid hash or missing CLI leaves the working
    # install intact. Replace it only after the new CLI launches.
    staging = tempfile.mkdtemp(prefix=".stage-qflipper-", dir=directory)
    tmp = tempfile.NamedTemporaryFile(prefix="cc-qflipper-", suffix=".zip", dir=directory, delete=False)
    tmp.close()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "cyber-controller-qflipper-provision"})
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp.name, "wb") as out:
            _stream_capped(resp, out)
        got = _sha256_file(tmp.name)
        if got.lower() != sha256.lower():
            raise RuntimeError(f"SHA-256 mismatch (got {got[:12]}…, expected {sha256[:12]}…)")
        log("[qflipper] SHA-256 verified")
        with zipfile.ZipFile(tmp.name) as zf:
            for name in zf.namelist():
                if name.endswith("/"):
                    continue
                target = os.path.join(staging, name)
                if not os.path.realpath(target).startswith(os.path.realpath(staging) + os.sep):
                    raise RuntimeError(f"unsafe archive member: {name!r}")
                os.makedirs(os.path.dirname(target) or staging, exist_ok=True)
                with zf.open(name) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
        _rm(tmp.name)
        staged_cli = _first_existing(staging, _CLI_NAMES)
        if not staged_cli:
            raise RuntimeError("qFlipper-cli not found after extract (bundle layout changed?)")
        if not _launches(staged_cli):
            raise RuntimeError(
                "qFlipper-cli extracted but would not launch (missing system libraries?). "
                "Install qFlipper from https://flipperzero.one/update instead.")
        _atomic_promote(staging, dest)
        staging = None
    finally:
        _rm(tmp.name)
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)

    cli = _first_existing(dest, _CLI_NAMES)
    if not cli:
        raise RuntimeError("qFlipper-cli not found after install")
    log(f"[qflipper] ready: {cli}")
    return cli


def _atomic_promote(staging: str, dest: str) -> None:
    """Windows cannot replace a nonempty directory with os.replace. Move dest aside until the
    validated staging tree takes its place. Restore the backup on failure so an installation
    remains available.
    """
    backup = None
    if os.path.exists(dest):
        backup = dest + ".old-" + os.urandom(4).hex()
        os.replace(dest, backup)
    try:
        os.replace(staging, dest)
    except OSError:
        if backup is not None:
            os.replace(backup, dest)
        raise
    if backup is not None:
        shutil.rmtree(backup, ignore_errors=True)


def _rm(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def say_what_the_cli_leaves_out(tgz_path: str, on_line: Line) -> None:
    """Say, for a bundle that carries SD resources, that qFlipper-cli installs the Core firmware
    alone, and how to install the rest."""
    if bundle_has_resources(tgz_path):
        on_line("[info] Installing the Core firmware headlessly (qFlipper-cli). SD resources "
                "(SubGHz/IR/NFC databases, apps) are NOT installed this way. For a full install "
                "with resources, use the qFlipper app's 'Install from file' on the package, or "
                "the on-device updater.")


class _OwnedRun(NamedTuple):
    code: int
    seen_gone: bool


def _default_runner(argv: list[str], on_line: Line) -> _OwnedRun:
    """Run the standalone flash in the owned tree and retain whether it was seen gone."""
    seen_gone = True

    def heard(line: str) -> None:
        nonlocal seen_gone
        if isinstance(line, tool_process.RunnerNotice) and tool_process.NOT_SEEN_GONE in line:
            seen_gone = False
        on_line(line)

    code = tool_process.run(argv, heard, echo="$ " + " ".join(argv),
                            name=os.path.basename(argv[0]), silence=tool_process.TOOL_SILENCE)
    return _OwnedRun(code, seen_gone)


def flash_bundle(path: str, on_line: Line, *, allow_provision: bool = False,
                 runner: Optional[Callable[[list[str], Line], int]] = None) -> int:
    """Return zero only after qFlipper-cli flashes a raw .dfu or firmware.dfu from a .tgz. If
    the CLI is missing, provision it only with allow_provision after user consent. Missing
    CLI or firmware.dfu and nonzero CLI exits report failure.

    The CLI skips SD resources. When present, log that only core firmware was installed and
    point to the GUI or on-device updater for the full install.
    """
    run = runner or _default_runner
    tools = find_qflipper()
    cli = tools.cli
    if not cli and allow_provision:
        try:
            cli = provision_qflipper(on_line)
        except Exception as exc:  # noqa: BLE001 — surface the provisioning failure, don't fake a flash
            on_line(f"[error] could not provision qFlipper: {exc}")
            return 1
    if not cli:
        on_line("[error] qFlipper-cli not found. CC can install it for you (Flipper tab → Get "
                "qFlipper), or install qFlipper from https://flipperzero.one/update.")
        if tools.gui:
            on_line(f"[info] A qFlipper GUI is installed at {tools.gui} — you can open it and use "
                    "'Install from file' on the downloaded package for a full install with resources.")
        return 1

    lower = path.lower()
    if lower.endswith(".dfu"):
        dfu = path
        cleanup = None
    elif lower.endswith((".tgz", ".tar.gz")):
        try:
            tmpdir = tempfile.mkdtemp(prefix=PACKAGE_FOLDER)
            dfu = extract_firmware_dfu(path, tmpdir)
            cleanup = tmpdir
        except Exception as exc:  # noqa: BLE001
            on_line(f"[error] {exc}")
            return 1
        say_what_the_cli_leaves_out(path, on_line)
    else:
        on_line(f"[error] not a Flipper firmware package (.tgz) or DFU: {os.path.basename(path)}")
        return 1

    on_line(f"[qflipper] using {cli}")
    try:
        result = run(build_firmware_argv(cli, dfu), on_line)
    finally:
        if cleanup:
            try:
                shutil.rmtree(cleanup)
            except OSError:
                # A scanner can hold a file open just after the tool read it.
                log.warning("the folder %s of a flash could not be removed, and is left",
                            cleanup, exc_info=True)
    code, seen_gone = (result, True) if isinstance(result, int) else result
    outcome = flash_core.tool_ended(code, cli, seen_gone=seen_gone)
    if not outcome.ok:
        on_line(f"[error] {outcome.message}")
    return code if code != 0 else (0 if outcome.ok else 1)
