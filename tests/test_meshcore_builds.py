from src.core import flash_core
from tests.github_stand_in import asset
from tests.golden.flash import record
from tests.golden.flash.cases import STORED, Board, Listing, Request, case_of

TAG = "companion-v1.17.1"
STATION = "Station_G2_companion_radio_ble-v1.17.1-d929643-merged.bin"
BUILDS = {
    "Heltec_v3_companion_radio_ble-v1.17.1-d929643-merged.bin": "esp32s3",
    "M5Stack_Unit_C6L_companion_radio_ble-v1.17.1-d929643-merged.bin": "esp32c6",
    STATION: "esp32s3",
    "Tbeam_SX1262_companion_radio_ble-v1.17.1-d929643-merged.bin": "esp32",
    "Xiao_C3_companion_radio_ble-v1.17.1-d929643-merged.bin": "esp32c3",
}
EXCLUDED = (
    "Station_G2_companion_radio_ble-v1.17.1-d929643.bin",
    "Station_G2_companion_radio_usb-v1.17.1-d929643-merged.bin",
    "Ebyte_EoRa-S3_companion_radio_ble-v1.17.1-d929643-merged.bin",
)
COMPANION = Listing(TAG, tuple(
    asset(name, repo="meshcore-dev/MeshCore", tag=TAG) for name in (*BUILDS, *EXCLUDED)
))


def test_meshcore_companion_builds_match_their_boards():
    assert sorted(record.builds_of("meshcore", COMPANION)) == sorted(BUILDS.items())


def test_companion_1_19_has_only_usb_for_station_g2():
    tag = "companion-v1.19.0"
    builds = {
        "Heltec_v3_companion_radio_ble-v1.19.0-a292187-merged.bin": "esp32s3",
        "M5Stack_Unit_C6L_companion_radio_ble-v1.19.0-a292187-merged.bin": "esp32c6",
        "Tbeam_SX1262_companion_radio_ble-v1.19.0-a292187-merged.bin": "esp32",
        "Xiao_C3_companion_radio_ble-v1.19.0-a292187-merged.bin": "esp32c3",
    }
    usb = "Station_G2_companion_radio_usb-v1.19.0-a292187-merged.bin"
    listing = Listing(tag, tuple(
        asset(name, repo="meshcore-dev/MeshCore", tag=tag) for name in (*builds, usb)
    ))
    assert sorted(record.builds_of("meshcore", listing)) == sorted(builds.items())


def test_station_g2_board_is_an_s3():
    boards = flash_core.get_profile("meshcore").cfg["boards"]
    assert [board["chip"] for board in boards if board["name"] == "Station G2"] == ["esp32s3"]


def test_station_g2_build_is_accepted_on_s3():
    case = case_of("meshcore", "companion", Board("esp32s3", 4), Request(build=STATION))
    result = record.run(case, STORED, COMPANION)
    assert result.refused is None
    assert [file.name for file in result.files] == [STATION]


def test_station_g2_build_is_refused_on_classic_esp32():
    case = case_of("meshcore", "companion", Board("esp32", 4), Request(build=STATION))
    result = record.run(case, STORED, COMPANION)
    assert result.refused and "not a build for an ESP32," in result.refused["message"]
    assert not result.files
