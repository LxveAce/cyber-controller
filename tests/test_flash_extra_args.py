"""Profile options must survive both engine dispatch and profile overrides. Release lookups,
downloads and esptool are simulated.
"""

from __future__ import annotations

import pytest

flash_engine = pytest.importorskip("src.core.flash_engine")
from src.core import flash_core, tool_process  # noqa: E402
from src.core.flash_engine import FirmwareProfile, FlashEngine  # noqa: E402
from tests.esp_image_vectors import MIB, binary_partition_table, esp_image_bytes  # noqa: E402


def _capture_argv(prof, chip="esp32", **kw) -> list[str]:
    captured: dict = {}
    real = flash_core._run_stream

    def fake(argv, on_line):
        captured["argv"] = list(argv)
        return 0

    flash_core._run_stream = fake  # type: ignore[assignment]
    try:
        prof.flash_assets("PORTX", chip, "APP.bin", lambda s: None, mark=tool_process._write_mark("a write of the test", lambda: True), **kw)
    finally:
        flash_core._run_stream = real  # type: ignore[assignment]
    return captured["argv"]


def test_base_flash_assets_splices_extra_args_after_write_flash():
    prof = flash_core.get_profile("marauder")  # uses the base FirmwareProfile.flash_assets
    argv = _capture_argv(prof, mode="app", extra_args=["--flash_mode", "dio"])

    assert "--flash_mode" in argv, "extra_args token was dropped from the esptool argv"
    i = argv.index("--flash_mode")
    assert argv[i + 1] == "dio"
    assert argv.index("write_flash") < i, "extra_args must be part of the write_flash command"


def test_generic_profile_forwards_extra_args():
    gp = flash_core.GenericProfile({"id": "test-fw", "backend": "esptool"})
    argv = _capture_argv(gp, mode="app", extra_args=["--no-stub"])
    assert "--no-stub" in argv


def test_esp32div_override_forwards_extra_args():
    """The Esp32DivProfile override sets flash_freq itself but must still pass extra_args through."""
    div = flash_core.Esp32DivProfile()
    argv = _capture_argv(div, chip="esp32s3", mode="app", extra_args=["--flash_mode", "qio"])
    assert "--flash_mode" in argv and "qio" in argv
    assert "--flash_freq" in argv, "the override's own flash_freq must still be applied"


def test_the_full_erase_is_an_option_of_the_write_itself():
    """What the engine hands over for a profile's erase_first. esptool takes --erase-all before
    the first address of write_flash, in 4.7 and in 5, and no erase of its own is started."""
    prof = flash_core.get_profile("marauder")
    argv = _capture_argv(prof, mode="app", extra_args=["--erase-all"])

    at = argv.index("--erase-all")
    assert argv.index("write_flash") < at < argv.index("APP.bin") - 1
    assert argv.count("--erase-all") == 1 and "erase_flash" not in argv


def test_no_extra_args_leaves_argv_unchanged():
    prof = flash_core.get_profile("marauder")
    argv = _capture_argv(prof, mode="app")
    assert "--flash_mode" not in argv
    assert "--no-stub" not in argv


@pytest.mark.usefixtures("an_esp32_on_the_port")
def test_flash_engine_threads_profile_extra_args_to_flash_assets(monkeypatch, tmp_path):
    captured: dict = {}

    class FakeCore:
        image_model = flash_core.IMAGE_MULTI

        def has_boot_chain(self, chip):
            return True

        def latest_release(self):
            return ("v1", [{"name": "app.bin", "url": "https://github.com/x/app.bin", "chip": "esp32"}])

        def variants_for_chip(self, assets, chip):
            return list(assets)

        def default_variant(self, assets, chip):
            return assets[0]

        def app_offset(self, chip):
            return "0x10000"

        def flash_assets(self, port, chip, app_path, on_line, mode="app", baud=921600,
                         support=None, app_offset=None, flash_freq=None, extra_args=None, *,
                         mark):
            captured["extra_args"] = extra_args
            return 0

    binp = tmp_path / "app.bin"
    binp.write_bytes(esp_image_bytes(kind="app", chip_id=0, flash_size_code=2))
    monkeypatch.setattr(flash_core, "get_profile", lambda cid: FakeCore())
    monkeypatch.setattr(flash_core, "cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(flash_core, "download_to", lambda url, cache, name, on_line: str(binp))
    # The app alone goes where the board's own table says.
    monkeypatch.setattr(flash_core, "read_partition_table",
                        lambda port, chip, on_line, folder: binary_partition_table(4 * MIB))

    prof = FirmwareProfile(backend="esptool", chip="esp32", core_id="marauder",
                           flash_mode="app", extra_args=["--flash_mode", "dio"])
    ok = FlashEngine().flash("COM7", prof)

    assert ok is True
    assert captured.get("extra_args") == ["--flash_mode", "dio"], \
        "engine must thread profile.extra_args to flash_assets"
