"""Apply a verified release to a frozen onefile build. The updater decides when to prompt.
Before creating any file, require one published release with the exact target tag, one
canonical asset for this platform with a valid published size and one SHA256SUMS.txt. Reject
ambiguous names, archives, near matches and installer-only releases.

Use flash_core's HTTPS opener and GitHub redirect allowlist because downloads can move from
github.com to objects.githubusercontent.com. Refuse missing or mismatched SHA-256 sums. There
is no code signing. A checksum from the same release cannot protect against a compromised
release.

Windows locks running binaries, so a helper replaces and relaunches after exit. It can save a
checked copy beside the program for rollback once the swap succeeds. The live name is always
a move target and always holds a complete program. Unix keeps the running inode open,
allowing replacement and re-exec in place.
"""

from __future__ import annotations

import hashlib
import logging
import os
import struct
import subprocess
import sys
import tempfile
import urllib.request
from typing import Any, Callable, Mapping, Sequence

from src.core import flash_core, install, relaunch_args, update_exe_format, update_select, updater
from src.core import host_platform as platform
from src.version import __version__

log = logging.getLogger(__name__)

# Match the check layer's short, non-lingering default.
DEFAULT_TIMEOUT = 30.0

# (bytes_done, bytes_total): total is the validated published size, never Content-Length.
ProgressCb = Callable[[int, int], None]

# The one checksum manifest a release publishes, selected by exact name, and the bound on how
# many of its bytes are ever read: the real file is a few hundred bytes, one line per asset.
SUMS_ASSET_NAME = "SHA256SUMS.txt"
MAX_SUMS_BYTES = 64 * 1024


class SelfUpdateError(Exception):
    """A download/verify/apply failure. Callers surface it and stay on the old build."""


def is_frozen() -> bool:
    """Only frozen builds use sys.executable as the app binary. Refuse source updates."""
    return bool(getattr(sys, "frozen", False))


def current_exe() -> str:
    """Absolute, symlink-resolved path of the running binary (the thing we replace)."""
    return os.path.realpath(sys.executable)


def installed_kind() -> str:
    """Return source for unfrozen runs. Recognize onefile by its per-run _MEI extraction
    directory and onedir by sys._MEIPASS matching the app directory or its _internal child
    (PyInstaller 6+). Other frozen layouts are unknown.

    A onefile build can extract inside its executable's folder, so ancestry alone proves
    nothing. An onedir executable loads a separate application tree. Replacing only its
    bootstrap would orphan that tree, so use the installer. Layout alone cannot establish
    installer ownership.
    """
    if not is_frozen():
        return "source"
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return "unknown"   # frozen but no extraction bundle reported → unidentified, don't guess
    try:
        exe_dir = os.path.realpath(os.path.dirname(current_exe()))
        bundle = os.path.realpath(meipass)
    except (ValueError, OSError):
        return "unknown"
    # Positive onedir signals: the bundle IS the exe dir (legacy one-folder) or its _internal child.
    if bundle == exe_dir or bundle == os.path.join(exe_dir, "_internal"):
        return "onedir"
    # PyInstaller's per-run _MEI directory can sit inside the executable directory when the
    # executable runs from a temporary folder.
    if os.path.basename(bundle).startswith("_MEI"):
        return "onefile"
    return "unknown"   # ambiguous layout → don't assume onedir (and don't refuse below)


def can_self_update_in_place() -> bool:
    """Allow replacement only for a confirmed onefile build. Refuse source, onedir and unknown
    layouts.
    """
    return installed_kind() == "onefile"


def _non_onefile_refusal(kind: str) -> str:
    """Explain why this layout requires the release page instead of in-place replacement."""
    if kind == "onedir":
        return ("this is a one-folder (installer) build; in-place auto-update isn't available for "
                "it yet — download the latest installer from the release page")
    return ("couldn't identify this build's layout, so in-place auto-update is disabled for safety "
            "— download the latest build from the release page to update")


def platform_key(system: str | None = None, machine: str | None = None) -> str:
    """Return the canonical release asset key for one of the four published system and machine
    combinations. Reject unsupported architectures so the UI can offer the release page. A
    binary for another CPU can pass its checksum yet fail to run or require emulation.
    """
    system = system if system is not None else platform.system()
    machine = machine if machine is not None else platform.machine()
    try:
        return update_select.supported_platform_key(system, machine)
    except update_select.UnsupportedPlatform as exc:
        raise SelfUpdateError(
            f"no published build for this machine ({system}/{machine}); download the right build "
            "from the release page") from exc


def _strict(call, *args, **kwargs):
    """Run a strict selector and convert its finite refusal into this module's error type,
    keeping the original as the cause."""
    try:
        return call(*args, **kwargs)
    except update_select.ReleaseSelectionError as exc:
        raise SelfUpdateError(str(exc)) from exc


def select_sums_asset(assets: Sequence[Mapping[str, Any]]) -> dict:
    """The one ``SHA256SUMS.txt`` asset of a release, by exact name. A release without one
    cannot be verified, and one with several is ambiguous; both refuse."""
    matches = [dict(a) for a in assets
               if isinstance(a, Mapping) and str(a.get("name") or "") == SUMS_ASSET_NAME]
    if not matches:
        raise SelfUpdateError(
            f"release has no {SUMS_ASSET_NAME}; refusing to self-update unverified")
    if len(matches) > 1:
        raise SelfUpdateError(
            f"release publishes {len(matches)} assets named {SUMS_ASSET_NAME}; "
            "refusing an ambiguous manifest")
    return matches[0]


def sha256_file(path: str, _chunk: int = 1 << 20) -> str:
    """Streaming SHA-256 of a file (never loads a whole binary into memory)."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(_chunk), b""):
            h.update(block)
    return h.hexdigest()


def validate_staged_executable(path: str, key: str) -> None:
    """Check format and CPU only. Use one handle and its fstat length to plan and read the exact
    bounded prefix for validate_onefile_executable. Wrap refusals, short reads and filesystem
    errors in SelfUpdateError with the cause preserved. The caller owns cleanup. This check
    cannot establish runtime compatibility.
    """
    name = os.path.basename(path)
    try:
        with open(path, "rb") as fh:
            length = os.fstat(fh.fileno()).st_size

            def read(offset: int, size: int) -> bytes:
                fh.seek(offset)
                return fh.read(size)

            need = update_exe_format.required_prefix_length(read, key, length)
            fh.seek(0)
            prefix = fh.read(need)
            if len(prefix) != need:
                raise update_exe_format.ExecutableFormatError(
                    f"short read of the validation prefix: wanted {need} bytes, got {len(prefix)}")
            update_exe_format.validate_onefile_executable(prefix, key)
    except update_exe_format.ExecutableFormatError as exc:
        raise SelfUpdateError(f"{name} is not a {key} executable: {exc}") from exc
    except struct.error as exc:  # defence in depth; planner and validator bound every unpack
        raise SelfUpdateError(
            f"{name} could not be parsed as a {key} executable: {exc}") from exc
    except OSError as exc:
        raise SelfUpdateError(f"could not inspect {name}: {exc}") from exc


def _open(url: str, timeout: float):
    """Open *url* via flash_core's allowlisted opener (redirects confined to GitHub hosts)."""
    flash_core._require_allowed_url(url)
    req = urllib.request.Request(url, headers=flash_core._UA)
    return flash_core._OPENER.open(req, timeout=timeout)


def fetch_sums(assets: Sequence[Mapping[str, Any]],
               timeout: float = DEFAULT_TIMEOUT) -> dict[str, str]:
    """Fetch and strictly parse the release's one ``SHA256SUMS.txt``. Refuses a missing or
    duplicated manifest asset, a manifest beyond :data:`MAX_SUMS_BYTES` (only that many bytes
    plus one are ever read), bytes that are not UTF-8, and a name carrying two different
    digests. With no trustworthy checksums, self-update fails CLOSED."""
    sums_asset = select_sums_asset(assets)
    url = str(sums_asset.get("browser_download_url") or "")
    try:
        with _open(url, timeout) as resp:
            raw = resp.read(MAX_SUMS_BYTES + 1)
    except Exception as exc:  # noqa: BLE001
        raise SelfUpdateError(f"could not fetch {SUMS_ASSET_NAME}: {exc}") from exc
    if len(raw) > MAX_SUMS_BYTES:
        raise SelfUpdateError(
            f"{SUMS_ASSET_NAME} exceeds {MAX_SUMS_BYTES} bytes; refusing an implausible manifest")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SelfUpdateError(f"{SUMS_ASSET_NAME} is not UTF-8 text") from exc
    return _strict(update_select.parse_sums_strict, text)


def download_asset(url: str, dest: str, timeout: float = DEFAULT_TIMEOUT,
                   progress: ProgressCb | None = None, *, expected_size: int) -> str:
    """Stream *url* into a file this call CREATES at *dest*, bounded by the validated published
    *expected_size*.

    Ownership is by exclusive creation: a pre-existing file at *dest* is never opened, truncated
    or removed (the call refuses instead), and on any later failure the only file removed is the
    one this call created. The stream is read at most one byte past *expected_size*, so an
    overrun is refused before any excess byte is written; a stream that ends early is refused
    as short. ``Content-Length`` is never consulted, so a missing or malformed header cannot
    defeat a valid download; progress reports against *expected_size*."""
    if type(expected_size) is not int or expected_size <= 0:
        raise SelfUpdateError(f"expected size must be a positive integer, got {expected_size!r}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    created = False
    try:
        fd = os.open(dest, flags, 0o600)
    except FileExistsError as exc:
        raise SelfUpdateError(f"refusing to overwrite an existing file at {dest}") from exc
    except OSError as exc:
        raise SelfUpdateError(f"could not create {dest}: {exc}") from exc
    created = True
    try:
        fh = os.fdopen(fd, "wb")
    except Exception as exc:  # noqa: BLE001
        # Windows cannot remove the partial file while this descriptor is open.
        try:
            os.close(fd)
        except OSError:
            pass
        _quiet_remove(dest)
        raise SelfUpdateError(f"could not open {dest} for writing: {exc}") from exc
    try:
        with fh, _open(url, timeout) as resp:
            done = 0
            while True:
                chunk = resp.read(min(1 << 16, expected_size - done + 1))
                if not chunk:
                    break
                if done + len(chunk) > expected_size:
                    raise SelfUpdateError(
                        f"download exceeds the published size {expected_size}; refusing")
                fh.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, expected_size)
            if done != expected_size:
                raise SelfUpdateError(
                    f"download ended at {done} bytes, expected {expected_size}")
    except SelfUpdateError:
        if created:
            _quiet_remove(dest)
        raise
    except Exception as exc:  # noqa: BLE001
        if created:
            _quiet_remove(dest)
        raise SelfUpdateError(f"download failed: {exc}") from exc
    return dest


_DETACHED = (
    getattr(subprocess, "DETACHED_PROCESS", 0)
    | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
)


def failed_update_marker(cur_exe: str | None = None) -> str:
    """Path of the breadcrumb the swap helper drops beside the exe when the swap fails. Read on the
    next launch (:func:`read_failed_update`) so a silently-failed update surfaces instead of the app
    quietly coming back on the old build."""
    exe = cur_exe if cur_exe is not None else current_exe()
    return exe + ".update-failed"


def read_failed_update(cur_exe: str | None = None) -> str | None:
    """The breadcrumb's message if a previous swap failed, else None. The app calls this at startup
    to tell the user 'the update did not apply' rather than pretending it installed."""
    try:
        with open(failed_update_marker(cur_exe), "r", encoding="ascii", errors="replace") as fh:
            return fh.read().strip() or None
    except OSError:
        return None


def clear_failed_update(cur_exe: str | None = None) -> None:
    """Dismiss this executable's failure notice without deleting staged files.

    The notice has no durable record of which files an update attempt owns. A sibling's name or
    suffix is not sufficient proof, so acknowledgment must not sweep the installation directory.
    """
    exe = cur_exe if cur_exe is not None else current_exe()
    _quiet_remove(failed_update_marker(exe))


def kept_copy_path(cur_exe: str | None = None) -> str:
    """The one name the program a swap replaces is kept under, beside the program. It ends as
    the program's own name does, so a person can start the kept copy by hand when the program
    in place does not start."""
    exe = cur_exe if cur_exe is not None else current_exe()
    stem, ext = (exe[:-4], exe[-4:]) if exe.lower().endswith(".exe") else (exe, "")
    return stem + ".previous" + ext


def set_aside_path(cur_exe: str | None = None) -> str:
    """Where a copy of the running program waits for the swap helper, which moves it to
    :func:`kept_copy_path` once the program has been replaced."""
    return kept_copy_path(cur_exe) + ".new"


def _copy_hashed(src: str, dst: str, _chunk: int = 1 << 20) -> str:
    """Copy *src* to *dst*, on disk before this returns, and give the SHA-256 of what was
    read."""
    digest = hashlib.sha256()
    with open(src, "rb") as fh, open(dst, "wb") as out:
        for block in iter(lambda: fh.read(_chunk), b""):
            digest.update(block)
            out.write(block)
        out.flush()
        os.fsync(out.fileno())
    return digest.hexdigest()


def keep_running_program(cur_exe: str | None = None, version: str = __version__) -> str:
    """Set aside a verified sibling copy, record its version and return its SHA-256. Read back
    the partial file before renaming so the helper sees only complete copies. Only a
    successful swap replaces the previous backup. On failure remove this call's files and
    raise. Never modify the running program.
    """
    exe = cur_exe if cur_exe is not None else current_exe()
    aside = set_aside_path(exe)
    part = aside + ".part"
    try:
        copied = _copy_hashed(exe, part)
        if sha256_file(part) != copied:
            raise OSError("the copy does not read back as it was written")
        os.replace(part, aside)
    except OSError as exc:
        _quiet_remove(part)
        raise SelfUpdateError(f"could not keep a copy of the running program: {exc}") from exc
    try:
        install.record_kept_copy(copied, version)
    except OSError as exc:
        _quiet_remove(aside)
        raise SelfUpdateError(
            f"could not record which version the kept copy is: {exc}") from exc
    return copied


def drop_set_aside(cur_exe: str | None = None) -> None:
    """Remove the copy :func:`keep_running_program` set aside, when the hand-over it was made
    for did not happen. The kept copy itself is not touched."""
    _quiet_remove(set_aside_path(cur_exe))


def win_swap_script(pid: int, new_exe: str, cur_exe: str, *, going_back: bool = False) -> str:
    """Return batch text that waits for our PID to disappear from tasklist, swaps the program,
    relaunches and deletes itself. Poll about once a second with ping because a detached
    child lacks the console timeout.exe needs.

    Antivirus or child handles may briefly lock the binary. Retry the move up to ten times
    about a second apart. Always move onto the program name so it holds a complete
    executable. On success clear failed_update_marker and use the same retries to move any
    set-aside copy over kept_copy_path. Without a set-aside copy leave the backup alone.

    If all attempts fail, for example in an unwritable directory, leave the verified .new and
    previous backup intact, discard the set-aside copy, write the marker for next launch and
    restart the old program. With going_back the kept copy is the source and the marker
    reports rollback failure.
    """
    marker = failed_update_marker(cur_exe)
    # cmd.exe expands variables even in quoted paths. Double literal percent signs in paths or
    # the swap and its failure record can land in the wrong directory. Leave the script's own
    # %tries% and %~f0 intact.
    cur_q = cur_exe.replace("%", "%%")
    new_q = new_exe.replace("%", "%%")
    marker_q = marker.replace("%", "%%")
    kept_q = kept_copy_path(cur_exe).replace("%", "%%")
    aside_q = set_aside_path(cur_exe).replace("%", "%%")
    if going_back:
        not_applied = (
            f'>"{marker_q}" echo going back did not apply - could not replace the running '
            f'binary. kept copy left at "{new_q}"\r\n')
    else:
        not_applied = (
            f'>"{marker_q}" echo update did not apply - could not replace the running binary. '
            f'staged update left at "{new_q}"\r\n')
    return (
        "@echo off\r\n"
        ":wait\r\n"
        f'tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul\r\n'
        "if not errorlevel 1 (\r\n"
        "  ping -n 2 127.0.0.1 >nul\r\n"
        "  goto wait\r\n"
        ")\r\n"
        "set /a tries=0\r\n"
        ":try\r\n"
        f'move /Y "{new_q}" "{cur_q}" >nul\r\n'
        "if not errorlevel 1 goto swapped\r\n"
        "set /a tries+=1\r\n"
        "if %tries% lss 10 (\r\n"
        "  ping -n 2 127.0.0.1 >nul\r\n"
        "  goto try\r\n"
        ")\r\n"
        + not_applied +
        f'del "{aside_q}" >nul 2>nul\r\n'
        "goto relaunch\r\n"
        ":swapped\r\n"
        f'del "{marker_q}" >nul 2>nul\r\n'
        f'if not exist "{aside_q}" goto relaunch\r\n'
        "set /a tries=0\r\n"
        ":keep\r\n"
        f'move /Y "{aside_q}" "{kept_q}" >nul\r\n'
        "if not errorlevel 1 goto relaunch\r\n"
        "set /a tries+=1\r\n"
        "if %tries% lss 10 (\r\n"
        "  ping -n 2 127.0.0.1 >nul\r\n"
        "  goto keep\r\n"
        ")\r\n"
        ":relaunch\r\n"
        f'start "" "{cur_q}"\r\n'
        'del "%~f0"\r\n'
    )


def _oem_encoding() -> str:
    """Return cmd.exe's OEM code page so non-ASCII paths survive move and start in the batch
    file. ASCII could raise UnicodeEncodeError after staging. Fall back to UTF-8 if the query
    fails or Python lacks the codec.
    """
    try:
        import codecs
        import ctypes  # Windows-only; any failure falls through to the utf-8 fallback below.

        cp = int(ctypes.windll.kernel32.GetOEMCP())  # type: ignore[attr-defined]
        codec = f"cp{cp}"
        codecs.lookup(codec)  # raises LookupError if Python has no such codec
        return codec
    except Exception:  # noqa: BLE001 — any failure => safe universal fallback
        return "utf-8"


def _apply_windows(cur_exe: str, new_exe: str, pid: int, argv: Sequence[str], *,
                   going_back: bool = False) -> None:
    """Launch the detached helper. The caller must then exit to unlock the executable for
    replacement and relaunch. With going_back, new_exe is the kept copy.

    Encode full paths in cmd.exe's OEM code page and raise SelfUpdateError if they cannot be
    represented. Batch files cannot safely carry arbitrary arguments. After writing the
    script, store argv[1:] in a per-attempt relaunch_args sidecar and pass its token only in
    the child's copied environment. The new process restores the arguments. Sidecar failure
    raises SelfUpdateError before launch and preserves both binaries.
    """
    script_text = win_swap_script(pid, new_exe, cur_exe, going_back=going_back)
    left = "the kept copy was not put in place" if going_back else "update staged but not applied"
    try:
        # errors='strict' so an un-encodable path surfaces as UnicodeEncodeError (caught below),
        # never silently mangled into a wrong path the swap would target.
        data = script_text.encode(_oem_encoding(), errors="strict")
    except UnicodeEncodeError as exc:
        raise SelfUpdateError(
            f"cannot encode the self-update swap script for path {cur_exe!r} in the console code "
            f"page ({exc}); {left}") from exc
    # Binary mode preserves CRLF. Until the helper starts, this attempt owns the script and
    # sidecar. Remove only those on failure and leave the verified .new staged. The running
    # helper removes its own script.
    try:
        fd, script = tempfile.mkstemp(prefix="cc-update-", suffix=".cmd")
    except OSError as exc:
        raise SelfUpdateError(
            f"could not create the self-update swap script: {exc}; {left}") from exc
    try:
        fh = os.fdopen(fd, "wb")
    except Exception as exc:  # noqa: BLE001
        try:
            os.close(fd)
        except OSError:
            pass
        _quiet_remove(script)
        raise SelfUpdateError(
            f"could not open the self-update swap script {script}: {exc}; {left}") from exc
    try:
        with fh:
            fh.write(data)
    except OSError as exc:
        _quiet_remove(script)
        raise SelfUpdateError(
            f"could not write the self-update swap script {script}: {exc}; {left}") from exc
    # Save arguments before launch so failure leaves both binaries intact. Pass the token only
    # in the child's environment copy.
    token = relaunch_args.new_token()
    try:
        sidecar = relaunch_args.write_sidecar(cur_exe, token, list(argv)[1:])
    except relaunch_args.RelaunchArgsError as exc:
        _quiet_remove(script)
        raise SelfUpdateError(
            f"could not save launch arguments for the self-update relaunch ({exc.reason}); "
            f"{left}") from exc
    try:
        subprocess.Popen(["cmd", "/c", script], close_fds=True, creationflags=_DETACHED,
                         env={**os.environ, relaunch_args.TOKEN_ENV: token})  # noqa: S603,S607
    except OSError as exc:
        _quiet_remove(script)
        _quiet_remove(sidecar)
        raise SelfUpdateError(
            f"could not launch the self-update swap helper: {exc}; {left}") from exc
    log.info("self-update: swap helper spawned (%s); app should exit now", script)


def _apply_unix(cur_exe: str, new_file: str, argv: Sequence[str]) -> None:
    """Replace the path while the kernel retains the running inode. os.execv replaces this
    process and never returns on success.
    """
    try:
        os.chmod(new_file, 0o755)
        os.replace(new_file, cur_exe)  # same-dir staging guarantees the same filesystem
    except OSError as exc:
        raise SelfUpdateError(
            f"could not replace the running binary with the staged update: {exc}; the "
            f"verified update is left at {new_file}") from exc
    log.info("self-update: replaced %s, re-executing", cur_exe)
    try:
        os.execv(cur_exe, [cur_exe, *list(argv)[1:]])
    except OSError as exc:
        raise SelfUpdateError(
            f"the update was installed but relaunch failed: {exc}; it takes effect on the "
            "next launch") from exc


def apply(cur_exe: str, staged: str, key: str, pid: int | None = None,
          argv: Sequence[str] | None = None) -> None:
    """Swap the verified *staged* binary into *cur_exe* and relaunch. Refuses on a non-frozen build
    so a source checkout can never clobber ``sys.executable`` (the Python interpreter)."""
    if not is_frozen():
        raise SelfUpdateError("refusing to self-update a non-frozen (source) build")
    # Defense in depth: apply() is a separate entry point (the UI calls it after staging). Only a
    # positively-identified onefile is swap-safe; refuse onedir (corrupts the install) and unknown.
    kind = installed_kind()
    if kind != "onefile":
        raise SelfUpdateError(_non_onefile_refusal(kind))
    # The caller owns the staged file. Refusal must leave it intact.
    validate_staged_executable(staged, key)
    if key.startswith("windows"):
        _apply_windows(cur_exe, staged, pid if pid is not None else os.getpid(),
                       argv if argv is not None else sys.argv)
    else:
        _apply_unix(cur_exe, staged, argv if argv is not None else sys.argv)


def go_back(cur_exe: str, key: str, pid: int | None = None,
            argv: Sequence[str] | None = None) -> None:
    """Swap the kept copy back into *cur_exe* and relaunch, keeping the program it replaces as
    the kept copy. Only where a copy is kept: a frozen single-file build on Windows.

    The running program is set aside first (:func:`keep_running_program`), so the swap can
    never be the end of it. The kept copy passes the same read-only header check as a staged
    update. A refusal raises with the program, and the kept copy, as they were."""
    if not is_frozen():
        raise SelfUpdateError("a source build keeps no copy of the program to go back to")
    kind = installed_kind()
    if kind != "onefile" or not key.startswith("windows"):
        raise SelfUpdateError("this build keeps no copy of the program to go back to")
    kept = kept_copy_path(cur_exe)
    validate_staged_executable(kept, key)
    keep_running_program(cur_exe)
    try:
        _apply_windows(cur_exe, kept, pid if pid is not None else os.getpid(),
                       argv if argv is not None else sys.argv, going_back=True)
    except SelfUpdateError:
        drop_set_aside(cur_exe)
        raise


def stage(result: "updater.CheckResult", releases: list[dict] | None = None,
          timeout: float = DEFAULT_TIMEOUT, progress: ProgressCb | None = None) -> tuple[str, str]:
    """Stage a frozen onefile update beside the running program. Before creating files, require
    the exact published result.latest_tag, canonical platform asset, valid size and matching
    entry in the sole SHA256SUMS.txt.

    Bound the .part download by published size. Delete and raise on SHA-256 mismatch.
    Validate the executable header before staging as .new on the same filesystem for atomic
    replacement. Return the staged path and verified digest so callers can recheck later.
    apply does not reread it.
    """
    if not is_frozen():
        raise SelfUpdateError("refusing to self-update a non-frozen (source) build")
    kind = installed_kind()
    if kind != "onefile":
        # Refuse unknown layouts before downloading. Swapping a onedir executable would orphan
        # _internal, so those builds require the installer.
        raise SelfUpdateError(_non_onefile_refusal(kind))
    tag = result.latest_tag
    if not tag:
        raise SelfUpdateError("no target release tag to update to")
    if releases is None:
        releases = updater.latest_releases(timeout)
    rel = _strict(update_select.select_published_release, releases, tag)
    assets = list(rel.get("assets") or [])
    key = platform_key()
    asset = _strict(update_select.select_release_asset, assets, tag, key)
    size = _strict(update_select.validate_asset_size, asset)
    name = str(asset["name"])
    sums = fetch_sums(assets, timeout)
    expected = _strict(update_select.checksum_for, sums, name)

    cur = current_exe()
    dst_dir = os.path.dirname(cur)
    part = os.path.join(dst_dir, name + ".part")
    download_asset(str(asset["browser_download_url"]), part, timeout, progress,
                   expected_size=size)

    try:
        got = sha256_file(part)
    except OSError as exc:
        _quiet_remove(part)
        raise SelfUpdateError(f"could not read the downloaded {name}: {exc}") from exc
    if got != expected:
        _quiet_remove(part)
        raise SelfUpdateError(
            f"checksum mismatch for {name}: got {got[:12]}…, expected {expected[:12]}…")

    # Validate the header and architecture before staging. Only the downloaded .part belongs
    # to this attempt. Its suffix alone does not establish ownership.
    try:
        validate_staged_executable(part, key)
    except SelfUpdateError:
        _quiet_remove(part)
        raise

    staged = os.path.join(dst_dir, name + ".new")
    # A verified download may replace a staged file left by a failed swap. Its name proves
    # nothing about its contents or origin. If replacement fails, remove only our own partial
    # download.
    try:
        os.replace(part, staged)
    except OSError as exc:
        _quiet_remove(part)
        raise SelfUpdateError(f"could not stage {name} at {staged}: {exc}") from exc
    log.info("self-update: %s verified + staged at %s", name, staged)
    return staged, expected


def self_update(result: "updater.CheckResult", releases: list[dict] | None = None,
                timeout: float = DEFAULT_TIMEOUT, progress: ProgressCb | None = None,
                restart: bool = True) -> str:
    """:func:`stage` the release named by *result* and, if *restart*, apply it and relaunch.
    Returns the staged path."""
    staged, _checked = stage(result, releases, timeout, progress)
    if restart:
        apply(current_exe(), staged, platform_key())
    return staged


def _quiet_remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
