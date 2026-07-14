"""Run parser timing checks in subprocesses so a stalled match cannot hang the suite."""
from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest


def _repo_root() -> str:
    return str(pathlib.Path(__file__).resolve().parents[1])


# (module, class, matching prefix that starts the regex but never reaches the delimiter)
_CASES = [
    ("flipper", "FlipperProtocol", "NFC: Type: A"),
    ("marauder", "MarauderProtocol", "AP: A"),
    ("bw16", "BW16Protocol", "0: A"),
]

# Keep whitespace inside the line because the Flipper parser strips trailing spaces.
_SNIPPET = (
    "import sys; sys.path.insert(0, r'{root}')\n"
    "from src.protocols.{mod} import {cls}\n"
    "bad = '{prefix}' + ' ' * 100000 + 'Z'\n"
    "{cls}().parse_line(bad)\n"
    "print('DONE')\n"
)


@pytest.mark.parametrize("mod,cls,prefix", _CASES)
def test_parser_redos_bounded_killable_subprocess(mod, cls, prefix):
    root = _repo_root()
    code = _SNIPPET.format(root=root, mod=mod, cls=cls, prefix=prefix)
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code], cwd=root,
            capture_output=True, text=True, timeout=6,
        )
    except subprocess.TimeoutExpired:
        raise AssertionError(
            f"{mod}.parse_line did not terminate on a ~100 KiB pathological line within 6s "
            f"(HEAD: O(n^2) regex backtracking -> serial-reader thread DoS)",
        )
    assert proc.returncode == 0, f"child failed: {proc.stderr}"
    assert "DONE" in proc.stdout


def test_legit_lines_still_parse():
    from src.protocols.bw16 import BW16Protocol
    from src.protocols.flipper import FlipperProtocol
    from src.protocols.marauder import MarauderProtocol

    nfc = FlipperProtocol().parse_line(
        "NFC: Type: Mifare Classic 1K | UID: 04:AB:CD:EF | ATQA: 0004 | SAK: 08")
    assert nfc is not None and nfc.data["nfc_type"] == "Mifare Classic 1K"
    assert nfc.data["sak"] == "08"

    bt = FlipperProtocol().parse_line("BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF | RSSI: -55")
    assert bt is not None and bt.data["name"] == "MyDevice"

    ap = MarauderProtocol().parse_line("AP: MyNet BSSID: aa:bb:cc:dd:ee:ff Ch: 6 RSSI: -42")
    assert ap is not None and ap.data["ssid"] == "MyNet" and ap.data["channel"] == 6

    vamp = BW16Protocol().parse_line("0: KashPatels007 (CH 1, RSSI -42)")
    assert vamp is not None and vamp.data["ssid"] == "KashPatels007" and vamp.data["channel"] == 1

    brack = BW16Protocol().parse_line("[0] MySSID  ch:6  -42dBm  AA:BB:CC:DD:EE:FF")
    assert brack is not None and brack.data["ssid"] == "MySSID"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
