"""Link state, polling and stream limits use the merged Device.link record. A tier change can
arrive before the next full link report.
"""
from __future__ import annotations

from src.core.node_link import (
    POLL_BASE_MS,
    POLL_THROTTLED_MS,
    poll_interval_ms,
    stream_blocked,
)


def test_no_link_polls_at_base():
    assert poll_interval_ms({}) == POLL_BASE_MS


def test_wifi_and_espnow_poll_at_base():
    assert poll_interval_ms({"tier": "wifi"}) == POLL_BASE_MS
    assert poll_interval_ms({"tier": "espnow"}) == POLL_BASE_MS


def test_lora_link_throttles_the_poll():
    assert poll_interval_ms({"tier": "lora"}) == POLL_THROTTLED_MS


def test_compact_mode_throttles_even_on_an_odd_tier():
    # The firmware's explicit "I'm bandwidth-constrained" signal throttles regardless of tier.
    assert poll_interval_ms({"tier": "espnow", "mode": "compact"}) == POLL_THROTTLED_MS


def test_failover_to_lora_throttles_immediately():
    assert poll_interval_ms({"link_event": "tier", "tier": "wifi", "to": "lora"}) == POLL_THROTTLED_MS


def test_poll_interval_honours_custom_bounds():
    assert poll_interval_ms({"tier": "lora"}, base_ms=1000, throttled_ms=30000) == 30000
    assert poll_interval_ms({"tier": "wifi"}, base_ms=1000, throttled_ms=30000) == 1000


def test_stream_allowed_off_a_relay_and_on_wifi():
    assert stream_blocked({}) is False
    assert stream_blocked({"tier": "wifi"}) is False
    assert stream_blocked({"tier": "espnow"}) is False


def test_stream_blocked_on_lora_and_compact():
    assert stream_blocked({"tier": "lora"}) is True
    assert stream_blocked({"tier": "wifi", "mode": "compact"}) is True
    assert stream_blocked({"link_event": "tier", "to": "lora"}) is True
