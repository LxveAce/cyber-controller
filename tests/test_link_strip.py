"""Link state, polling and stream limits use the merged Device.link record. A tier change can
arrive before the next full link report.
"""
from __future__ import annotations

from src.ui.qt.link_strip import link_strip_render


def test_no_link_hides_the_strip():
    view = link_strip_render({})
    assert view.visible is False
    assert view.text == ""


def test_non_dict_link_hides_the_strip():
    # A malformed value must never raise or show a stale strip.
    assert link_strip_render(None).visible is False  # type: ignore[arg-type]


def test_wifi_link_is_green_and_labelled():
    view = link_strip_render({"link_event": "link", "tier": "wifi", "rssi": -42, "up": True})
    assert view.visible is True
    assert "Wi-Fi" in view.text
    assert "-42 dBm" in view.text
    assert view.color == "#3fb950"


def test_lora_link_is_blue_and_shows_data_rate():
    view = link_strip_render({
        "link_event": "link", "tier": "lora", "rssi": -104, "snr": -7,
        "dr": "sf9bw125", "latency_ms": 620, "up": True, "peer": "nodeA", "role": "relay",
    })
    assert "LoRa" in view.text
    assert "sf9bw125" in view.text
    assert "620 ms" in view.text
    assert "relay > nodeA" in view.text
    assert view.color == "#58a6ff"


def test_down_link_renders_red_and_says_down():
    view = link_strip_render({"link_event": "link", "tier": "lora", "up": False})
    assert "DOWN" in view.text
    assert view.color == "#f85149"


def test_failover_frame_shows_arrow_and_tracks_new_tier():
    # A tier frame supplies only to=. The merged tier= field may still describe the previous link.
    view = link_strip_render({"link_event": "tier", "tier": "wifi", "from": "wifi",
                              "to": "lora", "reason": "rssi"})
    assert "⇄ Wi-Fi -> LoRa (rssi)" in view.text
    assert view.color == "#58a6ff"


def test_unknown_tier_renders_verbatim_muted():
    view = link_strip_render({"link_event": "link", "tier": "starlink"})
    assert "starlink" in view.text
    assert view.color == "#8b949e"
