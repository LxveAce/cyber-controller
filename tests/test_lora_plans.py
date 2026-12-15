import pytest

from src.core.lora.lorawan import OperatorTracker, recognize
from src.core.lora.plans import ListeningPlan, airtime_s, plan_for


def test_regional_turn_order_and_optional_uplink_channel():
    for country, frequencies in {
        "US": [906875000, 910525000, 903900000],
        "DE": [869525000, 869618000, 868100000],
        "AU": [919875000, 915800000, 916800000],
        "NZ": [919875000, 917375000, 916800000],
        "KR": [922875000, 922100000],
        "BR": [903875000, 923125000, 916800000],
    }.items():
        turns = plan_for(country, ["all", "lorawan"])
        assert [turn["freq_hz"] for turn in turns] == frequencies
        assert all(turn["dwell_s"] == 30 for turn in turns)
        assert turns[-1]["network"] == "lorawan"
    assert plan_for("BR", ["meshcore"])[0]["receive_only"]


def test_preset_selection_requires_a_usable_default_plan():
    turbo, = plan_for("CA", ["longturbo"])
    assert (turbo["freq_hz"], turbo["bw_hz"], turbo["cr"], turbo["dwell_s"]) == (
        908750000, 500000, 8, 0,
    )
    assert plan_for("GB", ["longturbo"]) == plan_for("GB", [])
    assert [p["label"] for p in plan_for("GB", [])] == ["LongFast", "Public"]
    for country in ("", "01", "JP", "TW", "IN"):
        assert plan_for(country, ["longturbo", "lorawan"]) == []


def test_replan_preserves_the_turn_and_its_deadline_when_possible():
    plan = ListeningPlan()
    assert plan.replan(plan_for("US", []), 0)["label"] == "LongFast"
    assert plan.current(30)["label"] == "Public"
    assert plan.replan(plan_for("US", ["lorawan"]), 50)["label"] == "Public"
    assert plan.current(60)["label"] == "LoRaWAN"
    assert plan.replan(plan_for("GB", []), 65)["label"] == "LongFast"
    assert plan.current(94)["label"] == "LongFast"
    plan.replan(plan_for("GB", ["meshcore"]), 95)
    assert plan.current(1000)["label"] == "Public"


def test_explicit_header_airtime_with_crc():
    assert airtime_s(20, 7, 125000, 5, 8) == pytest.approx(0.056576)
    assert airtime_s(20, 11, 250000, 5, 16) == pytest.approx(0.395264)
    assert airtime_s(22, 12, 125000, 5, 8) == pytest.approx(1.482752)
    assert airtime_s(22, 12, 256000, 5, 8) == pytest.approx(0.644)


def _frame(dev_addr, header=0x40, control=0):
    return bytes([header]) + dev_addr.to_bytes(4, "little") + bytes([control]) + bytes(6)


def test_operator_prefixes_and_synthetic_addresses():
    for address, net_id, name, exact in (
        (0x27FFFFFF, "000013", "The Things Network", True),
        (0x78000001, "00003C", "Helium", True),
        (0xE005FFFF, "600002", "Netmore", False),
        (0xFC000801, "C00002", "ResIOT", False),
        (0xFE00107F, "E00020", "Techtenna b.v.", False),
    ):
        hit = recognize(_frame(address))
        assert (hit["net_id"], hit["operator"], hit["exact"]) == (net_id, name, exact)
    assert recognize(_frame(0x78000001))["address"] == "02:4C:57:00:00:3C"


def test_rejects_invalid_headers_unknown_and_experimental_prefixes():
    options = _frame(0x26000000, 0x80, 0xF2)
    assert recognize(options + bytes(2))["uplink"]
    assert recognize(options + bytes(1)) is None
    assert recognize(bytes(11)) is None
    for header in (0, 0x41, 0xC0):
        assert recognize(_frame(0x26000000, header)) is None
    for address in (0, 0x02000000, 0x0A000000):
        assert recognize(_frame(address)) is None


def test_operator_confirmation_uses_recent_sightings_per_network():
    tracker = OperatorTracker()
    down = _frame(0x26000001, 0x60)
    assert tracker.observe(down, -80, 0) is None
    assert tracker.observe(down, -80, 3601) is None
    assert tracker.observe(_frame(0x27000002, 0xA0), -150, 3602)["rssi"] == -127
    assert tracker.observe(down, None, 9000)["rssi"] is None
    assert tracker.observe(_frame(0x78000001), 1, 9001)["rssi"] == 0
