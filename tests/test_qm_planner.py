from collections import Counter
from dataclasses import replace
from time import time

import pytest

from src.core.field.node import NodePlan
from src.core.qmnode.planner import channels_for, countries, masks, plan


def node(key, *caps, **settings):
    return dict(id=key, capabilities=caps, protocol="1", link_state="ready",
                saved=True, **settings)


def test_country_masks():
    for codes, expected in (
        ("01", 0x000001fe),
        ("US CA", 0x1bfffffe),
        ("AU", 0x0bfe3ffe),
        ("BR KR", 0x03effffe),
        ("CN", 0x03e001fe),
        ("GB HK MX TW", 0x03fffffe),
        ("JP", 0x001ffffe),
        ("NZ", 0x0ffffffe),
        ("AT BE BG CH CY CZ DE DK EE ES FI FR GR HR HU IE IN IS IT LI LT LU LV "
         "MT NL NO PL PT RO SE SI SK", 0x0feffffe),
    ):
        for code in codes.split():
            low, high = channels_for(code)
            assert low == list(range(1, 12 if code in ("01", "US") else 14))
            assert masks(low, high) == (0xffe if len(low) == 11 else 0x3ffe, expected)
    assert channels_for() == channels_for("us")
    assert channels_for("XX") == channels_for("01")
    assert masks([], []) == (1, 1)
    assert masks([1, 1], [36, 100, 149, 177]) == (2, 0x10200202)
    with pytest.raises(ValueError):
        masks([], [37])


def test_only_changed_plans_advance():
    nodes = [node("a", "wifi24", "ble", ble_enabled=True),
             node("b", "wifi24", "ble", ble_enabled=False)]
    first = plan(nodes, "US", None, False, {})
    second = plan(nodes[::-1], "US", None, True, first)
    assert second["a"] == replace(first["a"], version=2, ble=True)
    assert second["b"] == first["b"]
    assert NodePlan.from_json(second["a"].to_json()) == second["a"]
    second["a"] = replace(second["a"], version=0xffffffff)
    fallback = plan(nodes, "ZZ", [], True, second)
    for item in fallback.values():
        assert item.country == "01" and 0 < item.version < 0xffffffff
        assert (item.mask24, item.mask5, item.channels) == (1, 1, ())


def test_relay_gets_a_shorter_contiguous_run_and_usb_takes_precedence():
    hub = node("h", is_hub=True)
    usb = node("a", "wifi24", "wifi5")
    air = node("b", "wifi24", "wifi5", role="air", hops=2, last_heard_at=time())
    inactive = [dict(air, id="c", last_heard_at=time() - 60), dict(usb, protocol="2"),
                dict(usb, id="d", saved=False), dict(usb, id="e", link_state="lost")]
    assert plan([air, *inactive], "CA", None, False, {}) == {}
    plans = plan([hub, air, usb, dict(air, id="a"), *inactive], "CA", ["2.4"], True, {})
    assert list(plans) == ["a", "b"]
    assert plans["a"].channels == tuple(range(1, 9))
    assert plans["b"].channels == tuple(range(9, 14))
    assert all(p.mask5 == 1 and not p.ble for p in plans.values())


def test_busy_channels_get_two_distinct_receivers():
    plans = plan([node(k, "wifi24", "wifi5") for k in "abc"], "US", None, False, {})
    low, high = channels_for("US")
    counts = Counter(ch for p in plans.values() for ch in set(p.channels))
    assert counts == Counter(low + high + [1, 6, 11])


def test_block_gets_a_run_and_another_radio_covers_its_gaps():
    fleet = [node("a", "wifi24"), node("b", "wifi24", "wifi5", "block"),
             node("c", "wifi24", "wifi5")]
    plans = plan(fleet, "US", None, False, {})
    low, high = channels_for("US")
    assert Counter(ch for p in plans.values() for ch in p.channels) == Counter(
        low + high + [1, 6, 11])
    assert plans["a"].mask5 == 1
    assert {104, 108} <= set(plans["c"].channels)
    order = [ch for ch in low + high if ch not in (104, 108)]
    block = plans["b"].channels
    start = order.index(block[0])
    assert block == tuple(order[start:start + len(block)])


def test_band_filter_precedes_allocation():
    fleet = [node("a", "wifi24"), node("b", "wifi5"), node("c", "wifi24")]
    plans = plan(fleet, "JP", ["5"], False, {})
    assert plans["a"].channels == plans["c"].channels == ()
    assert plans["b"].channels == tuple(channels_for("JP")[1])
    assert plans["b"].mask24 == 1


def test_every_country_offered_plans_under_its_own_name():
    codes = countries()
    assert codes == tuple(sorted(set(codes))) and {"01", "GB", "US"} <= set(codes)
    assert "UK" not in codes
    for code in codes:
        assert plan([node("a", "wifi24")], code, ["2.4"], False, {})["a"].country == code


def test_a_new_plan_is_numbered_above_the_ones_already_sent():
    fleet = [node("a", "wifi24")]
    assert plan(fleet, "US", None, False, {})["a"].version == 1
    sent = plan(fleet, "US", None, False, {}, after=7)
    assert sent["a"].version == 8
    assert plan(fleet, "US", None, False, sent, after=8) == sent
    assert plan(fleet, "GB", None, False, sent, after=8)["a"].version == 9
