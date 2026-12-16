import pytest

from src.core.toolkit.board_sources import board_references

_PINOUTS = (
    "https://github.com/valleytechsolutions/black-wire-pinouts/blob/"
    "c74040348e3dfbc0fb4f99bc94ddc41c3194fdea/boards/m5stack/"
)
_GUIDE = (
    "https://github.com/valleytechsolutions/BWM-Technical-Reference-Guide/blob/"
    "8262dee69f1f2175eecc481ca49598b6163dff73/data/library-source.json"
)


@pytest.fixture(autouse=True)
def no_link_opening(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("Board lookup tried to open a link")

    monkeypatch.setattr("webbrowser.open", fail)
    monkeypatch.setattr("urllib.request.urlopen", fail)


@pytest.mark.parametrize(
    ("board", "revision", "record"),
    [
        ("Cardputer", "K132", "source-collection/cardputer--dc0288bf"),
        ("Cardputer", "K132-V11", "esp32-s3/cardputer-v1-1--084cf66d"),
        ("Cardputer v1.1", "K132-V11", "esp32-s3/cardputer-v1-1--084cf66d"),
        ("Cardputer-ADV", "K132-Adv", "esp32-s3/cardputer-adv--52772803"),
        ("Cardputer ADV", "K132-ADV", "esp32-s3/cardputer-adv--52772803"),
        ("Cardputer Zero", "C154-V1", "raspberry-pi-cm0/cardputerzero--f53c0029"),
    ],
)
def test_exact_record_and_guide_provenance(board, revision, record):
    result = board_references("M5Stack", board, revision)
    assert not result.mismatch
    pinouts, guide = result.links
    assert pinouts.url == f"{_PINOUTS}{record}/README.md"
    assert "Black Wire Pinouts" in pinouts.label
    assert revision.lower() in pinouts.label.lower()
    assert "CC BY 4.0" in pinouts.attribution
    assert guide.url == _GUIDE
    assert "BWM Technical Reference Guide" in guide.label
    assert "MIT" in guide.attribution
    for link in result.links:
        assert "Kal" in link.attribution
        assert "Valleytech Solutions" in link.attribution


@pytest.mark.parametrize("revision", ["C154-V1", "C154", "C154-B", "C155", "C155-B"])
def test_zero_lists_the_selected_revision_on_its_shared_record(revision):
    result = board_references("M5Stack", "CardputerZero", revision)
    page, _ = result.links
    assert page.url == _PINOUTS + "raspberry-pi-cm0/cardputerzero--f53c0029/README.md"
    assert revision in page.label


@pytest.mark.parametrize(
    ("manufacturer", "board", "revision", "reason"),
    [
        ("Other", "Cardputer", "K132", "manufacturer"),
        ("M5Stac\N{KELVIN SIGN}", "Cardputer", "K132", "manufacturer"),
        ("M5Stack", "Cardputer Plus", "K132", "board"),
        ("M5Stack", "Cardputer", "", "revision"),
        ("M5Stack", "Cardputer", "K132-V12", "revision"),
        ("M5Stack", "Cardputer", "\N{KELVIN SIGN}132", "revision"),
        ("M5Stack", "Cardputer v1.1", "K132", "revision"),
        ("M5Stack", "Cardputer-Adv", "C154", "revision"),
        ("M5Stack", "CardputerZero", "K132-Adv", "revision"),
        ("M5Stack", "CardputerZero", "C155-A", "revision"),
        ("M5Stack", "CardputerZero", "C154/C155", "revision"),
        ("M5Stack", "https://example.invalid/Cardputer", "K132", "board"),
        ("M5Stack", "Cardputer", "K132?url=https://example.invalid", "revision"),
    ],
)
def test_uncertain_or_untrusted_input_has_no_fallback(manufacturer, board, revision, reason):
    result = board_references(manufacturer, board, revision)
    assert result.links == ()
    assert reason in result.mismatch.lower()
    assert "https://" not in result.mismatch
