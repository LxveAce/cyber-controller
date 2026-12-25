from __future__ import annotations


def test_the_app_finds_no_port_either():
    from src.core import device_detect

    assert device_detect.enumerate_ports() == []
