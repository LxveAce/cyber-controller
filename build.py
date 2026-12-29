"""Build Cyber Controller with PyInstaller for the current platform.

Run python build.py for a single self-extracting executable. The Windows installer
packages the faster-starting folder build from python build.py --onedir.

Use python scripts/check_wheel.py to build and check a wheel. In this directory python
-m build finds this file before the packaging tool and builds nothing.
"""

from __future__ import annotations

import importlib
import json
import platform
import re
import subprocess
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
_ENTRY = _ROOT / "src" / "app.py"
_ICON = _ROOT / "assets" / "icon.ico"
_LOGO = _ROOT / "assets" / "cc-logo.png"
_NAME = "CyberController"
# Local builds can skip missing packages. A Windows release needs the web UI and both pywebview
# and pythonnet for the desktop window.
_WINDOWS_RUNTIME = ("webview", "pythonnet", "flask", "flask_socketio", "engineio", "socketio",
                    "jinja2", "werkzeug", "pyzipper", "esp_idf_nvs_partition_gen")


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


def _require_windows_runtime(available=None) -> None:
    """Fail before freezing when a Windows build would come out without part of the app."""
    available = available or _module_available
    missing = [name for name in _WINDOWS_RUNTIME if not available(name)]
    if missing:
        raise RuntimeError(
            "This environment cannot build the whole Windows app. Not installed: "
            + ", ".join(missing) + '. Install with: pip install ".[desktop]"')


def _version_info(version: str) -> str:
    """The version resource of the Windows executable, in the form PyInstaller reads.

    Without it the file's Properties page is empty and nothing tells one CyberController.exe
    from another. Windows wants four numbers, so a beta of 2.1.0 is 2.1.0.0 there and carries
    its full name in the text fields.
    """
    number = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
    if number is None:
        raise ValueError(f"{version!r} does not begin with X.Y.Z")
    four = (*map(int, number.groups()), 0)
    strings = {"CompanyName": "LxveAce", "FileDescription": "Cyber Controller",
               "FileVersion": version, "InternalName": _NAME,
               "OriginalFilename": f"{_NAME}.exe", "ProductName": "Cyber Controller",
               "ProductVersion": version}
    rows = ",\n        ".join(f"StringStruct({key!r}, {value!r})"
                             for key, value in strings.items())
    return f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={four}, prodvers={four}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
        {rows}])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def _tool_pack_files(tools_dir: Path, system: str) -> list[Path]:
    """The tool packs made for *system*, each after its manifest.

    A pack holds programs for one system and is dead weight in a build for another.
    """
    from scripts import gen_frozen_resource_manifest as resources

    target = resources.TOOL_PLATFORMS.get(system)
    if target is None:
        return []
    files: list[Path] = []
    for manifest in sorted(tools_dir.glob("*.manifest.json")):
        described = json.loads(manifest.read_text(encoding="utf-8"))
        payload = resources.native_pack(described, target)
        if payload is None:
            continue
        files.append(manifest)
        pack = tools_dir / payload
        if pack.is_file():
            files.append(pack)
    return files


def _detect_platform() -> str:
    """Return a short platform tag."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows":
        if "arm" in machine or "aarch64" in machine:
            return "windows-arm64" if "64" in machine else "windows-arm"
        return "windows-x64" if "64" in machine or machine == "amd64" else "windows-x86"
    if system == "linux":
        if "arm" in machine or "aarch64" in machine:
            return "linux-arm64" if "64" in machine else "linux-arm"
        return "linux-x64"
    if system == "darwin":
        return "macos-arm64" if machine == "arm64" else "macos-x64"
    return f"{system}-{machine}"


def _module_available(name: str) -> bool:
    """Check availability without importing anything. PyInstaller handles imports.

    Use path lookups for each component, trying builtin and frozen finders first at the
    top level. importlib.util.find_spec would run the parent package's __init__. Missing
    components and namespace-only packages count as unavailable because a directory
    alone doesn't establish that a module exists.
    """
    from importlib.machinery import BuiltinImporter, FrozenImporter, PathFinder

    parts = name.split(".")
    search = None
    for depth in range(len(parts)):
        qualified = ".".join(parts[: depth + 1])
        spec = None
        if depth == 0:
            spec = BuiltinImporter.find_spec(qualified) or FrozenImporter.find_spec(qualified)
        if spec is None:
            if depth and not search:
                return False
            spec = PathFinder.find_spec(qualified, search)
        if spec is None or spec.origin is None:
            return False
        search = spec.submodule_search_locations
    return True


def _qt_imports(available) -> list[str]:
    """The hidden imports of a build in which Qt draws the dialogs and the window: every build
    but the Windows one."""
    names = [
        "--hidden-import", "PyQt5",
        "--hidden-import", "PyQt5.sip",
        "--hidden-import", "PyQt5.QtCore",
        "--hidden-import", "PyQt5.QtGui",
        "--hidden-import", "PyQt5.QtWidgets",
        # Without QtSvg, PyInstaller can omit the qsvg plugin and leave the tab and window icons
        # blank.
        "--hidden-import", "PyQt5.QtSvg",
    ]
    # Importing QtWebEngineWidgets makes PyInstaller bundle QtWebEngineProcess, Chromium
    # resources and ICU. The pywebview shell can do without them. Linux builds require them in
    # _require_linux_runtime().
    if available("PyQt5.QtWebEngineWidgets"):
        names += [
            "--hidden-import", "PyQt5.QtWebEngineWidgets",
            "--hidden-import", "PyQt5.QtWebEngineCore",
        ]
    else:
        print("note: PyQtWebEngine not installed — the Qt desktop shell will not be bundled; "
              "pywebview (system webview) and the browser fallback remain.")
    return names + [
        # QWebChannel ships with base PyQt5 and backs the native file bridge of the Qt shell.
        "--hidden-import", "PyQt5.QtWebChannel",
        "--hidden-import", "PyQt5.QtNetwork",
        "--hidden-import", "PyQt5.QtPrintSupport",
        "--hidden-import", "src.ui.launcher",
    ]


def _qt_left_in(folder: Path) -> list[Path]:
    """What of PyQt5 a folder build still holds. The Windows build is to hold none."""
    return sorted(path for path in folder.rglob("PyQt5*")
                  if path.name == "PyQt5" or path.name.startswith("PyQt5-"))


def _workspace_files(root=None):
    from src.ui.web.workspace.kit.bindings import PACKAGE, catalogue
    from src.ui.web.workspace.kit.dispatch import Services
    from src.ui.web.workspace.kit.routes import ROOT, _local, described

    root = root or ROOT
    book = catalogue(root)
    book.bind(Services(None))
    files = {"shell.html", "kit/routes.json", "kit/frame.json", "kit/persistence.json"}
    # The same list the app's loader serves, so a described panel's scripts are packaged.
    for module in described(root, book.modules, book.declared):
        script = module["script"]
        if script:
            files.update((script, script[:-3] + ".json"))
        if module["style"]:
            files.add(module["style"])
        files.update(module["extensions"])
        for panel in module.get("panels", []):
            folder = script[:-3] if script else module["extensions"][0].rsplit("/", 1)[0]
            manifest = f"{folder}/{panel['name']}.json"
            # A panel converted from an extension can keep its manifest beside the old script.
            if not panel.get("described") or _local(root, manifest).is_file():
                files.add(manifest)
    files.update(f"handlers/{stem}.json" for stem in book.declarations)
    paths = [_local(root, name) for name in sorted(files)]
    for path in paths:
        if not path.is_file():
            raise ValueError(f"Missing workspace asset: {path.name}")
    # A declared module has no manifest beside it, so only its name brings it into the build.
    stems = [*book.declarations, *book.declared]
    return paths, [PACKAGE, *(f"{PACKAGE}.{stem}" for stem in stems)]


def _assemble_command(onedir: bool, *, available=_module_available,
                      version_file: Path | None = None) -> list[str]:
    """The PyInstaller argv for this checkout; optional inputs are decided through *available*.

    *version_file* is the Windows version resource to put into the executable, if any.
    """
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
    if version_file is not None:
        cmd.extend(["--version-file", str(version_file)])

    # A windowed onefile build can spend 10 to 20 seconds extracting before the first window
    # appears. The app closes the splash when the window is ready. PyInstaller supports it on
    # Windows and Linux. An onedir build skips extraction.
    if not onedir and platform.system() in ("Windows", "Linux") and _LOGO.exists():
        cmd.extend(["--splash", str(_LOGO)])

    sep = ";" if platform.system() == "Windows" else ":"
    catalog_dir = _ROOT / "data" / "recon"
    for name in ("device_catalog.json", "device_catalog.schema.json", "PROVENANCE.md"):
        catalog_resource = catalog_dir / name
        if not catalog_resource.is_file():
            raise FileNotFoundError(f"Required catalog resource missing: {catalog_resource}")
        cmd.extend(["--add-data", f"{catalog_resource}{sep}data/recon"])
    profiles_dir = _ROOT / "src" / "config" / "profiles"
    if profiles_dir.is_dir():
        cmd.extend(["--add-data", f"{profiles_dir}{sep}src/config/profiles"])
    for folder in ("sdr", "lora", "alerts"):
        field_dir = _ROOT / "src" / "config" / folder
        if field_dir.is_dir():
            cmd.extend(["--add-data", f"{field_dir}{sep}src/config/{folder}"])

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

    # PyInstaller skips the pack files and manifests. Include only packs for the target
    # platform. The app unpacks them only after the user opts in.
    for pack_file in _tool_pack_files(_ROOT / "src" / "config" / "tools", platform.system()):
        cmd.extend(["--add-data", f"{pack_file}{sep}src/config/tools"])

    # The Software tab and --flash-os need the catalog offline.
    os_catalog = _ROOT / "src" / "config" / "os_catalog.json"
    if os_catalog.is_file():
        cmd.extend(["--add-data", f"{os_catalog}{sep}src/config"])

    # The list of reference tools has no copy to fall back on.
    reference_tools = _ROOT / "src" / "config" / "reference_tools.json"
    if reference_tools.is_file():
        cmd.extend(["--add-data", f"{reference_tools}{sep}src/config"])

    # Without the IEEE OUI and Bluetooth SIG tables, vendor and company lookups return empty
    # strings in frozen builds. Keep each source note with its table. The Bluetooth note
    # includes the required licence.
    for _tbl in ("oui_table.tsv.gz", "oui_table.SOURCE.md",
                 "ble_company_ids.tsv.gz", "ble_company_ids.SOURCE.md"):
        _tbl_path = _ROOT / "src" / "config" / _tbl
        if _tbl_path.is_file():
            cmd.extend(["--add-data", f"{_tbl_path}{sep}src/config"])

    assets_dir = _ROOT / "assets"
    if assets_dir.is_dir():
        cmd.extend(["--add-data", f"{assets_dir}{sep}assets"])

    # In-app Help documents resolved through resource_path.
    licence = _ROOT / "LICENSE"
    cmd.extend(["--add-data", f"{licence}{sep}."])
    howto = _ROOT / "docs" / "HOWTO.md"
    if howto.is_file():
        cmd.extend(["--add-data", f"{howto}{sep}docs"])
    guide = _ROOT / "docs" / "USER_GUIDE.md"
    if guide.is_file():
        cmd.extend(["--add-data", f"{guide}{sep}docs"])
    workspace_guide = _ROOT / "docs" / "WORKSPACE_GUIDE.md"
    if workspace_guide.is_file():
        cmd.extend(["--add-data", f"{workspace_guide}{sep}docs"])
    recon_guide = _ROOT / "docs" / "RECON.md"
    if recon_guide.is_file():
        cmd.extend(["--add-data", f"{recon_guide}{sep}docs"])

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

    theme_dir = _ROOT / "src" / "ui" / "qtshell" / "theme"
    for qss in theme_dir.glob("*.qss"):
        cmd.extend(["--add-data", f"{qss}{sep}src/ui/qtshell/theme"])

    # --collect-submodules skips Jinja templates and static files. Missing templates break every
    # page in the frozen app.
    web_templates = _ROOT / "src" / "ui" / "web" / "templates"
    if web_templates.is_dir():
        cmd.extend(["--add-data", f"{web_templates}{sep}src/ui/web/templates"])
    web_static = _ROOT / "src" / "ui" / "web" / "static"
    if web_static.is_dir():
        cmd.extend(["--add-data", f"{web_static}{sep}src/ui/web/static"])

    cmd.extend([
        "--hidden-import", "serial",
        "--hidden-import", "serial.tools.list_ports",
        # Who draws the interface chooser and the unlock prompt is decided there.
        "--hidden-import", "src.ui.dialogs",
    ])
    if platform.system() == "Windows":
        # Windows uses WebView2 and native dialogs. Exclude PyQt5 explicitly so an indirect
        # import cannot pull it into the build. _qt_left_in() checks the result.
        cmd.extend([
            "--exclude-module", "PyQt5",
            "--hidden-import", "src.ui.native.chooser_dialog",
            "--hidden-import", "src.ui.native.gate_dialog",
        ])
    else:
        cmd.extend(_qt_imports(available))

    # The frozen --_run-esptool dispatcher needs the whole package, including stub_flasher JSON
    # files and dependencies. PyInstaller cannot infer that from a subprocess call.
    cmd.extend(["--collect-all", "esptool"])
    if platform.system() == "Linux":
        cmd.extend(["--collect-all", "qtpy"])

    # The provisioner imports esp_idf_nvs_partition_gen dynamically. Linux builds require it
    # before freezing.
    if available("esp_idf_nvs_partition_gen"):
        cmd.extend(["--collect-all", "esp_idf_nvs_partition_gen"])
        print("Bundling esp_idf_nvs_partition_gen (Dead Man's Switch NVS provisioning).")
    else:
        print("note: esp_idf_nvs_partition_gen not installed — DMS NVS provisioning won't be bundled.")

    # pyzipper (+ its pycryptodome AES backend) decrypts the bundled crack-tool packs at runtime
    # (src/core/tool_bundle.py). Collect it fully so the frozen app can unpack aircrack-ng/... on opt-in.
    if available("pyzipper"):
        cmd.extend(["--collect-all", "pyzipper"])
    else:
        print("note: pyzipper not installed — bundled crack-tool packs can't be unpacked in this build.")

    # Linux checks the web and renderer dependencies before collection. Other builds can skip
    # missing packages.
    for _webpkg in ("flask", "flask_socketio", "engineio", "socketio", "jinja2", "werkzeug"):
        if available(_webpkg):
            cmd.extend(["--collect-all", _webpkg])
        else:
            print(f"note: {_webpkg} not installed — the qtweb/web UI won't be fully bundled in this build.")

    # launch_desktop imports pywebview lazily. Collect the platform backends explicitly so the
    # installed app can open a native window. The build needs the [desktop] extra.
    if available("webview"):
        cmd.extend(["--collect-all", "webview"])
        # PyInstaller follows the WebView2 backend's import of clr only if pythonnet is
        # installed. Without it Windows falls back to the browser.
    else:
        print("note: pywebview not installed — the Normal GUI (system webview) will NOT be bundled; "
              "the packaged app would fall back to the browser UI. Install .[desktop] before building.")

    # Collect web modules even when they have no direct imports. Outside Windows the chooser,
    # gate dialog and icon pull in src.ui.qtshell through their imports.
    cmd.extend(["--collect-submodules", "src.ui.web"])

    # Field services load on demand, so PyInstaller cannot follow their imports.
    from src.ui.web.field_wiring import SERVICE_MODULES

    for module in SERVICE_MODULES.values():
        if _ROOT.joinpath(*module.split(".")).with_suffix(".py").is_file():
            cmd.extend(["--hidden-import", module])

    workspace, handlers = _workspace_files()
    for path in workspace:
        destination = path.parent.relative_to(_ROOT).as_posix()
        cmd.extend(["--add-data", f"{path}{sep}{destination}"])
    for module in handlers:
        cmd.extend(["--hidden-import", module])

    # The installer can omit optional radio libraries only if each has its own folder outside
    # the executable.
    if onedir and platform.system() == "Windows":
        from scripts.build_installer import radio_options

        cmd.extend(radio_options())

    cmd.append(str(_ENTRY))
    return cmd


# Windows refuses a command line longer than 32,767 characters, and every workspace file is
# one --add-data argument with its full path. A longer line goes to PyInstaller through a file.
_WINDOWS_LINE_LIMIT = 30000
_RUN_FROM_FILE = ("import json, sys\n"
                  "from PyInstaller.__main__ import run\n"
                  "run(json.loads(open(sys.argv[1], encoding='utf-8').read()))\n")


def _run_pyinstaller(cmd: list[str]):
    if (platform.system() != "Windows" or cmd[1:3] != ["-m", "PyInstaller"]
            or len(subprocess.list2cmdline(cmd)) < _WINDOWS_LINE_LIMIT):
        return subprocess.run(cmd)
    args = _ROOT / "build" / "pyinstaller-args.json"
    args.parent.mkdir(exist_ok=True)
    args.write_text(json.dumps(cmd[3:]), encoding="utf-8")
    print(f"The command line is {len(subprocess.list2cmdline(cmd))} characters; "
          f"PyInstaller reads its arguments from {args}")
    return subprocess.run([cmd[0], "-c", _RUN_FROM_FILE, str(args)])


def _build() -> int:
    onedir = "--onedir" in sys.argv[1:]
    plat = _detect_platform()
    if platform.system() == "Linux":
        _require_linux_runtime()
    if platform.system() == "Windows":
        _require_windows_runtime()
    print(f"Platform : {plat}")
    print(f"Mode     : {'--onedir (folder; instant startup, for the installer)' if onedir else '--onefile'}")
    print(f"Entry    : {_ENTRY}")
    print(f"Icon     : {_ICON if _ICON.exists() else '(not found, skipping)'}")
    print()

    version_file = None
    if platform.system() == "Windows":
        sys.path.insert(0, str(_ROOT))
        from src.version import __version__
        version_file = _ROOT / "build" / "version_info.txt"
        version_file.parent.mkdir(exist_ok=True)
        version_file.write_text(_version_info(__version__), encoding="utf-8")
        print(f"Version  : {__version__}")
    cmd = _assemble_command(onedir, version_file=version_file)

    print(f"Running: {' '.join(cmd)}")
    print()

    start = time.time()
    result = _run_pyinstaller(cmd)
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
            left = _qt_left_in(folder) if platform.system() == "Windows" else []
            if left:
                print("Build FAILED: the Windows build is to hold no PyQt5, and it holds:")
                for path in left:
                    print(f"  {path}")
                return 1
        else:
            for exe in dist.glob(f"{_NAME}*"):
                if exe.is_file():
                    size_mb = exe.stat().st_size / (1024 * 1024)
                    print(f"  Binary : {exe.name} ({size_mb:.1f} MB)")
    else:
        print(f"Build FAILED (exit code {result.returncode})")

    return result.returncode


NOT_THE_WHEEL_TOOL = """\
This is Cyber Controller's own build script. It freezes the app with PyInstaller:

    python build.py [--onedir]

"python -m build" is the Python packaging tool of the same name. Started in this folder,
that command found this file in its place, and nothing was built. To build a wheel:

    python -m pip wheel . --no-deps --wheel-dir wheelhouse

To build one, check what it holds, install it and start it:

    python scripts/check_wheel.py
"""


def _main(spec=None) -> int:
    """Build only for direct invocation (spec is None). A set __spec__ means python -m
    build, which is meant for the wheel builder.
    """
    if spec is not None:
        print(NOT_THE_WHEEL_TOOL, file=sys.stderr)
        return 2
    return _build()


if __name__ == "__main__":
    sys.exit(_main(__spec__))
