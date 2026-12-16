import pytest

from src.core.profile_loader import expected_sha256, firmware_url, list_boards
from src.core.toolkit import skid_release
from src.core.toolkit.skid_release import Unavailable, skid_release_profile

VERSION = "2.1.0"
BASE = (
    "https://raw.githubusercontent.com/valleytechsolutions/Skid-Detector/"
    "d06e8a380d007fce8010cc22d8221b5a2c590213/flasher/firmware/"
)
TARGETS = [
    (
        "xiao_s3",
        "esp32s3",
        1,
        2,
        True,
        "abe9ed6d60cc494bed50f5d7365ae93fbb0dd5db27a2da23ce1732206fe17c0a",
    ),
    (
        "xiao_c3",
        "esp32c3",
        2,
        3,
        True,
        "7454384860a8609f7e36fd7ac847f743b8187aa37aa0b2f0ddf029d6d9ff4008",
    ),
    (
        "xiao_c6",
        "esp32c6",
        0,
        1,
        True,
        "6e2dfc866f051d5379a98cf8bc99448ce5bea403505f5fecbba908f8d252e40f",
    ),
    (
        "xiao_c5",
        "esp32c5",
        1,
        0,
        True,
        "e6e6595a00cafa576bf1a0282fedcf1e33a269e551924711fec5fa6b19fd5838",
    ),
    (
        "esp32",
        "esp32",
        4,
        5,
        True,
        "126d54bb6016f839d44db0b8e9b845b4dcfdf008970b7eb8c2488f3a0e2ece5c",
    ),
    (
        "esp32_s2",
        "esp32s2",
        4,
        5,
        False,
        "b375abb17b4447d63e62dac779466c54472f49bb3b742f5ddf9e29ee1d43435d",
    ),
]


@pytest.mark.parametrize("target,chip,din,buzzer,ble,digest", TARGETS)
def test_exact_board_release(target, chip, din, buzzer, ble, digest):
    profile = skid_release_profile(chip, target, VERSION)
    assert profile["id"] == f"skid_{target}"
    assert profile["image_model"] == "merged-single-bin"
    (board,) = list_boards(profile)
    assert (board["id"], board["chip"]) == (target, chip)
    assert board["matrix"] == "XIAO 6x10 RGB"
    assert (board["matrix_gpio"], board["buzzer_gpio"]) == (din, buzzer)
    assert board["wifi_ghz"] == [2.4]
    assert board["ble"] is ble
    assert firmware_url(profile, VERSION) == f"{BASE}{target}.bin?v=2.1.0"
    assert expected_sha256(profile, VERSION) == digest
    for other in ("latest", "2.1.1", "v2.1.0", ""):
        assert firmware_url(profile, other) is None
        assert expected_sha256(profile, other) is None
        assert isinstance(skid_release_profile(chip, target, other), Unavailable)


@pytest.mark.parametrize("target,chip", [(row[0], row[1]) for row in TARGETS])
def test_chip_cannot_select_a_different_board(target, chip):
    for other, *_ in TARGETS:
        if other != target:
            result = skid_release_profile(chip, other, VERSION)
            assert isinstance(result, Unavailable)
            assert "chip" in result.reason


@pytest.mark.parametrize(
    "chip,board",
    [
        ("esp32h2", "xiao_h2"),
        ("esp32h2", "xiao_c5"),
        ("esp32", "generic"),
        ("esp32", "ESP32"),
        ("esp32s3", "xiao"),
        ("esp32c3", ""),
        ("", "xiao_c6"),
    ],
)
def test_no_guess_from_chip_or_generic_name(chip, board):
    result = skid_release_profile(chip, board, VERSION)
    assert isinstance(result, Unavailable)
    assert result.reason


@pytest.mark.parametrize(
    "key,value,reason",
    [
        ("firmware_urls", {}, "URL"),
        ("firmware_urls", {"latest": f"{BASE}xiao_c5.bin?v=2.1.0"}, "URL"),
        ("firmware_urls", {VERSION: None}, "URL"),
        ("firmware_urls", {VERSION: "invalid"}, "URL"),
        ("firmware_urls", {VERSION: "https://example.org/xiao_c5.bin?v=2.1.0"}, "URL"),
        ("firmware_urls", {VERSION: f"{BASE}xiao_c5.bin?v=2.0.0"}, "URL"),
        ("firmware_sha256", None, "SHA-256"),
        ("firmware_sha256", {"latest": TARGETS[3][-1]}, "SHA-256"),
        ("firmware_sha256", {VERSION: ""}, "SHA-256"),
        ("firmware_sha256", {VERSION: "x" * 64}, "SHA-256"),
        ("firmware_sha256", {VERSION: "a" * 64}, "SHA-256"),
    ],
)
def test_unverified_pair_is_unavailable(key, value, reason):
    candidate = skid_release_profile("esp32c5", "xiao_c5", VERSION)
    candidate[key] = value
    result = skid_release_profile("esp32c5", "xiao_c5", VERSION, candidate=candidate)
    assert isinstance(result, Unavailable)
    assert reason in result.reason


def test_another_boards_valid_pair_is_unavailable():
    other = skid_release_profile("esp32", "esp32", VERSION)
    result = skid_release_profile("esp32s2", "esp32_s2", VERSION, candidate=other)
    assert isinstance(result, Unavailable)


@pytest.mark.parametrize("pins", [{}, {"xiao_c5.bin": "z" * 64}])
def test_candidate_cannot_supply_a_missing_publication_pin(monkeypatch, pins):
    candidate = skid_release_profile("esp32c5", "xiao_c5", VERSION)
    monkeypatch.setattr(skid_release, "_SHA256", pins)
    result = skid_release_profile("esp32c5", "xiao_c5", VERSION, candidate=candidate)
    assert isinstance(result, Unavailable)
    assert "SHA-256" in result.reason


def test_supplied_settings_do_not_change_published_capabilities():
    candidate = skid_release_profile("esp32c5", "xiao_c5", VERSION)
    candidate["boards"][0]["wifi_ghz"].append(5)
    candidate["brightness"] = 33
    result = skid_release_profile("esp32c5", "xiao_c5", VERSION, candidate=candidate)
    assert result["boards"][0]["wifi_ghz"] == [2.4]
    assert "brightness" not in result
