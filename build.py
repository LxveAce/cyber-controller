"""Build Cyber Controller with PyInstaller for the current platform.

Run python build.py for a single self-extracting executable. The Windows installer
packages the faster-starting folder build from python build.py --onedir.

Usage:
    python build.py            # default: --onefile (single self-extracting .exe)
    python build.py --onedir   # folder build (instant startup) — what the Windows installer packages
"""

from __future__ import annotations

import importlib
import platform
import subprocess
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
_ENTRY = _ROOT / "src" / "app.py"
_ICON = _ROOT / "assets" / "icon.ico"
_LOGO = _ROOT / "assets" / "cc-logo.png"
_NAME = "CyberController"


def _require_linux_runtime() -> None:
    """Fail before freezing when the Linux GUI or core web runtime cannot import."""
    required = (
        "PyQt5.QtWebEngineWidgets", "PyQt5.QtWebEngineCore", "qtpy.QtWebEngineWidgets",
        "webview", "flask", "flask_socketio", "engineio.async_drivers.threading",
        "cryptography.hazmat.primitives.ciphers.aead", "esptool", "pyzipper", "defusedxml",
        "esp_idf_nvs_partition_gen",
    )
    for name in required:
        try:
            importlib.import_module(name)
        except Exception as exc:
            raise RuntimeError(f"Linux runtime dependency {name} could not load: {exc}") from exc


def _detect_platform() -> str:
    """Return a short platform tag."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows":
        return "windows-x64" if "64" in machine or machine == "amd64" else "windows-x86"
    if system == "linux":
        if "arm" in machine or "aarch64" in machine:
            return "linux-arm64" if "64" in machine else "linux-arm"
        return "linux-x64"
    if system == "darwin":
        return "macos-arm64" if machine == "arm64" else "macos-x64"
    return f"{system}-{machine}"


def _build() -> int:
    onedir = "--onedir" in sys.argv[1:]
    plat = _detect_platform()
    if platform.system() == "Linux":
        _require_linux_runtime()
    print(f"Platform : {plat}")
    print(f"Mode     : {'--onedir (folder; instant startup, for the installer)' if onedir else '--onefile'}")
    print(f"Entry    : {_ENTRY}")
    print(f"Icon     : {_ICON if _ICON.exists() else '(not found, skipping)'}")
    print()

    cmd: list[str] = [
        sys.executable, "-m", "PyInstaller",
        # The overwrite prompt can hang a headless rebuild or raise EOFError.
        "--noconfirm",
        "--onedir" if onedir else "--onefile",
        "--windowed",
        "--name", _NAME,
    ]

    if _ICON.exists():
        cmd.extend(["--icon", str(_ICON)])

    # A windowed onefile build can spend 10 to 20 seconds extracting before the first window
    # appears. The app closes the splash when the window is ready. PyInstaller supports it on
    # Windows and Linux. An onedir build skips extraction.
    if not onedir and platform.system() in ("Windows", "Linux") and _LOGO.exists():
        cmd.extend(["--splash", str(_LOGO)])

    sep = ";" if platform.system() == "Windows" else ":"
    profiles_dir = _ROOT / "src" / "config" / "profiles"
    if profiles_dir.is_dir():
        cmd.extend(["--add-data", f"{profiles_dir}{sep}src/config/profiles"])

    # PyInstaller skips .bin files. Detect board needs the merged CYD probe image.
    probes_dir = _ROOT / "src" / "config" / "probes"
    if probes_dir.is_dir():
        cmd.extend(["--add-data", f"{probes_dir}{sep}src/config/probes"])

    # suicide_setup.partitions_csv checks these first because the pinned submodule lacks the 8
    # MB guardian layout.
    dms_parts_dir = _ROOT / "src" / "config" / "dms_partitions"
    if dms_parts_dir.is_dir():
        cmd.extend(["--add-data", f"{dms_parts_dir}{sep}src/config/dms_partitions"])

    # PyInstaller skips GeoJSON. The Flock heatmap uses the public domain Natural Earth 110m
    # map.
    maps_dir = _ROOT / "src" / "config" / "maps"
    if maps_dir.is_dir():
        cmd.extend(["--add-data", f"{maps_dir}{sep}src/config/maps"])

    # The offline picker needs these text files from SecLists (MIT). PyInstaller skips them.
    wordlists_dir = _ROOT / "src" / "config" / "wordlists"
    if wordlists_dir.is_dir():
        cmd.extend(["--add-data", f"{wordlists_dir}{sep}src/config/wordlists"])

    # Bundled crack-tool packs (AES-encrypted aircrack-ng/... + manifests). tool_bundle.list_packs()
    # reads resource_path("src","config","tools") in the frozen build; encrypted so Defender can't
    # delete them at rest (they extract only into a user-excluded folder on opt-in). PyInstaller never
    # touches a plain .pack/.json data dir.
    tools_dir = _ROOT / "src" / "config" / "tools"
    if tools_dir.is_dir():
        cmd.extend(["--add-data", f"{tools_dir}{sep}src/config/tools"])

    # The Software tab and --flash-os need the catalog offline.
    os_catalog = _ROOT / "src" / "config" / "os_catalog.json"
    if os_catalog.is_file():
        cmd.extend(["--add-data", f"{os_catalog}{sep}src/config"])

    # Bundled lookup tables (gzipped): the IEEE OUI MAC-vendor table (src/core/oui.py) and the Bluetooth-SIG
    # company-id table (src/core/ble_numbers.py). Both resolve via resource_path("src","config",...), so they
    # MUST be added here or the vendor/company enrichment silently returns "" in the frozen .exe (C-8 class —
    # previously the OUI table was never bundled at all).
    for _tbl in ("oui_table.tsv.gz", "ble_company_ids.tsv.gz"):
        _tbl_path = _ROOT / "src" / "config" / _tbl
        if _tbl_path.is_file():
            cmd.extend(["--add-data", f"{_tbl_path}{sep}src/config"])

    assets_dir = _ROOT / "assets"
    if assets_dir.is_dir():
        cmd.extend(["--add-data", f"{assets_dir}{sep}assets"])

    # In-app How-To guide (rendered by the How-To tab via resource_path).
    howto = _ROOT / "docs" / "HOWTO.md"
    if howto.is_file():
        cmd.extend(["--add-data", f"{howto}{sep}docs"])

    # PyInstaller skips the JSON files that MacroRecorder.seed_default_macros() copies on first
    # run.
    default_macros_dir = _ROOT / "src" / "core" / "default_macros"
    if default_macros_dir.is_dir():
        cmd.extend(["--add-data", f"{default_macros_dir}{sep}src/core/default_macros"])

    # --deadman-setup loads the host provisioner and partition CSVs at runtime. CI checks out
    # submodules recursively. For local builds use git submodule update --init deadmans-switch.
    ds_host = _ROOT / "deadmans-switch" / "host"
    if ds_host.is_dir():
        cmd.extend(["--add-data", f"{ds_host}{sep}deadmans-switch/host"])
    ds_parts = _ROOT / "deadmans-switch" / "firmware" / "partitions"
    if ds_parts.is_dir():
        cmd.extend(["--add-data", f"{ds_parts}{sep}deadmans-switch/firmware/partitions"])

    theme_dir = _ROOT / "src" / "ui" / "qt" / "theme"
    for qss in theme_dir.glob("*.qss"):
        cmd.extend(["--add-data", f"{qss}{sep}src/ui/qt/theme"])

    # Textual TUI stylesheet — CyberControllerTUI.CSS_PATH resolves it via resource_path; without
    # bundling it the packaged `--ui tui` crashes on launch (Textual can't find styles.tcss in _MEIPASS).
    tui_styles = _ROOT / "src" / "ui" / "tui" / "styles.tcss"
    if tui_styles.is_file():
        cmd.extend(["--add-data", f"{tui_styles}{sep}src/ui/tui"])

    # --collect-submodules skips Jinja templates and static files. Missing templates break every
    # page in the frozen app.
    web_templates = _ROOT / "src" / "ui" / "web" / "templates"
    if web_templates.is_dir():
        cmd.extend(["--add-data", f"{web_templates}{sep}src/ui/web/templates"])
    web_static = _ROOT / "src" / "ui" / "web" / "static"
    if web_static.is_dir():
        cmd.extend(["--add-data", f"{web_static}{sep}src/ui/web/static"])

    # Hidden imports — all UI variants + serial + launcher
    cmd.extend([
        "--hidden-import", "serial",
        "--hidden-import", "serial.tools.list_ports",
        # PyQt5 (full GUI + launcher dialog)
        "--hidden-import", "PyQt5",
        "--hidden-import", "PyQt5.sip",
        "--hidden-import", "PyQt5.QtCore",
        "--hidden-import", "PyQt5.QtGui",
        "--hidden-import", "PyQt5.QtWidgets",
        # QtSvg: the tab/window icons load from assets/icons/*.svg via QSvgRenderer (src/ui/qt/icons.py).
        # Without this the module + its qsvg icon-engine plugin can be dropped from the frozen build and the
        # icons render blank. Assets themselves already ship via --add-data assets above.
        "--hidden-import", "PyQt5.QtSvg",
        # QtWebEngine powers the reformed `--ui qtweb` "Full GUI" (now the default). Importing
        # QtWebEngineWidgets triggers PyInstaller's PyQt5 hook to bundle QtWebEngineProcess + the Chromium
        # resources/ICU; the rest are used by the desktop shell + the QWebChannel bridge
        # (src/ui/web/desktop_qt.py). Without these the packaged app has no reformed GUI at all — it was
        # falling back to the legacy `qt` interface on every release.
        "--hidden-import", "PyQt5.QtWebEngineWidgets",
        "--hidden-import", "PyQt5.QtWebEngineCore",
        "--hidden-import", "PyQt5.QtWebChannel",
        "--hidden-import", "PyQt5.QtNetwork",
        "--hidden-import", "PyQt5.QtPrintSupport",
        # Tkinter (lightweight GUI)
        "--hidden-import", "tkinter",
        "--hidden-import", "tkinter.ttk",
        "--hidden-import", "tkinter.messagebox",
        "--hidden-import", "tkinter.filedialog",
        # Textual (TUI)
        "--hidden-import", "textual",
        "--hidden-import", "textual.app",
        # Launcher
        "--hidden-import", "src.ui.launcher",
    ])

    # The frozen --_run-esptool dispatcher needs the whole package, including stub_flasher JSON
    # files and dependencies. PyInstaller cannot infer that from a subprocess call.
    cmd.extend(["--collect-all", "esptool"])
    if platform.system() == "Linux":
        cmd.extend(["--collect-all", "qtpy"])

    # esp-idf-nvs-partition-gen: the Dead Man's Switch provisioner (deadmans-switch/host/provision.py)
    # imports this ESP-IDF tool DYNAMICALLY at runtime to bake the guardcfg NVS image, so PyInstaller's
    # static analysis never sees it — the frozen app raised "Could not find the NVS partition generator"
    # on Dead Man's Switch provisioning. Collect it fully when present. Guarded so a build env without it
    # (the linux-arm --no-deps job) still builds; DMS NVS provisioning just isn't bundled there.
    try:
        import esp_idf_nvs_partition_gen  # noqa: F401
        cmd.extend(["--collect-all", "esp_idf_nvs_partition_gen"])
        print("Bundling esp_idf_nvs_partition_gen (Dead Man's Switch NVS provisioning).")
    except ImportError:
        print("note: esp_idf_nvs_partition_gen not installed — DMS NVS provisioning won't be bundled.")

    # pyzipper (+ its pycryptodome AES backend) decrypts the bundled crack-tool packs at runtime
    # (src/core/tool_bundle.py). Collect it fully so the frozen app can unpack aircrack-ng/... on opt-in.
    try:
        import pyzipper  # noqa: F401
        cmd.extend(["--collect-all", "pyzipper"])
    except ImportError:
        print("note: pyzipper not installed — bundled crack-tool packs can't be unpacked in this build.")

    # Flask + Flask-SocketIO serve the reformed `--ui qtweb` GUI (now the default) and `--ui web`: the
    # desktop shell runs an in-process Flask/SocketIO server that QtWebEngine renders. Collect them and the
    # Engine.IO / Socket.IO stack fully so the frozen app can serve reform.html. Guarded so a --no-deps
    # build env (e.g. the linux-arm job) still builds; the qtweb/web UI just isn't bundled there.
    for _webpkg in ("flask", "flask_socketio", "engineio", "socketio", "jinja2", "werkzeug"):
        try:
            __import__(_webpkg)
            cmd.extend(["--collect-all", _webpkg])
        except ImportError:
            print(f"note: {_webpkg} not installed — the qtweb/web UI won't be fully bundled in this build.")

    # launch_desktop imports pywebview lazily. Collect the platform backends explicitly so the
    # installed app can open a native window. The build needs the [desktop] extra.
    try:
        __import__("webview")
        cmd.extend(["--collect-all", "webview"])
        # PyInstaller follows the WebView2 backend's import of clr only if pythonnet is
        # installed. Without it Windows falls back to the browser.
    except ImportError:
        print("note: pywebview not installed — the Normal GUI (system webview) will NOT be bundled; "
              "the packaged app would fall back to the browser UI. Install .[desktop] before building.")

    # Collect submodules for all UI variants
    cmd.extend([
        "--collect-submodules", "src.ui.qt",
        "--collect-submodules", "src.ui.tk",
        "--collect-submodules", "src.ui.tui",
        "--collect-submodules", "src.ui.web",
    ])

    cmd.append(str(_ENTRY))

    print(f"Running: {' '.join(cmd)}")
    print()

    start = time.time()
    result = subprocess.run(cmd)
    elapsed = time.time() - start

    print()
    if result.returncode == 0:
        dist = _ROOT / "dist"
        print("Build succeeded.")
        print(f"  Time   : {elapsed:.1f}s")
        print(f"  Output : {dist}")
        if onedir:
            folder = dist / _NAME
            print(f"  Folder : {folder}  (package this with the installer)")
        else:
            for exe in dist.glob(f"{_NAME}*"):
                if exe.is_file():
                    size_mb = exe.stat().st_size / (1024 * 1024)
                    print(f"  Binary : {exe.name} ({size_mb:.1f} MB)")
    else:
        print(f"Build FAILED (exit code {result.returncode})")

    return result.returncode


if __name__ == "__main__":
    sys.exit(_build())
