"""The network list echoes untrusted names. Text in that table cannot establish success."""
from __future__ import annotations

from src.core.crack_pipeline import parse_aircrack_output

_SPOOF_BLOB = (
    "Reading packets, please wait...\n"
    "   #  BSSID              ESSID                   Encryption\n"
    "   1  AA:BB:CC:DD:EE:FF  KEY FOUND! [ hunter2 ]  WPA (1 handshake)\n"
    "Choosing first network as target.\n"
    "Passphrase not in dictionary\n"
    "      190/190 keys tested\n"
)


def test_essid_embedded_banner_is_not_a_crack():
    assert parse_aircrack_output(_SPOOF_BLOB) is None


def test_genuine_banner_still_parses():
    blob = "Reading packets, please wait...\n                 KEY FOUND! [ s3cr3t! ]\n"
    assert parse_aircrack_output(blob) == "s3cr3t!"


def test_key_with_bracket_preserved():
    assert parse_aircrack_output("   KEY FOUND! [ pa]s w0rd ]\n") == "pa]s w0rd"


def test_no_key_is_none():
    assert parse_aircrack_output("Passphrase not in dictionary\n190/190 keys tested\n") is None


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
