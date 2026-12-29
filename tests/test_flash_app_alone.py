"""App-only writes follow the board's partition table. Fixtures use esptool 5.3.0 output,
Arduino core 2.0.11 default_8MB and min_spiffs layouts, and v1.20.0 build sizes. No tools,
ports or downloads are used.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.core import flash_core
from src.core.cross_comm import EventBus, TargetPool
from src.core.flash_engine import FirmwareProfile, FlashEngine, FlashOutcome
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.protocols.marauder import MarauderProtocol
from tests.esp_image_vectors import (
    MIB,
    VectorPartition,
    binary_partition_table,
    esp_image_bytes,
    merged_image_bytes,
)
from tests.test_bytes_are_heard import _Reads

PORT = "PORT-OF-A-TEST"
#: How the builds of the release v1.20.0 are named, before the board.
RELEASE = "esp32_marauder_v1_20_0_20261028_"
#: The number of a chip in an image header (esptool 5.3.0, ``targets/*.py``, ``IMAGE_CHIP_ID``).
ESP32, C5, C6 = 0, 23, 13
#: The bytes of the build for the Marauder v8 in the release v1.20.0.
V8_BYTES = 2_108_656

#: ``tools/partitions/default_8MB.csv`` and ``min_spiffs.csv`` of the Arduino core 2.0.11.
DEFAULT_8MB = binary_partition_table(8 * MIB, entries=(
    VectorPartition("nvs", 1, 2, 0x9000, 0x5000),
    VectorPartition("otadata", 1, 0, 0xE000, 0x2000),
    VectorPartition("app0", 0, 0x10, 0x10000, 0x330000),
    VectorPartition("app1", 0, 0x11, 0x340000, 0x330000),
    VectorPartition("spiffs", 1, 0x82, 0x670000, 0x180000),
    VectorPartition("coredump", 1, 3, 0x7F0000, 0x10000)))
MIN_SPIFFS = binary_partition_table(4 * MIB, entries=(
    VectorPartition("nvs", 1, 2, 0x9000, 0x5000),
    VectorPartition("otadata", 1, 0, 0xE000, 0x2000),
    VectorPartition("app0", 0, 0x10, 0x10000, 0x1E0000),
    VectorPartition("app1", 0, 0x11, 0x1F0000, 0x1E0000),
    VectorPartition("spiffs", 1, 0x82, 0x3D0000, 0x20000),
    VectorPartition("coredump", 1, 3, 0x3F0000, 0x10000)))
#: A table with one app and no data that says which slot is started.
FACTORY_ONLY = binary_partition_table(4 * MIB, entries=(
    VectorPartition("nvs", 1, 2, 0x9000, 0x6000),
    VectorPartition("factory", 0, 0, 0x10000, 0x200000)))
#: What an erased board holds where its table would be.
BLANK = b"\xff" * 0xC00

#: What esptool prints of the read of a board's table (``cmds.py``, ``read_flash``).
TABLE_READ = f"Reading from 0x00008c00 [{'=' * 30}] 100.0% 3072/3072 bytes... "
NO_ANSWER = "A fatal error occurred: Failed to connect to ESP32-C5: No serial data received."
#: The name esptool gives each chip, after ``--chip`` (``targets/*.py``, ``CHIP_NAME``).
CHIP_NAME = {"esp32": "ESP32", "esp32s3": "ESP32-S3", "esp32c5": "ESP32-C5",
             "esp32c6": "ESP32-C6"}
NUMBER = {"esp32": ESP32, "esp32s3": 9, "esp32c5": C5, "esp32c6": C6}

FULL_FIRST = "Flash this firmware in full first."
INSTALLER_FIRST = "Set the board up with the firmware's own installer first."


def build(number: int = C5, size: int = 0x1000) -> bytes:
    """An app built for the chip with *number*, of *size* bytes."""
    image = esp_image_bytes(kind="app", chip_id=number, flash_size_code=3)
    return image + bytes(max(0, size - len(image)))


class Bench:
    """A board and an esptool that are stood in for, the release and its downloads, and what
    was asked of each.

    *builds* are the release's builds by the part of their name after the release's, with
    their bytes. *table* is what the board holds 0x8000 in, or None for a board whose table
    esptool cannot read. *release* is the tag of the release and the start of its builds'
    names.
    """

    def __init__(self, monkeypatch, tmp_path, board, builds, table, release=("v1.20.0", RELEASE)):
        self.engine, self.ran, self.said, self.written = FlashEngine(), [], [], {}
        self.fetched, self.downloaded, self.pinned, self.boot_files = 0, [], [], []
        tag, start = release
        self.builds = {f"{start}{part}.bin": data for part, data in builds.items()}

        def github_latest(api_url):
            self.fetched += 1
            return tag, [{"name": name, "browser_download_url": (
                f"https://github.com/justcallmekoko/ESP32Marauder/releases/download/{tag}/"
                f"{name}")} for name in self.builds]

        def download(variant, cache, on_line):
            self.downloaded.append(variant["name"])
            path = tmp_path / variant["name"]
            path.write_bytes(self.builds.get(variant["name"]) or build(ESP32, 0x1000))
            return str(path)

        def boot_file(url, cache, name, on_line):
            """A file of the boot chain, from the firmware's tree: a bootloader for a classic
            ESP32, a table for a 4MB flash, or the data that says which slot is started."""
            self.boot_files.append(url)
            path = tmp_path / name
            path.write_bytes(esp_image_bytes(kind="bootloader", chip_id=ESP32, flash_size_code=2)
                             if "bootloader" in name else MIN_SPIFFS if "partitions" in name
                             else b"\x01\x00\x00\x00" + b"\xff" * 0x1FFC)
            return str(path)

        def run_stream(argv, on_line, **_kwargs):
            words = list(argv[3:])
            self.ran.append(words)
            chip = words[words.index("--chip") + 1]
            if "read_flash" in words:
                if table is None:
                    on_line(NO_ANSWER)
                    return 2
                Path(words[-1]).write_bytes(table)
                on_line(TABLE_READ)
                on_line(f"Read 3072 bytes from 0x00008000 in 0.1 seconds (245.8 kbit/s) to "
                        f"'{words[-1]}'.")
                return 0
            rest = words[words.index("detect") + 1:]
            files = rest[next(at for at, word in enumerate(rest) if word.startswith("0x")):]
            pairs = list(zip(files[::2], files[1::2]))
            for _place, path in pairs:
                data = Path(path).read_bytes()
                if data[:1] == b"\xe9" and int.from_bytes(data[12:14], "little") != NUMBER[chip]:
                    on_line(f"A fatal error occurred: '{path}' is not an an {CHIP_NAME[chip]} "
                            "image. Use the force argument to flash anyway.")
                    return 2
            for place, path in pairs:
                self.written[place] = Path(path).read_bytes()
                size, at = len(self.written[place]), int(place, 16)
                on_line(f"Writing at {at:#010x} [{' ' * 30}]   0.0% 0/{size} bytes... ")
                on_line(f"Writing at {at + size:#010x} [{'=' * 30}] 100.0% {size}/{size} "
                        "bytes... ")
                on_line(f"Wrote {size} bytes ({size // 2} compressed) at {at:#010x} in 1.0 "
                        "seconds (800.0 kbit/s).")
                on_line("Verifying written data...")
                on_line("Hash of data verified.")
            return 0

        monkeypatch.setattr(flash_core, "read_board",
                            lambda port, on_line: flash_core.Board(*board))
        monkeypatch.setattr(flash_core, "_github_latest", github_latest)
        monkeypatch.setattr(flash_core, "download_variant_image", download)
        monkeypatch.setattr(flash_core, "download_to", boot_file)
        monkeypatch.setattr(flash_core, "verify_sha256",
                            lambda path, sha256, on_line: self.pinned.append(Path(path).name))
        monkeypatch.setattr(flash_core, "cache_dir", lambda: str(tmp_path))
        monkeypatch.setattr(flash_core, "_run_stream", run_stream)

    def progress(self, percent, message):
        self.said.append((percent, message))

    def flash(self, profile="marauder", **fields) -> FlashOutcome:
        engine_profile = FirmwareProfile.from_file(
            Path(__file__).resolve().parents[1] / "src" / "config" / "profiles" / f"{profile}.json")
        for name, value in fields.items():
            setattr(engine_profile, name, value)
        return self.engine.flash_outcome(PORT, engine_profile, self.progress)

    @property
    def lines(self) -> list:
        return [message for _percent, message in self.said]

    @property
    def writes(self) -> list:
        return [words for words in self.ran if "write_flash" in words]


@pytest.fixture
def bench(monkeypatch, tmp_path):
    def make(board=("esp32c5", 8), builds=None, table=DEFAULT_8MB):
        return Bench(monkeypatch, tmp_path, board, builds or {"v8": build(C5, V8_BYTES)}, table)

    return make


def write_of(chip: str, *files) -> list:
    """The words esptool is handed for one write of *files*, places and paths, to *chip*."""
    return ["--chip", chip, "--port", PORT, "--baud", "921600", "--before", "default_reset",
            "--after", "hard_reset", "write_flash", "-z", "--flash_size", "detect", *files]


def test_the_app_alone_goes_into_the_first_slot_of_the_boards_table_in_one_write(bench):
    """A board that was last updated over the air starts its second slot. The data that says
    which slot is started is emptied in the same write, so the board starts the new app."""
    b = bench(board=("esp32c5", 8), table=DEFAULT_8MB)

    outcome = b.flash(flash_mode="app", variant="v8")

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32c5", mode="app")
    table_read, write = b.ran
    assert table_read[:6] == ["--chip", "esp32c5", "--port", PORT, "read_flash", "0x8000"]
    assert table_read[6] == "0xc00"
    assert write == write_of("esp32c5", "0xe000", write[-3], "0x10000", write[-1])
    assert b.written == {"0xe000": b"\xff" * 0x2000, "0x10000": build(C5, V8_BYTES)}
    assert f"[file] {RELEASE}v8.bin is an app, and goes into the partition \"app0\" at 0x10000" in (
        b.lines)
    assert not Path(write[-3]).exists(), "the emptied data is not left lying"


def test_the_app_alone_into_a_table_with_one_app_is_the_app_alone(bench):
    b = bench(board=("esp32c5", 8), table=FACTORY_ONLY, builds={"v8": build(C5, 0x1000)})

    outcome = b.flash(flash_mode="app", variant="v8")

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32c5", mode="app")
    assert "read_flash" in b.ran[0], "the place is the table's"
    assert b.writes == [write_of("esp32c5", "0x10000", b.writes[0][-1])]


@pytest.mark.parametrize("table, why", [
    (MIN_SPIFFS, f"{RELEASE}v8.bin holds {V8_BYTES} bytes, and the partition \"app0\" of the board "
                 "holds 1966080."),
    (BLANK, f"An app alone would not start on the board on {PORT}: there is no partition table "
            "on it."),
    (None, f"The partition table of the board on {PORT} could not be read, and an app goes to "
           "the place that table gives."),
], ids=["the older table, too small for the build", "a blank board", "a table not read"])
def test_the_app_alone_that_cannot_go_onto_a_c5_offers_a_full_flash(bench, table, why):
    """Each ESP32-C5 board's own boot files are pinned, so a full flash is the way out."""
    b = bench(board=("esp32c5", 8), table=table)

    outcome = b.flash(flash_mode="app", variant="v8")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32c5", mode="app",
                                   try_mode="full", message=(
        f"Nothing was written. {why} {FULL_FIRST}"))
    assert b.writes == [] and b.said[-1] == (0, outcome.message)


def test_the_app_alone_that_cannot_go_onto_a_classic_esp32_offers_a_full_flash(bench):
    b = bench(board=("esp32", 4), table=BLANK, builds={"old_hardware": build(ESP32)})

    outcome = b.flash(flash_mode="app", variant="old_hardware")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", mode="app", try_mode="full",
                                   message=(
        f"Nothing was written. An app alone would not start on the board on {PORT}: there is no "
        f"partition table on it. {FULL_FIRST}"))
    assert b.writes == []


@pytest.mark.parametrize("content, found", [
    (b"\x00" * 4096, "no image of the ESP32 family at its start, and no partition table"),
    (DEFAULT_8MB, "a partition table by itself"),
], ids=["noise", "a partition table"])
def test_a_build_that_is_not_an_app_is_not_written_as_one(bench, content, found):
    b = bench(builds={"v8": content})

    outcome = b.flash(flash_mode="app", variant="v8")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32c5", mode="app", message=(
        f"Nothing was written. {RELEASE}v8.bin is not an app alone, and an app alone is what "
        f"goes into the board's app partition. It is {found}."))
    assert b.ran == [], "the board's table is not read for it"


def test_a_firmware_that_comes_as_one_whole_image_has_no_app_alone(bench):
    b = bench(board=("esp32s3", 8))

    outcome = b.flash(profile="m5gotchi", flash_mode="app")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", try_mode="full", message=(
        "Nothing was written. This firmware comes as one whole image, so there is no app alone "
        "to write. Flash it in full."))
    assert b.fetched == 0 and b.ran == [] and b.downloaded == []


def test_the_ble_collector_goes_by_the_boards_table(bench):
    """Its profile asks for the app alone, and its release has no boot chain."""
    b = bench(board=("esp32", 16), table=DEFAULT_8MB)

    outcome = b.flash(profile="ble_collector", variant="M5Core2")

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32", mode="app")
    write = b.writes[0]
    assert write[-4:-2] == ["0xe000", write[-3]] and write[-2] == "0x10000"
    assert Path(write[-1]).name == "M5Core2-BLECollector.bin"
    assert b.pinned == ["M5Core2-BLECollector.bin"], "its pinned SHA-256 is still checked"


@pytest.mark.parametrize("table, why", [
    (binary_partition_table(4 * MIB, entries=(
        VectorPartition("factory", 0, 0, 0x10000, 0x800),)),
     "M5Core2-BLECollector.bin holds 4096 bytes, and the partition \"factory\" of the board holds "
     "2048."),
    (BLANK, f"An app alone would not start on the board on {PORT}: there is no partition table "
            "on it."),
    (None, f"The partition table of the board on {PORT} could not be read, and an app goes to "
           "the place that table gives."),
], ids=["a partition too small", "a blank board", "a table not read"])
def test_the_ble_collector_that_cannot_go_onto_a_board_sends_the_person_to_its_installer(
        bench, table, why):
    b = bench(board=("esp32", 16), table=table)

    outcome = b.flash(profile="ble_collector", variant="M5Core2")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", mode="app", message=(
        f"Nothing was written. {why} {INSTALLER_FIRST}"))
    assert b.writes == []


#: The partition factory ends at 0x20800, in the sector 0x20000 to 0x21000, and storage begins
#: in it: a write into factory erases the start of storage.
CUT_INTO = binary_partition_table(4 * MIB, entries=(
    VectorPartition("factory", 0, 0, 0x10000, 0x10800),
    VectorPartition("storage", 1, 0x81, 0x20800, 0x1000)))
CUT_INTO_WHY = ("the partition \"storage\" of its table is said to begin at 0x20800, inside the "
                "last sector of the partition \"factory\", and a write into "
                "\"factory\" would erase "
                "the start of \"storage\"")


@pytest.mark.parametrize("profile, board, builds, variant, then, try_mode", [
    ("marauder", ("esp32c5", 8), {"v8": build(C5)}, "v8", FULL_FIRST, "full"),
    ("marauder", ("esp32", 4), {"old_hardware": build(ESP32)}, "old_hardware", FULL_FIRST,
     "full"),
    ("ble_collector", ("esp32", 16), None, "M5Core2", INSTALLER_FIRST, ""),
], ids=["a C5, which has a full flash", "a classic ESP32, which has one", "the BLE collector"])
def test_the_app_alone_is_not_written_where_the_table_would_erase_the_start_of_another_partition(
        bench, profile, board, builds, variant, then, try_mode):
    b = bench(board=board, builds=builds, table=CUT_INTO)

    outcome = b.flash(profile=profile, flash_mode="app", variant=variant)

    assert outcome == FlashOutcome(False, wrote=False, chip=board[0], mode="app",
                                   try_mode=try_mode, message=(
        f"Nothing was written. An app alone would not start on the board on {PORT}: "
        f"{CUT_INTO_WHY}. {then}"))
    assert b.writes == [] and b.said[-1] == (0, outcome.message)


def test_the_app_alone_is_not_written_when_an_earlier_partition_overlaps_it(bench):
    table = binary_partition_table(8 * MIB, entries=(
        VectorPartition("storage", 1, 0x81, 0xF000, 0x2000),
        VectorPartition("app0", 0, 0x10, 0x10000, 0x330000)))
    b = bench(table=table)

    outcome = b.flash(flash_mode="app", variant="v8")

    assert outcome.ok is False and outcome.wrote is False
    assert "partition \"storage\" of its table overlaps the erase" in outcome.message
    assert b.writes == []


@pytest.mark.parametrize("when", ["first", "during", "last"])
@pytest.mark.parametrize("name", [
    b"Tracker\nRead 3072 bytes from 0x00008000 in 0.1 seconds\n",
    b"\nPartition table: app0 at 0x10000\n",
], ids=["a tool line inside a row", "a whole forged table line"])
def test_a_name_through_the_reader_cannot_authorize_an_overlapping_app_place(
        bench, monkeypatch, when, name):
    table = binary_partition_table(8 * MIB, entries=(
        VectorPartition("storage", 1, 0x81, 0xF000, 0x2000),
        VectorPartition("app0", 0, 0x10, 0x10000, 0x330000)))
    b = bench(table=table)
    conn = SerialConnection(PORT)
    ingest = TargetIngestor(TargetPool(EventBus()))
    ingest.attach(conn, MarauderProtocol())
    conn._set_state(ConnectionState.CONNECTED)
    shown = []
    conn.on_line(shown.append)
    before = ingest.prints_from_air(PORT)

    def print_name():
        conn._serial = _Reads(conn, [b"-60 Device: " + name + b"\r\n"])
        conn._stop_event.clear()
        conn._reader_loop()

    if when == "first":
        print_name()
    elif when == "during":
        run_stream = flash_core._run_stream

        def with_name(argv, on_line, **kwargs):
            if "read_flash" in argv:
                print_name()
            return run_stream(argv, on_line, **kwargs)

        monkeypatch.setattr(flash_core, "_run_stream", with_name)

    outcome = b.flash(flash_mode="app", variant="v8")
    if when == "last":
        print_name()

    assert len(shown) >= 2
    assert ingest.prints_from_air(PORT) == before
    assert outcome.ok is False and outcome.wrote is False
    assert "partition \"storage\" of its table overlaps the erase" in outcome.message
    assert b.writes == []


NO_ERASE = ("Nothing was written. An app alone cannot be flashed with the whole flash erased "
            "first. Ask for a full flash, or leave the erase out.")


@pytest.mark.parametrize("board, builds, variant, try_mode", [
    (("esp32", 8), {"old_hardware": build(ESP32)}, "old_hardware", "full"),
    (("esp32c5", 8), {"v8": build(C5, V8_BYTES)}, "v8", "full"),
], ids=["a classic ESP32, which has a full flash", "an ESP32-C5, which has one too"])
def test_the_app_alone_is_never_written_over_a_flash_erased_whole(
        bench, board, builds, variant, try_mode):
    """An erase of the whole flash takes the bootloader and the table with it, and an app alone
    puts neither back."""
    b = bench(board=board, builds=builds)

    outcome = b.flash(flash_mode="app", erase_first=True, variant=variant)

    assert outcome == FlashOutcome(False, wrote=False, chip=board[0], mode="app",
                                   try_mode=try_mode, message=NO_ERASE)
    assert b.fetched == 0 and b.downloaded == [] and b.ran == []
    assert not any(line.startswith("[erase]") for line in b.lines), "no erase is said to come"


def test_a_profile_that_asks_for_the_app_alone_is_not_erased_whole_either(bench):
    b = bench(board=("esp32", 16))

    outcome = b.flash(profile="ble_collector", erase_first=True, variant="M5Core2")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", mode="app", message=NO_ERASE)
    assert b.ran == [] and b.downloaded == []


def test_a_whole_image_asked_for_alone_with_the_erase_is_refused_for_the_erase(bench):
    b = bench(board=("esp32s3", 8))

    outcome = b.flash(profile="m5gotchi", flash_mode="app", erase_first=True)

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", try_mode="full",
                                   message=NO_ERASE)
    assert b.fetched == 0 and b.ran == []


def test_a_build_for_another_chip_is_not_flashed_in_full(bench):
    """A known ESP32 filename cannot override a header identifying a different chip."""
    b = bench(board=("esp32", 4), builds={"old_hardware": build(C5, 0x1000)})

    outcome = b.flash(flash_mode="full", variant="old_hardware")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", mode="full", message=(
        f"Nothing was written. {RELEASE}old_hardware.bin was built for an ESP32-C5, and the board "
        f"on {PORT} is an ESP32. "
        "Choose a file built for this board and chip."))
    assert b.ran == [] and b.boot_files == [], "no boot chain is fetched for it"
    assert b.said[-1] == (0, outcome.message)


def test_a_build_for_another_chip_is_not_flashed_as_the_app_alone(bench):
    b = bench(board=("esp32c5", 8), builds={"v8": build(ESP32, 0x1000)})

    outcome = b.flash(flash_mode="app", variant="v8")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32c5", mode="app", message=(
        f"Nothing was written. {RELEASE}v8.bin was built for an ESP32, and the board on {PORT} "
        "is an ESP32-C5. "
        "Choose a file built for this board and chip."))
    assert b.ran == [], "the board's table is not read for it"


def test_a_whole_image_for_another_chip_is_not_flashed(bench):
    """esptool would write it: its bootloader lies 0x1000 in, where esptool looks at no
    header."""
    whole = merged_image_bytes(chip="esp32", flash_size_bytes=4 * MIB)[0]
    b = bench(board=("esp32s3", 8), builds={"cardputer": whole})

    outcome = b.flash(profile="m5gotchi")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32s3", message=(
        f"Nothing was written. {RELEASE}cardputer.bin was built for an ESP32, and the board on "
        f"{PORT} is an ESP32-S3. "
        "Choose a file built for this board and chip."))
    assert b.ran == []


def test_a_build_that_names_no_chip_is_flashed_in_full(bench):
    b = bench(board=("esp32", 4), builds={"old_hardware": b"\x00" * 4096})

    outcome = b.flash(flash_mode="full", variant="old_hardware")

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32", mode="full")
    assert sorted(b.written) == ["0x1000", "0x10000", "0x8000", "0xe000"]


def test_an_app_for_a_chip_with_a_number_nobody_knows_is_left_to_esptool(bench):
    """Such an app names no chip here. esptool holds the number against the chip, and its
    word is the last one."""
    b = bench(board=("esp32c5", 8), builds={"v8": build(77, 0x1000)})

    outcome = b.flash(flash_mode="app", variant="v8")

    assert len(b.writes) == 1, "esptool is handed it"
    assert outcome == FlashOutcome(False, wrote=False, chip="esp32c5", mode="app")
    assert b.written == {}
    assert any("is not an an ESP32-C5 image" in line for line in b.lines)


def test_a_full_flash_with_no_boot_chain_for_the_chip_ends_before_anything_is_fetched(bench):
    b = bench(board=("esp32", 16))

    outcome = b.flash(profile="ble_collector", flash_mode="full", variant="M5Core2")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", mode="full", try_mode="app",
                                   message=(
        "Nothing was written. The profile has no boot files for ESP32. "
        "App only requires a board already running this firmware. "
        "For a first installation, check the board maker's documentation."))
    assert b.fetched == 0 and b.downloaded == [] and b.boot_files == [] and b.ran == []
    assert b.said[-1] == (0, outcome.message)


def test_a_full_flash_on_a_classic_esp32_writes_the_boot_chain_and_the_build(bench):
    b = bench(board=("esp32", 4), builds={"old_hardware": build(ESP32, 0x1000)})

    outcome = b.flash(variant="old_hardware")

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32", mode="full")
    write = b.writes[0]
    assert write[-8::2] == ["0x1000", "0x8000", "0xe000", "0x10000"]
    assert b.written["0x10000"] == build(ESP32, 0x1000)
    assert [url.rsplit("/", 2)[-2:] for url in b.boot_files] == [
        ["MarauderV4", "esp32_marauder.ino.bootloader.bin"],
        ["MarauderV4", "esp32_marauder.ino.partitions.bin"],
        ["FlipperZeroMultiBoardS3", "boot_app0.bin"]]


def test_a_full_flash_to_a_classic_esp32_that_did_not_say_its_flash_size_fetches_nothing(bench):
    b = bench(board=("esp32", None), builds={"old_hardware": build(ESP32, 0x1000)})

    outcome = b.flash(flash_mode="full", variant="old_hardware")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", mode="full", try_mode="app",
                                   message=(
        "Nothing was written. The board did not say how much flash it has, so the app cannot tell "
        "whether the partition table of a full flash fits it, and a table that reaches past the "
        "end of the flash leaves a board that does not start. Reconnect the board and try again, "
        "or flash the app alone to a board already running this firmware."))
    assert b.fetched == 0 and b.downloaded == [] and b.boot_files == [] and b.ran == []


def test_a_table_from_the_tree_that_reaches_past_the_boards_flash_is_not_written(
        bench, monkeypatch, tmp_path):
    """The table the firmware's tree gives is held against the size the board said, before the
    write, as the table of a whole image is."""
    b = bench(board=("esp32", 4), builds={"old_hardware": build(ESP32, 0x1000)})
    tree = flash_core.download_to

    def table_for_8mb(url, cache, name, on_line):
        path = tree(url, cache, name, on_line)
        if "partitions" in name:
            Path(path).write_bytes(DEFAULT_8MB)
        return path

    monkeypatch.setattr(flash_core, "download_to", table_for_8mb)

    outcome = b.flash(flash_mode="full", variant="old_hardware")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", mode="full", message=(
        "Nothing was written. This build needs 8MB of flash and the board has 4MB, so it would "
        "not boot. Choose a build made for a 4MB board."))
    assert len(b.boot_files) == 3 and b.writes == [] and b.written == {}


@pytest.mark.parametrize("profile, chip, has", [
    ("marauder", "esp32", True), ("marauder", "esp32s2", True), ("marauder", "esp32s3", True),
    ("marauder", "esp32c5", True), ("marauder", "esp32c6", True),
    ("marauder", "esp32h2", False),
    ("m5gotchi", "esp32s3", True), ("m5gotchi", "esp32c5", True),
    ("rnode", "esp32c5", True), ("esp32_wardriver", "esp32c5", True),
    ("ble_collector", "esp32", False),
], ids=lambda value: str(value))
def test_a_profile_says_whether_it_has_a_boot_chain_for_a_chip_without_fetching(
        monkeypatch, profile, chip, has):
    """A whole image carries its own, and so does a build of RNode. Marauder's come from its
    tree, one folder a chip, and for a C5 or a C6 each board's are pinned. Pinned files are the
    firmware's own."""
    monkeypatch.setattr(flash_core, "download_to", lambda *_args: pytest.fail("fetched"))

    assert flash_core.get_profile(profile).has_boot_chain(chip) is has


def test_the_boot_chain_of_a_chip_with_none_is_still_refused_where_it_is_fetched():
    with pytest.raises(RuntimeError, match="No auto support-file mapping for esp32h2"):
        flash_core.get_profile("marauder").support_files("esp32h2", "unused", lambda line: None)


def test_a_c5_build_that_names_no_board_gets_no_boot_files_of_its_chip():
    """Each C5 board pins its own, so a build without a board takes none of them."""
    with pytest.raises(flash_core.downloads.Refused) as refused:
        flash_core.get_profile("marauder").support_files("esp32c5", "unused", lambda line: None)

    assert str(refused.value) == (
        "Nothing was written. The boot files for ESP32-C5 are pinned for each board, and this "
        "build names none of the boards. Choose the build for this board, or flash the app alone "
        "to a board already running this firmware.")


def test_the_app_alone_goes_where_the_table_puts_it_and_the_data_for_the_slot(bench):
    """Not every table has its first slot at 0x10000 and the data for it at 0xe000."""
    table = binary_partition_table(8 * MIB, entries=(
        VectorPartition("nvs", 1, 2, 0x9000, 0x6000),
        VectorPartition("otadata", 1, 0, 0xF000, 0x2000),
        VectorPartition("ota_0", 0, 0x10, 0x20000, 0x2A0000),
        VectorPartition("ota_1", 0, 0x11, 0x2C0000, 0x2A0000)))
    b = bench(board=("esp32c5", 8), table=table)

    outcome = b.flash(flash_mode="app", variant="v8")

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32c5", mode="app")
    assert b.written == {"0xf000": b"\xff" * 0x2000, "0x20000": build(C5, V8_BYTES)}
    assert (f"[file] {RELEASE}v8.bin is an app, and goes into the "
            "partition \"ota_0\" at 0x20000") in (
        b.lines)


def test_the_app_alone_is_written_at_the_baud_rate_of_the_profile(bench):
    b = bench(board=("esp32c5", 8), table=DEFAULT_8MB)

    outcome = b.flash(flash_mode="app", variant="v8", baud=115200)

    assert outcome.ok and len(b.writes) == 1
    assert b.writes[0][b.writes[0].index("--baud") + 1] == "115200"


def test_a_whole_image_for_the_board_is_not_written_as_the_app_alone(bench):
    """It names the board's own chip, so the header does not refuse it, and it is no app."""
    whole = merged_image_bytes(chip="esp32", flash_size_bytes=4 * MIB)[0]
    b = bench(board=("esp32", 4), builds={"old_hardware": whole})

    outcome = b.flash(flash_mode="app", variant="old_hardware")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", mode="app", message=(
        f"Nothing was written. {RELEASE}old_hardware.bin is not an app alone, and an app alone "
        "is what goes into the board's app partition. It is a whole image."))
    assert b.ran == [] and b.writes == []


def test_a_mode_that_is_neither_the_app_alone_nor_full_is_a_flash_in_full(bench):
    b = bench(board=("esp32", 4), builds={"old_hardware": build(ESP32, 0x1000)})

    outcome = b.flash(flash_mode="both", variant="old_hardware")

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32", mode="full")
    assert sorted(b.written) == ["0x1000", "0x10000", "0x8000", "0xe000"]


def test_a_boot_chain_that_cannot_be_fetched_ends_the_full_flash_and_says_why(
        bench, monkeypatch):
    """A chip the firmware has files for, and a download that fails: the app alone is not
    written in their place."""
    b = bench(board=("esp32", 4), builds={"old_hardware": build(ESP32, 0x1000)})

    def no_network(url, cache, name, on_line):
        raise OSError("the network is down")

    monkeypatch.setattr(flash_core, "download_to", no_network)

    outcome = b.flash(variant="old_hardware")

    assert outcome == FlashOutcome(False, wrote=False, chip="esp32", mode="full", message=(
        "Nothing was written. The app could not fetch the boot files (the network is down). "
        "Check the connection and retry the full flash."))
    assert b.ran == [] and b.written == {}
    assert b.said[-1] == (0, outcome.message)


@pytest.mark.parametrize("cfg, chip, has", [
    ({}, "esp32c5", False),
    ({"support_files": {"source": "repo_tree"}}, "esp32c5", True),
    ({"support_files": {"source": "repo_tree", "support_dir_by_chip": {"esp32": "A"}}},
     "esp32", True),
    ({"support_files": {"source": "repo_tree", "support_dir_by_chip": {"esp32": "A"}}},
     "esp32c5", False),
    ({"support_files": {"source": "pinned"}}, "esp32c5", True),
    ({"support_files": {"source": "somewhere else"}}, "esp32c5", False),
    ({"resolver_params": {"asset_match": {"expand": "per_board_zip"}}}, "esp32c5", True),
    ({"resolver_params": {"asset_match": {"expand": "a zip"}}}, "esp32c5", False),
    ({"resolver_params": {"asset_match": {"include_suffixes": [".bin"]}}}, "esp32c5", False),
    ({"image_model": flash_core.IMAGE_MERGED}, "esp32c5", True),
], ids=["no files", "tree of no chips", "tree with the chip", "tree without the chip", "pinned",
        "another source", "zip of a board", "another zip", "a match with no zip", "whole image"])
def test_a_profile_made_of_a_config_says_whether_it_has_a_boot_chain(cfg, chip, has):
    """Each way the config can name where the boot chain comes from, or name none."""
    assert flash_core.GenericProfile({"id": "test-fw", **cfg}).has_boot_chain(chip) is has


@pytest.mark.parametrize("option", ["--erase-all", "-e"])
@pytest.mark.parametrize("board, builds, variant, try_mode", [
    (("esp32", 8), {"old_hardware": build(ESP32)}, "old_hardware", "full"),
    (("esp32c5", 8), {"v8": build(C5, V8_BYTES)}, "v8", "full"),
], ids=["a classic ESP32, which has a full flash", "an ESP32-C5, which has one too"])
def test_an_erase_among_the_options_of_a_profile_is_an_erase_for_the_app_alone(
        bench, board, builds, variant, try_mode, option):
    """esptool takes ``--erase-all`` from the options the same as from erase_first."""
    b = bench(board=board, builds=builds)

    outcome = b.flash(flash_mode="app", extra_args=[option], variant=variant)

    assert outcome == FlashOutcome(False, wrote=False, chip=board[0], mode="app",
                                   try_mode=try_mode, message=NO_ERASE)
    assert b.fetched == 0 and b.downloaded == [] and b.ran == []


def test_an_erase_among_the_options_of_a_profile_is_kept_for_a_full_flash(bench):
    b = bench(board=("esp32", 4), builds={"old_hardware": build(ESP32)})

    outcome = b.flash(flash_mode="full", extra_args=["--erase-all"], variant="old_hardware")

    assert outcome.ok and outcome.mode == "full"
    assert b.writes[0].count("--erase-all") == 1


C5_BUILDS = ("esp32c5devkitc1", "xiao_esp32c5", "t_dongle_c5", "pancake", "ws_c5_35", "poom", "v8",
             "mini_v3", "dual_mini_c5")


def test_the_app_alone_with_no_build_named_on_a_c5_asks_which_of_the_nine(bench):
    """Nine builds are for an ESP32-C5 and the app cannot know which board this is. Nothing is
    downloaded, no table is read and nothing is written."""
    b = bench(board=("esp32c5", 8), builds={part: build(C5) for part in C5_BUILDS})

    outcome = b.flash(flash_mode="app", variant="")

    assert outcome.ok is False and outcome.wrote is False and outcome.chip == "esp32c5"
    assert outcome.message == (
        "Nothing was written yet. This firmware has 9 builds for an ESP32-C5. Choose the one "
        "for your board and press Flash again.")
    assert {choice["name"] for choice in outcome.choose_from} == {
        f"{RELEASE}{part}.bin" for part in C5_BUILDS}
    assert all(choice["label"] for choice in outcome.choose_from)
    assert b.downloaded == [] and b.ran == []
    assert b.said[-1] == (0, outcome.message)


@pytest.mark.parametrize("extra_args, options", [
    ([], ["--erase-all"]),
    (["-e"], ["-e"]),
    (["--erase-all"], ["--erase-all"]),
], ids=["only erase_first", "an -e among the options", "an --erase-all among the options"])
def test_a_full_flash_that_erases_has_one_erase_in_its_write(bench, extra_args, options):
    b = bench(board=("esp32", 4), builds={"old_hardware": build(ESP32)})

    outcome = b.flash(flash_mode="full", erase_first=True, extra_args=extra_args,
                      variant="old_hardware")

    assert outcome.ok and outcome.mode == "full"
    assert [word for word in b.writes[0] if word in ("--erase-all", "-e")] == options
    said = "[erase] the whole flash is erased before the write, in the same esptool call" in b.lines
    assert said is (extra_args == [])


def test_an_option_of_a_profile_that_is_no_erase_is_written_with_the_app_alone(bench):
    b = bench(board=("esp32c5", 8))

    outcome = b.flash(flash_mode="app", extra_args=["--no-compress"], variant="v8")

    assert outcome == FlashOutcome(True, wrote=True, verified=True, chip="esp32c5", mode="app")
    assert "--no-compress" in b.writes[0]
