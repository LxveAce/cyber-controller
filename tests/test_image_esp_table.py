import pytest

from src.core import firmware_file as ff
from src.core.firmware import images
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import BoardRead, Expect
from tests.esp_image_vectors import MIB, VectorPartition, binary_partition_table, esp_image_bytes
from tests.test_image_esp import stage as stage

BOOT = esp_image_bytes(
    kind="bootloader", chip_id=0, flash_size_code=2,
    extra_segments=((0x40080400, bytes(0x7400)),),
)
APP = esp_image_bytes(kind="app", chip_id=0, flash_size_code=2)


def merged(table_at=None, app_at=0x10000, *, boot_at=0x1000, boot=BOOT, app=APP):
    data = b"\xff" * boot_at + boot
    if table_at is not None:
        factory = VectorPartition("factory", 0, 0, app_at, MIB)
        data = data.ljust(table_at, b"\xff") + binary_partition_table(4 * MIB, entries=(factory,))
    return data.ljust(app_at, b"\xff") + app


def inspect(tmp_path, data):
    path = tmp_path / "merged.bin"
    path.write_bytes(data)
    return images._inspect(str(path), path.name, Expect(ff.WHOLE, "esp32"), frozenset())


@pytest.mark.parametrize("table_at,app_at", [(0x9000, 0x10000), (0x10000, 0x20000)])
def test_table_after_large_bootloader(tmp_path, table_at, app_at):
    result = inspect(tmp_path, merged(table_at, app_at))
    assert not isinstance(result, Refused)
    assert result.proved == {"structure"} and result.notes == ()


@pytest.mark.parametrize("table_at", [None, 0x11000])
def test_no_table_in_search_range(tmp_path, table_at):
    result = inspect(tmp_path, merged(table_at, 0x20000))
    assert not isinstance(result, Refused)
    assert not result.proved
    assert result.notes == ("No partition table was found from 0x8000 to 0x10000.",)


def test_cut_short_bootloader_is_still_truncated(tmp_path):
    result = inspect(tmp_path, merged(0x9000)[:0x8200])
    assert isinstance(result, Refused) and result.why == "truncated"
    assert "bootloader" in result.reason


def test_first_readable_table_wins_even_without_an_app(tmp_path):
    data = bytearray(merged(0xA000))
    storage = VectorPartition("storage", 1, 0x81, 0x20000, MIB)
    table = binary_partition_table(4 * MIB, entries=(storage,))
    data[0x9000:0x9000 + len(table)] = table
    result = inspect(tmp_path, data)
    assert not isinstance(result, Refused)
    assert not result.proved and result.notes == ("No populated app partition was identified.",)


def test_app_at_relocated_table_is_still_checked(tmp_path):
    data = bytearray(merged(0x9000))
    data[-1] ^= 1
    result = inspect(tmp_path, data)
    assert isinstance(result, Refused) and result.why == "hash"
    assert "app" in result.reason


def s2_app_with_bootloader(chip_id):
    data = bytearray(merged(0x9000))
    boot = esp_image_bytes(
        kind="bootloader", chip_id=chip_id, flash_size_code=2, first_load_addr=0x3FC80000,
        extra_segments=((0x40080400, bytes(0x7400)),),
    )
    data[0x1000:0x1000 + len(boot)] = boot
    data[-len(APP):] = esp_image_bytes(kind="app", chip_id=2, flash_size_code=2)
    return bytes(data)


@pytest.mark.parametrize("number,chip,board,reason", [
    (2, "esp32s2", "esp32", "merged.bin is for esp32s2. The board reports esp32."),
    (2, "esp32s2", "esp32s2",
     "The plan for merged.bin requires esp32. merged.bin reports esp32s2."),
    (0, "esp32", "esp32s3", "merged.bin is for esp32. The board reports esp32s3."),
    (9, "esp32s3", "esp32", "merged.bin is for esp32s3. The board reports esp32."),
], ids=["wrong-board", "wrong-plan", "matching-plan", "different-boot-offset"])
def test_relocated_table_checks_board_and_plan(stage, number, chip, board, reason):
    file = stage(s2_app_with_bootloader(number), "merged.bin")
    result = images.check(file, Expect(ff.WHOLE, "esp32"), takes=frozenset())
    assert isinstance(result, images.Checked)
    assert result.chip == chip
    assert result.proved == {"structure"} and result.notes == ()
    failure = images.against_board(result, BoardRead(board))
    assert isinstance(failure, Refused) and failure.why == "chip"
    assert failure.reason == reason


@pytest.mark.parametrize("plan,boot_at,number,chip", [
    ("esp32s3", 0x0, 5, "esp32c3"),
    ("esp32c5", 0x2000, 18, "esp32p4"),
])
def test_relocated_table_reads_chip_at_planned_offset(stage, plan, boot_at, number, chip):
    boot = esp_image_bytes(kind="bootloader", chip_id=number, flash_size_code=2)
    app = esp_image_bytes(kind="app", chip_id=number, flash_size_code=2)
    file = stage(merged(0x9000, boot_at=boot_at, boot=boot, app=app))
    result = images.check(file, Expect(ff.WHOLE, plan), takes=frozenset())
    assert isinstance(result, images.Checked)
    assert result.proved == {"structure"} and result.notes == ()
    assert result.chip == chip


def test_unknown_bootloader_chip_withholds_structure(tmp_path):
    result = inspect(tmp_path, s2_app_with_bootloader(0x7FFF))
    assert not isinstance(result, Refused)
    assert result.chip == "" and not result.proved
    assert result.notes == (
        "At 0x1000 the bootloader names chip number 32767, which this app does not know.",
    )


@pytest.mark.parametrize("table_at", range(0x9000, 0x10001, 0x1000), ids=hex)
def test_bootloader_chip_at_each_relocated_table(tmp_path, table_at):
    result = inspect(tmp_path, merged(table_at, 0x20000))
    assert not isinstance(result, Refused)
    assert result.chip == "esp32"
    assert result.proved == {"structure"} and result.notes == ()


def test_unreadable_bootloader_stops_table_search(tmp_path):
    data = bytearray(merged(0x9000))
    data[0x1001] = 17
    result = inspect(tmp_path, data)
    assert not isinstance(result, Refused)
    assert result.chip == "" and not result.proved
    assert result.notes == ("At 0x1000 the bootloader image segment count 17 is outside 1..16.",)
