from src.ui.qt.link_strip import link_strip_render


def test_stale_link_renders_muted():
    link = {"tier": "wifi", "rssi": -42, "up": True}
    fresh = link_strip_render(link, stale=False)
    assert fresh.visible and "Wi-Fi" in fresh.text and "stale" not in fresh.text
    stale = link_strip_render(link, stale=True)
    assert stale.visible and "stale" in stale.text
