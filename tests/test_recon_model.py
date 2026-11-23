from datetime import datetime, timedelta, timezone
from importlib import import_module

import pytest


def test_model_round_trip_preserves_every_result_field():
    m = import_module("src.core.recon.model")
    script = m.Script(id="example", output="hello", data={"names": ["one", {"two": "value"}]})
    scan = m.Scan(
        id="20261111-221530-a3f9",
        engine="nmap",
        label="Lab",
        command="nmap -sV 192.0.2.8",
        targets=["192.0.2.8"],
        state="done",
        started_at="2026-11-11T22:15:30+00:00",
        finished_at="2026-11-11T22:15:32+00:00",
        elapsed_s=2.5,
        scanner="Nmap 7.95",
        hosts_up=1,
        hosts_down=0,
        hosts_total=1,
        warnings=["An optional number was unreadable."],
        pre_scripts=[script],
        post_scripts=[script],
        hosts=[
            m.Host(
                status="up",
                reason="syn-ack",
                addresses=[m.Address(addr="192.0.2.8", type="ipv4", vendor="")],
                hostnames=[m.Hostname(name="lab.example.net", type="PTR")],
                ports=[
                    m.Port(
                        protocol="tcp", port=443, state="open", reason="syn-ack", reason_ttl=52,
                        service=m.Service(
                            name="https", product="Example Server", version="1.2",
                            extrainfo="lab", ostype="ExampleOS", hostname="lab.example.net",
                            devicetype="general purpose", tunnel="ssl", method="probed", conf=10,
                            cpe=["cpe:/a:example:server:1.2"],
                        ),
                        scripts=[script],
                    )
                ],
                extraports=[m.ExtraPorts(state="closed", count=9,
                                        reasons=[{"reason": "resets", "count": 9}])],
                os_matches=[m.OsMatch(name="ExampleOS", accuracy=90, classes=[m.OsClass(
                    type="general purpose", vendor="Example", family="ExampleOS", gen="1",
                    accuracy=90, cpe=["cpe:/o:example:os:1"],
                )])],
                os_fingerprint="invented fingerprint",
                uptime_s=123, last_boot="example boot time", distance=2,
                trace=m.Trace(proto="tcp", port=443, hops=[m.Hop(
                    ttl=1, addr="192.0.2.1", rtt_ms=0.5, host="router.example.net",
                )]),
                scripts=[script], started_at=1794435330, ended_at=1794435332,
            )
        ],
    )
    data = m.scan_to_json(scan)
    assert data["format"] == 1
    assert m.scan_from_json(data) == scan
    assert m.scan_from_json(data).hosts[0].ports[0].service.cpe == ["cpe:/a:example:server:1.2"]


@pytest.mark.parametrize("data", [None, [], "scan", {"format": 0}, {"format": 2},
                                 {"format": True}, {}])
def test_storage_boundary_rejects_wrong_type_or_format(data):
    m = import_module("src.core.recon.model")
    with pytest.raises(ValueError):
        m.scan_from_json(data)


@pytest.mark.parametrize("field,value", [("hosts", "wrong"), ("elapsed_s", "fast"),
                                       ("hosts_up", True), ("warnings", [1]),
                                       ("saved", "no"), ("saved", 0), ("problem", 3)])
def test_storage_boundary_rejects_invalid_field_types(field, value):
    m = import_module("src.core.recon.model")
    data = m.scan_to_json(m.Scan())
    data[field] = value
    with pytest.raises(ValueError):
        m.scan_from_json(data)


def test_a_scan_says_whether_it_was_saved_and_what_stopped_it():
    m = import_module("src.core.recon.model")
    assert (m.Scan().saved, m.Scan().problem) == (True, "")
    unsaved = m.Scan(id="20261112-200000-64bf", saved=False, problem="The disk refused it.")

    data = m.scan_to_json(unsaved)

    assert (data["saved"], data["problem"]) == (False, "The disk refused it.")
    assert m.scan_from_json(data) == unsaved
    assert m.scan_from_json({"format": 1}).saved is True, "a file made before the field was"


def test_host_key_prefers_first_ip_then_mac_then_hostname():
    m = import_module("src.core.recon.model")
    host = m.Host(
        addresses=[m.Address(addr="02:00:00:00:00:01", type="mac"),
                   m.Address(addr="2001:db8::8", type="ipv6"),
                   m.Address(addr="192.0.2.8", type="ipv4")],
        hostnames=[m.Hostname(name="lab.example.net")],
    )
    assert host.key == "2001:db8::8"
    host.addresses = host.addresses[:1]
    assert host.key == "02:00:00:00:00:01"
    host.addresses = []
    assert host.key == "lab.example.net"
    assert m.Host().key == ""


def test_missing_results_stay_unknown_and_lists_are_independent():
    m = import_module("src.core.recon.model")
    first, second = m.Scan(), m.Scan()
    first.hosts.append(m.Host())
    assert second.hosts == []
    assert second.hosts_up is None
    assert m.Port().port is None
    assert m.Service().conf is None
    assert m.Host().trace is None
    assert m.scan_from_json(m.scan_to_json(second)) == second


def test_scan_id_uses_utc_and_four_random_hex_digits():
    m = import_module("src.core.recon.model")
    now = datetime(2026, 11, 11, 17, 15, 30, tzinfo=timezone(timedelta(hours=-5)))
    identifier = m.new_scan_id(now, b"\xa3\xf9")
    assert identifier == "20261111-221530-a3f9"
    assert m.SCAN_ID_RE.fullmatch(identifier)
    assert not m.SCAN_ID_RE.fullmatch(identifier + "/child")
    assert not m.SCAN_ID_RE.fullmatch("../../elsewhere")


def test_scan_id_rejects_too_few_random_bytes():
    m = import_module("src.core.recon.model")
    with pytest.raises(ValueError):
        m.new_scan_id(datetime(2026, 11, 11, tzinfo=timezone.utc), b"\xa3")


def test_storage_boundary_reports_float_overflow_as_invalid_data():
    m = import_module("src.core.recon.model")
    with pytest.raises(ValueError):
        m.scan_from_json({"format": 1, "elapsed_s": 10**400})


@pytest.mark.parametrize("depth", [66, 1100])
def test_storage_rejects_excessive_script_depth_without_recursing(depth):
    from src.core.recon.model import scan_from_json

    data = "leaf"
    for _ in range(depth):
        data = [data]
    with pytest.raises(ValueError, match="depth|nested"):
        scan_from_json({"format": 1, "pre_scripts": [{"data": data}]})


def test_storage_accepts_65_script_containers():
    from src.core.recon.model import scan_from_json, scan_to_json

    data = "leaf"
    for _ in range(65):
        data = [data]
    value = {"format": 1, "pre_scripts": [{"data": data}]}
    assert scan_to_json(scan_from_json(value))["pre_scripts"][0]["data"] == data
