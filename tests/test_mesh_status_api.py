"""Tests for the read-only Meshtastic status API, using the ACTUAL snapshot shapes: asdict(MeshNode) raw fields
(no computed hw_model_name/role_label/has_position), the real transport dict {bound,retired,cleanup_pending,
input_lost}, and the config_status envelope. Synthetic dicts + a frozen clock; no app/server/transport/thread.
"""
from __future__ import annotations

import struct
from typing import Any, Dict

import pytest

from src.protocols import meshtastic_proto as mp
from src.protocols.stream_framer import StreamFramer
from src.ui.web.mesh_status_api import build_status, status_for

NOW = 1_000_000  # frozen clock (epoch seconds)
STILL_SENDING = "The node is still sending its settings and its node list."
NOT_READ = ("The app could not read the node's settings and its node list. "
            "Disconnect the node and connect it again.")


def _row(**over: Any) -> Dict[str, Any]:
    # asdict(MeshNode) RAW fields — hw_model/role are ints; hw_model_name/role_label/has_position are @property
    # and are NOT serialised, so they are absent here on purpose.
    row = {"num": 7, "node_id": "!deadbeef", "long_name": "Owner Node", "short_name": "OWN",
           "hw_model": 9, "role": 0, "snr": 6.5, "last_heard": NOW - 30, "battery": 84, "voltage": 4.02,
           "channel_util": 12.0, "air_util_tx": 3.0, "hops_away": 0, "via_mqtt": False, "is_local": True}
    row.update(over)
    return row


def _tp(**over: Any) -> Dict[str, Any]:
    tp = {"bound": True, "retired": False, "cleanup_pending": False, "input_lost": False}
    tp.update(over)
    return tp


def _cfg(**over: Any) -> Dict[str, Any]:
    cfg = {"state": "ready", "inventory_stale": False, "resync_required": False, "reason": None}
    cfg.update(over)
    return cfg


def _snap(**over: Any) -> Dict[str, Any]:
    snap = {"my_node_num": 7, "config_complete": True, "config_status": _cfg(), "retired": False,
            "nodes": [_row()], "bootstrap_status": {"publication_admitted": True},
            "transport_status": _tp(), "last_word_epoch": NOW - 30}
    snap.update(over)
    return snap


def _p(snap):
    return lambda: snap


def _keys_and_strings(obj, out=None):
    out = [] if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.append(str(k)); _keys_and_strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _keys_and_strings(v, out)
    else:
        out.append(str(obj))
    return out


# ── provider / owner availability ──────────────────────────────────────────────────────────────────

def test_provider_error_and_non_dict_are_unavailable():
    def boom():
        raise RuntimeError("x")
    assert build_status(boom, now=NOW)["reason"] == "provider-error"
    assert build_status(lambda: None, now=NOW)["reason"] == "provider-error"


def test_absent_owner_and_neighbor_only_never_substitute():
    assert build_status(_p(_snap(my_node_num=None)), now=NOW)["reason"] == "owner-not-admitted"
    neigh = _snap(my_node_num=7, nodes=[_row(num=99, long_name="Neighbor")])
    assert build_status(_p(neigh), now=NOW) == {"available": False, "reason": "owner-not-admitted",
                                                "message": STILL_SENDING,
                                                "transport": "bound", "read_at_epoch": NOW}


# ── healthy admitted config-ready owner ──────────────────────────────────────────────────────────────

def test_healthy_admitted_ready_owner_is_available_with_real_shapes():
    r = build_status(_p(_snap()), now=NOW)
    assert r["available"] is True
    # name + reported hops ("direct"); hw_model_name/role_label absent from asdict, so never invented.
    assert r["identity"] == {"num": 7, "name": "Owner Node · direct", "node_id": "!00000007",
                             "hardware": "RAK4631"}
    assert r["battery"] == {"state": "percent", "percent": 84, "voltage": 4.02}
    assert "link" not in r                  # a node measures no signal of its own
    assert r["readiness"] == {"config_complete": True, "publication_admitted": True, "transport": "bound"}
    # By the app's clock: when the app last heard from the node, and when it read this.
    assert r["freshness"] == {"last_word_epoch": NOW - 30, "age_s": 30, "read_at_epoch": NOW}


# ── MS-1: real transport dict + admission/config gating WITHHOLDS telemetry ──────────────────────────

@pytest.mark.parametrize("tp,reason", [
    (_tp(retired=True), "transport-uncertain"),  # transport-dict retired -> unhealthy transport
    (_tp(input_lost=True), "transport-uncertain"),
    (_tp(cleanup_pending=True), "transport-uncertain"),
    (_tp(bound=False), "transport-uncertain"),
    ("connected", "transport-uncertain"),        # a bare string (the old fixture shape) is NOT healthy
    (None, "transport-uncertain"),
])
def test_transport_dict_states_withhold_telemetry(tp, reason):
    r = build_status(_p(_snap(transport_status=tp)), now=NOW)
    assert r["available"] is False and r["reason"] == reason
    assert "battery" not in r and "identity" not in r           # telemetry withheld


def test_retired_snapshot_is_unavailable_not_telemetry():
    r = build_status(_p(_snap(retired=True)), now=NOW)
    assert r == {"available": False, "reason": "transport-retired",
                 "message": "The connection to the node has closed.",
                 "transport": "bound", "read_at_epoch": NOW}


def test_unadmitted_withholds_telemetry():
    assert build_status(_p(_snap(bootstrap_status={"publication_admitted": False})), now=NOW)["reason"] == "owner-not-admitted"
    snap = _snap(); del snap["bootstrap_status"]
    assert build_status(_p(snap), now=NOW)["reason"] == "owner-not-admitted"


@pytest.mark.parametrize("over", [
    {"config_complete": False},
    {"config_status": _cfg(inventory_stale=True)},
])
def test_incomplete_or_stale_inventory_withholds_telemetry(over):
    r = build_status(_p(_snap(**over)), now=NOW)
    assert r["available"] is False and r["reason"] == "inventory-not-ready"
    assert r["message"] == STILL_SENDING
    assert "battery" not in r


@pytest.mark.parametrize("over", [
    # The first answer ran past its time, or carried a frame the app could not read: nothing of
    # the node was kept, and the app asks nothing again by itself.
    {"my_node_num": None, "nodes": [], "config_complete": False,
     "config_status": _cfg(state="sync_failed", inventory_stale=True, reason="timeout")},
    {"my_node_num": None, "nodes": [], "config_complete": False,
     "config_status": _cfg(state="sync_failed", inventory_stale=True, reason="malformed")},
    # A node read once, whose later rows did not fit.
    {"config_complete": False, "config_status": _cfg(
        state="sync_failed", inventory_stale=True, reason="capacity", inventory_confirmed=True)},
])
def test_a_read_that_failed_is_not_said_to_be_still_sending(over):
    r = build_status(_p(_snap(**over)), now=NOW)
    assert r == {"available": False, "reason": "settings-not-read", "message": NOT_READ,
                 "transport": "bound", "read_at_epoch": NOW}


@pytest.mark.parametrize("over", [
    {"config_status": _cfg(resync_required=True)},
    {"config_status": _cfg(state="sync_failed", inventory_stale=True, resync_required=True),
     "config_complete": False},
])
def test_a_backend_that_lost_input_asks_to_be_connected_again(over):
    r = build_status(_p(_snap(**over)), now=NOW)
    assert r["available"] is False and r["reason"] == "resync-required"
    assert r["message"] == ("The app lost part of what the node sent. "
                            "Disconnect the node and connect it again.")
    assert "battery" not in r and "identity" not in r


# Each reason with what causes it, in the order the status asks: the app lost input, the
# connection, the read that failed, then the node still sending.
_CAUSES = [
    ("resync-required", {}, {"resync_required": True}),
    ("transport-retired", {"retired": True}, {}),
    ("transport-uncertain", {"transport_status": _tp(bound=False)}, {}),
    ("settings-not-read", {}, {"state": "sync_failed", "inventory_stale": True}),
    ("owner-not-admitted", {"my_node_num": None}, {}),
    ("owner-not-admitted", {"nodes": [_row(num=8)]}, {}),
    ("owner-not-admitted", {"bootstrap_status": {"publication_admitted": False}}, {}),
    ("owner-not-admitted", {"bootstrap_status": None}, {}),
    ("inventory-not-ready", {"config_complete": False}, {}),
]


@pytest.mark.parametrize("first,second", [
    pytest.param(a, b, id=f"{a[0]}-before-{b[0]}")
    for i, a in enumerate(_CAUSES) for b in _CAUSES[i + 1:] if a[0] != b[0]])
def test_with_two_causes_the_first_in_order_is_said(first, second):
    over = {**second[1], **first[1]}
    over["config_status"] = _cfg(**{**second[2], **first[2]})
    assert build_status(_p(_snap(**over)), now=NOW)["reason"] == first[0]


def test_a_standalone_node_that_lost_input_says_so_before_it_is_admitted():
    snap = _snap(config_status=_cfg(resync_required=True, inventory_confirmed=False))
    del snap["bootstrap_status"]
    assert build_status(_p(snap), now=NOW)["reason"] == "resync-required"


@pytest.mark.parametrize("cfg", [None, [], "ready"])
def test_a_config_status_that_is_no_dict_is_not_ready_and_does_not_fail(cfg):
    standalone = _snap(config_status=cfg)
    del standalone["bootstrap_status"]
    assert build_status(_p(standalone), now=NOW)["reason"] == "owner-not-admitted"
    assert build_status(_p(_snap(config_status=cfg)), now=NOW)["reason"] == "inventory-not-ready"


@pytest.mark.parametrize("now", [None, float("nan"), True, "1000000"])
def test_a_read_time_that_is_no_time_is_an_unknown_age(now):
    f = build_status(_p(_snap()), now=now)["freshness"]
    assert f == {"last_word_epoch": NOW - 30, "age_s": "unknown", "read_at_epoch": None}


@pytest.mark.parametrize("over,reason,message", [
    ({"transport_status": _tp(bound=False)}, "transport-uncertain",
     "The connection to the node is not open."),
    ({"retired": True}, "transport-retired", "The connection to the node has closed."),
    ({"bootstrap_status": {"publication_admitted": False}}, "owner-not-admitted", STILL_SENDING),
    ({"config_complete": False}, "inventory-not-ready", STILL_SENDING),
])
def test_each_reason_carries_its_words(over, reason, message):
    r = build_status(_p(_snap(**over)), now=NOW)
    assert (r["reason"], r["message"]) == (reason, message)


def test_a_reader_that_fails_says_so_in_words():
    def boom():
        raise RuntimeError("x")
    for provider in (boom, lambda: None):
        r = build_status(provider, now=NOW)
        assert (r["reason"], r["message"]) == ("provider-error",
                                               "The app could not read the node's state.")


# ── battery / link edge values ─────────────────────────────────────────────────────────────────────

def test_battery_101_external_and_missing_battery_unknown():
    assert build_status(_p(_snap(nodes=[_row(battery=101)])), now=NOW)["battery"] == {
        "state": "external", "percent": None, "voltage": 4.02}
    assert build_status(_p(_snap(nodes=[_row(battery=None, voltage=None)])), now=NOW)["battery"] == {
        "state": "unknown", "percent": None, "voltage": None}


# ── freshness is the app's clock, never the node's ─────────────────────────────────────────────

def test_nothing_heard_yet_is_an_unknown_age():
    f = build_status(_p(_snap(last_word_epoch=None)), now=NOW)["freshness"]
    assert f == {"last_word_epoch": None, "age_s": "unknown", "read_at_epoch": NOW}


def test_a_word_after_the_read_is_an_unknown_age_not_zero():
    # Only a clock set back between the two gives this. It is no fresh 0.
    f = build_status(_p(_snap(last_word_epoch=NOW + 500)), now=NOW)["freshness"]
    assert f == {"last_word_epoch": NOW + 500, "age_s": "unknown", "read_at_epoch": NOW}
    f = build_status(_p(_snap(last_word_epoch=NOW)), now=NOW)["freshness"]
    assert f["age_s"] == 0


@pytest.mark.parametrize("last_heard", [None, 0, NOW - 5, NOW + 500])
def test_the_nodes_own_last_heard_is_never_read(last_heard):
    # The node stamps its own row by its own clock, 0 when it has no time from the network.
    f = build_status(_p(_snap(nodes=[_row(last_heard=last_heard)])), now=NOW)["freshness"]
    assert f == {"last_word_epoch": NOW - 30, "age_s": 30, "read_at_epoch": NOW}


# ── MS-3: position projected out BEFORE the mapper — never a GPS map, never a crash ──────────────────

def test_has_position_with_none_coords_does_not_crash_and_is_available():
    # Root's crash witness: has_position true + None coords would crash node_to_readings' GPS format.
    r = build_status(_p(_snap(nodes=[_row(has_position=True, latitude=None, longitude=None)])), now=NOW)
    assert r["available"] is True and r["identity"]["num"] == 7   # position dropped; status still read


def test_malformed_location_never_reaches_gps_or_fails_the_read():
    r = build_status(_p(_snap(nodes=[_row(latitude="junk", longitude=[1, 2], altitude={})])), now=NOW)
    assert r["available"] is True and "battery" in r             # location projected out, no exception


def test_no_gps_neighbor_channel_config_leakage_in_whole_response():
    snap = _snap(
        nodes=[_row(latitude=40.7, longitude=-74.0, altitude=10, has_position=True),
               _row(num=99, long_name="Neighbor", latitude=1.0, longitude=2.0)],
        channels=[{"index": 0, "role": 1, "psk": "secret", "name": "LongFast"}],
        lora_config={"region": 3, "modem_preset": 4, "use_preset": True})
    r = build_status(_p(snap), now=NOW)
    tokens = [t.lower() for t in _keys_and_strings(r)]
    for f in ("lat", "latitude", "lon", "longitude", "altitude", "gps", "position", "neighbor",
              "channel", "psk", "lora_config", "longfast", "40.7", "-74.0", "secret"):
        assert not any(f in t for t in tokens), f"leaked {f!r}"
    assert set(r) == {"available", "identity", "battery", "mesh", "radio", "freshness",
                      "readiness"}
    assert r["mesh"] == {"nodes_known": 1, "heard_directly": 1}
    assert r["radio"] == {"region": "EU_868", "preset": "MEDIUM_FAST", "custom": False}


# ── V2-1: malformed selected VALUES become unknown, never passed through or leaked ───────────────────

def test_nested_or_list_telemetry_values_become_unknown_and_do_not_leak():
    snap = _snap(nodes=[_row(battery={"percent": {"psk": "SECRET"}, "lat": 1.0},
                             voltage={"psk": "x"}, snr=[1, 2], long_name={"private": "MARKER"})])
    r = build_status(_p(snap), now=NOW)
    assert r["available"] is True
    assert r["battery"] == {"state": "unknown", "percent": None, "voltage": None}
    assert "link" not in r
    tokens = [t.lower() for t in _keys_and_strings(r)]
    for f in ("psk", "secret", "marker", "private", "'lat'", "lat'"):
        assert not any(f in t for t in tokens), f"leaked {f!r}"


@pytest.mark.parametrize("bad", [True, float("nan"), float("inf"), 10 ** 20, {"x": 1}, [1], "84"])
def test_malformed_battery_value_is_unknown(bad):
    assert build_status(_p(_snap(nodes=[_row(battery=bad)])), now=NOW)["battery"]["state"] == "unknown"


@pytest.mark.parametrize("snr", [None, 0.0, 6.5, float("nan"), {"x": 1}, "6.5"])
def test_the_own_rows_snr_is_never_read(snr):
    # The node sends 0 for its own row: it measures no link to itself.
    r = build_status(_p(_snap(nodes=[_row(snr=snr)])), now=NOW)
    assert r["available"] is True and "link" not in r and "snr" not in str(r)


def test_malformed_voltage_becomes_none_not_passthrough():
    r = build_status(_p(_snap(nodes=[_row(voltage={"psk": "x"})])), now=NOW)
    assert r["battery"] == {"state": "percent", "percent": 84, "voltage": None}


# ── V2-2: a non-finite / malformed time does not raise; returns unknown ──────────────────────────

@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan"), True, {"x": 1}, [1], "1000", 10 ** 20])
def test_nonfinite_or_malformed_last_word_is_unknown_not_a_crash(bad):
    f = build_status(_p(_snap(last_word_epoch=bad)), now=NOW)["freshness"]
    assert f["last_word_epoch"] is None and f["age_s"] == "unknown"


# ── V3-1: validate node identity before selecting the owner (reject bool/coercion aliases) ───────────

def test_boolean_row_num_does_not_alias_a_valid_integer_owner():
    # my_node_num=1 with a row whose num is the boolean True: raw equality treats True == 1 as a match and
    # would select the malformed row, then the scalar normalizer nulls it -> available:true with a null
    # identity. The identity must be validated FIRST: the row is not the owner, so this is owner-not-admitted.
    snap = _snap(my_node_num=1, nodes=[_row(num=True, long_name="Owned note node")])
    r = build_status(_p(snap), now=NOW)
    assert r == {"available": False, "reason": "owner-not-admitted", "message": STILL_SENDING,
                 "transport": "bound", "read_at_epoch": NOW}


@pytest.mark.parametrize("bad_owner", [True, False, 1.0, "1", [1], {"x": 1}, -1, 2 ** 32])
def test_non_integer_owner_id_is_owner_not_admitted(bad_owner):
    # the caller's owner id must be a valid integer identity (bool and float coercion rejected)
    r = build_status(_p(_snap(my_node_num=bad_owner)), now=NOW)
    assert r["available"] is False and r["reason"] == "owner-not-admitted"


@pytest.mark.parametrize("bad_num", [True, False, 1.0, "1", None, [1], {"x": 1}])
def test_non_integer_row_id_is_never_selected_as_owner(bad_num):
    # owner id is the valid integer 1; a candidate row whose num is a bool/float/etc. that could alias 1 under
    # raw equality must not be selected, and no neighbor is substituted -> owner-not-admitted.
    r = build_status(_p(_snap(my_node_num=1, nodes=[_row(num=bad_num)])), now=NOW)
    assert r["available"] is False and r["reason"] == "owner-not-admitted"


def test_valid_integer_owner_is_still_selected_and_emitted():
    # regression: a genuine integer owner id with a matching integer row num is selected and emits that identity
    r = build_status(_p(_snap(my_node_num=1, nodes=[_row(num=1, long_name="Owner One")])), now=NOW)
    assert r["available"] is True and r["identity"] == {
        "num": 1, "name": "Owner One · direct", "node_id": "!00000001", "hardware": "RAK4631"}


# ── the hub's own snapshot, after a node's config burst ──────────────────────────────────────────

OWN = 0x043AE298


def _float(field_no, value):
    return mp._tag(field_no, mp.WT_I32) + struct.pack("<f", value)


def _node_frame(num, name, *, hw=43, battery=None, voltage=None, snr=None, last_heard=None,
                hops=None, mqtt=False, position=False):
    user = mp.field_bytes(1, mp.node_id_str(num).encode()) + mp.field_bytes(2, name.encode())
    if hw is not None:
        user += mp.field_varint(5, hw)
    ni = mp.field_varint(1, num) + mp.field_bytes(2, user)
    if position:
        ni += mp.field_bytes(3, mp.field_fixed32(1, 407000000) + mp.field_fixed32(2, -740000000))
    if snr is not None:
        ni += _float(4, snr)
    if last_heard is not None:
        ni += mp.field_fixed32(5, last_heard)
    metrics = b""
    if battery is not None:
        metrics += mp.field_varint(1, battery)
    if voltage is not None:
        metrics += _float(2, voltage)
    if metrics:
        ni += mp.field_bytes(6, metrics)
    if mqtt:
        ni += mp.field_varint(8, 1)
    if hops is not None:
        ni += mp.field_varint(9, hops)
    return StreamFramer.frame(mp.field_bytes(4, ni))


def _channel_frame(index, name, role):
    settings = mp.field_bytes(2, b"\x01" * 16) + mp.field_bytes(3, name.encode())
    ch = mp.field_varint(1, index) + mp.field_bytes(2, settings) + mp.field_varint(3, role)
    return StreamFramer.frame(mp.field_bytes(10, ch))


def _lora_frame(region=3, preset=4, use_preset=1):
    """A node's LoRa settings as it sends them: a field at its default (0) is not on the wire."""
    lora = b"".join(mp.field_varint(number, value)
                    for number, value in ((1, use_preset), (2, preset), (7, region)) if value)
    return StreamFramer.frame(mp.field_bytes(5, mp.field_bytes(6, lora)))


EU_868_MEDIUM_FAST = _lora_frame()


def _burst(conn, *, own=None, others=None, lora=EU_868_MEDIUM_FAST):
    """A node's answer to the config request: its number, its own row, its LoRa settings
    unless *lora* is None, the others, the end."""
    requested_id = mp.parse(StreamFramer().feed(conn.written[-1])[0])[3][0]
    frames = StreamFramer.frame(mp.field_bytes(3, mp.field_varint(1, OWN)))
    frames += own if own is not None else _node_frame(OWN, "Base Station", battery=101, voltage=4.2)
    if lora is not None:
        frames += lora
    frames += _channel_frame(0, "LongFast", 1)
    for frame in (others if others is not None else []):
        frames += frame
    conn.feed(frames + StreamFramer.frame(mp.field_varint(7, requested_id)))


@pytest.fixture
def live_hub(request):
    from tests.test_meshtastic_hub_wireup import _bare_hub, _plug

    hub = _bare_hub(request)
    return hub, _plug(hub, "COM-MESH")


def test_the_hubs_snapshot_after_a_config_burst_is_available(live_hub):
    hub, conn = live_hub
    _burst(conn)
    r = build_status(lambda: hub.mesh_snapshot("COM-MESH"), now=NOW)
    assert r["available"] is True
    assert r["identity"]["num"] == OWN and r["identity"]["name"].startswith("Base Station")
    assert r["battery"] == {"state": "external", "percent": None, "voltage": pytest.approx(4.2)}


def test_the_owned_node_says_what_the_node_measures(live_hub):
    hub, conn = live_hub
    _burst(conn, others=[
        _node_frame(0x1001, "Heard Directly", hops=0, snr=7.5),
        _node_frame(0x1002, "Over The Internet", hops=0, mqtt=True),
        _node_frame(0x1003, "Two Hops Away", hops=2),
        _node_frame(0x1004, "Hops Not Reported", position=True),
    ])
    r = build_status(lambda: hub.mesh_snapshot("COM-MESH"), now=NOW)
    assert r["available"] is True
    assert r["identity"] == {"num": OWN, "name": "Base Station", "node_id": "!043ae298",
                             "hardware": "HELTEC_V3"}
    assert r["mesh"] == {"nodes_known": 4, "heard_directly": 1}
    assert r["radio"] == {"region": "EU_868", "preset": "MEDIUM_FAST", "custom": False}
    assert "link" not in r
    text = str(r)
    for other in ("Heard Directly", "Over The Internet", "Two Hops Away", "Hops Not Reported",
                  "!00001001", "4097", "LongFast", "40.7"):
        assert other not in text


def test_an_own_row_without_signal_or_time_is_aged_by_the_apps_clock(live_hub):
    # What a node with no time from the network sends for itself: no SNR, no last-heard.
    hub, conn = live_hub
    _burst(conn, own=_node_frame(OWN, "Base Station", battery=80))
    heard = hub.mesh_snapshot("COM-MESH")["last_word_epoch"]
    r = build_status(lambda: hub.mesh_snapshot("COM-MESH"), now=heard + 12)
    assert r["available"] is True and "link" not in r
    assert r["freshness"] == {"last_word_epoch": heard, "age_s": 12, "read_at_epoch": heard + 12}


def test_an_own_row_stamped_by_the_nodes_clock_is_still_aged_by_the_apps(live_hub):
    hub, conn = live_hub
    _burst(conn, own=_node_frame(OWN, "Base Station", snr=0.0, last_heard=1))
    heard = hub.mesh_snapshot("COM-MESH")["last_word_epoch"]
    r = build_status(lambda: hub.mesh_snapshot("COM-MESH"), now=heard + 3)
    assert r["freshness"]["age_s"] == 3 and "link" not in r


def test_a_node_that_reports_no_radio_settings_has_none(live_hub):
    hub, conn = live_hub
    _burst(conn, own=_node_frame(OWN, "Quiet", hw=None), lora=None)
    r = build_status(lambda: hub.mesh_snapshot("COM-MESH"), now=NOW)
    assert r["radio"] == {"region": None, "preset": None, "custom": None}
    assert r["mesh"] == {"nodes_known": 0, "heard_directly": 0}
    assert r["identity"]["hardware"] is None and r["identity"]["node_id"] == "!043ae298"


def test_radio_labels_come_from_the_codes_the_node_reports():
    for lora, radio in (
            ({"region": 1, "modem_preset": 0}, {"region": "US", "preset": "LONG_FAST"}),
            ({"region": 99, "modem_preset": 99}, {"region": "region#99", "preset": "preset#99"}),
            ({"region": None, "modem_preset": 4}, {"region": None, "preset": "MEDIUM_FAST"}),
            ({"region": True, "modem_preset": "4"}, {"region": None, "preset": None})):
        got = build_status(_p(_snap(lora_config={**lora, "use_preset": True})), now=NOW)["radio"]
        assert got == {**radio, "custom": False}
    # Only a use_preset that is true names a preset: the decoder gives a bool, nothing else.
    for use_preset in (False, None, 1, "yes"):
        got = build_status(_p(_snap(lora_config={"region": 1, "modem_preset": 0,
                                                  "use_preset": use_preset})), now=NOW)["radio"]
        assert got == {"region": "US", "preset": None, "custom": True}, use_preset
    for lora in (None, [], "US"):
        assert build_status(_p(_snap(lora_config=lora)), now=NOW)["radio"] == {
            "region": None, "preset": None, "custom": None}


@pytest.mark.parametrize("lora,radio", [
    pytest.param(_lora_frame(region=3, preset=0),
                 {"region": "EU_868", "preset": "LONG_FAST", "custom": False}, id="default-preset"),
    pytest.param(_lora_frame(region=0, preset=4),
                 {"region": "UNSET", "preset": "MEDIUM_FAST", "custom": False}, id="region-unset"),
    pytest.param(_lora_frame(region=0, preset=0),
                 {"region": "UNSET", "preset": "LONG_FAST", "custom": False}, id="both-default"),
    pytest.param(_lora_frame(region=1, preset=0, use_preset=0),
                 {"region": "US", "preset": None, "custom": True}, id="custom"),
    pytest.param(_lora_frame(region=1, preset=4, use_preset=0),
                 {"region": "US", "preset": None, "custom": True}, id="custom-preset-sent"),
])
def test_the_radio_is_read_as_the_node_sends_it(live_hub, lora, radio):
    hub, conn = live_hub
    _burst(conn, lora=lora)
    assert build_status(lambda: hub.mesh_snapshot("COM-MESH"), now=NOW)["radio"] == radio


def test_counts_leave_out_the_own_row_and_rows_not_heard_directly():
    rows = [_row(), _row(num=8, hops_away=0), _row(num=9, hops_away=0, via_mqtt=True),
            _row(num=10, hops_away=1), _row(num=11, hops_away=None), _row(num=12, hops_away=0)]
    assert build_status(_p(_snap(nodes=rows)), now=NOW)["mesh"] == {
        "nodes_known": 5, "heard_directly": 2}


@pytest.mark.parametrize("bad_num", [None, True, 8.0, "8", -1, 2 ** 32])
def test_a_row_with_no_valid_node_number_is_not_counted(bad_num):
    rows = [_row(), _row(num=8, hops_away=0), _row(num=bad_num, hops_away=0)]
    assert build_status(_p(_snap(nodes=rows)), now=NOW)["mesh"] == {
        "nodes_known": 1, "heard_directly": 1}


def test_a_standalone_snapshot_is_admitted_by_its_confirmed_inventory():
    standalone = _snap(config_status=_cfg(inventory_confirmed=True))
    del standalone["bootstrap_status"]
    assert build_status(_p(standalone), now=NOW)["available"] is True
    for confirmed in (False, None, 1, "yes"):
        standalone["config_status"] = _cfg(inventory_confirmed=confirmed)
        assert build_status(_p(standalone), now=NOW)["reason"] == "owner-not-admitted"


def test_a_managed_snapshot_keeps_its_own_admission():
    managed = _snap(config_status=_cfg(inventory_confirmed=True),
                    bootstrap_status={"publication_admitted": False})
    assert build_status(_p(managed), now=NOW)["reason"] == "owner-not-admitted"


@pytest.mark.parametrize("boot", [None, "yes", True, 1, [], ["publication_admitted"]])
def test_a_managed_bootstrap_that_is_no_dict_is_not_admitted(boot):
    managed = _snap(config_status=_cfg(inventory_confirmed=True), bootstrap_status=boot)
    r = build_status(_p(managed), now=NOW)
    assert (r["reason"], r["message"]) == ("owner-not-admitted", STILL_SENDING)


def test_entries_among_the_nodes_that_are_no_rows_are_not_counted():
    rows = [_row(), None, "x", 5, [8], _row(num=8, hops_away=0)]
    r = build_status(_p(_snap(nodes=rows)), now=NOW)
    assert r["available"] is True and r["mesh"] == {"nodes_known": 1, "heard_directly": 1}


@pytest.mark.parametrize("hw_model", [True, "9", 9.5, -1, None])
def test_a_hardware_code_that_is_no_code_has_no_name(hw_model):
    r = build_status(_p(_snap(nodes=[_row(hw_model=hw_model)])), now=NOW)
    assert r["available"] is True and r["identity"]["hardware"] is None


def test_a_backend_driven_past_its_event_limit_asks_to_be_connected_again(live_hub):
    from src.protocols.meshtastic_stream import ConfigLimits

    hub, conn = live_hub
    _burst(conn)
    # More node updates in one read than the backend keeps events for: it drops them all and
    # stops reading until the connection is new.
    updates = b"".join(StreamFramer.frame(mp.field_bytes(4, mp.field_varint(1, 0x1000 + n)))
                       for n in range(ConfigLimits().events + 1))
    conn.feed(updates)
    r = build_status(lambda: hub.mesh_snapshot("COM-MESH"), now=NOW)
    assert r["available"] is False and r["reason"] == "resync-required"
    assert "Disconnect the node and connect it again." in r["message"]


def test_the_hubs_snapshot_before_the_node_answers_withholds_telemetry(live_hub):
    hub, _ = live_hub
    r = build_status(lambda: hub.mesh_snapshot("COM-MESH"), now=NOW)
    assert r == {"available": False, "reason": "owner-not-admitted", "message": STILL_SENDING,
                 "transport": "bound", "read_at_epoch": NOW}


def test_an_answer_the_app_could_not_read_says_so_and_nothing_is_asked_again(live_hub):
    hub, conn = live_hub
    requested_id = mp.parse(StreamFramer().feed(conn.written[-1])[0])[3][0]
    # The node's own row with its SNR, a float, sent length-delimited: the frame is malformed.
    bad_row = mp.field_varint(1, OWN) + mp.field_bytes(4, struct.pack("<f", 6.5))
    conn.feed(StreamFramer.frame(mp.field_bytes(4, bad_row))
              + StreamFramer.frame(mp.field_bytes(3, mp.field_varint(1, OWN)))
              + StreamFramer.frame(mp.field_varint(7, requested_id)))
    assert hub.mesh_snapshot("COM-MESH")["config_status"]["reason"] == "malformed"
    r = status_for(hub, None, now=NOW)
    assert (r["reason"], r["message"], r["port"]) == ("settings-not-read", NOT_READ, "COM-MESH")
    assert len(conn.written) == 1


def test_an_answer_that_never_came_says_so(live_hub):
    hub, conn = live_hub
    backend = hub.mesh_backend("COM-MESH")
    later = backend._now() + 60     # past the time the app gives the node to answer
    backend._now = lambda: later
    assert hub.mesh_snapshot("COM-MESH")["config_status"]["reason"] == "timeout"
    r = status_for(hub, None, now=NOW)
    assert (r["reason"], r["message"]) == ("settings-not-read", NOT_READ)
    assert len(conn.written) == 1
