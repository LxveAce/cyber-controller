"""Where the app looks for a physical key: removable drives, and drives that report as fixed and
are not beside the app's own data. Every drive here is a folder the test made."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from src.security import access_gate, gate_admin, vault
from src.security import physical_key as pk
from tests.support.gate_home import NOTE, GateHome, holds_the_note

# Taken before the suite's own fixture puts a machine with no drives in their place.
REAL_SCAN, REAL_DEVICE, REAL_REMOVABLE = pk._windows_drives, pk._device, pk.list_removable_drives
REAL_FIXED = pk.list_fixed_key_drives
REMOVABLE, FIXED, REMOTE, CDROM, RAMDISK, UNKNOWN, NO_ROOT = 2, 3, 4, 5, 6, 0, 1
SYSTEM = 1      # the volume Windows and the app's data are on


class Machine:
    """A machine whose drives are folders. Each has the type Windows would give it and the
    volume it is on. A folder that no drive holds is on no volume that can be read."""

    def __init__(self, tmp_path, monkeypatch):
        self.tops = tmp_path / "drives"
        self.listed: list[tuple[Path, int]] = []
        self.volume: dict[Path, int] = {}
        monkeypatch.setattr(pk, "_windows_drives", lambda: list(self.listed))
        monkeypatch.setattr(pk, "list_removable_drives", REAL_REMOVABLE)
        monkeypatch.setattr(pk, "list_fixed_key_drives", REAL_FIXED)
        monkeypatch.setattr(pk, "_mounted_media", lambda: [])
        monkeypatch.setattr(pk, "_device", self.device)

    def device(self, folder: Path):
        return next((volume for top, volume in self.volume.items()
                     if folder == top or top in folder.parents), None)

    def drive(self, letter: str, kind: int, volume) -> Path:
        top = self.tops / letter
        top.mkdir(parents=True)
        self.listed.append((top, kind))
        if volume is not None:
            self.volume[top] = volume
        return top

    def unplug(self, top: Path) -> None:
        self.listed = [(there, kind) for there, kind in self.listed if there != top]

    def comes_back_as(self, top: Path, letter: str) -> Path:
        """The same drive under another letter, as when another stick took its old one."""
        moved = self.tops / letter
        top.rename(moved)
        self.listed = [(moved if there == top else there, kind) for there, kind in self.listed]
        self.volume[moved] = self.volume.pop(top)
        return moved


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


@pytest.fixture
def machine(home, tmp_path, monkeypatch):
    made = Machine(tmp_path, monkeypatch)
    monkeypatch.setenv("SystemRoot", str(tmp_path / "drives" / "C" / "Windows"))
    made.volume[home.state] = SYSTEM
    return made


def unlock():
    """What a launch does with no folder named: the gate decides, then the vault is opened."""
    granted, _why = pk.check_access()
    return gate_admin.settle() if granted else None


def typing(monkeypatch, *answers):
    waiting = iter(answers)
    monkeypatch.setattr(access_gate.getpass, "getpass", lambda _prompt="": next(waiting))
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(waiting))


# -- which drives --------------------------------------------------------------------------------

def test_a_key_is_looked_for_on_removable_drives_and_on_fixed_ones_that_are_not_the_apps_own(
        machine):
    stick = machine.drive("A", REMOVABLE, 10)
    machine.drive("C", FIXED, SYSTEM)
    ssd = machine.drive("E", FIXED, 11)
    machine.drive("N", REMOTE, 12)
    machine.drive("R", CDROM, 13)
    machine.drive("Z", RAMDISK, 14)
    machine.drive("U", UNKNOWN, 15)
    machine.drive("X", NO_ROOT, 16)
    machine.drive("F", FIXED, None)

    assert pk.key_drives() == [pk.KeyDrive(stick, True), pk.KeyDrive(ssd, False)]
    assert pk.key_folders() == [stick, ssd]
    assert pk.list_removable_drives() == [stick] and pk.list_fixed_key_drives() == [ssd]


@pytest.mark.parametrize("beside", ["Windows", "the gate file", "the vault"])
def test_a_fixed_drive_on_the_volume_of_the_apps_own_data_is_not_looked_at(
        machine, monkeypatch, beside):
    own = machine.drive("D", FIXED, 20)
    other = machine.drive("E", FIXED, 21)
    inside = own / "kept" / "here"
    name, value = {"Windows": ("SystemRoot", inside),
                   "the gate file": ("CC_GATE_CONFIG", inside / "access_gate.json"),
                   "the vault": ("CC_VAULT_DIR", inside)}[beside]
    monkeypatch.setenv(name, str(value))

    assert pk.list_fixed_key_drives() == [other]


def test_a_second_letter_for_the_apps_own_volume_is_not_another_drive(machine):
    # What ``subst`` makes, and a volume that is mounted twice.
    machine.drive("C", FIXED, SYSTEM)
    machine.drive("S", FIXED, SYSTEM)

    assert pk.list_fixed_key_drives() == []


def test_a_system_that_names_no_windows_folder_leaves_out_its_own_volumes_only(
        machine, monkeypatch):
    monkeypatch.delenv("SystemRoot")
    machine.drive("C", FIXED, SYSTEM)
    other = machine.drive("E", FIXED, 21)

    assert pk.list_fixed_key_drives() == [other]


def test_a_named_folder_is_looked_in_and_the_drives_are_not(machine, tmp_path):
    machine.drive("A", REMOVABLE, 10)
    named = tmp_path / "named"

    assert pk.key_folders([named]) == [named] and pk.key_folders([]) == []


def test_removable_drives_are_the_removable_letters_and_the_mounted_media(
        machine, monkeypatch, tmp_path):
    stick = machine.drive("A", REMOVABLE, 10)
    machine.drive("E", FIXED, 11)
    media = tmp_path / "media" / "STICK"
    monkeypatch.setattr(pk, "_mounted_media", lambda: [media, stick, media])

    assert pk.list_removable_drives() == [stick, media]


def test_the_suite_gives_the_gate_no_drive_of_the_machine_it_runs_on():
    assert pk._windows_drives() == [] and pk._mounted_media() == [] and pk.key_drives() == []


@pytest.mark.skipif(os.name != "nt", reason="drive letters are a thing of Windows")
def test_the_scan_of_a_real_windows_gives_its_own_drive_as_fixed():
    # Asks for the letters and their types. No file on any drive is opened.
    assert (Path(os.environ["SystemDrive"] + "\\"), FIXED) in REAL_SCAN()


def test_the_device_of_a_folder_that_is_not_there_yet_is_that_of_the_folder_above(tmp_path):
    assert REAL_DEVICE(tmp_path / "not" / "made" / "yet") == os.stat(tmp_path).st_dev


def test_a_place_where_nothing_can_be_read_has_no_device(tmp_path, monkeypatch):
    def no_medium(_path):
        raise OSError("the device is not ready")

    with monkeypatch.context() as patch:
        patch.setattr(pk.os, "stat", no_medium)
        found = REAL_DEVICE(tmp_path)

    assert found is None


# -- a key on a drive that reports as fixed -------------------------------------------------------

def test_a_key_on_a_drive_that_reports_as_fixed_is_made_and_opens_the_gate(home, machine):
    ssd = machine.drive("E", FIXED, 11)

    kid = gate_admin.enroll_key(ssd, None)

    assert (ssd / pk.KEY_FILENAME).exists() and pk.load_config()["key"]["key_id"] == kid
    assert pk.present_key_drive() == pk.KeyDrive(ssd, False)
    opened = unlock()
    assert opened is not None, "the key on the fixed drive did not open the gate and the vault"
    opened.set("note", NOTE)

    machine.unplug(ssd)
    assert unlock() is None and pk.present_key_drive() is None and not pk.key_present()


def test_the_key_is_found_when_its_drive_comes_back_under_another_letter(home, machine):
    ssd = machine.drive("E", FIXED, 11)
    gate_admin.enroll_key(ssd, None)
    unlock().set("note", NOTE)

    moved = machine.comes_back_as(ssd, "F")

    assert not ssd.exists() and pk.present_key_drive() == pk.KeyDrive(moved, False)
    assert unlock().get("note") == NOTE


def test_a_key_on_a_removable_drive_is_still_found_and_is_said_to_be_removable(home, machine):
    stick = machine.drive("A", REMOVABLE, 10)
    machine.drive("E", FIXED, 11)

    gate_admin.enroll_key(stick, None)

    assert pk.present_key_drive() == pk.KeyDrive(stick, True) and unlock() is not None


def test_a_key_on_a_fixed_drive_is_replaced_there(home, machine):
    ssd = machine.drive("E", FIXED, 11)
    first = gate_admin.enroll_key(ssd, None)
    opened = unlock()
    opened.set("note", NOTE)
    old = pk._read_key_secret(ssd / pk.KEY_FILENAME)

    second = gate_admin.enroll_key(ssd, opened)

    new = pk._read_key_secret(ssd / pk.KEY_FILENAME)
    assert second != first and new != old and pk.load_config()["key"]["key_id"] == second
    assert unlock().get("note") == NOTE and holds_the_note({"key": new})
    assert not holds_the_note({"key": old}), "the key that was replaced still opens the vault"


def unlock_with(password):
    granted, _why = pk.check_access(password=password)
    return gate_admin.settle(password) if granted else None


def joint_gate_on(ssd):
    """A password and a key on *ssd* under the policy both, a confirmed recovery code, and a
    vault changed over to the joint slot that holds NOTE."""
    gate_admin.change_password("p0", None)
    opened = unlock_with("p0")
    opened.set("note", NOTE)
    gate_admin.enroll_key(ssd, opened)
    gate_admin.confirm_recovery_code(gate_admin.make_recovery_code(opened), opened)
    access_gate.revoke_current_vault()
    opened = unlock_with("p0")
    assert sorted(vault.factors()) == ["both", "recovery"]
    return opened


def test_a_key_on_a_fixed_drive_is_replaced_there_under_the_joint_slot(home, machine):
    ssd = machine.drive("E", FIXED, 11)
    opened = joint_gate_on(ssd)
    old = pk._read_key_secret(ssd / pk.KEY_FILENAME)

    gate_admin.enroll_key(ssd, opened, password="p0")

    new = pk._read_key_secret(ssd / pk.KEY_FILENAME)
    assert new != old and sorted(vault.factors()) == ["both", "recovery"]
    assert holds_the_note({"password": b"p0", "key": new})
    assert not holds_the_note({"key": new}) and not holds_the_note({"password": b"p0"})
    assert not holds_the_note({"password": b"p0", "key": old})
    moved = machine.comes_back_as(ssd, "F")
    assert pk.present_key_drive() == pk.KeyDrive(moved, False)
    assert unlock_with("p0").get("note") == NOTE


def test_a_joint_key_change_cut_short_is_finished_when_its_drive_comes_back_elsewhere(
        home, machine, monkeypatch):
    ssd = machine.drive("E", FIXED, 11)
    opened = joint_gate_on(ssd)
    with monkeypatch.context() as patch:
        def ended(*_args, **_kwargs):
            raise KeyboardInterrupt("the app ended here")
        patch.setattr(pk, "promote_key_verifier", ended)
        with pytest.raises(KeyboardInterrupt):
            gate_admin.enroll_key(ssd, opened, password="p0")
    new = pk._read_key_secret(ssd / pk.KEY_FILENAME)
    access_gate.revoke_current_vault()

    machine.comes_back_as(ssd, "F")

    assert unlock_with("p0").get("note") == NOTE
    assert sorted(vault.factors()) == ["both", "recovery"] and vault.staged() == []
    assert "key_next" not in pk.load_config()
    assert holds_the_note({"password": b"p0", "key": new})


def test_recovery_finds_a_key_on_a_fixed_drive_when_the_gate_file_cannot_be_read(
        home, machine, capsys):
    ssd = machine.drive("E", FIXED, 11)
    kid = gate_admin.enroll_key(ssd, None)
    unlock().set("note", NOTE)
    access_gate.revoke_current_vault()
    home.gate_file.write_text("{ this is not a gate file", encoding="utf-8")
    assert pk.config_state() == "corrupt"

    assert access_gate.recover_cli() == 0

    assert pk.config_state() == "configured" and pk.load_config()["key"]["key_id"] == kid
    assert unlock().get("note") == NOTE
    capsys.readouterr()


# -- no key beside the data ----------------------------------------------------------------------

def test_no_key_is_made_on_the_volume_of_the_apps_own_data(home, machine):
    own = machine.drive("C", FIXED, SYSTEM)
    other = machine.drive("E", FIXED, 11)

    with pytest.raises(gate_admin.Refused, match="would never be found") as refused:
        gate_admin.enroll_key(own, None)

    assert "neither Windows nor the app's own data" in str(refused.value)
    assert str(other) in str(refused.value), "the refusal does not say where a key is looked for"
    assert list(own.iterdir()) == [] and not pk.is_configured() and not vault.exists()


def test_a_folder_below_the_top_of_a_drive_takes_no_key(home, machine):
    ssd = machine.drive("E", FIXED, 11)
    below = ssd / "keys"
    below.mkdir()

    with pytest.raises(gate_admin.Refused, match="would never be found"):
        gate_admin.enroll_key(below, None)

    assert list(below.iterdir()) == [] and not pk.is_configured()


def test_a_key_file_that_was_put_beside_the_data_by_hand_is_not_a_key(home, machine):
    # The owner copies the key file from the drive to the disk the app is on.
    ssd = machine.drive("E", FIXED, 11)
    own = machine.drive("C", FIXED, SYSTEM)
    gate_admin.enroll_key(ssd, None)
    (own / pk.KEY_FILENAME).write_bytes((ssd / pk.KEY_FILENAME).read_bytes())

    machine.unplug(ssd)

    assert not pk.key_present() and unlock() is None


# -- the command line ----------------------------------------------------------------------------

def test_the_command_lists_every_drive_and_says_which_report_as_built_in(
        home, machine, monkeypatch, capsys):
    stick = machine.drive("A", REMOVABLE, 10)
    ssd = machine.drive("E", FIXED, 11)
    typing(monkeypatch, "2")

    assert access_gate.create_key_cli() == 0

    out = capsys.readouterr().out
    assert f"    1) {stick}\n" in out and f"    2) {ssd}  (reports as built in)\n" in out
    assert pk.FIXED_NOTE in out
    assert (ssd / pk.KEY_FILENAME).exists() and list(stick.iterdir()) == []


def test_the_command_says_nothing_about_built_in_drives_when_none_is_listed(
        home, machine, monkeypatch, capsys):
    stick = machine.drive("A", REMOVABLE, 10)
    typing(monkeypatch, "1")

    assert access_gate.create_key_cli() == 0

    out = capsys.readouterr().out
    assert f"    1) {stick}\n" in out and "built in" not in out


def test_the_command_says_so_when_no_drive_can_hold_a_key(home, machine, capsys):
    machine.drive("C", FIXED, SYSTEM)

    assert access_gate.create_key_cli() == 1

    assert "No drive that can hold a key was found" in capsys.readouterr().err
    assert not pk.is_configured()


def test_a_folder_beside_the_data_is_refused_when_it_is_named_at_the_command_line(
        home, machine, capsys):
    own = machine.drive("C", FIXED, SYSTEM)

    assert access_gate.create_key_cli(str(own)) == 2

    assert "would never be found" in capsys.readouterr().err
    assert list(own.iterdir()) == [] and not pk.is_configured()


def test_the_status_says_where_the_key_is_and_what_its_drive_reports_as(home, machine, capsys):
    ssd = machine.drive("E", FIXED, 11)
    gate_admin.enroll_key(ssd, None)
    capsys.readouterr()

    assert access_gate.status_cli() == 0
    out = capsys.readouterr().out
    assert f"  key present now: True, on {ssd} (reports as built in)\n" in out
    assert pk.FIXED_NOTE in out

    machine.unplug(ssd)
    access_gate.status_cli()
    out = capsys.readouterr().out
    assert "  key present now: False\n" in out and "built in" not in out


def test_the_status_of_a_key_on_a_removable_drive_names_the_drive_and_no_more(
        home, machine, capsys):
    stick = machine.drive("A", REMOVABLE, 10)
    gate_admin.enroll_key(stick, None)
    capsys.readouterr()

    access_gate.status_cli()

    out = capsys.readouterr().out
    assert f"  key present now: True, on {stick}\n" in out and "built in" not in out


def test_recovery_takes_a_joint_vault_s_key_from_a_fixed_drive_under_another_letter(
        home, machine, monkeypatch, capsys):
    ssd = machine.drive("E", FIXED, 11)
    joint_gate_on(ssd)
    kid = pk.load_config()["key"]["key_id"]
    access_gate.revoke_current_vault()
    home.gate_file.write_text("{ this is not a gate file", encoding="utf-8")
    machine.comes_back_as(ssd, "F")
    typing(monkeypatch, "p0")

    assert access_gate.recover_cli() == 0

    assert pk.load_config()["key"]["key_id"] == kid and pk.get_policy() == "both"
    assert unlock_with("p0").get("note") == NOTE
    capsys.readouterr()
