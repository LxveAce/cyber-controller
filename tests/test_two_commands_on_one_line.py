"""Only a command that writes a drive or changes the gate must be typed alone."""

from itertools import combinations

import pytest

from src import app
from src.core import backup, install, os_catalog

_GATE = {
    "reset-after-wipe", "recover-gate", "create-physical-key", "set-admin-password",
    "gate-policy", "new-recovery-code", "remove-recovery-code", "clear-gate",
}
_DRIVE = {"flash-tails", "flash-os"}
_OTHER = {
    "prepare-flash", "deadman-setup", "gate-status", "list-os", "verify-backup",
    "list-backups", "wardrive-summary", "wardrive-plan", "wardrive-kml", "wardrive-gpx",
    "wardrive-geojson", "antenna", "check-firmware-updates", "mission",
}
_OPTIONS = {
    "ui", "log-level", "log-file", "host", "port", "no-browser", "key-drive",
    "tails-image", "tails-sha256", "tails-sig", "target", "yes", "os-image", "os-sig",
    "offline", "wardrive-plan-nodes", "antenna-unit", "antenna-vf",
}
_COMMANDS = _GATE | _DRIVE | _OTHER


def test_each_parser_option_has_a_role():
    names = {name for action in app._parser()._actions for name in action.option_strings}
    assert names == {"-h", "--help"} | {"--" + name for name in _COMMANDS | _OPTIONS}
    assert {cmd.dest.replace("_", "-") for cmd in app._COMMANDS} == _COMMANDS


def flags(name):
    if name == "gate-policy":
        return ["--gate-policy", "either"]
    if name == "antenna":
        return ["--antenna", "433"]
    if name.startswith("wardrive-") or name in {"flash-os", "verify-backup", "mission"}:
        return ["--" + name, "sample"]
    return ["--" + name]


def test_all_command_pairs_in_either_order(monkeypatch, capsys):
    monkeypatch.setattr(app, "_default_log_file", lambda: "unused")
    monkeypatch.setattr(app.paths, "chosen_root", lambda: None)
    monkeypatch.setattr(app, "_setup_logging", lambda *args: None)
    monkeypatch.setattr(app, "_start", lambda *args: 77)
    refused = 0
    for a, b in combinations(sorted(_COMMANDS), 2):
        alone = bool({a, b} & (_GATE | _DRIVE))
        messages = []
        for left, right in ((a, b), (b, a)):
            assert app.main(flags(left) + flags(right)) == (1 if alone else 77), (left, right)
            messages.append(capsys.readouterr().err)
        assert messages[0] == messages[1]
        if alone:
            refused += 1
            assert "--" + a in messages[0] and "--" + b in messages[0]
            assert ("changes the access gate" if {a, b} & _GATE else "writes a drive") in messages[0]
    assert refused == 185


@pytest.mark.parametrize("file", ["sample", ""])
def test_refused_before_logging_or_choosing_a_folder(tmp_path, monkeypatch, capsys, file):
    folder = tmp_path / "data"
    log = tmp_path / "app.log"
    monkeypatch.setenv("CC_DATA_DIR", str(folder))
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setattr(install, "reconcile", lambda: pytest.fail("reconciled"))
    monkeypatch.setattr(os_catalog, "run_os_flash_cli", lambda *a, **k: pytest.fail("flashed"))
    monkeypatch.setattr(backup, "verify_backup_cli", lambda *a: pytest.fail("verified"))
    assert app.main(["--verify-backup", file, "--flash-os", "kali", "--target", "unused",
                     "--yes", "--log-file", str(log)]) == 1
    assert capsys.readouterr().err.strip() == (
        "--flash-os runs on its own, because it writes a drive. It was typed with "
        "--verify-backup. Nothing was done. Type each command on its own line.")
    assert not log.exists() and not folder.exists()


def test_writers_are_named_first_in_dispatch_order(monkeypatch, capsys):
    monkeypatch.setattr(app, "_start", lambda *a: pytest.fail("started"))
    assert app.main(["--gate-status", "--flash-os", "kali", "--clear-gate"]) == 1
    message = capsys.readouterr().err
    assert message.index("--clear-gate") < message.index("--flash-os") < message.index("--gate-status")


def test_two_setup_commands_still_get_the_specific_refusal(monkeypatch, capsys):
    monkeypatch.setattr(install, "reconcile", lambda: None)
    monkeypatch.setattr(app, "_setup_logging", lambda *a: None)
    assert app.main(["--prepare-flash", "--deadman-setup"]) == 2
    assert "Choose --prepare-flash or --deadman-setup" in capsys.readouterr().err
