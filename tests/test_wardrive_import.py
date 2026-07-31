"""WigleWifi-1.6 inserts Frequency before RSSI, shifting both coordinates. Only headerless rows
use fixed 1.6 positions."""
from __future__ import annotations

from src.core.wardrive import summarize_wigle_csv, wigle_csv_to_points
from src.core.wardrive_import import iter_wigle_rows
from src.core.wardrive_planner import channel_yield

_HDR_14 = ("MAC,SSID,AuthMode,FirstSeen,Channel,Frequency,RSSI,CurrentLatitude,CurrentLongitude,"
           "AltitudeMeters,AccuracyMeters,RCOIs,MfgrId,Type")
_HDR_11 = ("MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,"
           "AltitudeMeters,AccuracyMeters,Type")

# WigleWifi-1.4 (11 cols): NO Frequency, so RSSI@5, lat@6, lon@7.
CSV_14 = ("WigleWifi-1.4,appRelease=1,model=x,release=x,device=x,display=x,board=x,brand=x\n"
          + _HDR_11 + "\n"
          "AA:BB:CC:DD:EE:01,HomeNet,[WPA2-PSK-CCMP][ESS],2020-01-01 00:00:00,6,-42,47.6,-122.3,10,5,WIFI\n"
          "AA:BB:CC:DD:EE:02,OpenCafe,[ESS],2020-01-01 00:00:01,36,-55,47.61,-122.31,10,5,WIFI\n")

# WigleWifi-1.6 (14 cols): Frequency@5 pushes RSSI@6, lat@7, lon@8.
CSV_16 = ("WigleWifi-1.6,appRelease=1,model=x\n"
          + _HDR_14 + "\n"
          "AA:BB:CC:DD:EE:01,HomeNet,[WPA2-PSK-CCMP][ESS],2020-01-01 00:00:00,6,2437,-42,47.6,-122.3,10,5,,,WIFI\n"
          "AA:BB:CC:DD:EE:02,OpenCafe,[ESS],2020-01-01 00:00:01,36,5180,-55,47.61,-122.31,10,5,,,WIFI\n")

# Kismet's kismetdb_to_wiglecsv (older builds emit 1.4; placeholder device fields; AccuracyMeters=0).
CSV_KISMET_14 = ("WigleWifi-1.4,appRelease=Kismet2020.04.R1,model=Kismet,release=kismet,device=kismet,"
                 "display=kismet,board=kismet,brand=Kismet\n"
                 + _HDR_11 + "\n"
                 "AA:BB:CC:DD:EE:03,KismetNet,[WPA2-PSK-CCMP][ESS],2020-01-01 00:00:02,11,-60,51.5,-0.12,0,0,WIFI\n")


def test_reader_maps_1_4_by_name_lat_lon_at_index_6_7():
    rows = list(iter_wigle_rows(CSV_14))
    assert len(rows) == 2
    r = rows[0]
    assert (r["mac"], r["ssid"], r["channel"], r["rssi"], r["lat"], r["lon"]) == \
           ("AA:BB:CC:DD:EE:01", "HomeNet", "6", "-42", "47.6", "-122.3")


def test_reader_maps_1_6_by_name_lat_lon_at_index_7_8():
    rows = list(iter_wigle_rows(CSV_16))
    r = rows[0]
    assert (r["channel"], r["rssi"], r["lat"], r["lon"]) == ("6", "-42", "47.6", "-122.3")


def test_reader_falls_back_to_1_6_positions_when_no_header():
    raw = "AA:BB:CC:DD:EE:09,Raw,[OPEN],2020,11,2412,-70,12.3,45.6,0,0,,,WIFI\n"
    r = list(iter_wigle_rows(raw))[0]
    assert (r["lat"], r["lon"], r["rssi"], r["channel"]) == ("12.3", "45.6", "-70", "11")


def test_reader_strips_bom_and_reads_reordered_columns():
    csv = (
        "﻿"  # UTF-8 BOM
        "WigleWifi-1.4,appRelease=1\n"
        # MAC stays first because it identifies data rows. The remaining columns can move.
        "MAC,SSID,CurrentLatitude,CurrentLongitude,Channel,RSSI,AuthMode,FirstSeen\n"
        "AA:BB:CC:DD:EE:04,MyNet,10.0,20.0,6,-33,[OPEN],2020\n"
    )
    r = list(iter_wigle_rows(csv))[0]
    assert (r["mac"], r["ssid"], r["lat"], r["lon"], r["rssi"], r["channel"]) == \
           ("AA:BB:CC:DD:EE:04", "MyNet", "10.0", "20.0", "-33", "6")


def test_summarize_reads_a_1_4_file_that_was_previously_dropped():
    s = summarize_wigle_csv(CSV_14)
    assert s["networks"] == 2
    assert s["wpa"] == 1 and s["open"] == 1
    assert s["band_24ghz"] == 1 and s["band_5ghz"] == 1   # ch 6 vs ch 36
    assert s["with_gps"] == 2
    assert s["rssi_strongest"] == -42 and s["rssi_weakest"] == -55


def test_points_reads_a_1_4_file_that_was_previously_dropped():
    pts = wigle_csv_to_points(CSV_14)
    assert len(pts) == 2
    by_mac = {bssid: (lat, lon, ssid) for (lat, lon, ssid, bssid) in pts}
    assert by_mac["AA:BB:CC:DD:EE:01"] == (47.6, -122.3, "HomeNet")


def test_channel_yield_reads_a_1_4_file_that_was_previously_dropped():
    assert channel_yield(CSV_14) == {6: 1, 36: 1}


def test_1_4_and_1_6_of_the_same_data_summarize_identically():
    assert summarize_wigle_csv(CSV_14) == summarize_wigle_csv(CSV_16)
    assert sorted(wigle_csv_to_points(CSV_14)) == sorted(wigle_csv_to_points(CSV_16))
    assert channel_yield(CSV_14) == channel_yield(CSV_16)


def test_kismet_1_4_wiglecsv_parses():
    s = summarize_wigle_csv(CSV_KISMET_14)
    assert s["networks"] == 1 and s["wpa"] == 1
    pts = wigle_csv_to_points(CSV_KISMET_14)
    assert pts == [(51.5, -0.12, "KismetNet", "AA:BB:CC:DD:EE:03")]


def test_concatenated_mixed_version_switches_mapping_per_header():
    # Pasted captures may change layouts partway through the file.
    combined = CSV_14 + CSV_16
    pts = {bssid: (lat, lon) for (lat, lon, _s, bssid) in wigle_csv_to_points(combined)}
    assert pts["AA:BB:CC:DD:EE:01"] == (47.6, -122.3)


def test_empty_and_header_only_never_crash():
    assert summarize_wigle_csv("")["networks"] == 0
    assert wigle_csv_to_points("WigleWifi-1.4\n" + _HDR_11 + "\n") == []
    assert channel_yield("") == {}
