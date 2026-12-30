"""The drive door takes a pass for one write and answers with how far that write got. Every drive
here is the fake one of the ending record."""
from __future__ import annotations

import ctypes
import hashlib
import os
from types import SimpleNamespace

import pytest

from src.core import admission
from src.core.admission import Check, Door, NotAdmitted, Staged
from src.core.backends import sd_backend as sd
from src.core.firmware.backend import Commit
from src.core.firmware.outcome import Performed
from src.core.tool_process import StaleMark, _write_mark
from tests.golden.flash.endings import doors_jobs
from tests.golden.flash.endings.doors_jobs import CHANGED, IMAGE, LOGGED, FakeDrive

LINUX, MACOS, WINDOWS = "Linux", "Darwin", "Windows"
SYSTEMS = (LINUX, MACOS, WINDOWS)
JOBS = {LINUX: "pi-image-linux", MACOS: "pi-image-macos", WINDOWS: "pi-image-windows"}

WHOLE_UNMOUNTED = "The drive's volumes were unmounted and the drive was not opened."
PARTWAY = ("The write to the drive failed before its end. The drive may hold part of the image. "
           "Write it again.")


def on(systems, *endings):
    return [pytest.param(system, ending, id=f"{system}-{ending}")
            for ending in endings for system in systems]


class Rig:
    """A fake drive, the pass for a write to it, and what was asked of the computer."""

    def __init__(self, monkeypatch, tmp_path, system, fails=""):
        self.drive = drive = FakeDrive(monkeypatch, tmp_path, system, fails)
        if system == MACOS:
            drive.padding = bytes(-len(drive.data) % 512)
        drive.image.write_bytes(drive.data)
        self.listed = 0
        #: Each command, and on Windows each volume or drive that was opened.
        self.asked = []
        self.lines = []
        self.mark = _write_mark("write to the drive", lambda: self.running)
        self.running = True
        self._watch(monkeypatch, sd, "detect_sd_cards", self._count)
        self._watch(monkeypatch, sd.subprocess, "run", self.asked.append)
        if system == WINDOWS:
            self._watch(monkeypatch, ctypes.windll.kernel32, "CreateFileW", self.asked.append)

    @staticmethod
    def _watch(monkeypatch, where, name, note):
        real = getattr(where, name)

        def watched(first, *more, **how):
            note(first)
            return real(first, *more, **how)

        monkeypatch.setattr(where, name, watched)

    def _count(self, _on_line):
        self.listed += 1

    def a_pass(self, **changed):
        image = Staged(str(self.drive.image), hashlib.sha256(self.drive.data).hexdigest())
        made = dict(door=Door.DRIVE, target=self.drive.target.identity, live=lambda: True,
                    mark=self.mark, files={"drive image": image})
        return admission._admit(**{**made, **changed})

    def write(self, given=None, on_progress=None) -> Performed:
        return sd.write_drive(given or self.a_pass(), self.drive.target, self.lines.append,
                              on_progress)

    def words(self, message) -> str:
        drive = self.drive
        return (message.replace(str(drive.image), "IMAGE").replace(drive.raw, "DRIVE")
                .replace(drive.device, "DRIVE").replace("/dev/partition-of-a-test", "PARTITION"))

    def words_of_today(self, ending) -> str:
        """What the old door says of the same end, by the ending record."""
        for job in (JOBS[self.drive.system], "pi-image-linux", "pi-image"):
            if ending in LOGGED[job]:
                return str(LOGGED[job][ending]).replace("RAW-DRIVE", "DRIVE")
        raise KeyError(ending)

    def once_open(self, monkeypatch, act):
        """Have *act* done when the drive is open and nothing was written to it yet."""
        if self.drive.system == WINDOWS:
            read = ctypes.windll.kernel32.ReadFile
            monkeypatch.setattr(ctypes.windll.kernel32, "ReadFile",
                                lambda *how: act() or read(*how))
        else:
            size = sd._device_size
            monkeypatch.setattr(sd, "_device_size", lambda *how: act() or size(*how))

    def list_again_as(self, monkeypatch, **changed):
        """Have every listing but the first show the drive *changed*, or none for ``gone``."""
        real = sd.detect_sd_cards

        def detect(on_line):
            cards = real(on_line)
            if self.listed == 1:
                return cards
            return [] if "gone" in changed else [{**card, **changed} for card in cards]

        monkeypatch.setattr(sd, "detect_sd_cards", detect)

    def mark_is_spent(self) -> bool:
        self.running = True
        try:
            self.mark._spend()
        except StaleMark:
            return True
        return False

    def assert_untouched(self):
        assert self.drive.holds == "nothing"
        if self.drive.file.exists():
            assert self.drive.file.read_bytes() == self.drive.original
        assert not self.mark_is_spent()


@pytest.fixture
def rig(monkeypatch, tmp_path):
    made = []

    def make(system, fails="") -> Rig:
        made.append(Rig(monkeypatch, tmp_path, system, fails))
        return made[-1]

    yield make
    for one in made:
        left_open = one.drive.fd, one.drive.stream and not one.drive.stream.closed
        volumes = dict(one.drive.volumes)
        one.drive.close()
        assert left_open in ((None, None), (None, False)) and not volumes


class SaysItIsAPass:
    def __init__(self, given):
        self.given = given

    def __eq__(self, other):
        return True

    def __hash__(self):
        return hash(self.given)


def used_before(rig):
    given = rig.a_pass()
    admission.enter(given, Door.DRIVE, rig.drive.target.identity)
    return given


NO_PASS = {
    "a mark": (Check.MAKER, lambda rig: rig.mark),
    "True": (Check.MAKER, lambda rig: True),
    "a path": (Check.MAKER, lambda rig: str(rig.drive.image)),
    "says it equals one": (Check.MAKER, lambda rig: SaysItIsAPass(rig.a_pass())),
    "for a tool": (Check.DOOR, lambda rig: rig.a_pass(door=Door.TOOL, argv=("tool",))),
    "for another drive": (Check.TARGET, lambda rig: rig.a_pass(target="another reader")),
    "used before": (Check.USED, used_before),
    "hold has ended": (Check.HOLD, lambda rig: rig.a_pass(live=lambda: False)),
}


@pytest.mark.parametrize("system", SYSTEMS)
@pytest.mark.parametrize("what", NO_PASS)
def test_without_a_pass_for_this_write_the_drives_are_not_even_listed(rig, system, what):
    one = rig(system)
    check, make = NO_PASS[what]
    with pytest.raises(NotAdmitted) as refused:
        one.write(make(one))
    assert refused.value.check is check
    assert (one.listed, one.asked) == (0, [])
    one.assert_untouched()


def test_a_drive_that_was_not_picked_from_the_list_spends_no_pass(rig):
    one = rig(LINUX)
    given = one.a_pass()
    with pytest.raises(TypeError, match="write_drive takes the DriveTarget"):
        sd.write_drive(given, one.drive.device, one.lines.append)
    assert one.listed == 0
    assert admission.enter(given, Door.DRIVE, one.drive.target.identity)


@pytest.mark.parametrize("roles", [(), ("drive image", "another image")])
def test_a_pass_with_no_image_or_with_two_is_a_fault_of_its_maker(rig, roles):
    one = rig(LINUX)
    with pytest.raises(ValueError, match="one image"):
        one.write(one.a_pass(files={role: Staged(str(one.drive.image), "") for role in roles}))
    assert (one.listed, one.asked) == (0, [])
    one.assert_untouched()


@pytest.mark.parametrize("system", SYSTEMS)
def test_a_good_write_is_on_the_drive_when_the_door_says_so(rig, system):
    one = rig(system)
    progress = []
    assert one.write(on_progress=progress.append) == Performed(True, Commit.BEGUN, opened=True)
    assert one.drive.file.read_bytes() == IMAGE + one.drive.original[len(IMAGE):]
    assert one.drive.flushed
    assert one.mark_is_spent()
    assert len(progress) == 2 and progress[-1] == 1.0


@pytest.mark.parametrize("fails", ["", "not-opened"])
@pytest.mark.parametrize("system", SYSTEMS)
def test_a_card_with_no_partition_table_and_no_volume_can_be_written(
        rig, monkeypatch, system, fails):
    monkeypatch.setattr(doors_jobs, "VOLUMES", ())
    one = rig(system, fails)
    one.drive.original = b"\xcc" * 1024
    card, = sd.detect_sd_cards(one.lines.append)
    card.update(disk_id="", volume_paths=[])
    one.drive.target = sd.DriveTarget.from_card(card)
    if system != WINDOWS:
        one.drive.mounted.clear()
    ended = one.write()
    if fails:
        assert not ended.ok and ended.message.endswith(WHOLE_UNMOUNTED)
    else:
        assert ended == Performed(True, Commit.BEGUN, opened=True)


@pytest.mark.parametrize("system, ending", [
    *on((LINUX, MACOS), "no-permission"),
    *on(SYSTEMS, "system-drive", "drive-changed", "not-removable", "drive-not-listed",
        "too-large"),
])
def test_a_drive_that_fails_a_check_is_left_as_it_was(rig, system, ending):
    one = rig(system, ending)
    ended = one.write()
    assert (ended.ok, ended.began, ended.opened) == (False, Commit.NOT_BEGUN, False)
    assert one.words(ended.message) == one.words_of_today(ending)
    assert one.asked == []
    one.assert_untouched()


def test_an_image_that_is_gone_is_named(rig):
    one = rig(LINUX)
    one.drive.image.unlink()
    ended = one.write()
    assert (ended.ok, ended.began, ended.opened) == (False, Commit.NOT_BEGUN, False)
    assert one.words(ended.message) == "image not found: IMAGE"
    assert one.listed == 0


@pytest.mark.parametrize("system, ending", [
    *on((LINUX, MACOS), "unmount-refused"), *on((LINUX,), "still-mounted"),
    *on((WINDOWS,), "volume-not-opened", "volume-not-locked"),
])
def test_a_volume_that_stays_mounted_is_what_the_refusal_names(rig, system, ending):
    one = rig(system, ending)
    ended = one.write()
    assert (ended.ok, ended.began, ended.opened) == (False, Commit.NOT_BEGUN, False)
    assert one.words(ended.message) == (
        "A volume on the drive could not be locked and unmounted. The drive was not opened."
        if system == WINDOWS else one.words_of_today(ending))
    one.assert_untouched()


@pytest.mark.parametrize("system, ending", [
    *on(SYSTEMS, "not-opened"), *on((LINUX, MACOS), "drive-held")])
def test_a_drive_that_does_not_open_is_said_to_be_unmounted(rig, system, ending):
    one = rig(system, ending)
    ended = one.write()
    assert (ended.ok, ended.began, ended.opened) == (False, Commit.NOT_BEGUN, False)
    why = ("The drive could not be opened for writing. Raw access to a drive needs the app to "
           "run as Administrator." if system == WINDOWS else f"{one.words_of_today(ending)}.")
    assert one.words(ended.message) == f"{why} {WHOLE_UNMOUNTED}"
    one.assert_untouched()


@pytest.mark.parametrize("system, ending", [
    *on((LINUX, MACOS), "another-size", "not-a-disk"), *on(SYSTEMS, "another-id"),
    *on((WINDOWS,), "id-not-read", "not-rewound"),
])
def test_a_drive_refused_once_it_was_open_is_said_to_have_been_opened(rig, system, ending):
    one = rig(system, ending)
    ended = one.write()
    assert (ended.ok, ended.began, ended.opened) == (False, Commit.NOT_BEGUN, True)
    assert one.words(ended.message) == one.words_of_today(ending)
    one.assert_untouched()


@pytest.mark.parametrize("changed", [
    {"identity": "another reader"}, {"size": 4 << 20}, {"disk_id": "87654321"}, {"bus": "SD"},
    {"system": True}, {"boot": True}, {"fixed": True},
    {"medium_id": "another card", "labels_known": True},
    {"gone": True},
], ids=lambda changed: next(iter(changed)))
@pytest.mark.parametrize("system", SYSTEMS)
def test_a_drive_that_is_another_one_once_it_is_open_is_not_written(
        rig, monkeypatch, system, changed):
    one = rig(system)
    one.list_again_as(monkeypatch, **changed)
    ended = one.write()
    assert (ended.ok, ended.began, ended.opened) == (False, Commit.NOT_BEGUN, True)
    assert ended.message.endswith("nothing was written")
    one.assert_untouched()


@pytest.mark.parametrize("system", SYSTEMS)
def test_what_the_unmount_takes_from_the_listing_does_not_stop_a_write(rig, monkeypatch, system):
    one = rig(system)
    card, = sd.detect_sd_cards(one.lines.append)
    card.update(labels=["DATA"], labels_known=True, medium_id="a card")
    one.drive.target = sd.DriveTarget.from_card(card)
    one.listed = 0
    one.list_again_as(monkeypatch, labels=[], labels_known=False, medium_id="")
    assert one.write() == Performed(True, Commit.BEGUN, opened=True)


@pytest.mark.parametrize("system", SYSTEMS)
def test_a_drive_whose_size_is_not_known_is_left_as_it_was(rig, system):
    one = rig(system)
    card, = sd.detect_sd_cards(one.lines.append)
    card["size"] = 0
    one.drive.target = sd.DriveTarget.from_card(card)
    ended = one.write()
    assert (ended.ok, ended.began, ended.opened) == (False, Commit.NOT_BEGUN, False)
    assert ended.message == ("The size of the drive is not known, so the app cannot tell whether "
                             "the image fits. Nothing was written.")
    assert one.asked == []
    one.assert_untouched()


@pytest.mark.parametrize("system", SYSTEMS)
def test_an_image_that_goes_away_once_the_drive_is_open_began_no_write(rig, monkeypatch, system):
    one = rig(system)
    one.once_open(monkeypatch, lambda: one.drive.image.unlink(missing_ok=True))
    ended = one.write()
    assert (ended.ok, ended.began, ended.opened) == (False, Commit.NOT_BEGUN, True)
    assert "No such file" in ended.message
    one.assert_untouched()


@pytest.mark.parametrize("system", SYSTEMS)
def test_an_image_emptied_once_the_drive_is_open_began_no_write(rig, monkeypatch, system):
    one = rig(system)
    one.once_open(monkeypatch, lambda: one.drive.image.write_bytes(b""))
    assert one.write() == Performed(False, Commit.NOT_BEGUN, opened=True,
                                    message="Nothing was written. The image holds no bytes.")
    one.assert_untouched()


@pytest.mark.parametrize("system", [LINUX, MACOS])
def test_a_drive_whose_open_descriptor_gives_no_stream_was_opened_and_is_closed(
        rig, monkeypatch, system):
    one = rig(system)

    def no_stream(*_how, **_more):
        raise OSError(5, "No stream")

    monkeypatch.setattr(sd.os, "fdopen", no_stream)
    ended = one.write()
    fd, one.drive.fd = one.drive.fd, None
    with pytest.raises(OSError):
        os.fstat(fd)
    assert ended == Performed(False, Commit.NOT_BEGUN, opened=True,
                              message="[Errno 5] No stream")
    one.assert_untouched()


@pytest.mark.parametrize("system", SYSTEMS)
def test_a_write_whose_work_ended_on_the_way_stops_before_the_first_byte(rig, system):
    one = rig(system)

    def ends_the_work(line):
        if line.startswith("[sd] target confirmed"):
            one.running = False

    ended = sd.write_drive(one.a_pass(), one.drive.target, ends_the_work)
    assert (ended.ok, ended.began, ended.opened) == (False, Commit.NOT_BEGUN, True)
    assert ended.message == ("The write to the drive has ended, so the app started no tool "
                             "for it.")
    one.assert_untouched()


@pytest.mark.parametrize("system, ending", [
    *on(SYSTEMS, "first-write-fails", "short-write", "later-write-short"),
    *on((WINDOWS,), "later-write-fails"),
])
def test_a_write_that_fails_partway_has_begun(rig, system, ending):
    one = rig(system, ending)
    ended = one.write()
    assert (ended.ok, ended.began, ended.opened) == (False, Commit.BEGUN, True)
    assert one.words(ended.message) == (
        PARTWAY if system == WINDOWS else one.words_of_today(ending))
    assert one.mark_is_spent()


@pytest.mark.parametrize("system", SYSTEMS)
def test_a_write_the_system_did_not_flush_has_not_ended_well(rig, system):
    one = rig(system, "flush-fails")
    ended = one.write()
    assert (ended.ok, ended.began, ended.opened) == (False, Commit.BEGUN, True)
    assert ended.message == (
        "The system did not confirm that the last of the image is on the drive."
        if system == WINDOWS else one.words_of_today("flush-fails"))


def test_the_old_door_still_answers_0_for_a_windows_flush_that_failed(rig):
    one = rig(WINDOWS, "flush-fails")
    assert sd.write_image(str(one.drive.image), one.drive.target, one.lines.append,
                          confirmed=True) == 0


@pytest.mark.parametrize("system", SYSTEMS)
def test_an_image_changed_after_its_check_is_a_failed_write(rig, system):
    one = rig(system, "file-changed")
    ended = one.write()
    assert (ended.ok, ended.began, ended.opened) == (False, Commit.BEGUN, True)
    assert ended.message == ("The image changed after it was checked. The drive holds bytes that "
                             "were not checked. Write it again.")
    assert one.drive.file.read_bytes() == CHANGED + one.drive.original[len(CHANGED):]


@pytest.mark.parametrize("system", SYSTEMS)
def test_an_image_of_no_bytes_goes_to_no_drive(rig, system):
    one = rig(system, "empty-image")
    assert one.write() == Performed(False, Commit.NOT_BEGUN,
                                    message="Nothing was written. The image holds no bytes.")
    assert (one.listed, one.asked) == (0, [])
    one.assert_untouched()


@pytest.mark.parametrize("system", [MACOS, WINDOWS])
def test_the_last_block_of_an_odd_image_is_filled_with_zeros(rig, system):
    one = rig(system, "partial-sector")
    image = one.drive.data
    assert len(image) % 512
    assert one.write() == Performed(True, Commit.BEGUN, opened=True)
    whole = image + bytes(-len(image) % 512)
    assert one.drive.file.read_bytes() == whole + one.drive.original[len(whole):]


def test_a_system_with_no_writer_is_named(rig, monkeypatch):
    one = rig(LINUX)
    monkeypatch.setattr(sd, "platform", SimpleNamespace(system=lambda: "Plan9"))
    assert one.write() == Performed(False, Commit.NOT_BEGUN,
                                    message="unsupported platform for SD write: Plan9")
    one.assert_untouched()


@pytest.mark.parametrize("system", SYSTEMS)
def test_a_fault_of_the_app_is_raised_and_reads_as_no_end_of_the_write(rig, system):
    one = rig(system)

    def broken(_done):
        raise LookupError("a fault")

    with pytest.raises(LookupError, match="a fault"):
        one.write(on_progress=broken)
