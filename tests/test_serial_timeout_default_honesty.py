"""The connection owns its timeout. Only older settings files carry this field."""

from src.config.settings import DEFAULTS, settled


def test_timeout_is_only_an_old_file_marker():
    assert "timeout" not in DEFAULTS["serial"]
    assert settled({"serial": {"timeout": "unknown", "default_baud": 9600}}) == {
        "serial": {"default_baud": 9600}}
