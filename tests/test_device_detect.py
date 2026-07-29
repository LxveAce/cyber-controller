"""USB and banner detection without serial I/O."""

import pytest

dd = pytest.importorskip("src.core.device_detect")


def test_identify_usb_none_vid_is_unknown():
    assert dd.identify_usb(None, 0x1234) == "unknown"


def test_identify_usb_exact_hit():
    assert dd.identify_usb(0x0483, 0x5740) == "Flipper Zero USB CDC"


def test_identify_usb_ch340k_7522_recognized():
    # Newer CYD panels use the CH340K.
    label = dd.identify_usb(0x1A86, 0x7522)
    assert "CH340K" in label
    assert label != "USB 1A86:7522"


def test_identify_usb_wildcard_pid_falls_back():
    # A missing PID matches any product under this VID.
    assert dd.identify_usb(0x1D6B, 0x9999) == "Linux USB gadget (Orbic RNDIS)"


def test_identify_usb_miss_with_pid_formats_hex():
    assert dd.identify_usb(0x9999, 0x1234) == "USB 9999:1234"


def test_identify_usb_miss_without_pid():
    assert dd.identify_usb(0x9999, None) == "USB 9999:????"


@pytest.mark.parametrize("text,name,ver", [
    ("ESP32 Marauder v1.2.3", "marauder", "1.2.3"),
    ("GhostESP v2.0", "ghostesp", "2.0"),
    ("Bruce V1.0", "bruce", "1.0"),
])
def test_match_firmware_name_and_version(text, name, ver):
    assert dd.match_firmware(text) == (name, ver)


def test_match_firmware_bw16_banner_version_is_empty_string():
    # An absent version matches the empty string here.
    name, ver = dd.match_firmware("RTL8720")
    assert name == "bw16"
    assert ver == ""


def test_match_firmware_vampire_deauther_banner():
    # The captured Vampire Deauther banner has no Realtek marker or version.
    assert dd.match_firmware("[Vampire Deauther Ready]") == ("vampire-deauther", None)


def test_match_firmware_vampire_deauther_captures_version():
    assert dd.match_firmware("Vampire Deauther v2.1 ready") == ("vampire-deauther", "2.1")


def test_match_firmware_vampire_beats_generic_bw16():
    # A BW16 boot log can precede the app banner. Check the specific firmware first.
    name, _ = dd.match_firmware("rltk_wlan init done\n[Vampire Deauther Ready]")
    assert name == "vampire-deauther"


def test_match_firmware_no_match():
    assert dd.match_firmware("nothing recognizable here") == (None, None)


@pytest.mark.parametrize("text,chip", [
    ("ESP32-S3 boot", "esp32s3"),   # specific variant beats the broad esp32 (checked first)
    ("ESP32-C5 rev", "esp32c5"),
    ("AmebaD ready", "rtl8720"),    # RTL family checked before the broad esp32
    ("ESP8266EX chip", "esp8266"),  # distinct chip; the bare \bESP32\b must not shadow it
    ("esp8266 lowercase", "esp8266"),  # ESP8266 matching ignores case.
    ("ESP32 WROOM", "esp32"),
    ("STM32", "stm32"),
])
def test_detect_chip_from_text(text, chip):
    assert dd.detect_chip_from_text(text) == chip


def test_detect_chip_lowercase_esp32_is_case_sensitive_miss():
    # The bare ESP32 pattern is case-sensitive.
    assert dd.detect_chip_from_text("esp32 only") is None


def test_detect_chip_no_match():
    assert dd.detect_chip_from_text("hello world") is None


def test_usb_map_has_wildcard_and_known_entries():
    assert (0x1D6B, None) in dd.USB_DEVICE_MAP        # the one wildcard-pid entry
    assert (0x1A86, 0x7523) in dd.USB_DEVICE_MAP      # the ambiguous CH340 (ESP32/BW16)


# ── probe_firmware opens without pulsing DTR/RTS ───────────────────────────
def test_probe_firmware_opens_without_pulsing_dtr_rts(monkeypatch):
    # Regression (CYD blank screen / probe returns None): probe_firmware must open the port with DTR and
    # RTS DEASSERTED so it doesn't yank a non-auto-reset CH340K CYD's EN/GPIO0 into ROM download mode.
    # The bad constructor form serial.Serial(port, baud, ...) opens with both lines asserted; the fix
    # builds the handle then sets dtr/rts False BEFORE open(). Assert both were False at the open() call.
    if not dd._HAVE_PYSERIAL:
        pytest.skip("pyserial not installed")

    captured = {}

    class _RecordingSerial:
        def __init__(self):
            self.is_open = False
            self.dtr = True   # pyserial's asserted default — probe must flip these off pre-open
            self.rts = True
            self.port = None
            self.baudrate = None
            self.timeout = None
            self.write_timeout = None
            self.closed = False

        def open(self):
            captured["dtr_at_open"] = self.dtr
            captured["rts_at_open"] = self.rts
            captured["port_at_open"] = self.port
            self.is_open = True

        @property
        def in_waiting(self):
            return 0

        def read(self, _n):
            return b""

        def write(self, payload):
            return len(payload)

        def flush(self):
            pass

        def close(self):
            self.closed = True
            self.is_open = False

    # serial.Serial() must be callable with NO positional args (deferred-open form). A regression to the
    # constructor form serial.Serial(port, baud, ...) would pass positionals here and never set dtr/rts
    # to False before open, so captured would show them still True.
    monkeypatch.setattr(dd.serial, "Serial", lambda *a, **k: _RecordingSerial())

    # Fast clock so the real _read_until_idle deadlines elapse instantly (this test cares about the
    # open() call, not the read timing). sleep is a no-op; monotonic jumps forward each call so every
    # `while time.monotonic() < deadline` loop exits after one iteration.
    ticks = iter(range(0, 10_000_000, 1000))
    monkeypatch.setattr(dd.time, "sleep", lambda _s: None)
    monkeypatch.setattr(dd.time, "monotonic", lambda: next(ticks))

    fw, ver, chip = dd.probe_firmware("COMX")

    assert captured.get("dtr_at_open") is False, "DTR must be deasserted before open()"
    assert captured.get("rts_at_open") is False, "RTS must be deasserted before open()"
    assert captured.get("port_at_open") == "COMX", "port must be set on the handle before open()"


def test_chip_patterns_check_rtl_before_broad_esp32():
    # Try RTL8720 and AmebaD before the broader ESP32 pattern.
    keys = list(dd._CHIP_PATTERNS.keys())
    assert keys.index("rtl8720") < keys.index("esp32")
