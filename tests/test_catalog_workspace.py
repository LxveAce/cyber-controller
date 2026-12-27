"""Offline coverage of public IEEE prefixes using synthetic device suffixes."""

from collections import Counter

import pytest

from src.core import oui
from src.core.alerts import categories
from src.core.alerts.classify import classify_ble, classify_wifi
from src.core.field.observation import Observation
from src.core.field.source import SourceRef

CASES = {
    "absent": (
        "14BA88 201300 202C05 28E888 3491F0 38F25D 4C6905 60F620 B0FF0D B83532 BC516C C819D8"
        " C8A162 E40540"
    ),
    "ambiguous": (
        "00037F 00047D 001885 001A7D 001F92 00BF15 00E04C 00F48D 083A88 0CBF15 145AFC 14B5CD"
        " 18B430 24B2B9 2824FF 28EA5B 34D270 384712 3C9180 4CCC34 5800E3 588E81 5C93A2 6099D1"
        " 641666 646E69 6837E9 700894 70C94E 744CA1 803049 80AA1C 8C1D55 9035EA 940853 985949"
        " 98D331 98DA92 9C2F9D A4C138 B81EA4 B8D7AF B8E28C C03532 D03957 D8F3BC E00AF6 E04F43"
        " E4AAEA E8D0FC EC1BBD F0272D F46ADD F85128 FC65DE FCDB21"
    ),
    "axon": "0025DF",
    "camera": (
        "000131 0002D1 0003C5 000463 000918 0013E2 0016B2 001BD8 001F4F 001F54 002542 00407F"
        " 00408C 00651E 00BC99 040312 044169 045747 04EECD 083BC1 085411 08A189 08CC81 08EDED"
        " 0C75D2 0CA64C 1012FB 14A78B 1868CB 188025 20BBBC 240F9B 2428FD 2432AE 244845 24526A"
        " 2474F7 24B105 2857BE 2C4205 2CA59C 2CAA8E 30DDAA 340962 34C6DD 38AF29 3C1BF8 3CA070"
        " 3CDA6D 3CE36B 3CEF8C 407AA4 40ACBF 40B570 4419B6 4427F3 4447CC 44A642 44B423 486264"
        " 48785B 48EA63 4C11BF 4C1F86 4C62DF 4C99E8 4CBD8F 4CF5DC 50DF95 50E538 548C81 54C415"
        " 54D60D 5803FB 5850ED 5870C6 588FCF 58A748 5C345B 5CF51A 607EA4 64244D 64DB8B 64F2FB"
        " 64FD29 686DBC 6C1C71 6CF17E 701AD5 70AD43 70E46E 741348 743FC2 74AB93 74C929 78A6A0"
        " 78C1AE 78DF72 7C78B2 80482C 80489F 807C62 80BEAF 80F5AE 849459 849A40 88263F 88DE39"
        " 8C22D2 8CE748 8CE9B4 9002A9 94E1AC 94EC13 94F827 988B0A 989DE5 98DF82 98F112 98F9CC"
        " 9C1463 9C8ECD A06032 A0BD1D A0FF0C A41162 A41437 A42902 A44BD9 A4A459 A4D5C2 A8CA87"
        " AC04AA AC1C26 ACB92F ACCB51 ACCC8E B4101C B44C3B B4A382 B859C8 B88880 B8A44F BC2978"
        " BC325F BC51FE BC5E33 BC9B5E BCAD28 BCBAC2 C0395A C0517E C056E3 C06DED C42F90 C47905"
        " C4AAC4 C8A702 CC13F3 D03F27 D42DC5 D43260 D4430E D4D919 D4E853 D89685 DC07F8 DCD26A"
        " E02EFE E0508B E0A700 E0BAAD E0CA3C E0DF13 E4246C E43022 E4D58B E4E66C E82725 E8A0ED"
        " EC71DB EC97E0 ECA971 ECC89C F074C1 F0C88B F47018 F4B1C2 F4DD9E F84DFC F8CE07 FC2422"
        " FC5F49 FC9C98 FC9FFD FCB69D"
    ),
    "drone": (
        "00121C 00267E 04A85A 0C9AE6 34D262 381D14 481CB9 4C43F6 58B858 60601F 882985 8C5823"
        " 9003B7 903AE6 9C5A8A A0143D E47A2C EC72F7"
    ),
    "flock": "B41E52",
    "listener": (
        "000E58 347E5C 38420B 48A6B8 542A1B 5CAAFD 74CA60 7828CA 804AF2 949F3E B8E937 C43875"
        " F0F6C1 F85C24"
    ),
    "ring": (
        "00B463 187F88 242BD6 343EA4 50E467 54E019 5C475E 649A63 90486C 9C7613 AC9FC3 C4DBAD"
        " CC3BFB"
    ),
    "unmapped": "001D96 0023BD 00A0D8 70B9BB D411D6",
}


COMPARISON = [(prefix, group) for group, keys in CASES.items() for prefix in keys.split()]


def test_registry_coverage():
    assert len(COMPARISON) == len({prefix for prefix, _ in COMPARISON}) == 318
    outcomes = Counter(categories.maker_evidence(p + "123456").outcome for p, _ in COMPARISON)
    assert outcomes == {"matched": 243, "ambiguous": 56, "unknown": 19}


@pytest.mark.parametrize("prefix,group", COMPARISON)
def test_prefix_evidence(prefix, group):
    address = prefix + "123456"
    result = categories.maker_evidence(address)
    hint = categories.maker_hint(address)
    if group != "absent":
        assert result.registration.prefix == prefix
        assert result.registration.organization == oui.lookup_vendor(address)
        assert "IEEE registration" in result.reason and "Wireshark" in result.reason
        assert f"{prefix}/24" in result.reason

    if group == "absent":
        assert result.outcome == "unknown" and result.registration is None
        assert "no registration" in result.reason.lower()
    elif group == "unmapped":
        assert result.outcome == "unknown" and "no family" in result.reason.lower()
    elif group == "ambiguous":
        assert result.outcome == "ambiguous" and "shared" in result.reason.lower()
    else:
        assert result.outcome == "matched" and result.category == group
        assert result.confidence in {"low", "medium"}
        assert "unverified" in result.reason and len(result.reason + "; no payload") <= 160
        assert hint == (group, result.confidence, result.reason)
        return
    assert hint is None and not result.category and result.confidence == "none"


def observation(kind, address, address_type="public"):
    return Observation(
        kind=kind, address=address, address_type=address_type, name="", name_hex=None,
        auth="", auth_raw=None, channel=None, frequency_mhz=None, band="", rssi=None,
        rssi_estimated=False, flags=None, mfgr_id=None, rcois="", heard_at=1.0,
        received_at=1.0, lat=None, lon=None, alt_m=None, accuracy_m=None,
        source=SourceRef("import", "test", via="", hops=None, air=False), session_id=None, seq=None,
    )


@pytest.mark.parametrize("kind,classify", [("wifi", classify_wifi), ("ble", classify_ble)])
def test_address_only_observations(kind, classify):
    for prefix, group in COMPARISON:
        address = bytes.fromhex(prefix + "ABCDEF").hex(":").upper()
        hits = classify(observation(kind, address))
        if group in {"absent", "unmapped", "ambiguous"}:
            assert hits == [], prefix
        else:
            hit, = hits
            assert hit.category == group and hit.confidence in {"low", "medium"}, prefix
            assert f"{prefix}/24" in hit.evidence and "unverified" in hit.evidence
            assert len(hit.evidence) <= 160
        local = f"{int(prefix[:2], 16) | 2:02X}" + address[2:]
        assert classify(observation(kind, local)) == [], local


@pytest.mark.parametrize("address_type", ["random", "", "public"])
def test_ble_requires_a_public_address(address_type):
    hits = classify_ble(observation("ble", "00:25:DF:12:34:56", address_type))
    if address_type == "public":
        assert [(hit.category, hit.confidence) for hit in hits] == [("axon", "medium")]
        assert "unverified" in hits[0].evidence
    else:
        assert hits == []


@pytest.mark.parametrize("address", [
    None, "", "00:25:DF", "00:25:DF:12:34:56:78", "00:25:DF:12:34:56!",
    "zz0025df123456", "02:25:DF:12:34:56", "01:25:DF:12:34:56", "FF:FF:FF:FF:FF:FF",
    "82:6B:F2:12:34:56", "00:00:00:00:00:00",
])
def test_ineligible_addresses_cannot_claim_a_maker(address, monkeypatch):
    def unexpected_lookup():
        pytest.fail("Ineligible address reached the registry")

    monkeypatch.setattr(oui, "_load_table", unexpected_lookup)
    result = categories.maker_evidence(address)
    assert result.outcome == "unknown" and result.reason
    assert result.registration is None and categories.maker_hint(address) is None
    assert oui.normalize_oui(address) is None and oui.lookup_vendor(address) == ""


@pytest.mark.parametrize("address", [
    "0025df123456", "00:25:df:12:34:56", "00-25-DF-12-34-56", "0025.df12.3456", "00 25 df 12 34 56",
])
def test_supported_address_formats(address):
    assert oui.normalize_oui(address) == "0025DF"
    assert categories.maker_hint(address)[:2] == ("axon", "medium")


@pytest.mark.parametrize("organization", [
    "Arlotto Comnet, Inc.", "Sorb Engineering Llc", "Sage Electronic Engineering LLC",
    "Shanghai Dahua Scale Factory", "Avedis Zildjian Company", "Private",
])
def test_similar_or_withheld_names_do_not_vote(monkeypatch, organization):
    monkeypatch.setattr(oui, "_table", {"0025DF": organization})
    assert categories.maker_evidence("0025DF123456").outcome == "unknown"
    assert categories.maker_hint("0025DF123456") is None


def test_most_specific_registration_and_local_provenance(monkeypatch, tmp_path):
    monkeypatch.setattr(oui, "_table", {})
    csv = tmp_path / "registry.csv"
    csv.write_text("MA-L,0025DF,Ring LLC,\n", encoding="utf-8")
    assert oui.load_ieee_csv(csv) == 1
    manuf = tmp_path / "manuf"
    manuf.write_text(
        "00:25:DF:10/28\tGoPro\n00:25:DF:12:30/36\tAmazon\tAmazon Technologies Inc.\n",
        encoding="utf-8",
    )
    assert oui.load_manuf(manuf) == 2
    large = categories.maker_evidence("0025DF223456")
    assert large.category == "ring" and "local CSV" in large.reason
    middle = categories.maker_evidence("0025DF133456")
    assert middle.category == "camera" and "0025DF1/28" in middle.reason
    small = categories.maker_evidence("0025DF123456")
    assert small.outcome == "ambiguous" and "0025DF123/36" in small.reason
    assert "local manuf" in small.reason and "IEEE registration" not in small.reason
    assert oui.lookup_vendor("0025DF123456") == "Amazon Technologies Inc."
    assert categories.maker_hint("0025DF123456") is None


def test_missing_registry(monkeypatch):
    monkeypatch.setattr(oui, "_table", {})
    assert categories.maker_hint("0025DF123456") is None
    result = categories.maker_evidence("0025DF123456")
    assert result.outcome == "unknown" and "unavailable" in result.reason


def test_invalid_manuf_blocks_cannot_create_a_maker_hint(monkeypatch, tmp_path):
    monkeypatch.setattr(oui, "_table", {})
    manuf = tmp_path / "manuf"
    manuf.write_text(
        "00:25:DF:00/25\tGoPro\n00:25:DF/bad\tGoPro\n00:25:DF/24/36\tGoPro\n"
        "00:25:DF:12:34:56\tGoPro\nzz0025DF\tGoPro\n00:25:DF:FF/24\tGoPro\n",
        encoding="utf-8",
    )
    assert oui.load_manuf(manuf) == 0
    assert categories.maker_hint("0025DFABCDEF") is None
