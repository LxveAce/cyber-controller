import json

import pytest

from src.core.toolkit.tunnel_session import (
    MAX_LINE_BYTES,
    MAX_SESSION_BYTES,
    review_tunnel_session,
)


WIO = "Seeed Studio Wio Tracker L2 Pro"
HELTEC = "Heltec V4-R8 Expansion V2"
CARDPUTER = "Cardputer ADV + LoRa-1262 U214"
PRIVATE = "private-test-message"


def record(kind, seq, **fields):
    row = dict(
        schema=1, type=kind, session="badc0ffe", seq=seq, monotonic_ms=100 * seq,
        capture_mode="wardriver", utc=None, utc_age_ms=None, timestamp_basis="gnss_latest_sentence",
        gps=dict(valid=False, lat=None, lon=None, alt_m=None, sats=0, hdop=None, age_ms=None),
    )
    if kind in ("session_start", "session_end"):
        row.update(board=WIO, firmware="0.6.1", counts=dict(
            ingress_drops=0, log_drops=0, radio_errors=0, storage_errors=0,
            flush_max_ms=0, ui_skips=0,
        ))
    if kind == "session_end":
        row["lora_coverage"] = dict(
            meshtastic_listen_ms=15, meshcore_listen_ms=0, meshtastic_received=0,
            meshcore_received=0, switches=0, hop_deferrals=0, hop_timeouts=0,
            hop_interruptions=0,
        )
    row.update(fields)
    return row


def jsonl(*rows):
    return b"".join(json.dumps(row).encode() + b"\n" for row in rows)


@pytest.mark.parametrize("board,variant", [
    (WIO, "Wio Tracker L2 Pro"),
    (HELTEC, "Heltec V4-R8"),
    (CARDPUTER, "Cardputer ADV"),
])
@pytest.mark.parametrize("mode", ["wardriver", "recon"])
def test_quiet_session_uses_recorded_board_and_counter_baseline(board, variant, mode):
    start = record("session_start", 1, board=board, capture_mode=mode)
    end = record("session_end", 2, board=board, capture_mode=mode)
    for row in (start, end):
        row["counts"].update(storage_errors=1, log_drops=5, ingress_drops=3, radio_errors=2)
    end["counts"].update(ui_skips=7, flush_max_ms=22)
    data = jsonl(start, end)
    review = review_tunnel_session(data, board_label=variant)
    assert review.status == "quiet"
    assert review.variant == variant and review.recorded_board == board
    assert review.label_matches is True
    assert (review.schema, review.firmware, review.capture_mode) == (1, "0.6.1", mode)
    assert review.start_counts.log_drops == review.end_counts.log_drops == 5
    assert review.first_damaged_record is None and not review.reasons
    assert review_tunnel_session(data).label_matches is None
    mismatch = review_tunnel_session(data, board_label=PRIVATE)
    assert mismatch.label_matches is False and mismatch.variant == variant
    assert PRIVATE not in repr(mismatch)


def test_counts_observations_without_returning_identifiers_or_messages():
    wifi = dict(wifi_frame=False, bssid="02:00:00:00:00:01", ssid=PRIVATE, channel=2,
                frequency_mhz=2417, security="open", timestamp_basis="scan_result_delivery", rssi=-60)
    ble = dict(name=PRIVATE, address="02:00:00:00:00:02", address_type="random", rssi=-42,
               original_len=3, captured_len=2, payload_hex="abcd", payload_truncated=True)
    lora = dict(length=2, original_len=2, raw_hex="cafe", decoder_version=2, rssi=-90,
                decoded={"text": PRIVATE}, frequency_mhz=915, bandwidth_khz=125,
                spreading_factor=9, coding_rate_denominator=5, sync_word=1, preamble_symbols=8,
                profile=PRIVATE, lna=False, snr=5, crc_status="not_reported",
                payload_status="decoded", classification="meshtastic", truncated=False)
    end = record("session_end", 5)
    end["lora_coverage"]["meshtastic_received"] = 1
    data = jsonl(record("session_start", 1), record("wifi", 2, wifi=wifi),
                 record("ble", 3, ble=ble), record("lora", 4, lora=lora), end)
    review = review_tunnel_session(data)
    assert review.status == "observations"
    assert (review.wifi, review.ble, review.lora, review.lora_received) == (1, 1, 1, 1)
    for value in (PRIVATE, "badc0ffe", "cafe", "abcd", "02:00:00"):
        assert value not in repr(review)


@pytest.mark.parametrize("counter,reason", [
    ("ingress_drops", "incoming"), ("log_drops", "log records"),
    ("storage_errors", "Storage"), ("radio_errors", "Radio"),
])
def test_loss_despite_contiguous_markers(counter, reason):
    end = record("session_end", 2)
    end["counts"][counter] = 1
    review = review_tunnel_session(jsonl(record("session_start", 1), end))
    assert review.status == "uncertain" and reason in review.reasons[0]
    assert review.first_damaged_record is None
    assert review.end_counts is not None


def test_counter_regression_and_receive_mismatch_are_both_reported():
    start, end = record("session_start", 1), record("session_end", 2)
    start["counts"]["storage_errors"] = 2
    end["lora_coverage"]["meshcore_received"] = 3
    review = review_tunnel_session(jsonl(start, end))
    assert review.status == "uncertain" and review.lora_received == 3
    assert "backwards" in review.reasons[0] and "receive total" in review.reasons[1]


def test_final_write_failure_is_separate_from_the_serialized_counters():
    data = jsonl(record("session_start", 1), record("session_end", 2))
    assert review_tunnel_session(data).status == "quiet"
    review = review_tunnel_session(data, write_failure_reported=True)
    assert review.status == "uncertain" and "write failure" in review.reasons[0]
    assert review.start_counts.storage_errors == review.end_counts.storage_errors == 0
    assert review.first_damaged_record is None


@pytest.mark.parametrize("changes,reason", [
    ({"board": HELTEC}, "board"), ({"schema": 2}, "schema"),
    ({"schema": True}, "schema"), ({"firmware": PRIVATE}, "firmware"),
    ({"seq": 3}, "sequence"), ({"seq": 2.0}, "sequence"),
    ({"session": "baadf00d"}, "identifier"), ({"capture_mode": "recon"}, "mode"),
    ({"type": "session_start"}, "type"), ({"type": []}, "type"),
    ({"counts": {}}, "counters"), ({"lora_coverage": None}, "coverage"),
    ({"gps": {}}, "GPS"), ({"monotonic_ms": False}, "time"),
    ({"wifi": {"ssid": PRIVATE}}, "type"), ({"timestamp_basis": PRIVATE}, "time"),
    ({"utc_age_ms": -1}, "UTC"),
])
def test_broken_end_never_proves_quiet(changes, reason):
    end = record("session_end", 2)
    end.update(changes)
    review = review_tunnel_session(jsonl(record("session_start", 1), end))
    assert review.status == "uncertain" and review.end_counts is None
    assert review.first_damaged_record == 2 and reason in review.reasons[0]
    assert PRIVATE not in repr(review)


@pytest.mark.parametrize("bad", [True, -1, 1.0, 2**32, PRIVATE])
def test_invalid_counter_is_not_zero(bad):
    end = record("session_end", 2)
    end["counts"]["log_drops"] = bad
    review = review_tunnel_session(jsonl(record("session_start", 1), end))
    assert review.first_damaged_record == 2 and "counters" in review.reasons[0]
    assert PRIVATE not in repr(review)


def test_location_damage_only_reports_the_record_number_and_reason():
    start = record("session_start", 1)
    start["gps"].update(valid=True, age_ms=0, lat=1.25, lon=2.5)
    end = record("session_end", 2)
    end["gps"].update(valid=True, age_ms=2, lat=PRIVATE, lon=2.5)
    review = review_tunnel_session(jsonl(start, end))
    assert review.first_damaged_record == 2 and "GPS" in review.reasons[0]
    assert PRIVATE not in repr(review) and "1.25" not in repr(review)


def test_interruption_differs_from_torn_tail_and_extra_data():
    start, end = jsonl(record("session_start", 1)), jsonl(record("session_end", 2))
    missing = review_tunnel_session(start)
    assert missing.status == "uncertain" and missing.first_damaged_record is None
    assert "Missing session end" in missing.reasons[0]
    for tail in (end[:-1], end[:15]):
        torn = review_tunnel_session(start + tail)
        assert torn.status == "uncertain" and torn.first_damaged_record == 2
        assert "Torn tail" in torn.reasons[0] and torn.end_counts is None
    extra = review_tunnel_session(start + end + start)
    assert extra.status == "uncertain" and extra.first_damaged_record == 3
    assert "after" in extra.reasons[0]


@pytest.mark.parametrize("changes", [
    {"board": "Wio Tracker L2 Pro"}, {"board": None}, {"board": PRIVATE},
    {"schema": 0}, {"firmware": "0.6.2"}, {"session": "00000000"},
    {"type": "session_end"}, {"seq": True}, {"capture_mode": PRIVATE},
])
def test_label_cannot_rescue_an_unsupported_start(changes):
    start = record("session_start", 1)
    start.update(changes)
    review = review_tunnel_session(jsonl(start), board_label=WIO)
    assert review.status == "refused" and review.first_damaged_record == 1
    assert review.recorded_board is review.variant is review.label_matches is None
    assert review.reasons and PRIVATE not in repr(review)


@pytest.mark.parametrize("bad", [
    b'{"text":"private-test-message",}\n', b'{"a":0,"a":1}\n', b'\xff\n', b"null\n",
    b'{"x":NaN}\n', b'{"x":1e999}\n', b"[" * 3000 + b"]" * 3000 + b"\n",
    jsonl(record("lora", 3, lora={"decoder_version": 3, "rssi": -50})),
    jsonl(record("ble", 3, ble={"rssi": -50, "captured_len": 2, "payload_hex": "ff"})),
])
def test_first_damage_stops_counting_and_keeps_errors_private(bad):
    frame = dict(wifi_frame=True, tx_address="02:00:00:00:00:03", raw_frame_hex="abcd",
                 original_len=2, captured_len=2, rssi=-44, ssid=PRIVATE, channel=1,
                 frequency_mhz=2412, security="", timestamp_basis="packet_callback", frame_truncated=False)
    prefix = jsonl(record("session_start", 1), record("wifi", 2, wifi=frame))
    review = review_tunnel_session(prefix + bad + b"broken\n" + jsonl(record("session_end", 5)))
    assert review.status == "uncertain" and review.first_damaged_record == 3
    assert review.wifi == 1 and review.ble == review.lora == 0 and review.end_counts is None
    assert PRIVATE not in repr(review)


def test_file_and_line_bounds():
    start, end = jsonl(record("session_start", 1)), jsonl(record("session_end", 2))
    full_line = end[:-1].ljust(MAX_LINE_BYTES - 1) + b"\n"
    assert review_tunnel_session(start + full_line).status == "quiet"
    oversized = review_tunnel_session(start + b" " + full_line)
    assert oversized.first_damaged_record == 2 and "line limit" in oversized.reasons[0]
    for data in (b"", b"x" * (MAX_SESSION_BYTES + 1)):
        refused = review_tunnel_session(data)
        assert refused.status == "refused" and refused.reasons
