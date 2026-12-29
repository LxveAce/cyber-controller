"""External requirements of a selected firmware build, without starting a tool."""
from __future__ import annotations

import sys
from unittest.mock import Mock

import psutil
import pytest
from process_completion import has_exited

from src.core import flash_backends, flash_badges, flash_inventory, qflipper_tool, tool_process
from src.core.backends import adb_backend, rtl8720_backend
from src.core.flash_engine import FirmwareProfile, FlashEngine


def test_every_shipped_profile_and_selected_uf2_build_has_its_own_requirement():
    paths = flash_badges.profiles()
    assert len(paths) == 53
    for name, path in paths.items():
        raw = flash_badges._read(path)
        assert raw is not None, name
        backend, _chip = flash_backends.backend_of(raw)
        answer = flash_inventory.for_profile(raw)
        assert answer["backend"] == backend
        expected = [backend] if flash_backends.BACKENDS[backend].tool else []
        if raw["id"] == "rayhunter":
            expected = []
        assert [item["id"] for item in answer["requirements"]] == expected

    meshtastic = flash_badges._read(next(path for path in paths.values()
                                         if path.stem == "meshtastic"))
    assert meshtastic is not None
    assert flash_backends.backend_of(meshtastic, "rak4631")[0] == "uf2"
    answer = flash_inventory.for_profile(meshtastic, "rak4631")
    assert [item["id"] for item in answer["requirements"]] == ["uf2_drive"]


def test_inventory_and_engine_select_the_same_tool_for_every_profile_build():
    for name, path in flash_badges.profiles().items():
        profile = FirmwareProfile.from_file(path)
        raw = profile.raw
        builds = {""}
        builds.update(board.get("name", "") for board in profile.boards
                      if isinstance(board, dict))
        family = (raw.get("resolver_params") or {}).get("chip_uf2_boards") or {}
        for chip, boards in (family.get("boards_by_chip") or {}).items():
            builds.add(chip)
            builds.update(board for board in boards if isinstance(board, str))
        for build in builds:
            selected, chip = flash_backends.backend_of(raw, build)
            profile.variant = build
            if chip:
                profile.chip = chip
            else:
                profile.chip = raw.get("chip") or "auto"
            answer = flash_inventory.for_profile(raw, build)
            assert answer["backend"] == selected == FlashEngine._backend_for(profile), (name, build)
            expected = (["uf2_drive"] if selected == "uf2" else
                        [selected] if flash_backends.BACKENDS[selected].tool and
                        raw["id"] != "rayhunter" else [])
            assert [item["id"] for item in answer["requirements"]] == expected, (name, build)


def test_a_windowed_qflipper_is_never_started_for_a_version(monkeypatch, tmp_path):
    gui = tmp_path / "qFlipper.exe"
    gui.touch()
    monkeypatch.setattr(qflipper_tool, "find_qflipper", lambda directory=None:
                        qflipper_tool.QFlipperTools(str(gui), str(gui), "configured"))
    monkeypatch.setattr(tool_process, "run", lambda *_a, **_k:
                        (_ for _ in ()).throw(AssertionError("windowed program started")))
    item = flash_inventory.for_profile({"id": "f", "backend": "qflipper"},
                                       check_versions=True)["requirements"][0]
    assert item["version"] == "unknown"
    assert "windowed" in item["version_reason"].lower()


def test_a_hanging_version_program_and_its_child_are_ended(monkeypatch, tmp_path):
    program = str(tmp_path / "nrfutil")
    monkeypatch.setattr(flash_backends.shutil, "which", lambda name: program
                        if name == "nrfutil" else None)
    original_timer = flash_inventory.threading.Timer

    def bounded_timer(seconds, callback):
        assert seconds == 3
        return original_timer(seconds, callback)

    monkeypatch.setattr(flash_inventory.threading, "Timer", bounded_timer)
    original_tree = tool_process._Tree
    trees = []
    ended = []

    class HangingTree(original_tree):
        def __init__(self, argv, env):
            script = ("import subprocess, sys, time\n"
                      "subprocess.Popen([sys.executable, '-c', "
                      "'import time; time.sleep(600)'], stdout=subprocess.DEVNULL)\n"
                      "print('started', flush=True)\n"
                      "while True:\n"
                      " print('tick', flush=True)\n"
                      " time.sleep(0.1)\n")
            super().__init__([sys.executable, "-c", script], env)
            trees.append(self)

        def end(self):
            children = psutil.Process(self.process.pid).children(recursive=True)
            gone = super().end()
            ended.append((gone, [child.pid for child in children]))
            return gone

    monkeypatch.setattr(tool_process, "_Tree", HangingTree)
    item = flash_inventory.for_profile({"id": "n", "backend": "nrf_dfu"},
                                       check_versions=True)["requirements"][0]
    assert item["version"] == "unknown"
    assert "timed out" in item["version_reason"]
    assert len(trees) == 1
    assert ended and ended[0][0]
    assert ended[0][1]
    assert all(has_exited(pid) for pid in ended[0][1])


def test_a_found_program_is_only_found_and_a_missing_one_has_a_next_step(monkeypatch, tmp_path):
    program = str(tmp_path / "cc2538-bsl")
    monkeypatch.setattr(flash_backends.shutil, "which", lambda name: program
                        if name == "cc2538-bsl" else None)
    found = flash_inventory.for_profile({"id": "cat", "backend": "cc2538_bsl"})
    missing = flash_inventory.for_profile({"id": "hack", "backend": "hackrf_spiflash"})
    assert found["requirements"][0]["state"] == "installed"
    assert found["requirements"][0]["version"] == "unknown"
    assert found["requirements"][0]["compatibility"] == "unknown"
    assert found["requirements"][0]["path"] == program
    assert missing["requirements"][0]["state"] == "missing"
    assert "hackrf" in missing["requirements"][0]["next_step"]


def test_an_ordinary_inventory_read_starts_no_version_probe(monkeypatch, tmp_path):
    monkeypatch.setattr(flash_backends.shutil, "which", lambda name: str(tmp_path / name))

    def forbidden(_path, _backend):
        assert False, "an ordinary inventory read started a version probe"

    monkeypatch.setattr(flash_inventory, "_version", forbidden)
    assert flash_inventory.for_profile({"id": "n", "backend": "nrf_dfu"})[
        "requirements"][0]["version"] == "unknown"


def test_inventory_in_a_row_does_not_change_the_flash_admission_reason(monkeypatch):
    monkeypatch.setattr(flash_backends.shutil, "which", lambda _name: None)
    row = next(row for row in flash_badges.rows() if row.id == "catsniffer")
    assert row.requirements["requirements"][0]["state"] == "missing"
    assert row.why == "no tool"
    assert row.tool_found is False


def test_selected_paths_match_the_flash_lookup_order(tmp_path, monkeypatch):
    chosen = tmp_path / "chosen"
    other = tmp_path / "other"
    chosen.mkdir()
    other.mkdir()
    qcli = chosen / "qFlipper-cli.exe"
    qgui = chosen / "qFlipper.exe"
    realtek = chosen / "upload_image_tool.exe"
    dll = chosen / "cygwin1.dll"
    for path in (qcli, qgui, realtek, dll):
        path.touch()
    monkeypatch.setenv("CC_QFLIPPER", str(qcli))
    monkeypatch.setenv("CYBERC_AMEBAD_TOOL", str(realtek))
    monkeypatch.setattr(flash_backends.shutil, "which", lambda _name: str(other / "tool"))
    q = flash_inventory.for_profile({"id": "f", "backend": "qflipper"})
    rtl = flash_inventory.for_profile({"id": "r", "backend": "rtl8720"})
    assert q["requirements"][0]["path"] == qflipper_tool.find_qflipper().cli
    assert q["requirements"][0]["gui_path"] == str(qgui)
    assert rtl["requirements"][0]["path"] == rtl8720_backend.find_ambd_tool()
    assert rtl["requirements"][0]["source"] == "configured"
    assert rtl["requirements"][0]["windows_dll_present"] is True


def test_named_nrf_program_precedes_the_default_and_bad_override_is_named(monkeypatch, tmp_path):
    own = str(tmp_path / "my-nrfutil")
    fallback = str(tmp_path / "nrfutil")
    monkeypatch.setattr(flash_backends.shutil, "which", lambda name: {
        "my-nrfutil": own, "nrfutil": fallback}.get(name))
    raw = {"id": "n", "backend": "nrf_dfu", "nrf_dfu_tool": "my-nrfutil"}
    item = flash_inventory.for_profile(raw)["requirements"][0]
    assert item["path"] == flash_backends.program("nrf_dfu", "my-nrfutil") == own
    assert item["source"] == "profile"
    raw["nrf_dfu_tool"] = "gone"
    item = flash_inventory.for_profile(raw)["requirements"][0]
    assert item["path"] == fallback
    assert item["configured_path_missing"] == "gone"
    assert "gone" in item["next_step"]


@pytest.mark.parametrize("printed, version, compatibility", [
    ("1.3.3", "1.3.3", "compatible"), ("1.3.3-rc1", "unknown", "unknown"),
])
def test_version_check_is_explicit_bounded_and_uses_no_board_argument(
        monkeypatch, tmp_path, printed, version, compatibility):
    program = str(tmp_path / "qFlipper-cli.exe")
    (tmp_path / "qFlipper-cli.exe").touch()
    monkeypatch.setenv("CC_QFLIPPER", program)
    calls = []

    def run(argv, on_line, *, echo, name, silence, seen=None):
        calls.append((argv, silence))
        on_line("qFlipper " + printed)
        return 0

    monkeypatch.setattr(tool_process, "run", run)
    raw = {"id": "f", "backend": "qflipper"}
    assert flash_inventory.for_profile(raw)["requirements"][0]["version"] == "unknown"
    assert calls == []
    item = flash_inventory.for_profile(raw, check_versions=True)["requirements"][0]
    assert item["version"] == version
    assert item["compatibility"] == compatibility
    assert calls == [([program, "--version"], 3)]


def test_only_a_signed_in_version_request_runs_the_program(monkeypatch, tmp_path):
    from tests.test_web_flash_list_api import _all_tools, _Rig

    program = str(tmp_path / "adafruit-nrfutil.exe")
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setattr(flash_backends.shutil, "which", lambda name: program
                        if name == "adafruit-nrfutil" else None)
    calls = []

    def run(command, heard, **kwargs):
        calls.append(command)
        heard("adafruit-nrfutil version 0.5.3.post16")
        return 0

    monkeypatch.setattr(tool_process, "run", run)
    rig = _Rig(monkeypatch, _all_tools)
    rig.records.record_repeat = Mock()
    try:
        url = "/api/firmware-requirements?profile_id=rnode_nrf&build=nrf52840&check_versions="
        assert rig.app.test_client().get(url + "1").status_code == 401
        assert rig.client.get("/api/firmware-list").status_code == 200
        initial = rig.client.get(url + "0").get_json()
        assert initial["requirements"][0]["version"] == "unknown"
        assert calls == []
        checked = rig.client.get(url + "1").get_json()
        assert calls == [[program, "version"]]
        assert checked["requirements"][0]["version"] == "0.5.3.post16"
        assert checked["hardware_proven"] is initial["hardware_proven"] is False
    finally:
        rig.close()


def test_a_timeout_and_a_program_that_cannot_start_leave_version_unknown(monkeypatch, tmp_path):
    program = str(tmp_path / "nrfutil")
    monkeypatch.setattr(flash_backends.shutil, "which", lambda name: program
                        if name == "nrfutil" else None)
    raw = {"id": "n", "backend": "nrf_dfu"}

    def timed_out(argv, on_line, **kwargs):
        return tool_process.ended_silent(on_line, "nrfutil", kwargs["silence"])

    monkeypatch.setattr(tool_process, "run", timed_out)
    item = flash_inventory.for_profile(raw, check_versions=True)["requirements"][0]
    assert item["version"] == "unknown"
    assert "timed out" in item["version_reason"]
    monkeypatch.setattr(tool_process, "run", lambda *_a, **_k: tool_process.NOT_STARTED)
    item = flash_inventory.for_profile(raw, check_versions=True)["requirements"][0]
    assert item["version"] == "unknown"
    assert "could not start" in item["version_reason"]


def test_an_unreadable_version_and_a_tool_without_safe_probe_remain_unknown(monkeypatch, tmp_path):
    program = str(tmp_path / "nrfutil")
    monkeypatch.setattr(flash_backends.shutil, "which", lambda name: program
                        if name in ("nrfutil", "hackrf_spiflash") else None)
    calls = []

    def run(argv, on_line, **_kwargs):
        calls.append(argv)
        on_line("help only")
        return 0

    monkeypatch.setattr(tool_process, "run", run)
    nrf = flash_inventory.for_profile({"id": "n", "backend": "nrf_dfu"},
                                      check_versions=True)["requirements"][0]
    hackrf = flash_inventory.for_profile({"id": "h", "backend": "hackrf_spiflash"},
                                         check_versions=True)["requirements"][0]
    assert nrf["version"] == "unknown"
    assert "no readable version" in nrf["version_reason"]
    assert hackrf["version"] == "unknown"
    assert "No safe version" in hackrf["version_reason"]
    assert calls == [[program, "--version"], [program, "version"]]


@pytest.mark.parametrize("program, answers, expected, compatibility", [
    ("adafruit-nrfutil", {"version": (0, "adafruit-nrfutil version 0.5.3.post16")},
     "0.5.3.post16", "compatible"),
    ("Adafruit-nrfutil.exe", {"version": (0, "adafruit-nrfutil version 0.5.3.post16.dev1")},
     "unknown", "unknown"),
    ("nrfutil.exe", {"--version": (0, "nrfutil 7.11.1 (abc 2024)")},
     "7.11.1", "incompatible"),
    ("nrfutil", {"--version": (2, "nrfutil 7.11.1"), "version": (0, "nrfutil version 6.1.7")},
     "6.1.7", "compatible"),
    ("NRFUTIL.EXE", {"--version": (0, "help"), "version": (0, "nrfutil version 6.1.7")},
     "6.1.7", "compatible"),
    ("nrfutil", {"--version": (2, "unknown option"), "version": (1, "nrfutil version 6.1.7")},
     "unknown", "unknown"),
])
def test_nordic_version_questions(monkeypatch, tmp_path, program, answers, expected, compatibility):
    path = str(tmp_path / program)
    monkeypatch.setattr(flash_backends.shutil, "which", lambda name: path)
    calls = []

    def run(command, heard, *, echo, name, silence, seen=None):
        executable, question = command
        assert executable == path and echo == "$ " + question
        assert name == program.lower() and silence == 3
        calls.append(question)
        code, line = answers[question]
        heard(line)
        return code

    monkeypatch.setattr(tool_process, "run", run)
    item, = flash_inventory.for_profile({"id": "n", "backend": "nrf_dfu"},
                                       check_versions=True)["requirements"]
    assert calls == list(answers)
    assert item["version"] == expected
    assert item["compatibility"] == compatibility
    assert bool(item["version_reason"]) == (expected == "unknown")


@pytest.mark.parametrize("code", tool_process.Cut)
def test_incomplete_version_check_never_retries(monkeypatch, code):
    calls = []

    def run(command, heard, **kwargs):
        calls.append(command)
        heard("nrfutil 7.11.1")
        return code

    monkeypatch.setattr(tool_process, "run", run)
    assert flash_inventory._version("nrfutil", "nrf_dfu")[0] == "unknown"
    assert calls == [["nrfutil", "--version"]]


@pytest.mark.parametrize("code", [0, 1])
def test_unconfirmed_exit_after_long_output_stops_the_check(monkeypatch, code):
    calls = []

    def run(command, heard, *, seen=None, **kwargs):
        calls.append(command)
        heard("nrfutil 7.11.1 (abc 2024)")
        heard("x" * 9000)
        if seen is not None:
            seen.gone = False
        heard(tool_process.NOT_SEEN_END)
        return code

    monkeypatch.setattr(tool_process, "run", run)
    assert flash_inventory._version("nrfutil", "nrf_dfu") == (
        "unknown", "The version check ended, but the program may still be running.")
    assert calls == [["nrfutil", "--version"]]


def test_unreadable_version_is_not_a_failed_command(monkeypatch):
    calls = []

    def run(command, heard, **kwargs):
        calls.append(command)
        if command[1] == "--version":
            heard("nrfutil 7.11.1-rc2 (abc 2024)")
            return 0
        return 1

    monkeypatch.setattr(tool_process, "run", run)
    assert flash_inventory._version("nrfutil", "nrf_dfu") == (
        "unknown", "The tool gave no readable version.")
    assert calls == [["nrfutil", "--version"], ["nrfutil", "version"]]


@pytest.mark.parametrize("line, expected", [
    (" " * 8192 + "qFlipper 1.3.3", "unknown"),
    ("qFlipper 1.3.3".rjust(8192) + "-rc1", "unknown"),
    ("qFlipper 1.3.3 " + "x" * 9000, "1.3.3"),
    (tool_process.NOT_SEEN_END + " qFlipper 1.3.3", "1.3.3"),
], ids=["after limit", "cut suffix", "before limit", "printed notice"])
def test_version_depends_on_bounded_output_and_the_actual_exit(monkeypatch, line, expected):
    def run(command, heard, **kwargs):
        heard(line)
        return 0

    monkeypatch.setattr(tool_process, "run", run)
    assert flash_inventory._version("qFlipper-cli", "qflipper")[0] == expected


def test_retries_share_one_deadline_but_no_output_or_exit_state(monkeypatch):
    timer = Mock()
    monkeypatch.setattr(flash_inventory.threading, "Timer", timer)
    attempts = []

    def run(command, heard, *, seen=None, **kwargs):
        attempts.append(seen)
        if command[1] == "--version":
            heard("nrfutil 7.11.1")
            heard("x" * 9000)
            return 2
        heard("nrfutil version 6.1.7")
        return 0

    monkeypatch.setattr(tool_process, "run", run)
    assert flash_inventory._version("nrfutil", "nrf_dfu") == ("6.1.7", "")
    assert len(attempts) == 2 and attempts[0] is not attempts[1]
    timer.assert_called_once()
    assert timer.call_args.args[0] == 3
    timer.return_value.start.assert_called_once_with()
    timer.return_value.cancel.assert_called_once_with()


def test_expired_deadline_prevents_a_retry(monkeypatch):
    timer = Mock()
    monkeypatch.setattr(flash_inventory.threading, "Timer", timer)
    calls = []

    def run(command, heard, **kwargs):
        calls.append(command)
        timer.call_args.args[1]()
        assert tool_process.stop_asked()
        return 1

    monkeypatch.setattr(tool_process, "run", run)
    version, reason = flash_inventory._version("nrfutil", "nrf_dfu")
    assert version == "unknown" and "timed out" in reason
    assert calls == [["nrfutil", "--version"]]


def test_version_forms_touch_only_the_computer(monkeypatch):
    calls = []

    def run(command, heard, **kwargs):
        assert isinstance(command, tool_process.Command)
        assert command.touches is tool_process.Touch.COMPUTER
        assert not tool_process._on_the_port()
        calls.append(tuple(command))
        return 2

    monkeypatch.setattr(tool_process, "run", run)
    for name in ("adafruit-nrfutil", "nrfutil", "custom-nrfutil", "nrfutil.cmd", "qflipper-cli"):
        flash_inventory._version(name, "nrf_dfu")
    flash_inventory._version("qFlipper-cli", "qflipper")
    flash_inventory._version("nrfutil", "qflipper")
    flash_inventory._version("qFlipper-cli.cmd", "qflipper")
    assert calls == [
        ("adafruit-nrfutil", "version"), ("nrfutil", "--version"), ("nrfutil", "version"),
        ("qFlipper-cli", "--version"),
    ]


def test_only_grounded_cli_versions_get_a_compatibility_verdict(monkeypatch, tmp_path):
    paths = {name: str(tmp_path / name) for name in ("nrfutil", "adafruit-nrfutil",
                                                     "qFlipper-cli.exe", "dfu-util")}
    monkeypatch.setattr(flash_backends.shutil, "which", lambda name: paths.get(name))
    monkeypatch.setattr(qflipper_tool, "find_qflipper", lambda directory=None:
                        qflipper_tool.QFlipperTools(paths["qFlipper-cli.exe"], None, "PATH"))
    versions = {"nrf_dfu": "6.1.0", "qflipper": "1.3.3"}
    monkeypatch.setattr(flash_inventory, "_version", lambda _path, backend:
                        (versions.get(backend, "unknown"), ""))
    nrf = {"id": "n", "backend": "nrf_dfu", "nrf_dfu_tool": "nrfutil"}
    q = {"id": "q", "backend": "qflipper"}
    assert flash_inventory.for_profile(nrf, check_versions=True)["requirements"][0][
        "compatibility"] == "compatible"
    versions["nrf_dfu"] = "7.0.0"
    assert flash_inventory.for_profile(nrf, check_versions=True)["requirements"][0][
        "compatibility"] == "incompatible"
    nrf["nrf_dfu_tool"] = "adafruit-nrfutil"
    versions["nrf_dfu"] = "0.5.3"
    assert flash_inventory.for_profile(nrf, check_versions=True)["requirements"][0][
        "compatibility"] == "compatible"
    assert flash_inventory.for_profile(q, check_versions=True)["requirements"][0][
        "compatibility"] == "compatible"
    versions["qflipper"] = "1.4.0"
    assert flash_inventory.for_profile(q, check_versions=True)["requirements"][0][
        "compatibility"] == "unknown"
    assert flash_inventory.for_profile({"id": "d", "backend": "dfu"},
                                       check_versions=True)["requirements"][0][
        "compatibility"] == "unknown"


def test_missing_qflipper_instructions_match_the_platform_and_fetch_setting(monkeypatch):
    monkeypatch.setattr(qflipper_tool, "find_qflipper", lambda directory=None:
                        qflipper_tool.QFlipperTools(None, None, ""))
    monkeypatch.setattr(qflipper_tool, "provision_qflipper", lambda *_a, **_k:
                        (_ for _ in ()).throw(AssertionError("inspection must not fetch")))
    monkeypatch.setenv("CC_QFLIPPER_AUTOFETCH", "1")
    monkeypatch.setattr(qflipper_tool, "can_provision", lambda: True)
    item = flash_inventory.for_profile({"id": "f", "backend": "qflipper"})["requirements"][0]
    assert item["state"] == "configured_to_fetch"
    assert "future" in item["next_step"]
    monkeypatch.setattr(qflipper_tool, "can_provision", lambda: False)
    item = flash_inventory.for_profile({"id": "f", "backend": "qflipper"})["requirements"][0]
    assert item["state"] == "missing"
    assert "qFlipper-cli" in item["next_step"]
    assert "Dashboard" not in item["next_step"]


def test_realtek_without_its_windows_dll_gives_a_specific_step(monkeypatch, tmp_path):
    program = tmp_path / "upload_image_tool.exe"
    program.touch()
    monkeypatch.setenv("CYBERC_AMEBAD_TOOL", str(program))
    item = flash_inventory.for_profile({"id": "r", "backend": "rtl8720"})["requirements"][0]
    assert item["state"] == "incomplete"
    assert item["windows_dll_present"] is False
    assert "cygwin1.dll" in item["next_step"]
    assert "CYBERC_AMEBAD_TOOL" in item["next_step"]
    assert "tools/realtek/" in item["next_step"]


def test_orbic_network_install_and_retained_legacy_adb_have_different_needs(monkeypatch):
    monkeypatch.setattr(adb_backend, "find_adb", lambda: None)
    active = flash_inventory.for_profile({"id": "rayhunter", "backend": "adb"})
    legacy = flash_inventory.legacy_rayhunter()
    assert active["requirements"] == []
    assert "no adb" in active["no_external_tool"].lower()
    assert legacy["requirements"][0]["id"] == "adb"
    assert legacy["requirements"][0]["state"] == "missing"


def test_recon_requirements_use_the_engine_answer_as_the_nmap_source():
    engines = {"nmap": {"available": True, "path": "/chosen/nmap", "version": "7.95"},
               "builtin": {"available": True}}
    answer = flash_inventory.for_recon(engines)
    assert answer["nmap"]["path"] == "/chosen/nmap"
    assert answer["nmap"]["version"] == "7.95"
    assert answer["builtin"]["no_external_tool"]


def test_an_unknown_backend_does_not_claim_it_needs_no_external_tool():
    answer = flash_inventory.for_profile({"id": "custom", "backend": "teleport"})
    assert answer["requirements"] == []
    assert answer["no_external_tool"] == ""
    assert "does not know" in answer["unknown_tool"]
