"""FlashEngine dfu-util + UF2 (mass-storage) backends — Phase-3 scaffolds.

HW-validation pending: these tests cover the argv/flow (dfu) and detection/copy logic (uf2)
with NO hardware and NO network — flash_core (release fetch + download) and the removable-volume
scan are stubbed, and a tmp_path directory stands in for a mounted UF2 bootloader drive.

Invariant under test (shared with the qFlipper regression): a backend NEVER reports success when
its tool is missing, the release can't be fetched, or nothing was actually resolved/flashed.
"""

from __future__ import annotations

from tests.tool_file_vectors import INTEL_HEX, dfuse_file, nrf_package, uf2_file


class _FakeCore:
    """Minimal flash_core profile stub: one downloadable asset, chip-agnostic selection."""

    def latest_release(self):
        return ("v1", [{"name": "fw.uf2", "url": "http://x/fw.uf2", "chip": "rp2040"}])

    def variants_for_chip(self, assets, chip):
        return list(assets)

    def default_variant(self, assets, chip):
        return assets[0] if assets else None


def _wire_download(monkeypatch, flash_core, returned_path):
    """Stub the release and the download so that the build's file is *returned_path*."""
    monkeypatch.setattr(flash_core, "PROFILES", {"pico": object()})
    monkeypatch.setattr(flash_core, "get_profile", lambda cid: _FakeCore())
    monkeypatch.setattr(flash_core, "cache_dir", lambda: "/tmp")
    monkeypatch.setattr(
        flash_core, "download_variant_image", lambda build, cache, on_line: returned_path)


def _file(tmp_path, name, data) -> str:
    """A file of the kind its tool takes, built from that kind's layout."""
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


# ── dfu-util backend ─────────────────────────────────────────────────


def test_dfu_builds_argv_without_id_and_succeeds(monkeypatch, tmp_path):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    rec = {}
    monkeypatch.setattr(flash_engine.shutil, "which", lambda name: "/usr/bin/dfu-util")
    app = _file(tmp_path, "app.dfu", dfuse_file())
    _wire_download(monkeypatch, flash_core, app)

    def fake_run(argv, on_line, *, result=False):
        rec["argv"] = list(argv)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)

    prof = FirmwareProfile(backend="dfu", core_id="pico", local_path="")
    assert FlashEngine()._flash_dfu("AUTO", prof, None).ok is True
    # No dfu_id set -> no -d flag; alt defaults to 0; -R resets after download.
    assert rec["argv"] == ["/usr/bin/dfu-util", "-a", "0", "-D", app, "-R"]


def test_dfu_builds_argv_with_id_and_alt(monkeypatch, tmp_path):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    rec = {}
    monkeypatch.setattr(flash_engine.shutil, "which", lambda name: "/usr/bin/dfu-util")
    app = _file(tmp_path, "app.dfu", dfuse_file())
    _wire_download(monkeypatch, flash_core, app)

    def fake_run(argv, on_line, *, result=False):
        rec["argv"] = list(argv)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)

    prof = FirmwareProfile(backend="dfu", core_id="pico", local_path="",
                           raw={"dfu_alt": 1, "dfu_id": "2e8a:0003"})
    assert FlashEngine()._flash_dfu("AUTO", prof, None).ok is True
    # dfu_id -> -d VID:PID inserted between the alt setting and the -D download.
    assert rec["argv"] == ["/usr/bin/dfu-util", "-a", "1", "-d", "2e8a:0003", "-D", app, "-R"]


def test_dfu_returns_false_on_nonzero_rc(monkeypatch, tmp_path):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    monkeypatch.setattr(flash_engine.shutil, "which", lambda name: "/usr/bin/dfu-util")
    _wire_download(monkeypatch, flash_core, _file(tmp_path, "app.dfu", dfuse_file()))
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line, *, result=False: 1)

    prof = FirmwareProfile(backend="dfu", core_id="pico", local_path="")
    assert FlashEngine()._flash_dfu("AUTO", prof, None).ok is False


def test_dfu_returns_false_when_dfu_util_missing(monkeypatch):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    called = {"run": False}
    monkeypatch.setattr(flash_engine.shutil, "which", lambda name: None)

    def boom_run(argv, on_line, *, result=False):
        called["run"] = True
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", boom_run)

    prof = FirmwareProfile(backend="dfu", core_id="pico", local_path="")
    # No dfu-util on PATH -> nothing written, and we NEVER shell out (no false success).
    outcome = FlashEngine()._flash_dfu("AUTO", prof, None)
    assert outcome.ok is False and outcome.wrote is False
    assert called["run"] is False


def test_dfu_returns_false_when_release_fetch_fails(monkeypatch):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    class _BoomCore:
        def latest_release(self):
            raise RuntimeError("offline")

    monkeypatch.setattr(flash_engine.shutil, "which", lambda name: "/usr/bin/dfu-util")
    monkeypatch.setattr(flash_core, "PROFILES", {"pico": object()})
    monkeypatch.setattr(flash_core, "get_profile", lambda cid: _BoomCore())

    prof = FirmwareProfile(backend="dfu", core_id="pico", local_path="")
    outcome = FlashEngine()._flash_dfu("AUTO", prof, None)
    assert outcome.ok is False and outcome.wrote is False  # no false success


# ── UF2 (mass-storage) backend ───────────────────────────────────────


def test_uf2_copies_to_detected_volume(tmp_path, monkeypatch):
    from src.core import flash_core
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    cache = tmp_path / "cache"
    cache.mkdir()
    drive = tmp_path / "drive"
    drive.mkdir()
    (drive / "INFO_UF2.TXT").write_text("UF2 Bootloader v1.0\nModel: Raspberry Pi RP2\n")
    src_uf2 = cache / "fw.uf2"
    src_uf2.write_bytes(uf2_file())

    _wire_download(monkeypatch, flash_core, str(src_uf2))
    # Stub the removable-volume scan to our fake drive; the REAL INFO_UF2.TXT detection then runs.
    monkeypatch.setattr(FlashEngine, "_uf2_candidate_volumes", lambda self: [str(drive)])

    prof = FirmwareProfile(backend="uf2", core_id="pico", local_path="")
    outcome = FlashEngine()._flash_uf2("AUTO", prof, None)
    assert outcome.ok is True and outcome.wrote is True and outcome.verified is False
    copied = drive / "fw.uf2"
    assert copied.is_file()
    assert copied.read_bytes() == uf2_file()


def test_uf2_uses_explicit_uf2_target_from_raw(tmp_path, monkeypatch):
    from src.core import flash_core
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    cache = tmp_path / "cache"
    cache.mkdir()
    drive = tmp_path / "explicit"
    drive.mkdir()
    # A board shows INFO_UF2.TXT on its drive, also on one the profile names.
    (drive / "INFO_UF2.TXT").write_text("UF2 Bootloader v1.0\n")
    src_uf2 = cache / "fw.uf2"
    src_uf2.write_bytes(uf2_file())

    _wire_download(monkeypatch, flash_core, str(src_uf2))

    def boom_scan(self):
        raise AssertionError("auto-detect must not run when uf2_target is set")

    monkeypatch.setattr(FlashEngine, "_uf2_candidate_volumes", boom_scan)

    prof = FirmwareProfile(backend="uf2", core_id="pico", local_path="",
                           raw={"uf2_target": str(drive)})
    assert FlashEngine()._flash_uf2("AUTO", prof, None).ok is True
    assert (drive / "fw.uf2").is_file()


def test_uf2_returns_false_when_no_volume_found(tmp_path, monkeypatch):
    from src.core import flash_core
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    empty = tmp_path / "not-a-uf2-drive"
    empty.mkdir()  # exists but has no INFO_UF2.TXT
    src_uf2 = tmp_path / "fw.uf2"
    src_uf2.write_bytes(uf2_file())

    _wire_download(monkeypatch, flash_core, str(src_uf2))
    monkeypatch.setattr(FlashEngine, "_uf2_candidate_volumes", lambda self: [str(empty)])

    prof = FirmwareProfile(backend="uf2", core_id="pico", local_path="")
    outcome = FlashEngine()._flash_uf2("AUTO", prof, None)
    assert outcome.ok is False and outcome.wrote is False


def test_uf2_returns_false_when_nothing_to_flash(monkeypatch):
    from src.core import flash_core
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    # core_id not resolvable and no local file -> _tool_and_file refuses before any scan.
    monkeypatch.setattr(flash_core, "PROFILES", {})

    def boom_scan(self):
        raise AssertionError("volume scan must not run when there is nothing to flash")

    monkeypatch.setattr(FlashEngine, "_uf2_candidate_volumes", boom_scan)

    prof = FirmwareProfile(backend="uf2", core_id="pico", local_path="")
    outcome = FlashEngine()._flash_uf2("AUTO", prof, None)
    assert outcome.ok is False and outcome.wrote is False


def test_uf2_returns_false_when_release_fetch_fails(monkeypatch):
    from src.core import flash_core
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    class _BoomCore:
        def latest_release(self):
            raise RuntimeError("offline")

    monkeypatch.setattr(flash_core, "PROFILES", {"pico": object()})
    monkeypatch.setattr(flash_core, "get_profile", lambda cid: _BoomCore())

    prof = FirmwareProfile(backend="uf2", core_id="pico", local_path="")
    outcome = FlashEngine()._flash_uf2("AUTO", prof, None)
    assert outcome.ok is False and outcome.wrote is False  # no false success


# ── nrf_dfu (Nordic nRF52 DFU .zip) backend ──────────────────────────


def test_nrf_dfu_adafruit_argv_and_succeeds(monkeypatch, tmp_path):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    rec = {}
    # Auto-detect: adafruit-nrfutil present, legacy nrfutil absent.
    monkeypatch.setattr(flash_engine.shutil, "which",
                        lambda name: "/usr/bin/adafruit-nrfutil" if name == "adafruit-nrfutil" else None)
    app = str(nrf_package(tmp_path / "app.zip"))
    _wire_download(monkeypatch, flash_core, app)

    def fake_run(argv, on_line, *, result=False):
        rec["argv"] = list(argv)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)

    prof = FirmwareProfile(backend="nrf_dfu", core_id="pico", local_path="")
    assert FlashEngine()._flash_nrf_dfu("COM7", prof, None).ok is True
    # adafruit-nrfutil serial-DFU shape; baud defaults to 115200; no -fc unless set.
    assert rec["argv"] == ["/usr/bin/adafruit-nrfutil", "dfu", "serial",
                           "-pkg", app, "-p", "COM7", "-b", "115200"]


def test_nrf_dfu_flow_control_and_baud_from_raw(monkeypatch, tmp_path):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    rec = {}
    monkeypatch.setattr(flash_engine.shutil, "which", lambda name: "/usr/bin/" + name)
    app = str(nrf_package(tmp_path / "app.zip"))
    _wire_download(monkeypatch, flash_core, app)

    def fake_run(argv, on_line, *, result=False):
        rec["argv"] = list(argv)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)

    prof = FirmwareProfile(backend="nrf_dfu", core_id="pico", local_path="",
                           raw={"nrf_dfu_tool": "adafruit-nrfutil", "nrf_dfu_baud": 57600,
                                "nrf_dfu_flow_control": 1})
    assert FlashEngine()._flash_nrf_dfu("COM3", prof, None).ok is True
    assert rec["argv"] == ["/usr/bin/adafruit-nrfutil", "dfu", "serial",
                           "-pkg", app, "-p", "COM3", "-b", "57600", "-fc", "1"]


def test_nrf_dfu_legacy_nrfutil_uses_usb_serial(monkeypatch, tmp_path):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    rec = {}
    monkeypatch.setattr(flash_engine.shutil, "which", lambda name: "/usr/bin/" + name)
    app = str(nrf_package(tmp_path / "app.zip"))
    _wire_download(monkeypatch, flash_core, app)

    def fake_run(argv, on_line, *, result=False):
        rec["argv"] = list(argv)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)

    prof = FirmwareProfile(backend="nrf_dfu", core_id="pico", local_path="",
                           raw={"nrf_dfu_tool": "nrfutil"})
    assert FlashEngine()._flash_nrf_dfu("COM7", prof, None).ok is True
    # legacy Nordic nrfutil 6.x uses "dfu usb-serial" (no -b/-fc in this shape).
    assert rec["argv"] == ["/usr/bin/nrfutil", "dfu", "usb-serial", "-pkg", app, "-p", "COM7"]


def test_nrf_dfu_returns_false_when_tool_missing(monkeypatch):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    called = {"run": False}
    monkeypatch.setattr(flash_engine.shutil, "which", lambda name: None)
    monkeypatch.setattr(flash_core, "_run_stream",
                        lambda argv, on_line, *, result=False: called.__setitem__("run", True) or 0)

    prof = FirmwareProfile(backend="nrf_dfu", core_id="pico", local_path="")
    # No Nordic tool on PATH -> nothing written, and we NEVER shell out (no false success).
    outcome = FlashEngine()._flash_nrf_dfu("COM7", prof, None)
    assert outcome.ok is False and outcome.wrote is False
    assert called["run"] is False


def test_nrf_dfu_returns_false_on_nonzero_rc(monkeypatch, tmp_path):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    monkeypatch.setattr(flash_engine.shutil, "which", lambda name: "/usr/bin/" + name)
    _wire_download(monkeypatch, flash_core, str(nrf_package(tmp_path / "app.zip")))
    monkeypatch.setattr(flash_core, "_run_stream", lambda argv, on_line, *, result=False: 1)

    prof = FirmwareProfile(backend="nrf_dfu", core_id="pico", local_path="")
    assert FlashEngine()._flash_nrf_dfu("COM7", prof, None).ok is False


def test_nrf_dfu_returns_false_when_release_fetch_fails(monkeypatch):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    class _BoomCore:
        def latest_release(self):
            raise RuntimeError("offline")

    monkeypatch.setattr(flash_engine.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(flash_core, "PROFILES", {"pico": object()})
    monkeypatch.setattr(flash_core, "get_profile", lambda cid: _BoomCore())

    prof = FirmwareProfile(backend="nrf_dfu", core_id="pico", local_path="")
    outcome = FlashEngine()._flash_nrf_dfu("COM7", prof, None)
    assert outcome.ok is False and outcome.wrote is False  # no false success


def test_nrf_dfu_raw_hex_generates_pkg_first_classic(monkeypatch, tmp_path):
    """nRF Sniffer for 802.15.4 ships a raw .hex — nrf_dfu must build a DFU .zip first."""
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    calls = []
    # classic Nordic nrfutil only (no adafruit-nrfutil on PATH).
    monkeypatch.setattr(flash_engine.shutil, "which",
                        lambda name: "/usr/bin/nrfutil" if name == "nrfutil" else None)
    hex_path = _file(tmp_path, "sniffer.hex", INTEL_HEX)
    _wire_download(monkeypatch, flash_core, hex_path)

    def fake_run(argv, on_line, *, result=False):
        calls.append(list(argv))
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)

    prof = FirmwareProfile(
        backend="nrf_dfu", core_id="pico", local_path="",
        raw={"nrf_dfu_pkg_generate": {"hw_version": 52, "sd_req": "0x00"}},
    )
    assert FlashEngine()._flash_nrf_dfu("COM7", prof, None).ok is True
    assert len(calls) == 2  # pkg-generate, then the actual DFU flash
    gen, flash = calls
    # 1) classic pc-nrfutil pkg-generate wraps the raw hex into a signed DFU zip.
    assert gen[:8] == ["/usr/bin/nrfutil", "pkg", "generate", "--hw-version", "52",
                       "--sd-req", "0x00", "--application"]
    assert gen[8] == hex_path
    out_zip = gen[9]
    # a UNIQUE per-invocation dir (not a shared cc_nrf_dfu_pkg.zip) — avoids the parallel-flash race
    assert out_zip.endswith(("/pkg.zip", "\\pkg.zip"))
    assert "cc_nrf_dfu_" in out_zip
    # 2) the flash consumes the GENERATED zip (never the raw hex).
    assert flash == ["/usr/bin/nrfutil", "dfu", "usb-serial", "-pkg", out_zip, "-p", "COM7"]


def test_nrf_dfu_raw_hex_adafruit_uses_genpkg(monkeypatch, tmp_path):
    """The adafruit-nrfutil fork spells pkg-generate as `dfu genpkg --dev-type`."""
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    calls = []

    def _which(name):
        return "/usr/bin/adafruit-nrfutil" if name == "adafruit-nrfutil" else None

    monkeypatch.setattr(flash_engine.shutil, "which", _which)
    hex_path = _file(tmp_path, "sniffer.hex", INTEL_HEX)
    _wire_download(monkeypatch, flash_core, hex_path)

    def fake_run(argv, on_line, *, result=False):
        calls.append(list(argv))
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)

    prof = FirmwareProfile(
        backend="nrf_dfu", core_id="pico", local_path="",
        raw={"nrf_dfu_pkg_generate": {"hw_version": 52, "sd_req": "0x00"}},
    )
    assert FlashEngine()._flash_nrf_dfu("COM7", prof, None).ok is True
    gen = calls[0]
    assert gen[:5] == ["/usr/bin/adafruit-nrfutil", "dfu", "genpkg", "--dev-type", "0x0052"]
    assert gen[5:7] == ["--application", hex_path]
    # unique per-invocation dir (not a shared cc_nrf_dfu_pkg.zip) — avoids the parallel-flash race
    assert gen[7].endswith(("/pkg.zip", "\\pkg.zip"))
    assert "cc_nrf_dfu_" in gen[7]


def test_nrf_dfu_raw_hex_pkg_generate_failure_aborts(monkeypatch, tmp_path):
    """If pkg-generate fails, we abort — never flash and never a false success."""
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    calls = []
    monkeypatch.setattr(flash_engine.shutil, "which",
                        lambda name: "/usr/bin/nrfutil" if name == "nrfutil" else None)
    _wire_download(monkeypatch, flash_core, _file(tmp_path, "sniffer.hex", INTEL_HEX))

    def fake_run(argv, on_line, *, result=False):
        calls.append(list(argv))
        return 1  # generate step fails

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)

    prof = FirmwareProfile(
        backend="nrf_dfu", core_id="pico", local_path="",
        raw={"nrf_dfu_pkg_generate": {"hw_version": 52, "sd_req": "0x00"}},
    )
    assert FlashEngine()._flash_nrf_dfu("COM7", prof, None).ok is False
    assert len(calls) == 1  # bailed after the failed generate; never shelled the flash


# ── registry wiring ──────────────────────────────────────────────────


def test_backends_registered():
    from src.core.flash_engine import FlashEngine

    eng = FlashEngine()
    assert eng._backends["dfu"] == eng._flash_dfu
    assert eng._backends["uf2"] == eng._flash_uf2
    assert eng._backends["nrf_dfu"] == eng._flash_nrf_dfu
    assert eng._backends["cc2538_bsl"] == eng._flash_cc2538_bsl
    assert eng._backends["hackrf_spiflash"] == eng._flash_hackrf_spiflash


# ── cc2538-bsl backend (TI CC13xx/CC26xx ROM bootloader) ─────────────


def test_cc2538_bsl_builds_argv_and_succeeds(monkeypatch, tmp_path):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    rec = {}
    monkeypatch.setattr(flash_engine.shutil, "which",
                        lambda name: "/usr/bin/cc2538-bsl" if name == "cc2538-bsl" else None)
    app = _file(tmp_path, "sniffle.hex", INTEL_HEX)
    _wire_download(monkeypatch, flash_core, app)

    def fake_run(argv, on_line, *, result=False):
        rec["argv"] = list(argv)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)

    prof = FirmwareProfile(backend="cc2538_bsl", core_id="pico", local_path="")
    assert FlashEngine()._flash_cc2538_bsl("COM9", prof, None).ok is True
    # default Sonoff USB auto-trigger; erase+write+verify; port + resolved .hex.
    assert rec["argv"] == [
        "/usr/bin/cc2538-bsl", "-p", "COM9", "--bootloader-sonoff-usb", "-ewv", app]


def test_cc2538_bsl_missing_tool_returns_false(monkeypatch):
    from src.core import flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    monkeypatch.setattr(flash_engine.shutil, "which", lambda name: None)
    prof = FirmwareProfile(backend="cc2538_bsl", core_id="sniffle", local_path="")
    # tool absent -> honest failure, never a faked success.
    outcome = FlashEngine()._flash_cc2538_bsl("COM9", prof, None)
    assert outcome.ok is False and outcome.wrote is False


# ── hackrf_spiflash backend (HackRF SPI flash — PortaPack Mayhem) ─────


def test_hackrf_spiflash_builds_argv_and_succeeds(monkeypatch, tmp_path):
    from src.core import flash_core, flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    rec = {}

    def _which(name):
        return "/usr/bin/hackrf_spiflash" if name == "hackrf_spiflash" else None

    monkeypatch.setattr(flash_engine.shutil, "which", _which)
    app = _file(tmp_path, "firmware_hackrf.bin", b"\x5a" * 1024)
    _wire_download(monkeypatch, flash_core, app)

    def fake_run(argv, on_line, *, result=False):
        rec["argv"] = list(argv)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", fake_run)

    prof = FirmwareProfile(backend="hackrf_spiflash", core_id="pico", local_path="")
    # HackRF is libusb-addressed, so the serial port is unused; -R resets into the new firmware.
    assert FlashEngine()._flash_hackrf_spiflash("AUTO", prof, None).ok is True
    assert rec["argv"] == ["/usr/bin/hackrf_spiflash", "-R", "-w", app]


def test_hackrf_spiflash_missing_tool_returns_false(monkeypatch):
    from src.core import flash_engine
    from src.core.flash_engine import FirmwareProfile, FlashEngine

    monkeypatch.setattr(flash_engine.shutil, "which", lambda name: None)
    prof = FirmwareProfile(backend="hackrf_spiflash", core_id="mayhem", local_path="")
    outcome = FlashEngine()._flash_hackrf_spiflash("AUTO", prof, None)
    assert outcome.ok is False and outcome.wrote is False
