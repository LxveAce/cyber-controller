import pytest

from src.core.toolkit.kalcard_board import kalcard_reference


def test_c5_has_a_published_target_and_a_source_build():
    text = kalcard_reference("C5")
    assert text == kalcard_reference(" xiao esp32-c5 ")
    assert "XIAO ESP32-C5" in text
    assert "published Piglet binary for C5" in text
    assert "C5 source build" in text


@pytest.mark.parametrize("module", ["C6", "S3"])
def test_source_only_modules_never_offer_a_binary(module):
    text = kalcard_reference(module)
    assert text == kalcard_reference(f"XIAO {module}")
    assert text == kalcard_reference(f"XIAO ESP32-{module}")
    assert f"XIAO ESP32-{module}" in text
    assert f"only a Piglet source build for XIAO_ESP32{module}" in text
    assert "C5" not in text
    assert "binary" not in text


@pytest.mark.parametrize("module", [None, "", "  ", "XIAO C3", "C5/C6", "C5.bin"])
def test_unknown_module_explains_why_no_target_was_selected(module):
    text = kalcard_reference(module)
    assert "Unknown module" in text
    assert "does not identify a single XIAO" in text
    assert "C5" not in text
    assert "binary" not in text
    assert "source build" not in text


@pytest.mark.parametrize("module", ["C5", "C6", "S3", "unknown"])
def test_reference_keeps_provenance_limits_and_links_offline(module, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("The reference tried to open a link")

    monkeypatch.setattr("webbrowser.open", forbidden)
    monkeypatch.setattr("urllib.request.urlopen", forbidden)
    monkeypatch.setattr("socket.create_connection", forbidden)
    monkeypatch.setattr("os.startfile", forbidden, raising=False)

    text = kalcard_reference(module)
    assert "KALCARD is a board design" in text
    assert "Piglet firmware separately" in text
    assert "cannot identify the log writer or confirm flash support" in text
    assert "CC BY-NC-SA 4.0" in text
    assert "Firmware rights are unverified" in text
    source = "https://github.com/valleytechsolutions/KALCARD/blob/f2e3b43045fadd39cf6c597b0d4a2ee925f63311"
    assert [word for word in text.split() if "://" in word] == [
        f"{source}/README.md#L36-L49",
        f"{source}/docs/FIRMWARE.md#L1-L15",
        f"{source}/LICENSE",
    ]
