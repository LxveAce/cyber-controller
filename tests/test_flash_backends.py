"""One record a flash backend (``src/core/flash_backends.py``), and the places that read it."""
from __future__ import annotations

import json

import conftest
import pytest
from conftest import PROFILES_DIR

from src.core import firmware_file, flash_backends, flash_badges
from src.core.flash_engine import FlashEngine

BACKENDS = flash_backends.BACKENDS


def test_every_handler_of_the_engine_has_a_record_and_every_record_a_handler():
    assert set(FlashEngine()._backends) == set(BACKENDS)


def test_the_workspace_offers_esptool_qflipper_and_the_realtek_tool():
    assert {name for name, backend in BACKENDS.items() if backend.offered} == {
        "esptool", "qflipper", "rtl8720"}


def test_the_list_takes_its_labels_and_its_tools_from_the_records():
    listing = flash_badges.rows(lambda backend: False)

    assert {row.backend: row.label for row in listing if not row.reason} == {
        "esptool": "esptool bundled"}
    assert {name: backend.tool for name, backend in BACKENDS.items() if backend.tool} == {
        "qflipper": "the qFlipper app", "adb": "Android platform-tools (adb)",
        "rtl8720": "the Realtek AmebaD ImageTool", "cc2538_bsl": "cc2538-bsl",
        "nrf_dfu": "adafruit-nrfutil", "hackrf_spiflash": "the hackrf tools", "dfu": "dfu-util"}
    assert {(row.backend, row.tool) for row in listing} <= {
        (name, backend.tool) for name, backend in BACKENDS.items()}


def test_each_tool_takes_the_kind_of_file_it_writes():
    takes = {name: backend.takes for name, backend in BACKENDS.items() if backend.takes}

    assert takes == {
        "uf2": {firmware_file.UF2},
        "cc2538_bsl": {firmware_file.INTEL_HEX},
        "nrf_dfu": {firmware_file.NRF_DFU_PACKAGE},
        "dfu": {firmware_file.DFUSE},
        "qflipper": {firmware_file.FLIPPER_PACKAGE},
        # A raw binary has no mark, so a file of every kind that has one is refused.
        "hackrf_spiflash": {firmware_file.UNKNOWN},
    }


def test_the_programs_a_backend_is_looked_up_by_reach_a_device():
    programs = {name: backend.programs for name, backend in BACKENDS.items() if backend.programs}

    assert programs == {
        "cc2538_bsl": ("cc2538-bsl", "cc2538-bsl.py"), "nrf_dfu": ("adafruit-nrfutil", "nrfutil"),
        "hackrf_spiflash": ("hackrf_spiflash",), "dfu": ("dfu-util",)}
    for names in programs.values():
        assert {conftest._program(name) for name in names} <= set(conftest._DEVICE_TOOLS)


def test_each_backend_has_the_label_a_row_and_a_sentence_give_it():
    assert {name: backend.label for name, backend in BACKENDS.items()} == {
        "esptool": "esptool bundled", "qflipper": "qFlipper", "adb": "adb",
        "sd": "SD card image", "sd-image": "SD card image", "rtl8720": "Realtek ImageTool",
        "cc2538_bsl": "cc2538-bsl", "hackrf_spiflash": "hackrf_spiflash", "dfu": "dfu-util",
        "uf2": "A UF2 bootloader", "nrf_dfu": "nrfutil"}


def test_each_backend_says_what_it_does_with_a_port():
    assert {name: backend.port for name, backend in BACKENDS.items()} == {
        "esptool": "handed", "cc2538_bsl": "handed", "nrf_dfu": "handed", "rtl8720": "handed",
        "qflipper": "freed",
        "dfu": "none", "hackrf_spiflash": "none", "uf2": "none", "adb": "none", "sd": "none",
        "sd-image": "none"}


def test_no_tool_that_takes_no_port_is_offered_until_the_card_follows_a_flash_by_its_id():
    # The workspace card follows a flash by the port it sent, and a flash with no port sends its
    # events under the name it is held under, so the card that started one would hear none of
    # them and would tell the person to hold BOOT while the copy may be done. The card has to
    # follow a flash by the id in the route's answer first; when it does, this test and the
    # one in firmware_card.test.cjs change with it.
    assert [name for name, backend in BACKENDS.items()
            if backend.port == "none" and backend.offered] == []


@pytest.mark.parametrize("backend, left_alone, another", [
    ("dfu", "dfu-util finds the board itself, so COM5 is left alone.",
     "Another flash with dfu-util is running. Wait for it to end and flash again."),
    ("hackrf_spiflash", "hackrf_spiflash finds the board itself, so COM5 is left alone.",
     "Another flash with hackrf_spiflash is running. Wait for it to end and flash again."),
    # No tool finds a UF2 board: the app looks among the drives for the one it shows.
    ("uf2", "The app looks for the board's UF2 drive itself, so COM5 is left alone.",
     "Another copy to a UF2 drive is running. Wait for it to end and flash again."),
])
def test_a_tool_that_takes_no_port_says_in_its_own_words_what_finds_the_board(
        backend, left_alone, another):
    assert flash_backends.left_alone(backend, "COM5") == left_alone
    assert flash_backends.another_flash(backend) == another


def _shipped(stem: str) -> dict:
    return json.loads((PROFILES_DIR / f"{stem}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("build, reached", [
    ("rak4631", ("uf2", "nrf52840")), ("meshtastic-rak4631-2.5.0", ("uf2", "nrf52840")),
    ("nrf52840", ("uf2", "nrf52840")), ("pico2w", ("uf2", "rp2350")),
    ("RAK4631", ("uf2", "nrf52840")), (" Meshtastic-Pico-2.5.0 ", ("uf2", "rp2040")),
    (" rak4631 ", ("uf2", "nrf52840")), (" RP2040 ", ("uf2", "rp2040")),
    ("RP2040", ("uf2", "rp2040")),
    ("tbeam", ("esptool", "")), ("", ("esptool", "")), ("rak", ("esptool", "")),
    ("meshtastic-tbeam-2.5.0", ("esptool", "")), ("esp32s3", ("esptool", "")),
    ("rak4631x", ("esptool", "")), ("xrak4631", ("esptool", "")), ("pico2", ("uf2", "rp2350")),
])
def test_a_build_of_meshtastic_reaches_the_uf2_copy_where_it_names_a_uf2_board_or_chip(
        build, reached):
    assert flash_backends.backend_of(_shipped("meshtastic"), build) == reached


def test_every_board_of_meshtastic_reaches_the_tool_of_its_family_by_the_name_of_its_build():
    params = _shipped("meshtastic")["resolver_params"]
    by_tool = {"uf2": params["chip_uf2_boards"]["boards_by_chip"],
               "esptool": params["chip_zip_boards"]["boards_by_chip"]}

    for backend, boards_by_chip in by_tool.items():
        for chip, boards in boards_by_chip.items():
            for board in boards:
                build = f"meshtastic-{board}-2.5.0"
                assert flash_backends.backend_of(_shipped("meshtastic"), build) == (
                    (backend, chip if backend == "uf2" else "")), build


@pytest.mark.parametrize("stem, backend", [("sniffle", "cc2538_bsl"), ("bruce", "esptool"),
                                           ("mayhem", "hackrf_spiflash")])
def test_a_profile_with_no_uf2_boards_reaches_its_own_backend_whatever_the_build(stem, backend):
    for build in ("", "rak4631", "nrf52840", "pico2w"):
        assert flash_backends.backend_of(_shipped(stem), build) == (backend, "")


def test_the_backend_of_a_profile_is_read_as_the_list_reads_it():
    assert flash_backends.backend_of({}) == ("esptool", "")
    assert flash_backends.backend_of({"backend": " DFU "}) == ("dfu", "")
    assert flash_backends.backend_of({"backend": None}, "rak4631") == ("esptool", "")


def _uf2_boards(boards_by_chip) -> dict:
    return {"backend": "esptool",
            "resolver_params": {"chip_uf2_boards": {"boards_by_chip": boards_by_chip}}}


@pytest.mark.parametrize("raw", [
    {"resolver_params": ["chip_uf2_boards"]}, {"resolver_params": {"chip_uf2_boards": []}},
    {"resolver_params": {"chip_uf2_boards": ["boards_by_chip"]}},
    _uf2_boards(["rak4631"]), _uf2_boards({"nrf52840": ["", 7, None]})],
    ids=["no object of parameters", "no uf2 boards", "a list of uf2 boards",
         "no object of chips", "no board names"])
def test_uf2_boards_the_profile_does_not_give_as_names_send_no_build_to_the_uf2_copy(raw):
    assert flash_backends.backend_of(raw, "meshtastic-rak4631-2.5.0") == ("esptool", "")


@pytest.mark.parametrize("boards_by_chip", [{"rp2040": ["pico"]}, ["pico"]],
                         ids=["no board named", "no object of chips"])
def test_a_profile_of_another_tool_with_uf2_boards_reaches_its_own_tool_where_none_is_named(
        boards_by_chip):
    raw = {**_uf2_boards(boards_by_chip), "backend": "dfu"}

    assert flash_backends.backend_of(raw, "other") == ("dfu", "")
    assert flash_backends.backend_of(raw) == ("dfu", "")


def test_a_named_board_among_boards_that_are_no_names_still_reaches_the_uf2_copy():
    raw = _uf2_boards({"nrf52840": ["", 7, "rak4631"]})

    assert flash_backends.backend_of(raw, "meshtastic-rak4631-2.5.0") == ("uf2", "nrf52840")


def test_a_backend_with_a_label_alone_has_no_tool_no_program_no_kind_and_is_not_offered():
    bare = flash_backends.Backend("a label")

    assert (bare.tool, bare.programs, bare.takes, bare.offered) == ("", (), frozenset(), False)
