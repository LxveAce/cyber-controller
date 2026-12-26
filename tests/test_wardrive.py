from __future__ import annotations

import io

from src.core import wardrive as wd


def test_dm_to_dd():
    assert round(wd._dm_to_dd("4807.038", "N"), 4) == 48.1173
    assert round(wd._dm_to_dd("01131.000", "E"), 4) == 11.5167
    assert wd._dm_to_dd("4807.038", "S") < 0
    assert wd._dm_to_dd("", "N") is None


def test_parse_nmea_gga_fix():
    f = wd.parse_nmea("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")
    assert f is not None and f.has_fix
    assert round(f.lat, 3) == 48.117 and round(f.lon, 3) == 11.517 and f.alt == 545.4
    assert f.sats == 8 and f.hdop == 0.9  # GGA fields 7 and 8


def test_parse_nmea_rmc_has_no_quality_fields():
    # RMC lacks satellite count and HDOP.
    f = wd.parse_nmea("$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A")
    assert f is not None and f.has_fix
    assert f.sats == 0 and f.hdop == 0.0


def test_parse_nmea_gga_garbled_quality_keeps_the_fix():
    # Bad quality fields shouldn't cost us a valid position.
    f = wd.parse_nmea("$GPGGA,123519,4807.038,N,01131.000,E,1,XX,YY,545.4,M,46.9,M,,*47")
    assert f is not None and f.has_fix
    assert round(f.lat, 3) == 48.117 and f.sats == 0 and f.hdop == 0.0


def test_parse_nmea_gga_garbled_altitude_keeps_the_fix():
    # Only latitude and longitude are needed to place the point.
    f = wd.parse_nmea("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,GARBAGE,M,46.9,M,,*47")
    assert f is not None and f.has_fix
    assert round(f.lat, 3) == 48.117 and f.sats == 8 and f.hdop == 0.9 and f.alt == 0.0


def test_parse_nmea_gga_nofix():
    f = wd.parse_nmea("$GPGGA,123519,,,,,0,00,,,M,,M,,*47")
    assert f is not None and not f.has_fix


def test_parse_nmea_rmc():
    ok = wd.parse_nmea("$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A")
    assert ok is not None and ok.has_fix
    void = wd.parse_nmea("$GPRMC,123519,V,,,,,,,230394,,*00")
    assert void is not None and not void.has_fix
    assert wd.parse_nmea("not nmea") is None


def test_channel_to_frequency():
    assert wd.channel_to_frequency(1) == 2412
    assert wd.channel_to_frequency(6) == 2437
    assert wd.channel_to_frequency(14) == 2484
    assert wd.channel_to_frequency(36) == 5180
    assert wd.channel_to_frequency(0) == 0


def test_parse_marauder_ap():
    a = wd.parse_marauder_ap("RSSI:-50 Ch:6 BSSID:AA:BB:CC:DD:EE:FF ESSID:MyNet")
    assert a and a.bssid == "aa:bb:cc:dd:ee:ff" and a.rssi == -50 and a.channel == 6 and a.ssid == "MyNet"
    b = wd.parse_marauder_ap("0) BSSID: 11:22:33:44:55:66 | RSSI: -67 | Ch: 11 | WPA2 | ESSID: HomeNet")
    assert b and b.rssi == -67 and b.channel == 11 and b.ssid == "HomeNet" and "WPA2" in b.auth
    assert wd.parse_marauder_ap("no mac here") is None


def test_parse_marauder_ap_ssid_not_overcaptured_without_pipe():
    # Without pipes, the next field name ends the SSID. Anything extra would be uploaded to
    # WiGLE as part of the name.
    a = wd.parse_marauder_ap("SSID: MyNet BSSID: aa:bb:cc:dd:ee:ff Ch: 6 RSSI: -52")
    assert a is not None
    assert a.ssid == "MyNet"
    assert a.bssid == "aa:bb:cc:dd:ee:ff" and a.channel == 6 and a.rssi == -52
    b = wd.parse_marauder_ap("SSID: MyNet | BSSID: aa:bb:cc:dd:ee:ff | Ch: 6 | RSSI: -52")
    assert b is not None and b.ssid == "MyNet"


def test_to_wigle_row():
    obs = wd.ApObservation(bssid="aa:bb:cc:dd:ee:ff", ssid="Net", channel=6, rssi=-40, auth="[WPA2][ESS]")
    fix = wd.GpsFix(lat=48.1173, lon=11.5167, alt=545.4, has_fix=True)
    row = wd.to_wigle_row(obs, fix, "2026-06-27 12:00:00")
    cols = row.split(",")
    assert cols[0] == "AA:BB:CC:DD:EE:FF" and cols[1] == "Net"
    assert cols[4] == "6" and cols[5] == "2437" and cols[6] == "-40"
    assert cols[7] == "48.117300" and cols[13] == "WIFI"


def test_session_gating_and_dedup():
    buf = io.StringIO()
    s = wd.WardriveSession(buf)
    s.start()
    text = buf.getvalue()
    assert text.splitlines()[0].startswith("WigleWifi-1.6")
    assert text.splitlines()[1] == wd.WIGLE_HEADER

    assert s.observe("BSSID:AA:BB:CC:DD:EE:FF RSSI:-40 Ch:1 ESSID:Net") is False
    assert s.ap_count == 0

    s.update_gps("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")
    assert s.has_fix
    assert s.observe("BSSID:AA:BB:CC:DD:EE:FF RSSI:-40 Ch:1 ESSID:Net", now="2026-06-27 00:00:00") is True
    assert s.ap_count == 1
    assert s.observe("BSSID:AA:BB:CC:DD:EE:FF RSSI:-60 Ch:1 ESSID:Net", now="2026-06-27 00:00:01") is False
    assert s.ap_count == 1
    assert s.observe("BSSID:AA:BB:CC:DD:EE:FF RSSI:-30 Ch:1 ESSID:Net", now="2026-06-27 00:00:02") is True
    assert s.ap_count == 1
    assert s.observe("BSSID:11:22:33:44:55:66 RSSI:-50 Ch:6 ESSID:Net2", now="2026-06-27 00:00:03") is True
    assert s.ap_count == 2

    data_rows = [ln for ln in buf.getvalue().splitlines()[2:] if ln]
    assert all(len(r.split(",")) == 14 for r in data_rows)


def test_csv_field_neutralizes_formula_injection():
    # A nearby device can choose an SSID that a spreadsheet runs as a formula. CSV quoting
    # alone can't prevent execution when the field has no delimiters.
    assert wd._csv_field("=cmd|'/C calc'!A0") == "'=cmd|'/C calc'!A0"
    assert wd._csv_field("+SUM(1+1)") == "'+SUM(1+1)"
    assert wd._csv_field("-2+3") == "'-2+3"
    assert wd._csv_field("@SUM(A1)") == "'@SUM(A1)"
    assert wd._csv_field("\t=1+1") == "'\t=1+1"
    # A leading CR needs both the formula guard and CSV quoting.
    assert wd._csv_field("\r=1+1") == '"\'\r=1+1"'
    assert wd._csv_field("MyNet") == "MyNet"
    assert wd._csv_field("[WPA2][ESS]") == "[WPA2][ESS]"


def test_wigle_row_defangs_malicious_ssid():
    # Avoid a pipe in the payload because parse_marauder_ap treats it as the end of the SSID.
    obs = wd.parse_marauder_ap("BSSID:AA:BB:CC:DD:EE:FF RSSI:-40 Ch:6 ESSID:=2+5+cmdexec")
    assert obs is not None and obs.ssid == "=2+5+cmdexec"
    fix = wd.GpsFix(lat=48.1173, lon=11.5167, alt=545.4, has_fix=True)
    row = wd.to_wigle_row(obs, fix, "2026-06-27 12:00:00")
    ssid_col = row.split(",")[1]
    assert not ssid_col.startswith("=")
    assert ssid_col == "'=2+5+cmdexec"


def test_zero_rssi_does_not_overwrite_strong_reading():
    # Zero means no signal. Comparing raw values would rank it above -40 and move the AP to the
    # wrong fix.
    buf = io.StringIO()
    s = wd.WardriveSession(buf)
    s.start()
    s.update_gps("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")
    assert s.observe("BSSID:AA:BB:CC:DD:EE:FF RSSI:-40 Ch:6 ESSID:Net", now="2026-06-27 00:00:00") is True
    assert s.seen["aa:bb:cc:dd:ee:ff"] == -40
    s.update_gps("$GPGGA,123520,4810.000,N,01135.000,E,1,08,0.9,545.4,M,46.9,M,,*4E")
    assert s.observe("BSSID:AA:BB:CC:DD:EE:FF RSSI:0 Ch:6 ESSID:Net", now="2026-06-27 00:00:01") is False
    assert s.seen["aa:bb:cc:dd:ee:ff"] == -40
    rows = [ln for ln in buf.getvalue().splitlines()[2:] if ln]
    assert len(rows) == 1
    assert rows[0].split(",")[6] == "-40" and rows[0].split(",")[7] == "48.117300"


def test_multiline_marauder_scanall_is_reassembled():
    # Marauder v1.12.3 and later can split one AP across serial lines. Wait for both BSSID and
    # RSSI before writing a row.
    buf = io.StringIO()
    s = wd.WardriveSession(buf)
    s.start()
    s.update_gps("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")
    wrote = [s.observe(ln, now="2026-06-27 00:00:00")
             for ln in ["ESSID: MyNet", "BSSID: aa:bb:cc:dd:ee:ff", "Ch: 6", "RSSI: -52"]]
    assert wrote == [False, False, False, True]
    rows = [ln for ln in buf.getvalue().splitlines()[2:] if ln]
    assert len(rows) == 1
    cols = rows[0].split(",")
    assert cols[0] == "AA:BB:CC:DD:EE:FF"
    assert cols[1] == "MyNet"
    assert cols[4] == "6" and cols[5] == "2437"
    assert cols[6] == "-52"
    assert s.ap_count == 1


def test_multiline_scanall_dedup_keeps_strongest_rssi():
    # Missing RSSI looks like zero, so a parser that loses it would pin each AP to its first
    # fix.
    buf = io.StringIO()
    s = wd.WardriveSession(buf)
    s.start()
    s.update_gps("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")
    for ln in ["ESSID: Cam", "BSSID: aa:bb:cc:dd:ee:ab", "RSSI: -70"]:
        s.observe(ln, now="2026-06-27 00:00:00")
    assert s.seen["aa:bb:cc:dd:ee:ab"] == -70
    for ln in ["ESSID: Cam", "BSSID: aa:bb:cc:dd:ee:ab", "RSSI: -80"]:
        s.observe(ln, now="2026-06-27 00:00:01")
    assert s.seen["aa:bb:cc:dd:ee:ab"] == -70
    for ln in ["ESSID: Cam", "BSSID: aa:bb:cc:dd:ee:ab", "RSSI: -30"]:
        s.observe(ln, now="2026-06-27 00:00:02")
    assert s.seen["aa:bb:cc:dd:ee:ab"] == -30
    assert s.ap_count == 1


_SUMMARY_CSV = (
    "WigleWifi-1.6,appRelease=1.0,model=CyberController,release=1.0,device=cyber-controller,"
    "display=,board=,brand=LxveAce,star=Sol,body=3,subBody=0\n"
    + wd.WIGLE_HEADER + "\n"
    "AA:BB:CC:DD:EE:01,Open1,[ESS],2026-06-27 00:00:00,6,2437,-40,48.1,11.5,0.0,0,,,WIFI\n"
    "AA:BB:CC:DD:EE:02,Secure2,[WPA2-PSK-CCMP][ESS],2026-06-27 00:00:01,6,2437,-55,48.1,11.5,0.0,0,,,WIFI\n"
    "AA:BB:CC:DD:EE:03,Weak3,[WEP][ESS],2026-06-27 00:00:02,11,2462,-70,,,0.0,0,,,WIFI\n"
    "AA:BB:CC:DD:EE:04,Fast4,[WPA2][ESS],2026-06-27 00:00:03,36,5180,-60,48.2,11.6,0.0,0,,,WIFI\n"
)


def test_summarize_wigle_csv():
    s = wd.summarize_wigle_csv(_SUMMARY_CSV)
    assert s["networks"] == 4
    assert s["open"] == 1 and s["wpa"] == 2 and s["wep"] == 1
    assert s["band_24ghz"] == 3 and s["band_5ghz"] == 1        # ch 6,6,11 vs ch 36
    assert s["with_gps"] == 3                                  # the WEP row had no lat/lon
    assert s["rssi_strongest"] == -40 and s["rssi_weakest"] == -70
    assert s["top_channels"][0] == (6, 2)


def test_summarize_wigle_csv_counts_gps_from_any_sighting_not_just_rssi_winner():
    # A weaker sighting may have the only GPS fix for the network.
    text = (
        wd.WIGLE_HEADER + "\n"
        "AA:BB:CC:DD:EE:10,Roam,[WPA2][ESS],2026-06-27 00:00:00,6,2437,-70,48.1,11.5,0.0,0,,,WIFI\n"
        "AA:BB:CC:DD:EE:10,Roam,[WPA2][ESS],2026-06-27 00:00:01,6,2437,-40,,,0.0,0,,,WIFI\n"
    )
    s = wd.summarize_wigle_csv(text)
    assert s["networks"] == 1
    assert s["rssi_strongest"] == -40
    assert s["with_gps"] == 1


def test_summarize_wigle_csv_header_only_and_empty():
    s = wd.summarize_wigle_csv("WigleWifi-1.6,x\n" + wd.WIGLE_HEADER + "\n")
    assert s["networks"] == 0 and s["top_channels"] == [] and s["rssi_strongest"] is None
    assert wd.summarize_wigle_csv("")["networks"] == 0


def test_summarize_wigle_csv_skips_garbled_rows():
    text = (
        wd.WIGLE_HEADER + "\n"
        "not,enough,cols\n"                                            # too few columns -> skipped
        "NOTAMAC,x,[ESS],t,6,2437,-40,48.1,11.5,0.0,0,,,WIFI\n"        # first field isn't a MAC -> skipped
        "AA:BB:CC:DD:EE:09,Ok,[ESS],t,6,2437,BADRSSI,48.1,11.5,0.0,0,,,WIFI\n"  # real row, unparseable RSSI
    )
    s = wd.summarize_wigle_csv(text)
    assert s["networks"] == 1
    assert s["rssi_strongest"] is None
    assert s["with_gps"] == 1


def test_wardrive_summary_cli(tmp_path, capsys):
    p = tmp_path / "w.csv"
    p.write_text(_SUMMARY_CSV, encoding="utf-8")
    assert wd.wardrive_summary_cli(str(p)) == 0
    out = capsys.readouterr().out
    assert "networks: 4" in out and "open 1" in out and "ch6 x2" in out

    assert wd.wardrive_summary_cli(str(tmp_path / "nope.csv")) == 1
    assert "no such file" in capsys.readouterr().out


def test_wigle_csv_to_points():
    # EE:03 has no position.
    pts = wd.wigle_csv_to_points(_SUMMARY_CSV)
    by_bssid = {bssid: (lat, lon, ssid) for lat, lon, ssid, bssid in pts}
    assert set(by_bssid) == {"AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02", "AA:BB:CC:DD:EE:04"}
    assert by_bssid["AA:BB:CC:DD:EE:04"] == (48.2, 11.6, "Fast4")
    assert all(lat != 0.0 or lon != 0.0 for lat, lon, _s, _b in pts)


def test_wigle_csv_to_points_plots_at_the_strongest_positioned_sighting():
    # The strongest reading lacks a fix. Use the weaker sighting to place the AP.
    text = (
        wd.WIGLE_HEADER + "\n"
        "AA:BB:CC:DD:EE:10,Roam,[WPA2][ESS],t,6,2437,-70,48.1,11.5,0.0,0,,,WIFI\n"
        "AA:BB:CC:DD:EE:10,Roam,[WPA2][ESS],t,6,2437,-40,,,0.0,0,,,WIFI\n"
    )
    pts = wd.wigle_csv_to_points(text)
    assert pts == [(48.1, 11.5, "Roam", "AA:BB:CC:DD:EE:10")]


def test_wigle_csv_to_points_tolerates_headers_and_garbage():
    text = (
        "WigleWifi-1.6,x\n" + wd.WIGLE_HEADER + "\n"
        "not,enough,cols\n"                                             # too few columns
        "NOTAMAC,x,[ESS],t,6,2437,-40,48.1,11.5,0.0,0,,,WIFI\n"        # field 0 isn't a MAC
        "AA:BB:CC:DD:EE:20,NullIsle,[ESS],t,6,2437,-40,0.0,0.0,0.0,0,,,WIFI\n"  # (0,0) sentinel
        "AA:BB:CC:DD:EE:21,Real,[ESS],t,6,2437,-40,48.1,11.5,0.0,0,,,WIFI\n"
    )
    assert wd.wigle_csv_to_points(text) == [(48.1, 11.5, "Real", "AA:BB:CC:DD:EE:21")]
    assert wd.wigle_csv_to_points("") == []


def test_wigle_csv_to_points_rejects_out_of_range_coords():
    # world_px doesn't clamp longitude. Even a finite value can stretch the map by millions of
    # world widths.
    text = (
        wd.WIGLE_HEADER + "\n"
        "AA:BB:CC:DD:EE:30,Wild,[ESS],t,6,2437,-40,37.77,1e9,0.0,0,,,WIFI\n"     # lon out of range
        "AA:BB:CC:DD:EE:31,Polar,[ESS],t,6,2437,-40,120.0,11.5,0.0,0,,,WIFI\n"   # lat > 90
        "AA:BB:CC:DD:EE:32,Real,[ESS],t,6,2437,-40,37.77,-122.4,0.0,0,,,WIFI\n"
    )
    assert wd.wigle_csv_to_points(text) == [(37.77, -122.4, "Real", "AA:BB:CC:DD:EE:32")]


def test_wigle_csv_to_points_keeps_only_wifi_for_the_wifi_layer():
    # WiGLE logs other radios too. Only Wi-Fi belongs on the AP layer.
    text = (
        wd.WIGLE_HEADER + "\n"
        "AA:BB:CC:DD:EE:40,WifiNet,[WPA2],t,6,2437,-40,47.6,-122.3,0,0,,,WIFI\n"
        "AA:BB:CC:DD:EE:41,,[BLE],t,0,0,-50,47.61,-122.31,0,0,,,BLE\n"
        "AA:BB:CC:DD:EE:42,,,t,0,0,-60,47.62,-122.32,0,0,,,BT\n"
    )
    assert wd.wigle_csv_to_points(text) == [(47.6, -122.3, "WifiNet", "AA:BB:CC:DD:EE:40")]


def test_wigle_csv_to_points_keeps_rows_with_no_type_column():
    # A missing Type is normal in the 11-column WigleWifi-1.4 format.
    text = ("MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,"
            "AltitudeMeters,AccuracyMeters,Type\n"
            "AA:BB:CC:DD:EE:43,NoType,[OPEN],t,6,-40,10.0,20.0,0,0,\n")
    assert wd.wigle_csv_to_points(text) == [(10.0, 20.0, "NoType", "AA:BB:CC:DD:EE:43")]


# These lines come from a physical Marauder v1.12.3 running scanall. The leading signed number
# is the RSSI, with no label.
_REAL_SCANALL_LINES = [
    "-71 Ch: 2 0e:73:be:f8:72:74 ESSID: SpectrumSetup-7272 11 15",
    "-85 Ch: 2 a0:8a:06:a7:d1:51 ESSID: SpectrumSetup-D154 31 14",
    "-74 Ch: 2 b4:bf:e9:11:19:ad ESSID: ESP_1119AD 21 04",
    "-54 Ch: 6 00:04:ea:7b:f7:ee ESSID: DIRECT-50-HP Smart Tank 5100 11 05",
]


def test_ap_accumulator_parses_real_marauder_scanall_lines():
    acc = wd._ApAccumulator()
    aps = [o for o in (acc.feed(ln) for ln in _REAL_SCANALL_LINES) if o]
    assert len(aps) == 4
    assert aps[0].bssid == "0e:73:be:f8:72:74"
    assert aps[0].rssi == -71 and aps[0].channel == 2
    assert aps[0].ssid == "SpectrumSetup-7272"
    # Only the trailing pair is metadata. Numbers inside the SSID belong to the name.
    assert aps[3].bssid == "00:04:ea:7b:f7:ee" and aps[3].rssi == -54
    assert aps[3].ssid == "DIRECT-50-HP Smart Tank 5100"


def test_ap_accumulator_ignores_interleaved_station_lines():
    # Station and multicast lines from the same capture carry two MAC addresses. Neither should
    # create an AP or affect the next record.
    seq = [
        "-71 Ch: 2 0e:73:be:f8:72:74 ESSID: SpectrumSetup-7272 11 15",
        "1: ap: 0e:73:be:f8:72:74 -> sta: 01:00:5e:00:00:07",
        " -71 Ch: 2 f0:7b:65:1a:36:76 ESSID: SpectrumSetup-3670 11 15",
        "2: ap: 0e:73:be:f8:72:74 -> sta: 01:00:5e:7f:ff:fa",
        "3: sta: 9c:f1:d4:48:6e:08 -> ap: 5c:fa:25:d6:21:d4",
    ]
    acc = wd._ApAccumulator()
    aps = [o for o in (acc.feed(ln) for ln in seq) if o]
    assert len(aps) == 2
    assert [a.bssid for a in aps] == ["0e:73:be:f8:72:74", "f0:7b:65:1a:36:76"]
    assert all(not a.bssid.startswith("01:00:5e") for a in aps)
    assert aps[0].ssid == "SpectrumSetup-7272" and aps[1].rssi == -71


def test_extract_ap_fields_leading_rssi_and_labelled_still_work():
    f = wd._extract_ap_fields("-64 Ch: 6 00:04:ea:7b:f7:ee ESSID: MyNet")
    assert f["rssi"] == -64 and f["channel"] == 6 and f["bssid"] == "00:04:ea:7b:f7:ee"
    f2 = wd._extract_ap_fields("SSID: Net BSSID: aa:bb:cc:dd:ee:ff Ch: 6 RSSI: -40")
    assert f2["rssi"] == -40
    f3 = wd._extract_ap_fields("BSSID: aa:bb:cc:dd:ee:ff Ch: 11")
    assert "rssi" not in f3


def test_wardrive_observation_flat_accessors_delegate():
    ap = wd.ApObservation(bssid="aa:bb:cc:dd:ee:ff", ssid="LabNet", channel=6, rssi=-55,
                          auth="[WPA2-PSK-CCMP][ESS]")
    fix = wd.GpsFix(lat=48.1173, lon=11.5167, alt=545.4, has_fix=True)
    obs = wd.WardriveObservation(ap, fix, first_seen="2026-07-25 12:00:00")
    assert obs.bssid == "aa:bb:cc:dd:ee:ff" and obs.ssid == "LabNet"
    assert obs.channel == 6 and obs.rssi == -55
    assert obs.auth == "[WPA2-PSK-CCMP][ESS]" and obs.kind == "WIFI"
    assert obs.lat == 48.1173 and obs.lon == 11.5167 and obs.alt == 545.4
    assert obs.has_fix is True


def test_wardrive_observation_display_name():
    fix = wd.GpsFix(lat=0.0, lon=0.0)
    named = wd.WardriveObservation(wd.ApObservation(bssid="a", ssid="Home"), fix)
    hidden = wd.WardriveObservation(wd.ApObservation(bssid="b", ssid=""), fix)
    assert named.display_name() == "Home"
    assert hidden.display_name() == "(hidden)"


def test_wardrive_observation_to_wigle_row_matches_module_function():
    ap = wd.ApObservation(bssid="aa:bb:cc:dd:ee:ff", ssid="Net", channel=6, rssi=-40, auth="[ESS]")
    fix = wd.GpsFix(lat=48.1173, lon=11.5167, alt=100.0, has_fix=True)
    obs = wd.WardriveObservation(ap, fix, first_seen="2026-07-25 12:00:00")
    assert obs.to_wigle_row() == wd.to_wigle_row(ap, fix, "2026-07-25 12:00:00")


def test_observations_at_pairs_every_ap_with_one_fix():
    fix = wd.GpsFix(lat=1.0, lon=2.0, has_fix=True)
    aps = [wd.ApObservation(bssid="a", ssid="One"), wd.ApObservation(bssid="b", ssid="Two")]
    obs = wd.observations_at(aps, fix, first_seen="t")
    assert [o.ssid for o in obs] == ["One", "Two"]
    assert all(o.fix is fix and o.first_seen == "t" for o in obs)


def test_summary_accounts_for_every_network(tmp_path, capsys):
    text = _SUMMARY_CSV.replace("[WPA2][ESS]", "[WAPI_PSK]")
    summary = wd.summarize_wigle_csv(text)
    assert [summary[k] for k in ("open", "wpa", "wep", "other")] == [1, 1, 1, 1]
    assert summary["networks"] == 4
    assert wd.summarize_wigle_csv("")["other"] == 0
    csv = tmp_path / "survey.csv"
    csv.write_text(text, encoding="utf-8")
    assert wd.wardrive_summary_cli(str(csv)) == 0
    assert "Other or unknown 1" in capsys.readouterr().out
