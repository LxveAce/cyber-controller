"""One record a flash backend (``src/core/flash_backends.py``), and the places that read it."""
from __future__ import annotations

import conftest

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


def test_a_backend_with_a_label_alone_has_no_tool_no_program_no_kind_and_is_not_offered():
    bare = flash_backends.Backend("a label")

    assert (bare.tool, bare.programs, bare.takes, bare.offered) == ("", (), frozenset(), False)
