"""The latest releases of six firmwares, as GitHub's API listed them when they were read for the
app's profiles (2026-11-18): the tag, when it was published, and each file with its bytes.

A test serves one of them in the place of GitHub (``tests/github_stand_in.py``). A file the test
downloads is served with bytes the test makes, and is listed with their size and SHA-256. Every
other file is listed by its name and its size as it was read, and with no digest, since the
digests were not noted. Where the size was not noted either, none is listed.
"""
from __future__ import annotations

import json
from typing import NamedTuple

from tests.github_stand_in import asset


class Release(NamedTuple):
    repo: str
    tag: str
    published: str
    #: Each file, as its name and its size in bytes (None where it was not noted).
    files: tuple

    @property
    def api_url(self) -> str:
        return f"https://api.github.com/repos/{self.repo}/releases/latest"

    def address(self, name: str) -> str:
        return f"https://github.com/{self.repo}/releases/download/{self.tag}/{name}"


_RNODE_BOARDS = (
    "esp32_generic", "featheresp32", "heltec32v2", "heltec32v3", "heltec32v4pa", "heltec_t114",
    "lora32v10", "lora32v20", "lora32v20_extled", "lora32v21", "lora32v21_extled",
    "lora32v21_tcxo", "ng20", "ng21", "rak4631", "t3s3", "t3s3_sx127x", "t3s3_sx1280_pa", "tbeam",
    "tbeam_supreme", "tbeam_sx1262", "tdeck", "techo", "xiao_esp32s3")
_RNODE_NRF_SIZES = {"heltec_t114": 250096, "rak4631": 243109, "techo": 252933}

RELEASES = {
    "sniffle": Release("nccgroup/Sniffle", "v1.11.0", "2025-07-12T16:07:38Z", (
        ("sniffle_cc1352p1_cc2652p1.hex", 164933), ("sniffle_cc1352p1_cc2652p1_1M.hex", 164933),
        ("sniffle_cc1352p7.hex", 164385), ("sniffle_cc1352p7_1M.hex", 164385),
        ("sniffle_cc1352r1.hex", 163763), ("sniffle_cc1354p10.hex", 172059),
        ("sniffle_cc2651p3.hex", 160425), ("sniffle_cc2652r1.hex", 163763),
        ("sniffle_cc2652r7.hex", 163186), ("sniffle_cc2652rb.hex", 177091),
        ("sniffle_cc2652rb_1M.hex", 177091))),
    "zstack_coordinator": Release(
        "Koenkk/Z-Stack-firmware", "Z-Stack_3.x.0_coordinator_20250321", "2025-07-10T13:23:39Z", (
            ("CC1352P2_CC2652P_launchpad_coordinator_20250321.zip", 213780),
            ("CC1352P2_CC2652P_other_coordinator_20250321.zip", 213772),
            ("CC1352P7_coordinator_20250321.zip", 213573),
            ("CC2652R7_coordinator_20250321.zip", 213216),
            ("CC2652RB_coordinator_20250321.zip", 216861),
            ("CC2652R_coordinator_20250321.zip", 213585))),
    "catsniffer": Release(
        "ElectronicCats/CatSniffer-Firmware", "v3.1.0.1", "2026-09-04T00:41:13Z", (
            ("airtag_scanner_CC1352P_7.hex", 281270), ("airtag_spoofer_CC1352P_7.hex", 288928),
            ("board_release.json", 208), ("catsniffer-v3.1.0.1.uf2", 171008),
            ("SHA256SUMS.txt", 827), ("sniffer_fw_Catsniffer_v2.x_p1.hex", 103656),
            ("sniffer_fw_Catsniffer_v3.x.hex", 133616))),
    "mayhem": Release("portapack-mayhem/mayhem-firmware", "v2.4.0", "2026-03-24T09:54:49Z", (
        ("COPY_TO_SDCARD_hackrf_mayhem_v2.4.0-no-world-map.zip", 209974768),
        ("COPY_TO_SDCARD_hackrf_mayhem_v2.4.0.zip", 572887610),
        ("COPY_TO_SDCARD_hpro_mayhem_v2.4.0-no-world-map.zip", 210399807),
        ("COPY_TO_SDCARD_hpro_mayhem_v2.4.0.zip", 573312649),
        ("COPY_TO_SDCARD_portarf_mayhem_v2.4.0-no-world-map.zip", 209978213),
        ("COPY_TO_SDCARD_portarf_mayhem_v2.4.0.zip", 572891055),
        ("FIRMWARE_mayhem_v2.4.0.zip", 8434462),
        ("OCI_hackrf_mayhem_v2.4.0.ppfw.tar", 2560000),
        ("OCI_hpro_mayhem_v2.4.0.ppfw.tar", 5703680),
        ("OCI_portarf_mayhem_v2.4.0.ppfw.tar", 3614720))),
    "whad_butterfly": Release("whad-team/butterfly", "v1.1.6", "2026-10-12T07:05:49Z", (
        ("butterfly-fwupgrade.zip", 162696), ("butterfly-mdk-connectkit-fwupgrade.uf2", 384000),
        ("butterfly-mdk-connectkit.hex", 539638), ("butterfly-mdk-fwupgrade.uf2", 384000),
        ("butterfly-mdk.hex", 539638), ("butterfly.hex", 456092))),
    "rnode_nrf": Release("markqvist/RNode_Firmware", "1.86", "2026-04-24T08:52:27Z", (
        ("console_image.bin", 1966080), ("release.json", 3118),
        *((f"rnode_firmware_{board}.zip", _RNODE_NRF_SIZES.get(board))
          for board in _RNODE_BOARDS))),
}


def served(pid: str, made: dict) -> dict:
    """What GitHub answers at each address for the latest release of *pid*: the release, as
    the API lists it, and the bytes of each file in *made* (a name and its bytes)."""
    release = RELEASES[pid]
    listed = []
    for name, size in release.files:
        if name in made:
            listed.append(asset(name, made[name], repo=release.repo, tag=release.tag,
                                updated_at=release.published))
        else:
            listed.append(asset(name, repo=release.repo, tag=release.tag,
                                updated_at=release.published, size=size, digest=None))
    answer = {"tag_name": release.tag, "published_at": release.published, "assets": listed}
    return {release.api_url: json.dumps(answer).encode(),
            **{release.address(name): content for name, content in made.items()}}
