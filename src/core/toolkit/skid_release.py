"""Offline RGB matrix release metadata from the publisher's board and checksum manifests."""

import re
from collections.abc import Mapping
from dataclasses import dataclass

_VERSION = "2.1.0"
_BASE = (
    "https://raw.githubusercontent.com/valleytechsolutions/Skid-Detector/"
    "d06e8a380d007fce8010cc22d8221b5a2c590213/flasher/firmware/"
)


@dataclass(frozen=True, slots=True)
class Unavailable:
    reason: str


@dataclass(frozen=True, slots=True)
class _Board:
    name: str
    chip: str
    flash_size: str
    matrix_gpio: int
    buzzer_gpio: int
    ble: bool


_BOARDS = {
    "xiao_s3": _Board("XIAO ESP32-S3", "esp32s3", "8MB", 1, 2, True),
    "xiao_c3": _Board("XIAO ESP32-C3", "esp32c3", "4MB", 2, 3, True),
    "xiao_c6": _Board("XIAO ESP32-C6", "esp32c6", "4MB", 0, 1, True),
    "xiao_c5": _Board("XIAO ESP32-C5", "esp32c5", "8MB", 1, 0, True),
    "esp32": _Board("ESP32 DevKit (wired matrix)", "esp32", "4MB", 4, 5, True),
    "esp32_s2": _Board("ESP32-S2 Saola (wired matrix)", "esp32s2", "4MB", 4, 5, False),
}

_SHA256 = {
    "esp32.bin": "126d54bb6016f839d44db0b8e9b845b4dcfdf008970b7eb8c2488f3a0e2ece5c",
    "esp32_s2.bin": "b375abb17b4447d63e62dac779466c54472f49bb3b742f5ddf9e29ee1d43435d",
    "xiao_c3.bin": "7454384860a8609f7e36fd7ac847f743b8187aa37aa0b2f0ddf029d6d9ff4008",
    "xiao_c5.bin": "e6e6595a00cafa576bf1a0282fedcf1e33a269e551924711fec5fa6b19fd5838",
    "xiao_c6.bin": "6e2dfc866f051d5379a98cf8bc99448ce5bea403505f5fecbba908f8d252e40f",
    "xiao_s3.bin": "abe9ed6d60cc494bed50f5d7365ae93fbb0dd5db27a2da23ce1732206fe17c0a",
}


def skid_release_profile(
    chip: str,
    board: str,
    version: str,
    *,
    candidate: Mapping[str, object] | None = None,
) -> dict[str, object] | Unavailable:
    """Match an exact target ID and chip. A supplied profile can only confirm the release."""
    target = _BOARDS.get(board)
    if target is None:
        return Unavailable("Select a published board ID with the matching RGB matrix wiring.")
    if chip != target.chip:
        return Unavailable(f"The selected board requires the {target.chip} chip.")
    if version != _VERSION:
        return Unavailable(f"Only version {_VERSION} has a verified release for this board.")

    asset = f"{board}.bin"
    digest = _SHA256.get(asset)
    if not digest or not re.fullmatch(r"[0-9a-f]{64}", digest):
        return Unavailable("No valid published SHA-256 is available for this board.")
    url = f"{_BASE}{asset}?v={version}"
    if candidate is not None:
        urls = candidate.get("firmware_urls")
        if not isinstance(urls, Mapping) or urls.get(version) != url:
            return Unavailable("The release URL is missing or does not match this release.")
        pins = candidate.get("firmware_sha256")
        if not isinstance(pins, Mapping) or pins.get(version) != digest:
            return Unavailable("The SHA-256 is missing or does not match the published image.")

    return {
        "id": f"skid_{board}",
        "name": f"Skid Detector for {target.name}",
        "image_model": "merged-single-bin",
        "boards": [
            {
                "id": board,
                "name": target.name,
                "chip": target.chip,
                "flash_size": target.flash_size,
                "matrix": "XIAO 6x10 RGB",
                "matrix_gpio": target.matrix_gpio,
                "buzzer_gpio": target.buzzer_gpio,
                "wifi_ghz": [2.4],
                "ble": target.ble,
            }
        ],
        "firmware_urls": {version: url},
        "firmware_sha256": {version: digest},
    }
