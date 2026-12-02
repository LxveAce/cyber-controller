"""Radio sightings as Recon keeps them: what one parsed line amounts to, what makes two rows the
same sighting, and what a saved survey must look like to be read back."""
from __future__ import annotations

import copy
import json

import pytest

from src.core.recon import radio_model
from src.core.recon.radio_model import Sighting, SurveyLog

T0, T1, T2 = ("2026-11-12T20:00:00+00:00", "2026-11-12T20:00:05.250000+00:00",
              "2026-11-12T20:01:00+00:00")
AP, AP2, STA = "02:00:00:aa:bb:01", "02:00:00:aa:bb:02", "02:00:00:cc:dd:01"


# -- one line, one sighting ---------------------------------------------------------------------

def test_an_access_point_row_is_an_access_point_with_what_the_row_said():
    seen = radio_model.from_event(
        "ap_found", {"ssid": "HomeNet", "bssid": "02:00:00:AA:BB:01", "rssi": -52, "channel": 6,
                     "index": 0}, T0)

    assert seen == Sighting("ap", AP, "HomeNet", 6, -52, -52, "", 1, T0, T0)


def test_a_station_row_keeps_the_access_point_it_was_seen_with():
    seen = radio_model.from_event("client_found", {"client_mac": STA, "ap_mac": AP}, T0)

    assert seen == Sighting("station", STA, ap=AP, rows=1, first_seen=T0, last_seen=T0)
    assert seen.rssi is None and seen.channel is None, "the firmware prints neither for a station"


def test_a_station_from_a_list_with_no_access_point_has_none():
    seen = radio_model.from_event("client_found", {"client_mac": STA, "station_index": 2}, T0)

    assert seen is not None and seen.ap == ""


def test_a_probe_is_the_station_and_the_name_it_asked_for():
    seen = radio_model.from_event(
        "probe_request", {"mac": STA, "ssid": "Cafe Guest", "rssi": -70, "channel": 11}, T0)

    assert seen == Sighting("probe", STA, "Cafe Guest", 11, -70, -70, "", 1, T0, T0)


def test_a_bluetooth_row_with_an_address_is_a_device_and_one_with_a_label_is_a_report():
    device = radio_model.from_event(
        "ble_found", {"mac": "AA:BB:CC:00:11:22", "name": "Tracker", "rssi": -60}, T0)
    report = radio_model.from_event(
        "ble_observation", {"label": "aa:bb:cc:00:11:22", "rssi": -61, "format": "live",
                            "addressable": False}, T0)

    assert device == Sighting("ble_device", "aa:bb:cc:00:11:22", "Tracker", None, -60, -60, "",
                              1, T0, T0)
    assert report == Sighting("ble_report", "", "aa:bb:cc:00:11:22", None, -61, -61, "", 1, T0, T0)
    assert report.address == "", "a label that looks like an address was taken for one"


@pytest.mark.parametrize("event_type, data", [
    ("deauth_detected", {"source": AP, "destination": STA, "rssi": -40, "channel": 1}),
    ("eapol_frame", {"mac": AP}),
    ("info", {"message": "-52 Ch: 6 02:00:00:aa:bb:01 ESSID: HomeNet"}),
    ("ap_list_restarted", {"cause": "scanall"}),
    ("ap_found", {"ssid": "no address", "rssi": -50, "channel": 1}),
    ("ap_found", {"ssid": "x", "bssid": "idx:COM7:3"}),
    ("ap_found", {"ssid": "x", "bssid": "02:00:00:aa:bb"}),
    ("client_found", {"ap_mac": AP}),
    ("probe_request", {"ssid": "x"}),
    ("ble_found", {"name": "x", "rssi": -60}),
    ("ble_observation", {"label": "", "rssi": -60}),
    ("ble_observation", {"label": 7, "rssi": -60}),
    ("ap_found", None),
    ("ap_found", ["bssid", AP]),
], ids=["a deauth frame", "an EAPOL frame", "plain output", "a restarted list",
        "an access point with no address", "a made-up address", "a short address",
        "a station row with no station", "a probe with no station", "a device with no address",
        "an empty label", "a label that is no text", "no data", "data that is a list"])
def test_a_line_that_is_no_sighting_makes_none(event_type, data):
    assert radio_model.from_event(event_type, data, T0) is None


@pytest.mark.parametrize("field, value", [
    ("rssi", 0), ("rssi", -128), ("rssi", 127), ("channel", 1), ("channel", 233)])
def test_a_number_at_the_edge_of_its_range_is_kept(field, value):
    seen = radio_model.from_event("ap_found", {"bssid": AP, "ssid": "", field: value}, T0)

    assert getattr(seen, field) == value


@pytest.mark.parametrize("field, value", [
    ("rssi", -129), ("rssi", 128), ("rssi", "-52"), ("rssi", -52.0), ("rssi", True),
    ("channel", 0), ("channel", 234), ("channel", "6")])
def test_a_number_the_board_cannot_have_meant_is_unknown_and_not_a_guess(field, value):
    seen = radio_model.from_event("ap_found", {"bssid": AP, "ssid": "x", field: value}, T0)

    assert seen is not None and getattr(seen, field) is None


def test_a_name_longer_than_any_label_is_cut():
    seen = radio_model.from_event("ap_found", {"bssid": AP, "ssid": "n" * 400}, T0)

    assert seen.name == "n" * 256


# -- the same thing seen again ------------------------------------------------------------------

def test_an_access_point_seen_again_is_one_record_with_both_rows():
    log = SurveyLog()
    log.take("ap_found", {"bssid": AP, "ssid": "HomeNet", "rssi": -52, "channel": 6}, T0)

    again = log.take("ap_found", {"bssid": AP.upper(), "ssid": "HomeNet", "rssi": -70,
                                  "channel": 11}, T1)

    assert log.sightings == [again]
    assert again == Sighting("ap", AP, "HomeNet", 11, -70, -52, "", 2, T0, T1)


def test_a_hidden_network_that_later_gives_its_name_keeps_the_name():
    log = SurveyLog()
    log.take("ap_found", {"bssid": AP, "ssid": "", "rssi": -52}, T0)
    log.take("ap_found", {"bssid": AP, "ssid": "HomeNet", "rssi": -52}, T1)

    kept = log.take("ap_found", {"bssid": AP, "ssid": "", "rssi": -52}, T2)

    assert kept.name == "HomeNet" and kept.rows == 3


def test_what_a_later_row_does_not_say_is_kept_from_the_earlier_one():
    log = SurveyLog()
    log.take("ap_found", {"bssid": AP, "ssid": "HomeNet", "rssi": -52, "channel": 6}, T0)

    kept = log.take("ap_found", {"bssid": AP, "ssid": "HomeNet"}, T1)

    assert (kept.rssi, kept.rssi_best, kept.channel) == (-52, -52, 6)


def test_a_station_seen_with_two_access_points_is_two_records():
    log = SurveyLog()
    log.take("client_found", {"client_mac": STA, "ap_mac": AP}, T0)
    log.take("client_found", {"client_mac": STA, "ap_mac": AP2}, T1)
    log.take("client_found", {"client_mac": STA, "ap_mac": AP}, T2)

    assert [(seen.address, seen.ap, seen.rows) for seen in log.sightings] == [
        (STA, AP, 2), (STA, AP2, 1)]


def test_a_probe_is_one_record_for_each_name_a_station_asks_for():
    log = SurveyLog()
    for name in ("Cafe Guest", "HomeNet", "Cafe Guest"):
        log.take("probe_request", {"mac": STA, "ssid": name, "rssi": -70, "channel": 1}, T0)

    assert [(seen.name, seen.rows) for seen in log.sightings] == [("Cafe Guest", 2), ("HomeNet", 1)]


def test_reports_are_counted_by_their_label_and_never_joined_to_a_device():
    log = SurveyLog()
    log.take("ble_found", {"mac": "aa:bb:cc:00:11:22", "name": "Tracker", "rssi": -60}, T0)
    log.take("ble_observation", {"label": "Tracker", "rssi": -61}, T0)
    log.take("ble_observation", {"label": "Tracker", "rssi": -40}, T1)
    log.take("ble_observation", {"label": "aa:bb:cc:00:11:22", "rssi": -66}, T1)

    assert [(seen.kind, seen.address, seen.name, seen.rows, seen.rssi_best)
            for seen in log.sightings] == [
        ("ble_device", "aa:bb:cc:00:11:22", "Tracker", 1, -60),
        ("ble_report", "", "Tracker", 2, -40),
        ("ble_report", "", "aa:bb:cc:00:11:22", 1, -66)]


def test_a_station_and_an_access_point_with_one_address_are_two_sightings():
    log = SurveyLog()
    log.take("ap_found", {"bssid": AP, "ssid": "HomeNet"}, T0)
    log.take("client_found", {"client_mac": AP, "ap_mac": AP2}, T0)

    assert [seen.kind for seen in log.sightings] == ["ap", "station"]


def test_merging_goes_by_the_time_a_row_was_read_and_not_by_the_order_of_the_call():
    earlier = Sighting("ap", AP, "Old", 1, -80, -80, "", 1, T0, T0)
    later = Sighting("ap", AP, "New", 6, -50, -50, "", 2, T1, T2)

    for joined in (radio_model.merged(earlier, later), radio_model.merged(later, earlier)):
        assert joined == Sighting("ap", AP, "New", 6, -50, -50, "", 3, T0, T2)


# -- a full survey ------------------------------------------------------------------------------

def test_a_full_survey_keeps_the_newest_and_counts_what_went():
    log = SurveyLog(limit=2)
    log.take("ap_found", {"bssid": AP, "ssid": "one"}, T0)
    log.take("ap_found", {"bssid": AP2, "ssid": "two"}, T0)

    assert log.take("ap_found", {"bssid": "02:00:00:aa:bb:03", "ssid": "three"}, T1)
    assert log.take("ap_found", {"bssid": "02:00:00:aa:bb:04", "ssid": "four"}, T1)
    again = log.take("ap_found", {"bssid": "02:00:00:aa:bb:03", "ssid": "three",
                                  "rssi": -30}, T2)

    assert log.dropped == 2 and [seen.name for seen in log.sightings] == ["three", "four"]
    assert again.rows == 2 and again.rssi == -30, "a known sighting stopped being added to"


def test_a_line_that_is_no_sighting_is_not_counted_against_a_full_survey():
    log = SurveyLog(limit=0)

    assert log.take("info", {"message": "x"}, T0) is None and log.dropped == 0


def test_a_survey_keeps_five_thousand_sightings():
    assert radio_model.MAX_SIGHTINGS == 5000 and SurveyLog()._limit == 5000


# -- saved and read back ------------------------------------------------------------------------

def a_survey() -> list[Sighting]:
    log = SurveyLog()
    log.take("ap_found", {"bssid": AP, "ssid": "HomeNet", "rssi": -52, "channel": 6}, T0)
    log.take("client_found", {"client_mac": STA, "ap_mac": AP}, T0)
    log.take("client_found", {"client_mac": STA}, T1)
    log.take("probe_request", {"mac": STA, "ssid": "Cafe Guest", "rssi": -70, "channel": 11}, T1)
    log.take("ble_found", {"mac": "aa:bb:cc:00:11:22", "name": "Tracker", "rssi": -60}, T1)
    log.take("ble_observation", {"label": "Tracker", "rssi": -61}, T2)
    return log.sightings


def test_a_survey_reads_back_as_it_was_saved():
    saved = json.loads(json.dumps(radio_model.sightings_to_json(a_survey(), not_kept=3)))

    assert saved["format"] == 1 and saved["not_kept"] == 3
    assert radio_model.sightings_from_json(saved) == (a_survey(), 3)


def damaged(change) -> dict:
    saved = copy.deepcopy(radio_model.sightings_to_json(a_survey()))
    change(saved)
    return saved


@pytest.mark.parametrize("change", [
    lambda saved: saved.update(format=2),
    lambda saved: saved.update(format="1"),
    lambda saved: saved.pop("not_kept"),
    lambda saved: saved.update(not_kept=-1),
    lambda saved: saved.update(not_kept=True),
    lambda saved: saved.update(extra=1),
    lambda saved: saved.update(sightings={}),
    lambda saved: saved["sightings"].append(dict(saved["sightings"][0])),
    lambda saved: saved["sightings"][0].update(kind="host"),
    lambda saved: saved["sightings"][0].pop("rows"),
    lambda saved: saved["sightings"][0].update(vendor="x"),
    lambda saved: saved["sightings"][0].update(address="02:00:00:AA:BB:01"),
    lambda saved: saved["sightings"][0].update(address=""),
    lambda saved: saved["sightings"][0].update(ap=AP2),
    lambda saved: saved["sightings"][1].update(ap="not an address"),
    lambda saved: saved["sightings"][5].update(address=AP),
    lambda saved: saved["sightings"][0].update(name=7),
    lambda saved: saved["sightings"][0].update(name="n" * 257),
    lambda saved: saved["sightings"][0].update(channel=0),
    lambda saved: saved["sightings"][0].update(rssi=-52.5),
    lambda saved: saved["sightings"][0].update(rssi_best=200),
    lambda saved: saved["sightings"][0].update(rows=0),
    lambda saved: saved["sightings"][0].update(rows=True),
    lambda saved: saved["sightings"][0].update(first_seen="yesterday"),
    lambda saved: saved["sightings"][0].update(last_seen="2026-11-12T20:00:00+01:00"),
    lambda saved: saved["sightings"].__setitem__(0, "an access point"),
], ids=["another format", "a format that is text", "no count", "a count below nought",
        "a count that is a truth value", "a field too many", "sightings that are no list",
        "the same sighting twice", "an unknown kind", "a field missing", "a field of its own",
        "an address in upper case", "an access point with no address",
        "an access point said to be seen with one", "a station's access point that is no address",
        "a report with an address", "a name that is a number", "a name too long", "channel nought",
        "a signal with a fraction", "a signal no radio reports", "no rows", "rows that are a truth "
        "value", "a time in words", "a time in another zone", "a sighting that is text"])
def test_a_saved_survey_this_app_did_not_write_is_refused(change):
    with pytest.raises(ValueError):
        radio_model.sightings_from_json(damaged(change))


@pytest.mark.parametrize("data", [None, [], "sightings", 7])
def test_saved_sightings_that_are_no_object_are_refused(data):
    with pytest.raises(ValueError):
        radio_model.sightings_from_json(data)


def test_more_sightings_than_a_survey_keeps_are_refused():
    one = radio_model.sightings_to_json(a_survey())["sightings"][0]
    many = [dict(one, address=f"02:00:{n >> 16 & 255:02x}:{n >> 8 & 255:02x}:{n & 255:02x}:01")
            for n in range(radio_model.MAX_SIGHTINGS + 1)]

    with pytest.raises(ValueError, match="more than 5000"):
        radio_model.sightings_from_json({"format": 1, "not_kept": 0, "sightings": many})
    kept, _count = radio_model.sightings_from_json(
        {"format": 1, "not_kept": 0, "sightings": many[:-1]})
    assert len(kept) == radio_model.MAX_SIGHTINGS
