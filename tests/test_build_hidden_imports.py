"""Load build.py by path so a build directory cannot shadow it. Inject optional module
availability without importing packages, installing anything or running PyInstaller.

In tests/rows/build_hidden_imports/report.json list computed import sites and explain how
the build finds the modules. HIDDEN covers Linux and Darwin. WINDOWS_HIDDEN covers Windows.
    [{"table":"known","file":"src/report.py","why":"The report modules are bundled by name."},
     {"table":"HIDDEN","name":"src.report_csv"},
     {"table":"WINDOWS_HIDDEN","name":"src.report_csv"},
     {"table":"config","name":"report.tsv.gz"},
     {"table":"config","name":"report.SOURCE.md"},
     {"table":"packs","manifest":"report.manifest.json","platform":"linux"}]
Each pack needs its matching .pack file. Include the source note for licensed tables.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import platform
import subprocess
import sys
import types
from functools import cache
from pathlib import Path

import pytest

from scripts import build_installer
from src.ui.web.field_wiring import SERVICE_MODULES
from src.ui.web.workspace.kit import bindings
from tests.rows_loader import Rows

ROOT = Path(__file__).resolve().parents[1]
RADIO = ["--exclude-module", "bleak", "--add-data", "site-packages/bleak;bleak"]
FIELD_SERVICES = tuple(name for name in SERVICE_MODULES.values()
                       if ROOT.joinpath(*name.split(".")).with_suffix(".py").is_file())
WORKSPACE = ROOT / "src/ui/web/workspace"
HANDLERS = tuple(".".join(path.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__")
                 for path in (WORKSPACE / "handlers").glob("*.py"))
QT_WEB = ("PyQt5.QtWebEngineWidgets", "PyQt5.QtWebEngineCore")
MANDATORY_QT = ("PyQt5", "PyQt5.sip", "PyQt5.QtCore", "PyQt5.QtGui", "PyQt5.QtWidgets",
                "PyQt5.QtSvg", "PyQt5.QtWebChannel", "PyQt5.QtNetwork", "PyQt5.QtPrintSupport")
HIDDEN = ("serial", "serial.tools.list_ports", "src.ui.dialogs", *MANDATORY_QT, *QT_WEB,
          "src.ui.launcher", *FIELD_SERVICES, *HANDLERS)
WINDOWS_HIDDEN = ("serial", "serial.tools.list_ports", "src.ui.dialogs",
                  "src.ui.native.chooser_dialog", "src.ui.native.gate_dialog", *FIELD_SERVICES, *HANDLERS)
ROWS = Rows(__file__, known="file why", HIDDEN="name", WINDOWS_HIDDEN="name", config="name",
            packs="manifest platform")


def _check_hidden(cmd, table, original):
    expected = [*original, *ROWS.additions(table, original, "name")]
    found = values_after(cmd, "--hidden-import")
    ROWS.check(found, expected, lambda name: ROWS.hint(name.split(".")[-1], table, name=name))
    assert sorted(found) == sorted(expected)


@pytest.fixture(scope="module")
def build_script():
    spec = importlib.util.spec_from_file_location("cc_build_script", ROOT / "build.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    catalogue = bindings.catalogue

    @cache
    def for_system(system, root, **options):
        return catalogue(root, **options)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bindings, "catalogue",
                      lambda root, **options: for_system(platform.system(), root, **options))
        yield module


@pytest.fixture(autouse=True)
def machine_type_is_given(monkeypatch):
    # Checking the machine type may start a system process that would reach the fake
    # subprocess.run.
    monkeypatch.setattr(platform, "machine", lambda: "AMD64")


@pytest.fixture(autouse=True)
def radio_libraries(monkeypatch):
    """The folder build asks where the radio libraries are installed. A stand-in answers, so
    that no test here depends on what this Python has."""
    monkeypatch.setattr(build_installer, "radio_options", lambda: list(RADIO))


def values_after(cmd, flag):
    return [cmd[i + 1] for i, arg in enumerate(cmd[:-1]) if arg == flag]


def assemble(build_script, monkeypatch, system, *, missing=(), onedir=False):
    monkeypatch.setattr(platform, "system", lambda: system)
    absent = set(missing)
    return build_script._assemble_command(onedir, available=lambda name: name not in absent)


@pytest.mark.parametrize("missing", [(), QT_WEB])
def test_a_windows_build_names_no_qt_and_keeps_it_out_by_name(build_script, monkeypatch, capsys,
                                                              missing):
    cmd = assemble(build_script, monkeypatch, "Windows", missing=missing)

    _check_hidden(cmd, "WINDOWS_HIDDEN", WINDOWS_HIDDEN)
    assert values_after(cmd, "--exclude-module") == ["PyQt5"]
    assert "esptool" in values_after(cmd, "--collect-all")
    assert "qtpy" not in values_after(cmd, "--collect-all")
    assert "Qt desktop shell" not in capsys.readouterr().out, "a note about what Windows never had"


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
def test_off_windows_qt_draws_the_dialogs_and_is_in_the_build(build_script, monkeypatch, capsys,
                                                              system):
    cmd = assemble(build_script, monkeypatch, system)

    _check_hidden(cmd, "HIDDEN", HIDDEN)
    assert values_after(cmd, "--exclude-module") == []
    assert "will not be bundled" not in capsys.readouterr().out


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
def test_without_qtwebengine_only_the_optional_names_are_left_out(build_script, monkeypatch,
                                                                  capsys, system):
    cmd = assemble(build_script, monkeypatch, system, missing=QT_WEB)
    hidden = values_after(cmd, "--hidden-import")

    for name in QT_WEB:
        assert name not in hidden
    for name in MANDATORY_QT:
        assert name in hidden
    assert "esptool" in values_after(cmd, "--collect-all")
    assert "Qt desktop shell will not be bundled" in capsys.readouterr().out


def test_what_of_qt_a_folder_build_holds_is_found_wherever_it_is(build_script, tmp_path):
    folder = tmp_path / "CyberController"
    for held in ("_internal/PyQt5/Qt5/bin", "_internal/PyQt5-5.15.11.dist-info"):
        (folder / held).mkdir(parents=True)
    (folder / "_internal/PyQt5/Qt5/bin/Qt5Core.dll").write_bytes(b"")
    (folder / "_internal/src/ui/qtshell").mkdir(parents=True)

    assert [path.relative_to(folder).as_posix() for path in build_script._qt_left_in(folder)] == [
        "_internal/PyQt5", "_internal/PyQt5-5.15.11.dist-info"]
    assert build_script._qt_left_in(folder / "_internal/src") == [], "the app's own Qt modules"


@pytest.mark.parametrize("system, held, code", [
    ("Windows", True, 1), ("Windows", False, 0), ("Linux", True, 0)])
def test_a_windows_folder_build_that_still_holds_qt_fails(build_script, monkeypatch, tmp_path,
                                                          capsys, system, held, code):
    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(sys, "argv", ["build.py", "--onedir"])
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(build_script, "_ROOT", tmp_path)
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.setattr(build_script, "_require_windows_runtime", lambda: None)
    monkeypatch.setattr(build_script, "_require_linux_runtime", lambda: None)
    monkeypatch.setattr(build_script, "_assemble_command", lambda onedir, **kwargs: ["fake"])
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=0))
    built = tmp_path / "dist" / "CyberController" / "_internal"
    (built / ("PyQt5" if held else "webview")).mkdir(parents=True)

    assert build_script._build() == code
    said = capsys.readouterr().out
    assert ("is to hold no PyQt5" in said) is (code == 1)


@pytest.mark.parametrize("system, onedir, apart", [
    ("Windows", True, True), ("Windows", False, False), ("Linux", True, False),
    ("Darwin", True, False)])
def test_only_the_windows_folder_build_keeps_the_radio_libraries_out_of_the_executable(
        build_script, monkeypatch, system, onedir, apart):
    # The installer can leave out a library that lies in a folder of its own, and nothing else.
    cmd = assemble(build_script, monkeypatch, system, onedir=onedir)

    assert (cmd[-1 - len(RADIO):-1] == RADIO) is apart
    assert ("bleak" in values_after(cmd, "--exclude-module")) is apart
    assert cmd[-1].endswith("app.py")


def test_only_the_web_interface_is_collected_whole(build_script, monkeypatch):
    for system in ("Windows", "Linux", "Darwin"):
        cmd = assemble(build_script, monkeypatch, system)
        assert values_after(cmd, "--collect-submodules") == ["src.ui.web"]


def _calls_an_importer(path):
    """True when the module imports something whose name it works out while it runs."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(
                node.func, "id", "")
            if called in ("import_module", "__import__"):
                return True
    return False


def test_nothing_the_app_starts_is_imported_by_a_computed_name():
    # PyInstaller cannot see computed imports. Account for each here. New imports may need
    # --hidden-import or --collect-submodules.
    known = {
        # Every protocol module it can name is also imported by a statement at the top of the file.
        "src/protocols/__init__.py",
        # The web package is collected whole and each field service is a hidden import.
        "src/ui/web/field_wiring.py",
    }
    found = {path.relative_to(ROOT).as_posix()
             for path in (ROOT / "src").rglob("*.py")
             if _calls_an_importer(path)}
    extra = ROWS.additions("known", known, "file")
    for where, row in ROWS.tables["known"]:
        assert row["why"] != "<explain>", where
    ROWS.check(found, known | extra.keys(), lambda file:
               "How does the build include these imports?\n"
               + ROWS.hint(file, "known", file=file, why="<explain>"))


def test_a_tool_pack_is_added_only_for_the_system_it_was_made_for(build_script, monkeypatch):
    tools = ROOT / "src" / "config" / "tools"
    made_for = {path.name: json.loads(path.read_text(encoding="utf-8"))["platform"]
                for path in tools.glob("*.manifest.json")}
    expected = {"aircrack-ng-1.7-win.manifest.json": "windows"}
    for name, row in ROWS.additions("packs", expected, "manifest").items():
        assert row["platform"] in {"windows", "linux", "darwin"}, row
        expected[name] = row["platform"]
    ROWS.check(made_for, expected, lambda name: ROWS.hint(
        name.removesuffix(".manifest.json"), "packs", manifest=name, platform=made_for[name]))
    assert made_for == expected

    def packs(system):
        cmd = assemble(build_script, monkeypatch, system)
        return sorted(Path(item.rsplit(";" if system == "Windows" else ":", 1)[0]).name
                      for item in values_after(cmd, "--add-data")
                      if item.endswith("src/config/tools"))

    for system in ("Windows", "Linux", "Darwin"):
        manifests = [name for name, target in expected.items() if target == system.lower()]
        assert packs(system) == sorted(manifests + [
            name.removesuffix(".manifest.json") + ".pack" for name in manifests])


@pytest.mark.parametrize("system", ["Windows", "Linux", "Darwin"])
def test_each_lookup_table_is_added_with_the_note_on_where_it_comes_from(
        build_script, monkeypatch, system):
    """The Bluetooth table's source asks that its licence go with every copy of the table."""
    cmd = assemble(build_script, monkeypatch, system)
    pairs = [item.rsplit(";" if system == "Windows" else ":", 1)
             for item in values_after(cmd, "--add-data")]

    config = [
        "ble_company_ids.SOURCE.md", "ble_company_ids.tsv.gz", "os_catalog.json",
        "oui_table.SOURCE.md", "oui_table.tsv.gz"]
    config.extend(ROWS.additions("config", config, "name"))
    found = [Path(source).name for source, to in pairs if to == "src/config"]
    ROWS.check(found, config, lambda name:
               "Does the table ship with its required source note?\n"
               + ROWS.hint(name.split(".")[0], "config", name=name))
    assert sorted(found) == sorted(config)


def test_tool_pack_files_follow_the_manifest(build_script, tmp_path):
    for name, system in (("one-win", "windows"), ("two-linux", "linux"), ("three-win", "windows")):
        (tmp_path / f"{name}.manifest.json").write_text(
            json.dumps({"name": name, "platform": system}), encoding="utf-8")
        (tmp_path / f"{name}.pack").write_bytes(b"pack")
    (tmp_path / "three-win.pack").unlink()
    (tmp_path / "stray.pack").write_bytes(b"no manifest")

    def names(system):
        return [path.name for path in build_script._tool_pack_files(tmp_path, system)]

    assert names("Windows") == ["one-win.manifest.json", "one-win.pack", "three-win.manifest.json"]
    assert names("Linux") == ["two-linux.manifest.json", "two-linux.pack"]
    assert names("Darwin") == [] and names("FreeBSD") == []
    assert build_script._tool_pack_files(tmp_path / "absent", "Windows") == []


def test_linux_with_qtwebengine_requests_the_names_and_collects_qtpy(build_script, monkeypatch):
    cmd = assemble(build_script, monkeypatch, "Linux")
    hidden = values_after(cmd, "--hidden-import")
    for name in QT_WEB:
        assert name in hidden
    assert "qtpy" in values_after(cmd, "--collect-all")
    assert all(":" in item for item in values_after(cmd, "--add-data"))


@pytest.mark.parametrize("onedir", [False, True])
def test_mode_and_identity_flags_are_untouched_by_the_gate(build_script, monkeypatch, onedir):
    with_qt = assemble(build_script, monkeypatch, "Linux", onedir=onedir)
    without_qt = assemble(build_script, monkeypatch, "Linux", missing=QT_WEB, onedir=onedir)
    for cmd in (with_qt, without_qt):
        assert ("--onedir" in cmd) is onedir
        assert ("--onefile" in cmd) is not onedir
        assert "--windowed" in cmd
        assert values_after(cmd, "--name") == ["CyberController"]
        assert cmd[-1].endswith("app.py")
    assert [a for a in with_qt if a not in without_qt] == list(QT_WEB)


def test_optional_packages_are_skipped_with_notes_when_unavailable(build_script, monkeypatch,
                                                                    capsys):
    missing = ("pyzipper", "webview", "esp_idf_nvs_partition_gen", "flask")
    cmd = assemble(build_script, monkeypatch, "Windows", missing=missing)
    collected = values_after(cmd, "--collect-all")
    for name in missing:
        assert name not in collected
    assert "flask_socketio" in collected
    out = capsys.readouterr().out
    assert "pyzipper not installed" in out
    assert "pywebview not installed" in out
    assert "esp_idf_nvs_partition_gen not installed" in out
    assert "flask not installed" in out


@pytest.fixture
def probe_tree(tmp_path, monkeypatch):
    """An inert package tree on sys.path whose parent __init__ raises if it is ever executed."""
    parent = tmp_path / "cc_probe_parent"
    parent.mkdir()
    (parent / "__init__.py").write_text("raise RuntimeError('inert parent WAS executed')\n",
                                        encoding="utf-8")
    (parent / "child.py").write_text("raise RuntimeError('inert child WAS executed')\n",
                                     encoding="utf-8")
    (tmp_path / "cc_probe_namespace_only").mkdir()
    (tmp_path / "cc_probe_module.py").write_text("raise RuntimeError('module WAS executed')\n",
                                                 encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in ("cc_probe_parent", "cc_probe_parent.child", "cc_probe_module"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    return tmp_path


@pytest.mark.parametrize("name,expected", [
    ("cc_probe_parent", True),
    ("cc_probe_parent.child", True),
    ("cc_probe_parent.absent", False),
    ("cc_probe_missing_parent.child", False),
    ("cc_probe_missing_parent", False),
    ("cc_probe_module", True),
    ("cc_probe_module.child", False),
    ("cc_probe_namespace_only", False),
    ("sys", True),
])
def test_discovery_reports_availability_without_executing(build_script, probe_tree, name, expected):
    assert build_script._module_available(name) is expected
    assert "cc_probe_parent" not in sys.modules
    assert "cc_probe_parent.child" not in sys.modules
    assert "cc_probe_module" not in sys.modules


def test_discovery_finds_an_extension_style_child_by_file(build_script, probe_tree):
    ext = probe_tree / "cc_probe_parent" / "native.pyd"
    ext.write_bytes(b"not a real extension; never loaded")
    assert build_script._module_available("cc_probe_parent.native") is (sys.platform == "win32")
    assert "cc_probe_parent" not in sys.modules


def test_build_runs_the_strict_linux_check_before_assembling(build_script, monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(sys, "argv", ["build.py"])

    def refuse():
        raise RuntimeError("Linux runtime dependency missing (double)")

    monkeypatch.setattr(build_script, "_require_linux_runtime", refuse)
    monkeypatch.setattr(build_script, "_assemble_command",
                        lambda *a, **k: pytest.fail("assembled before the strict check"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("build started"))
    with pytest.raises(RuntimeError, match="Linux runtime dependency missing"):
        build_script._build()


def test_a_windows_build_stops_when_part_of_the_app_could_not_be_bundled(build_script,
                                                                         monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(sys, "argv", ["build.py"])
    monkeypatch.setattr(build_script, "_module_available",
                        lambda name: name not in ("webview", "pythonnet"))
    monkeypatch.setattr(build_script, "_assemble_command",
                        lambda *a, **k: pytest.fail("assembled before the check"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("build started"))

    with pytest.raises(RuntimeError, match="Not installed: webview, pythonnet"):
        build_script._build()


def test_the_windows_check_names_only_what_the_build_would_skip(build_script):
    # Every name in the list is one _assemble_command skips with a note, or pywebview's Windows
    # backend. A name it does not know would be a second list to keep in step.
    source = (ROOT / "build.py").read_text(encoding="utf-8")
    for name in build_script._WINDOWS_RUNTIME:
        assert name == "pythonnet" or f'"{name}"' in source.split("def _assemble_command")[1], name
    build_script._require_windows_runtime(available=lambda name: True)


def test_the_version_resource_names_the_version_in_numbers_and_in_full(build_script):
    text = build_script._version_info("2.1.0-beta.1")

    assert "filevers=(2, 1, 0, 0)" in text and "prodvers=(2, 1, 0, 0)" in text
    assert "StringStruct('ProductVersion', '2.1.0-beta.1')" in text
    assert "StringStruct('FileVersion', '2.1.0-beta.1')" in text
    assert "StringStruct('ProductName', 'Cyber Controller')" in text
    assert "StringStruct('OriginalFilename', 'CyberController.exe')" in text
    assert "filevers=(12, 0, 34, 0)" in build_script._version_info("12.0.34")
    # PyInstaller reads the file as one expression made of these calls and nothing else.
    called = {node.func.id for node in ast.walk(ast.parse(text, mode="eval"))
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    assert called == {"VSVersionInfo", "FixedFileInfo", "StringFileInfo", "StringTable",
                      "StringStruct", "VarFileInfo", "VarStruct"}
    with pytest.raises(ValueError):
        build_script._version_info("beta")


def test_the_version_resource_is_handed_to_pyinstaller_only_when_given(build_script,
                                                                        monkeypatch, tmp_path):
    without = assemble(build_script, monkeypatch, "Windows")
    assert "--version-file" not in without

    monkeypatch.setattr(platform, "system", lambda: "Windows")
    given = build_script._assemble_command(True, available=lambda name: True,
                                           version_file=tmp_path / "version_info.txt")
    assert values_after(given, "--version-file") == [str(tmp_path / "version_info.txt")]


def test_a_windows_build_writes_the_version_of_the_source_into_its_resource(build_script,
                                                                            monkeypatch,
                                                                            tmp_path):
    from src.version import __version__
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(sys, "argv", ["build.py", "--onedir"])
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(build_script, "_ROOT", tmp_path)
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.setattr(build_script, "_require_windows_runtime", lambda: None)
    seen = {}

    def assemble_command(onedir, **kwargs):
        seen.update(kwargs)
        return ["fake-pyinstaller"]

    monkeypatch.setattr(build_script, "_assemble_command", assemble_command)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=0))

    assert build_script._build() == 0
    written = tmp_path / "build" / "version_info.txt"
    assert seen["version_file"] == written
    assert f"StringStruct('ProductVersion', {__version__!r})" in written.read_text("utf-8")


def test_build_hands_the_assembled_command_to_pyinstaller(build_script, monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(sys, "argv", ["build.py", "--onedir"])
    monkeypatch.setattr(build_script, "_require_linux_runtime",
                        lambda: pytest.fail("Linux check ran on Windows"))
    monkeypatch.setattr(build_script, "_require_windows_runtime", lambda: None)
    seen = {}

    def assemble_command(onedir, **kwargs):
        seen["onedir"] = onedir
        return ["fake-pyinstaller"]

    monkeypatch.setattr(build_script, "_assemble_command", assemble_command)

    def run(cmd, *a, **k):
        seen["cmd"] = cmd
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    assert build_script._build() == 0
    assert seen["onedir"] is True
    assert seen["cmd"] == ["fake-pyinstaller"]


@pytest.mark.parametrize("system", ["Windows", "Linux", "Darwin"])
def test_one_file_build_includes_the_licence_and_notices_at_the_root(
        build_script, monkeypatch, system):
    cmd = assemble(build_script, monkeypatch, system)
    sep = ";" if system == "Windows" else ":"
    data = values_after(cmd, "--add-data")
    for name in ("LICENSE", "CREDITS.md", "DISCLAIMER.md"):
        assert (ROOT / name).is_file()
        assert data.count(f"{ROOT / name}{sep}.") == 1


@pytest.mark.parametrize("system", ["Windows", "Linux", "Darwin"])
def test_workspace_assets_keep_their_package_paths(build_script, monkeypatch, system):
    cmd = assemble(build_script, monkeypatch, system)
    sep = ";" if system == "Windows" else ":"
    found = [item.rsplit(sep, 1) for item in values_after(cmd, "--add-data")
             if "src/ui/web/workspace" in item.replace(chr(92), "/")]
    expected = [[str(path), path.parent.relative_to(ROOT).as_posix()]
                for path in WORKSPACE.rglob("*")
                if path.suffix in {".html", ".css", ".json", ".js"}
                and path.name != "display-query.corpus.json"]
    assert sorted(found) == sorted(expected)


def test_missing_workspace_shell_fails_assembly(build_script, monkeypatch):
    exists = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda p: p != WORKSPACE / "shell.html" and exists(p))
    with pytest.raises(ValueError, match="shell.html"):
        build_script._workspace_files()


def test_a_windows_command_line_too_long_reaches_pyinstaller_through_a_file(
        build_script, monkeypatch, tmp_path):
    monkeypatch.setattr(build_script, "_ROOT", tmp_path)
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda cmd: seen.append(cmd) or "ran")
    args = ["--noconfirm"] + ["--add-data", "x" * 200 + ";dest"] * 200
    cmd = ["python.exe", "-m", "PyInstaller", *args]
    assert build_script._run_pyinstaller(cmd) == "ran"
    [launched] = seen
    assert launched[:2] == ["python.exe", "-c"] and "PyInstaller.__main__" in launched[2]
    assert len(subprocess.list2cmdline(launched)) < 1000
    assert json.loads(Path(launched[3]).read_text(encoding="utf-8")) == args


def test_a_short_command_line_runs_as_it_is(build_script, monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda cmd: seen.append(cmd) or "ran")
    cmd = ["python.exe", "-m", "PyInstaller", "--noconfirm", "app.py"]
    assert build_script._run_pyinstaller(cmd) == "ran"
    assert seen == [cmd]
