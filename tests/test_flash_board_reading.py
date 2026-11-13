"""What a board says of itself before a flash, and what esptool says of what it wrote.

The lines are esptool's own. Those marked 5.3.0 are from the source of the version installed
with the app, those marked 4.7.0 from its repository at that tag: the two ends of the range
``pyproject.toml`` allows. No esptool is started and no port is opened.
"""
from __future__ import annotations

import pytest

flash_core = pytest.importorskip("src.core.flash_core")
PORT = "PORT-OF-A-TEST"

# esptool 5.3.0, flash_id: the chip in the lines every command prints, then the flash.
ID_5 = ["esptool v5.3.0", "Serial port " + PORT + ":", "Connecting....",
        "Detecting chip type... ESP32-S3", "Connected to ESP32-S3 on " + PORT + ":",
        "Chip type:          ESP32-S3 (QFN56) (revision v0.2)", "Stub flasher running.",
        "Manufacturer: c8", "Device: 4017", "Detected flash size: 8MB",
        "Hard resetting via RTS pin..."]
# esptool 4.7.0, flash_id.
ID_4 = ["esptool.py v4.7.0", "Serial port " + PORT, "Connecting....",
        "Detecting chip type... ESP32", "Chip is ESP32-D0WD-V3 (revision v3.1)",
        "Manufacturer: 5e", "Device: 4016", "Detected flash size: 4MB",
        "Hard resetting via RTS pin..."]
NO_ANSWER = ["esptool v5.3.0", "Serial port " + PORT + ":", "Connecting......................",
             "A fatal error occurred: Failed to connect to Espressif device: No serial data "
             "received."]
# esptool 5.3.0, write_flash: one region, verified.
WROTE_5 = ["Wrote 1052672 bytes (642318 compressed) at 0x00010000 in 9.6 seconds (877.2 kbit/s).",
           "Verifying written data...", "Hash of data verified."]
# esptool 4.7.0, write_flash: one region, verified.
WROTE_4 = ["Wrote 26720 bytes (16370 compressed) at 0x00001000 in 0.6 seconds "
           "(effective 336.2 kbit/s)...", "Hash of data verified."]
CANNOT_VERIFY = "Cannot verify written data if encrypted or in secure download mode."


@pytest.fixture
def esptool(monkeypatch):
    """Stand in for the tool. ``say`` sets what it prints; ``ran`` is what it was started with."""
    state = {"lines": [], "ran": []}

    def run_stream(argv, on_line):
        state["ran"].append(argv)
        on_line("$ " + " ".join(argv))
        for line in state["lines"]:
            on_line(line)
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", run_stream)
    return state


@pytest.mark.parametrize("lines, board", [
    (ID_5, ("esp32s3", 8)),
    (ID_4, ("esp32", 4)),
    (NO_ANSWER, (None, None)),
    ([], (None, None)),
    (["Chip is ESP32-C3 (QFN32) (revision v0.4)", "Detected flash size: Unknown"],
     ("esp32c3", None)),
    (["Chip type:          ESP8266EX", "Detected flash size: 512KB"], ("esp8266", None)),
    (["Chip is ESP32-C5 (revision v1.0)", "Detected flash size: 16MB"], ("esp32c5", 16)),
    (["Detecting chip type... ESP8266", "Chip is ESP8285N08", "Detected flash size: 1MB"],
     ("esp8266", 1)),
    (["Detecting chip type... Unsupported detection protocol, switching and trying again...",
      "Connecting....", "Detecting chip type... ESP32",
      "Chip is ESP32-D0WD-V3 (revision v3.1)", "Detected flash size: 4MB"], ("esp32", 4)),
    (["Detecting chip type... ESP32-S3", "Chip is ESP32-S3 in Secure Download Mode"],
     ("esp32s3", None)),
    (["Connected to ESP32-S3 on " + PORT + ":", "Detected flash size: 8MB"], (None, 8)),
], ids=["5.3.0", "4.7.0", "no answer", "silence", "size not known", "less than 1MB", "a C5",
        "an ESP8285, by its family", "a second try at detecting", "secure download mode",
        "no line that states the chip"])
def test_a_board_is_read_for_its_chip_and_its_flash_in_one_call(esptool, lines, board):
    esptool["lines"] = lines
    heard = []

    assert flash_core.read_board(PORT, heard.append) == flash_core.Board(*board)
    assert esptool["ran"] == [flash_core.esptool_argv("--port", PORT, "flash_id")], (
        "one call, with no chip named, and one that writes nothing")
    assert heard[1:] == lines and heard[0].startswith("$ "), "every line goes on to the log"


#: esptool's name of each family it has in 5.3.0 (``esptool/targets/``), and the id it takes.
FAMILIES = [("ESP8266", "esp8266"), ("ESP32", "esp32"), ("ESP32-C2", "esp32c2"),
            ("ESP32-C3", "esp32c3"), ("ESP32-C5", "esp32c5"), ("ESP32-C6", "esp32c6"),
            ("ESP32-C61", "esp32c61"), ("ESP32-E22", "esp32e22"), ("ESP32-H2", "esp32h2"),
            ("ESP32-H21", "esp32h21"), ("ESP32-H4", "esp32h4"), ("ESP32-P4", "esp32p4"),
            ("ESP32-S2", "esp32s2"), ("ESP32-S3", "esp32s3"), ("ESP32-S31", "esp32s31")]


@pytest.mark.parametrize("name, chip", FAMILIES, ids=[name for name, _ in FAMILIES])
def test_every_family_esptool_names_is_read_by_its_own_name(esptool, name, chip):
    """Told no chip, esptool prints the family on the line it began with "Detecting chip
    type...", in 4.7.0 (``cmds.py:99`` and ``:147``) and in 5.3.0 (``cmds.py:155``)."""
    esptool["lines"] = ["Serial port " + PORT + ":", "Connecting....",
                        "Detecting chip type... " + name, f"Connected to {name} on {PORT}:",
                        f"Chip type:          {name} (revision v1.0)", "Detected flash size: 8MB"]

    assert flash_core.read_board(PORT, lambda line: None) == flash_core.Board(chip, 8)
    assert flash_core.chip_label(chip) == name


def test_a_family_this_app_has_never_heard_of_is_read_by_esptools_rule(esptool):
    """The id esptool takes after --chip is its name of the family in small letters with the
    dash left out. A family of a later esptool is read the same way, and a firmware then has
    no build for it, which is said in its own words."""
    esptool["lines"] = ["Detecting chip type... ESP32-X9", "Chip type:          ESP32-X9 (QFN48)"]

    assert flash_core.read_board(PORT, lambda line: None).chip == "esp32x9"


@pytest.mark.parametrize("part, chip", [
    ("ESP32-D0WD-V3 (revision v3.1)", "esp32"), ("ESP32-D0WDQ6 (revision v1.0)", "esp32"),
    ("ESP32-PICO-D4 (revision v1.1)", "esp32"), ("ESP32-S0WD (revision v1.0)", "esp32"),
    ("ESP32-U4WDH (revision v3.0)", "esp32"), ("ESP32-S2FH4 (revision v0.0)", "esp32s2"),
    ("ESP32-S3 (QFN56) (revision v0.2)", "esp32s3"),
    ("ESP32-C3 (QFN32) (revision v0.4)", "esp32c3"),
    ("ESP32-C6FH4 (QFN32) (revision v0.1)", "esp32c6"), ("ESP32-C61 (revision v1.0)", "esp32c61"),
    ("ESP32-C61HF4", "esp32c61"), ("ESP32-H21", "esp32h21"), ("ESP32-S31", "esp32s31"),
    ("ESP32-P4 (revision v1.0)", "esp32p4"), ("ESP8266EX", "esp8266"), ("ESP8285N08", None),
    ("an", None),
    # Every name esptool 4.7.0 and 5.3.0 give the part of a classic ESP32.
    ("ESP32-D0WD", "esp32"), ("ESP32-D0WDQ6-V3", "esp32"), ("ESP32-D0WDR2-V3", "esp32"),
    ("ESP32-D2WD", "esp32"), ("ESP32-S0WDQ6", "esp32"), ("ESP32-PICO-V3", "esp32"),
    ("ESP32-PICO-V3-02", "esp32"), ("ESP32", "esp32"),
    # A part esptool cannot place in its family: "Unknown" in 5.3.0, "unknown" in 4.7.0.
    ("Unknown ESP32 (revision v1.0)", "esp32"), ("unknown ESP32 (revision v1.0)", "esp32"),
    ("Unknown ESP32-C3 (revision v0.4)", "esp32c3"), ("unknown ESP32-S31", "esp32s31"),
    ("Unknown", None),
    # A family this list does not have is no family, and above all not the nearest one.
    ("ESP32-C62 (revision v1.0)", None), ("ESP32-S39", None), ("ESP32-H23FH4", None),
    ("ESP32-C7FH4 (QFN32)", None), ("ESP32-X9", None), ("ESP321", None), ("ESP32-", None),
    ("ESP82660", None),
])
def test_with_no_family_line_the_part_is_read_for_its_family(esptool, part, chip):
    """esptool told a chip does not find the family out. The part's own line is what is left:
    its name begins with the family's, and a classic ESP32's part goes on the way esptool
    names those."""
    for marker in ("Chip is ", "Chip type:          "):
        esptool["lines"] = [marker + part]
        assert flash_core.read_board(PORT, lambda line: None).chip == chip


def test_the_first_part_that_names_a_family_counts(esptool):
    """esptool names the part once. Should a second line ever name one, it does not replace
    the first, and a line that names no family does not stand in the way of the next."""
    esptool["lines"] = ["Chip is ESP32-C3 (QFN32)", "Chip is ESP32-S3 (QFN56)"]
    assert flash_core.read_board(PORT, lambda line: None).chip == "esp32c3"

    esptool["lines"] = ["Chip is ESP8285N08", "Chip is ESP32-S3 (QFN56)"]
    assert flash_core.read_board(PORT, lambda line: None).chip == "esp32s3"


def test_the_family_line_goes_before_the_part(esptool):
    esptool["lines"] = ["Chip is ESP8285N08", "Detecting chip type... ESP8266"]
    assert flash_core.read_board(PORT, lambda line: None).chip == "esp8266"

    esptool["lines"] = ["Chip is ESP32-C6FH4", "Detecting chip type... ESP32-C61"]
    assert flash_core.read_board(PORT, lambda line: None).chip == "esp32c61"


@pytest.mark.parametrize("line", [
    "Detecting chip type... Unsupported detection protocol, switching and trying again...",
    "Detecting chip type...", "Detecting chip type... ESP32-", "Detecting chip type... ESP32-S",
    "Detecting chip type... esp32", "Detecting chip type... ESP32-S3x",
    "Detecting chip type...  Autodetection failed, trying again...",
])
def test_a_word_that_is_not_a_family_is_not_a_chip(esptool, line):
    esptool["lines"] = [line]
    assert flash_core.read_board(PORT, lambda line: None).chip is None


def no_answer_on(port: str, version: int) -> list:
    """What esptool prints for a board that does not answer. It names the port first: with a
    colon in 5.3.0 (``__init__.py:1295``) and without one in 4.7.0 (``__init__.py:1015``)."""
    return [f"Serial port {port}:" if version == 5 else f"Serial port {port}",
            "Connecting......................",
            "A fatal error occurred: Failed to connect to Espressif device: No serial data "
            "received."]


@pytest.mark.parametrize("version", [4, 5])
@pytest.mark.parametrize("port", [
    "/dev/ESP32-S3", "/dev/ESP32", "/dev/serial/by-id/usb-Espressif_ESP32-S3_DevKit-if00",
    "ESP32-S3", "ESP32", "ESP8266"])
def test_a_port_named_after_a_chip_is_not_a_board_that_answered(esptool, port, version):
    """The command is echoed into the log, and esptool prints the name of the port before it
    connects. A port can carry the name of what is plugged into it."""
    esptool["lines"] = no_answer_on(port, version)

    assert flash_core.read_board(port, lambda line: None) == flash_core.Board(None, None)
    assert flash_core.detect_chip(port, lambda line: None) is None


def test_a_board_on_a_port_named_after_another_chip_is_read_by_what_esptool_says(esptool):
    port = "/dev/ESP32-S3"
    esptool["lines"] = [f"Serial port {port}:", "Connecting....", "Detecting chip type... ESP32",
                        f"Connected to ESP32 on {port}:",
                        "Chip type:          ESP32-D0WD-V3 (revision v3.1)",
                        "Detected flash size: 4MB"]

    assert flash_core.read_board(port, lambda line: None) == flash_core.Board("esp32", 4)
    assert flash_core.detect_chip(port, lambda line: None) == "esp32"


def test_what_follows_the_chip_on_its_line_is_not_read_for_the_chip(esptool):
    """Only the first word after the marker is the chip. No line of esptool 4.7 or 5.3 has more
    there that names a chip. One that put the port on that line would not turn an ESP32 into
    an ESP32-S3."""
    port = "/dev/ESP32-S3"
    esptool["lines"] = [f"Chip type:          ESP32-D0WD-V3 (revision v3.1) on {port}"]

    assert flash_core.read_board(port, lambda line: None) == flash_core.Board("esp32", None)


def test_reading_a_board_leaves_the_older_chip_question_as_it_was(esptool):
    esptool["lines"] = ID_5

    assert flash_core.detect_chip(PORT, lambda line: None) == "esp32s3"
    assert esptool["ran"] == [flash_core.esptool_argv("--port", PORT, "chip_id")]


def _regions(lines) -> flash_core.WrittenRegions:
    regions = flash_core.WrittenRegions()
    for line in lines:
        regions.line(line)
    return regions


@pytest.mark.parametrize("lines, count, verified", [
    (WROTE_5, 1, True),
    (WROTE_4, 1, True),
    (WROTE_4 + WROTE_5, 2, True),
    (WROTE_5[:2], 1, False),
    (WROTE_4 + WROTE_5[:2], 2, False),
    (WROTE_5[:1] + WROTE_4, 2, False),
    ([], 0, False),
    (["Hash of data verified."], 0, False),
    (WROTE_5[:2] + [CANNOT_VERIFY], 1, False),
    (["Wrote 3072 bytes at 0x00008000 in 0.1 seconds (245.0 kbit/s).", "Hash of data verified."],
     1, True),
    (["Erasing flash...", "Compressed 1052672 bytes to 642318...",
      "Writing at 0x00010000 [=>] 3.0%"], 0, False),
], ids=["5.3.0 verified", "4.7.0 verified", "two regions", "written and not verified",
        "the second not verified", "the first not verified", "nothing written",
        "a verdict on nothing", "cannot be verified", "not compressed", "progress only"])
def test_what_esptool_said_of_the_regions_it_wrote(lines, count, verified):
    regions = _regions(lines)
    assert (regions.count, regions.verified) == (count, verified)


def test_the_last_word_on_a_region_counts():
    """esptool 5 can write a region a second time, when a fast rewrite fails its check."""
    again = [WROTE_5[0], "Verifying written data...",
             "Verification failed after fast reflash (flash content did not match the expected "
             "data). Reflashing the whole image...", WROTE_5[0], "Verifying written data..."]

    assert _regions(again).verified is False
    assert _regions(again + ["Hash of data verified."]).verified is True
    assert _regions(again + ["Hash of data verified."]).count == 1


def test_one_address_written_in_two_ways_is_one_region():
    lines = ["Wrote 10 bytes at 0x10000 in 0.1 seconds.",
             "Wrote 10 bytes at 0x00010000 in 0.1 seconds.", "Hash of data verified."]
    regions = _regions(lines)
    assert (regions.count, regions.verified) == (1, True)


@pytest.mark.parametrize("chip, label", [
    ("esp32", "ESP32"), ("esp32s3", "ESP32-S3"), ("esp32s2", "ESP32-S2"), ("esp32c3", "ESP32-C3"),
    ("esp32c5", "ESP32-C5"), ("esp32c6", "ESP32-C6"), ("esp32c61", "ESP32-C61"),
    ("esp32h2", "ESP32-H2"), ("esp8266", "ESP8266"), ("ESP32-S3", "ESP32-S3"), ("", ""),
    (None, ""),
])
def test_a_chip_is_named_the_way_it_is_printed_on_it(chip, label):
    assert flash_core.chip_label(chip) == label
