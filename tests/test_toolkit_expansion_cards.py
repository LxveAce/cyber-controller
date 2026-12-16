import pytest

from src.core.toolkit.board_sources import board_references
from src.core.toolkit.expansion_cards import expansion_reference


@pytest.fixture(autouse=True)
def no_link_opening(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("Accessory lookup tried to open a link")

    monkeypatch.setattr("webbrowser.open", fail)
    monkeypatch.setattr("urllib.request.urlopen", fail)


@pytest.mark.parametrize(
    ("accessory", "revision", "name", "repository", "commit", "licence", "credit"),
    [
        (
            "PALPack", "", "PALPack", "PALPack",
            "bd19cf0d2848e7c1b2eb7a1006023b215c34d370",
            "CERN-OHL-S-2.0", "Valleytech Custom Solutions",
        ),
        (
            "CardConverter", "1", "CardConverter V1", "CardConverter",
            "560548d80a0b06f56f3e4aad2c0be9474f077011",
            "CC BY-NC-SA 4.0", "Kal",
        ),
        (
            "CardConverter", "2", "CardConverter V2", "CardConverter-V2",
            "bbc936aef3825bd9cc087c377103debb0a2c2447",
            "Custom noncommercial v1", "Valleytech Custom Solutions",
        ),
    ],
)
def test_adv_accessory_and_host_have_separate_sources(
    accessory, revision, name, repository, commit, licence, credit
):
    result = expansion_reference(accessory, "Cardputer ADV", "K132-Adv", revision)
    assert not result.mismatch
    assert result.host_links == board_references("M5Stack", "Cardputer ADV", "K132-Adv").links
    card = result.card
    assert card.name == name
    assert "Cardputer ADV" in card.description
    root = f"https://github.com/valleytechsolutions/{repository}"
    assert card.source.url == f"{root}/tree/{commit}"
    assert card.licence.url == f"{root}/blob/{commit}/LICENSE"
    assert card.licence.label == licence
    assert card.source.attribution == card.licence.attribution
    assert credit in card.source.attribution
    assert set(vars(card)) == {"name", "description", "source", "licence"}
    assert "flash" not in card.description.lower()
    assert "firmware" not in card.description.lower()


def test_palpack_accepts_the_adv_alias_without_an_accessory_revision():
    result = expansion_reference("PALPack", "Cardputer-ADV", "K132-ADV")
    assert result.card.name == "PALPack"
    assert "GPS" in result.card.description


@pytest.mark.parametrize("revision", ["1", "2"])
def test_converter_revision_alias_selects_the_same_card(revision):
    expected = expansion_reference("CardConverter", "Cardputer ADV", "K132-Adv", revision)
    alias = expansion_reference("CardConverter", "Cardputer ADV", "K132-Adv", f"V{revision}")
    assert alias == expected


@pytest.mark.parametrize("host", ["Cardputer Zero", "CardputerZero"])
@pytest.mark.parametrize("code", ["C154-V1", "C154", "C154-B", "C155", "C155-B"])
def test_converter_v2_keeps_the_selected_zero_revision(host, code):
    result = expansion_reference(" cardconverter ", host, code, " v2 ")
    assert not result.mismatch
    assert result.card.name == "CardConverter V2"
    assert "Cardputer Zero" in result.card.description
    assert result.host_links == board_references("M5Stack", host, code).links
    assert code in result.host_links[0].label


@pytest.mark.parametrize(
    ("accessory", "revision", "host", "code", "reason"),
    [
        ("PALPack", "", "Cardputer Zero", "C154", "host"),
        ("CardConverter", "1", "CardputerZero", "C155", "host"),
        ("CardConverter", "2", "Cardputer", "K132", "host"),
        ("CardConverter", "2", "Cardputer v1.1", "K132-V11", "host"),
        ("PALPack", "", "Unknown", "K132-Adv", "board"),
        ("PALPack", "", "CardConverter", "1", "board"),
        ("PALPack", "", "Cardputer ADV", "C154", "revision"),
        ("CardConverter", "2", "Cardputer Zero", "C154/C155", "revision"),
        ("CardConverter", "2", "Cardputer Zero", "", "revision"),
        ("CardConverter", "", "Cardputer Zero", "C154", "revision"),
        ("CardConverter", "1/2", "Cardputer ADV", "K132-Adv", "revision"),
        ("CardConverter", "V1/V2", "Cardputer ADV", "K132-Adv", "revision"),
        ("CardConverter", "3", "Cardputer ADV", "K132-Adv", "revision"),
        ("PALPack", "V", "Cardputer ADV", "K132-Adv", "revision"),
        ("PALPack", "2", "Cardputer ADV", "K132-Adv", "revision"),
        ("https://example.invalid", "", "Cardputer ADV", "K132-Adv", "accessory"),
        ("PALPac\N{KELVIN SIGN}", "", "Cardputer ADV", "K132-Adv", "accessory"),
    ],
)
def test_unconfirmed_pair_returns_only_a_reason(accessory, revision, host, code, reason):
    result = expansion_reference(accessory, host, code, revision)
    assert result.card is None
    assert result.host_links == ()
    assert reason in result.mismatch.lower()
    assert "https://" not in result.mismatch
