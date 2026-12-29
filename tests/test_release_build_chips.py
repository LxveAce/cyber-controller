"""The builds of three releases by the name each release gives them, under the chip that the
firmware's own build files give its board at that tag:

- Bruce 1.17: ``board`` in ``boards/**/*.ini``, and ``mcu`` of that board in ``boards/_jsonfiles``.
- GhostESP v2.2.2: ``idf_target`` beside ``zip_name`` in ``.github/workflows/compile_all.yml``.
- Launcher 3.1.0: ``board`` in ``boards/**/platformio.ini`` and the ``.ini`` files beside it, and
  ``mcu`` of that board in ``boards/_jsonfiles``.
"""
import io
import zipfile
from pathlib import Path
from typing import NamedTuple

import pytest

from src.core import flash_core
from src.core.firmware import registry
from src.core.flash_engine import FirmwareProfile, FlashEngine
from tests.github_stand_in import asset
from tests.golden.flash import record
from tests.golden.flash.cases import STORED, Board, Listing, Request, case_of


class Release(NamedTuple):
    profile: str
    repo: str
    tag: str
    file: str
    boards: tuple

    def chips(self) -> dict[str, str]:
        return {self.file.format(board): chip for chip, boards in self.boards
                for board in boards.split()}

    def listing(self) -> Listing:
        return Listing(self.tag, tuple(asset(name, repo=self.repo, tag=self.tag)
                                       for name in self.chips()))


BRUCE = Release("bruce", "BruceDevices/firmware", "1.17", "Bruce-{}.bin", (
    ("esp32", """
        Awok-Mini Awok-Touch CYD-2432S028 CYD-2432W328C CYD-2432W328C_2
        CYD-2432W328R-or-S024R CYD-2USB CYD-3248S035C CYD-3248S035R elecrow-24B elecrow-28B
        esp-wroom32-ili9341 esp-wroom32-st7789 LAUNCHER_CYD-2432S028 LAUNCHER_CYD-2432W328C
        LAUNCHER_CYD-2432W328R-or-S024R LAUNCHER_CYD-2USB LAUNCHER_CYD-3248S035C
        LAUNCHER_CYD-3248S035R LAUNCHER_m5stack-cplus1_1 LAUNCHER_Marauder-Mini
        LAUNCHER_Marauder-V4-V6 LAUNCHER_Marauder-v61 LAUNCHER_Marauder-v7
        LAUNCHER_Phantom_S024R LAUNCHER_WaveSentry-R1 lilygo-t-display-ttgo lilygo-t4
        m5stack-core16mb m5stack-core2 m5stack-core4mb m5stack-cplus1_1 m5stack-cplus2
        Marauder-Mini Marauder-V4-V6 Marauder-v61 Marauder-v7 Phantom_S024R WaveSentry-R1"""),
    ("esp32c5", """
        esp32-c5 esp32-c5-tft esp32-c5-tft-ST7789-170x320 esp32-c5-tft-ST7789-240x320
        nm-cyd-c5 waveshare-c5-35"""),
    ("esp32c6", """
        arduino-nesso-n1"""),
    ("esp32p4", """
        m5stack-tab5"""),
    ("esp32s3", """
        elecrow-advance-35-s3 ES3C28P esp32-s3-devkitc-1 esp32-s3-devkitc-1-psram
        Freenove-FNK0104AB lilka lilygo-t-deck lilygo-t-deck-pro lilygo-t-display-s3
        lilygo-t-display-s3-mmc lilygo-t-display-S3-pro lilygo-t-display-s3-touch
        lilygo-t-display-s3-touch-mmc lilygo-t-embed lilygo-t-embed-cc1101 lilygo-t-hmi
        lilygo-t-lora-pager lilygo-t-watch-s3 lilygo-t-watch-ultra m5stack-atoms3
        m5stack-cardputer m5stack-cores3 m5stack-dinmeter m5stack-stackchan m5stack-sticks3
        reaper S3_supermini_madara seeedstudio-xiao-esp32s3 smoochiee-board"""),
))

GHOSTESP = Release("ghost_esp", "GhostESP-Revival/GhostESP", "v2.2.2", "{}.zip", (
    ("esp32", """
        CYD2432S028R CYD2USB CYD2USB2.4Inch CYD2USB2.4Inch_C CYDDualUSB CYDMicroUSB
        esp32-generic FeberisPro JCMK_DevBoardPro MarauderV4_FlipperHub MarauderV6_AwokDual
        RabbitLabs_Minion"""),
    ("esp32c3", """
        esp32c3-generic GhostLink_P1_Peer"""),
    ("esp32c5", """
        ACE_C5 Banshee_C5 esp32c5-generic-v01 LilyGo-TDongleC5 MarauderPancake MarauderV8
        NM-CYD-C5 Poltergeist XIAO_C5"""),
    ("esp32c6", """
        esp32c6-generic ghostboard"""),
    ("esp32p4", """
        CrowPanel_Advanced_P4_5inch CrowPanel_Advanced_P4_7_9_10.1inch
        CrowPanel_Advanced_P4_7_9_10.1inch_v1.1"""),
    ("esp32s2", """
        AwokMini esp32s2-generic esp32v5_awok Flipper_JCMK_GPS"""),
    ("esp32s3", """
        ACE_S3 Banshee_S3 CardputerADV CrowPanel_1.28inch_Rotary CrowPanel_4.2_Epaper
        CrowPanel_5.79_Epaper CrowPanel_Advance_24 CrowPanel_Advance_28
        CrowPanel_Advance_35 CrowPanel_Advance_43 CrowPanel_Advance_5
        CrowPanel_Advance_7inch Crowtech_LCD ESP32-S3-Cardputer esp32s3-generic
        GhostLink_P1_Core HeltecV3 JC3248W535EN_LCD LilyGo-S3TWatch-2020 LilyGo-T-Deck
        LilyGo-TDisplayS3-Touch LilyGo-TDongleS3 LilyGo-TEmbedC1101 Lolin_S3_Pro
        M5Stack_AtomS3R M5Stack_CoreS3-SE Sunton_LCD Waveshare_LCD XIAO_S3 XIAO_S3_Sense"""),
))

LAUNCHER = Release("m5launcher", "bmorcelli/Launcher", "3.1.0", "Launcher-{}.bin", (
    ("esp32", """
        Awok-Mini Awok-Touch CYD-2-USB CYD-2432S022C CYD-2432S024R CYD-2432S028
        CYD-2432S032C CYD-2432S032R CYD-2432W328C CYD-2432W328C_2 CYD-2432W328R
        CYD-3248S035C CYD-3248S035R elecrow-24B elecrow-28B elecrow-35B elecrow-35Bv2_2
        ESP32-E32R40T headless-esp32-4mb headless-esp32-8mb m5stack-core m5stack-core-4Mb
        m5stack-core2 m5stack-cplus2 m5stack-paper m5stack-plus Marauder-Mini
        Marauder-v4-OG Marauder-v61 Marauder-v7 Phantom_S024R WaveSentry-R1
        xueersi-xiaomiao"""),
    ("esp32c3", """
        waveshare-esp32-c3-lcd-147 xteink-x3-x4"""),
    ("esp32c5", """
        headless-xiao-esp32c5-8mb lilygo-t-display-c5 lilygo-t-dongle-c5-tft Marauder-v8
        NM-CYD-C5 pancake waveshare-esp32-c5-lcd-147 waveshare-esp32-c5-touch-lcd-35"""),
    ("esp32c6", """
        arduino-nesso-n1 waveshare-esp32-c6-lcd-130 waveshare-esp32-c6-lcd-147
        waveshare-esp32-c6-touch-lcd-28"""),
    ("esp32p4", """
        elecrow-esp32p4-7in lilygo-t-display-p4 m5stack-tab5 seeedstudio-reterminal-d1001
        waveshare-esp32-p4-wifi6-touch-lcd-5"""),
    ("esp32s3", """
        CYD-3248W535C CYD-4827S043R CYD-8048S043C CYD-8048W550C elecrow-esp32s3-5in
        elecrow-thinknode-m9 ES3C28P ES3C40P headless-esp32s3-16mb headless-esp32s3-4mb
        headless-esp32s3-8mb headless-xiao-esp32s3-16mb headless-xiao-esp32s3-8mb
        heltec-lora32-expansion-v2 lcdwiki-es3c35p lilygo-t-deck lilygo-t-deck-plus
        lilygo-t-deck-pro lilygo-t-display-S3-amoled lilygo-t-display-S3-amoled-plus
        lilygo-t-display-S3-pro lilygo-t-display-S3-touch lilygo-t-dongle-s3-tft
        lilygo-t-embed-all lilygo-t-hmi lilygo-t-lora-pager lilygo-t-watch-s3
        lilygo-t-watch-ultra lilygo-t5-epaper-s3-pro m5stack-atoms3r m5stack-cardputer
        m5stack-cores3 m5stack-dinmeter m5stack-paper-color m5stack-paper-diy
        m5stack-paper-mono m5stack-paper-s3 m5stack-sticks3 reaper renphone-accretion
        seeedstudio-esp32s3-touch-147 seeedstudio-reterminal-e1001
        seeedstudio-reterminal-sticky seeedstudio-sensecap seeedstudio-wio-tracker-l2
        smoochiee-board waveshare-esp32-s3-lcd-147 waveshare-esp32-s3-touch-amoled-206
        waveshare-esp32-s3-touch-amoled-216 xteink-x4pro"""),
    ("esp32s31", """
        espressif-korvo"""),
))

# These archives hold a bootloader, a partition table and an app, and no whole image.
NOT_WRITTEN = ("CrowPanel_Advanced_P4_5inch", "CrowPanel_Advanced_P4_7_9_10.1inch",
               "CrowPanel_Advanced_P4_7_9_10.1inch_v1.1")

RELEASES = [pytest.param(release, id=release.profile) for release in (BRUCE, GHOSTESP, LAUNCHER)]

# These once fell to plain ESP32, or to a rule for another board, and were refused on their own.
ONCE_WRONG = {
    BRUCE: "Freenove-FNK0104AB lilka lilygo-t-watch-ultra m5stack-atoms3 m5stack-stackchan "
           "m5stack-tab5 S3_supermini_madara",
    GHOSTESP: "CrowPanel_1.28inch_Rotary CrowPanel_4.2_Epaper CrowPanel_5.79_Epaper "
              "CrowPanel_Advance_24 CrowPanel_Advance_28 CrowPanel_Advance_35 CrowPanel_Advance_43 "
              "CrowPanel_Advance_5 CrowPanel_Advance_7inch GhostLink_P1_Core GhostLink_P1_Peer",
    LAUNCHER: "CYD-3248W535C elecrow-esp32p4-7in elecrow-thinknode-m9 ES3C28P ES3C40P "
              "espressif-korvo heltec-lora32-expansion-v2 lcdwiki-es3c35p lilygo-t-display-p4 "
              "m5stack-atoms3r m5stack-paper-color m5stack-paper-diy m5stack-paper-mono "
              "m5stack-tab5 Marauder-v8 pancake renphone-accretion seeedstudio-reterminal-d1001 "
              "seeedstudio-reterminal-e1001 seeedstudio-reterminal-sticky seeedstudio-sensecap "
              "seeedstudio-wio-tracker-l2 WaveSentry-R1 waveshare-esp32-c3-lcd-147 "
              "waveshare-esp32-p4-wifi6-touch-lcd-5 xteink-x3-x4 xteink-x4pro",
}


@pytest.mark.parametrize("name,release", [("Bruce", BRUCE), ("M5Launcher", LAUNCHER)])
def test_readme_lists_the_chips_with_release_builds(name, release):
    readme = Path(__file__).resolve().parents[1] / "README.md"
    row, = (line for line in readme.read_text(encoding="utf-8").splitlines()
            if line.startswith(f"| {name} |"))
    chips = {chip.strip() for chip in row.split("|")[3].split(",")}
    assert chips == {chip.removeprefix("esp32").upper() or "ESP32"
                     for chip in release.chips().values()}


@pytest.mark.parametrize("profile,name,chip,size_mb,mode,freq", [
    ("bruce", "M5Stack Tab5", "esp32p4", 16, "qio", "40m"),
    ("ghost_esp", "ESP32-S2 Generic", "esp32s2", 4, "dio", "80m"),
    ("ghost_esp", "ESP32-C3 Generic", "esp32c3", 4, "dio", "80m"),
])
def test_shipped_flash_settings(profile, name, chip, size_mb, mode, freq):
    shipped = registry.load(record.PROFILES)
    boards = [board for board in shipped.profiles[profile].boards if board.name == name]
    assert len(boards) == 1, (profile, name)
    board = boards[0]
    assert board.chip == chip, (profile, name, "chip")
    flash = board.flash_chip
    assert flash is not None, (profile, name, "flash_chip")
    assert flash.size_mb == size_mb, (profile, name, "size_mb")
    assert flash.mode == mode, (profile, name, "mode")
    assert flash.freq == freq, (profile, name, "freq")


def flashed(release, build, chip):
    case = case_of(release.profile, "newest", Board(chip, 16), Request(build=build))
    return record.run(case, STORED, release.listing())


@pytest.mark.parametrize("release", RELEASES)
def test_every_build_is_listed_for_the_chip_of_its_board(release):
    assert dict(record.builds_of(release.profile, release.listing())) == release.chips()


@pytest.mark.parametrize("release", RELEASES)
def test_the_list_a_person_chooses_from_leaves_out_only_what_cannot_be_written(
        release, monkeypatch):
    """A build whose chip no board of the profile has is left out of the list."""
    monkeypatch.setattr(flash_core, "_github_latest",
                        lambda url: (release.tag, list(release.listing().files)))
    profile = FirmwareProfile.from_file(record.profile_file(release.profile))
    offered = {build["name"] for build in FlashEngine().builds_of(profile).builds}
    left_out = {GHOSTESP.file.format(board) for board in NOT_WRITTEN}
    assert offered == set(release.chips()) - left_out


@pytest.mark.parametrize("release, board", [
    pytest.param(release, board, id=f"{release.profile}-{board}")
    for release, boards in ONCE_WRONG.items() for board in boards.split()])
def test_a_build_is_accepted_on_the_chip_of_its_board_alone(release, board):
    build = release.file.format(board)
    chip = release.chips()[build]
    accepted = flashed(release, build, chip)
    assert accepted.refused is None
    assert [start.args[:2] for start in accepted.starts if "write_flash" in start.args] == [
        ("--chip", chip)]
    other = "esp32s3" if chip == "esp32" else "esp32"
    refused = flashed(release, build, other)
    assert "is not a build for an" in refused.refused["message"]
    assert not refused.files


@pytest.mark.parametrize("board", NOT_WRITTEN)
def test_a_ghostesp_archive_for_the_p4_says_that_it_holds_no_whole_image(board):
    build = GHOSTESP.file.format(board)
    listing = Listing(GHOSTESP.tag, (asset(build, repo=GHOSTESP.repo, tag=GHOSTESP.tag),))
    served = record._release_of(GHOSTESP.profile, listing)
    parts = io.BytesIO()
    with zipfile.ZipFile(parts, "w") as archive:
        for name in ("bootloader.bin", "firmware.bin", "partitions.bin"):
            archive.writestr(name, b"x")
    served.answers[listing.files[0]["browser_download_url"]] = parts.getvalue()
    served.answers[served.cfg["resolver_params"]["api_url"]] = served._listed(listing)
    case = case_of(GHOSTESP.profile, "one", Board("esp32p4", 16), Request(build=build))
    handed = record.run(case, STORED, listing)
    said = handed.refused["message"]
    assert said.startswith(f"Nothing was written. {build} could not be downloaded")
    assert "has no member named 'merged.bin'" in said
    assert not handed.files
