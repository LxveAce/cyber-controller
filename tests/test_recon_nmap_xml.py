from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "recon"


def test_standard_scan_fields():
    from src.core.recon.nmap_xml import parse_nmap_xml

    scan = parse_nmap_xml((FIXTURES / "versions.xml").read_bytes())
    assert (scan.engine, scan.state, scan.scanner) == ("import", "done", "nmap 7.95")
    assert scan.command == "nmap -A 192.0.2.0/24"
    assert scan.started_at == "2023-11-14T22:13:20+00:00"
    assert scan.finished_at == "2023-11-14T22:13:24+00:00"
    assert scan.elapsed_s == 4.25
    assert (scan.hosts_up, scan.hosts_down, scan.hosts_total) == (2, 1, 3)
    assert len(scan.hosts) == 3
    host = scan.hosts[0]
    assert (host.key, host.status, host.reason) == ("192.0.2.10", "up", "syn-ack")
    assert host.addresses[1].vendor == "Example"
    assert host.hostnames[0].name == "web.example.net"
    assert (host.started_at, host.ended_at) == (1700000001, 1700000003)
    port = host.ports[0]
    assert (port.protocol, port.port, port.state, port.reason_ttl) == ("tcp", 443, "open", 64)
    assert port.service.product == "Example Server"
    assert port.service.version == "2.0"
    assert port.service.conf == 10
    assert port.service.cpe == ["cpe:/a:example:server:2"]
    assert port.scripts[0].data == {"rows": [{"name": "first"}, {"name": "second"}], "count": "2"}
    assert host.extraports[0].reasons == [{"reason": "reset", "count": 999}]
    assert host.os_matches[0].classes[0].family == "ExampleOS"
    assert host.os_matches[0].classes[0].cpe == ["cpe:/o:example:os:1"]
    assert (host.os_fingerprint, host.uptime_s, host.last_boot, host.distance) == (
        "EXAMPLE", 600, "example time", 2,
    )
    assert (host.trace.proto, host.trace.port) == ("tcp", 443)
    assert (host.trace.hops[0].ttl, host.trace.hops[0].rtt_ms) == (1, 1.25)
    assert host.scripts[0].id == "host-check"
    assert scan.pre_scripts[0].data == {"ok": "yes"}
    assert scan.post_scripts[0].data is None
    assert not scan.warnings


@pytest.mark.parametrize("name", [
    "versions", "ping", "udp", "ipv6", "cut-host", "cut-attribute", "failed", "unknown",
])
def test_chunks_equal_whole_and_emit_hosts_once(name):
    from src.core.recon.nmap_xml import NmapXmlFeed, parse_nmap_xml

    data = (FIXTURES / f"{name}.xml").read_bytes()
    feed = NmapXmlFeed()
    emitted = [host for byte in data for host in feed.feed(bytes([byte]))]
    scan = feed.close()
    assert scan == parse_nmap_xml(data)
    assert emitted == scan.hosts
    assert feed.close() is scan


@pytest.mark.parametrize("name", ["cut-host", "cut-attribute"])
def test_truncated_keeps_completed_host(name):
    from src.core.recon.nmap_xml import parse_nmap_xml

    scan = parse_nmap_xml((FIXTURES / f"{name}.xml").read_bytes())
    assert scan.state == "interrupted"
    assert [host.key for host in scan.hosts] == ["192.0.2.1"]
    assert any("ended early" in warning for warning in scan.warnings)


def test_special_fixtures():
    from src.core.recon.nmap_xml import parse_nmap_xml

    scans = {name: parse_nmap_xml((FIXTURES / f"{name}.xml").read_bytes())
             for name in ("ping", "udp", "ipv6", "failed", "unknown")}
    assert scans["ping"].hosts[0].status == "down"
    assert scans["ping"].hosts_up == 0
    assert scans["udp"].hosts[0].ports[0].state == "open|filtered"
    assert scans["ipv6"].hosts[0].key == "2001:db8::10"
    assert (scans["failed"].state, scans["failed"].message) == ("failed", "Example scan failed")
    assert [host.key for host in scans["unknown"].hosts] == ["192.0.2.2"]
    assert scans["unknown"].hosts[0].ports == []


@pytest.mark.parametrize("data", [
    b"hello", b"", (FIXTURES / "wrong-root.xml").read_bytes(),
    (FIXTURES / "entity.xml").read_bytes(),
    b'<!DOCTYPE nmaprun [<!ENTITY ext SYSTEM "file:///never-read">]><nmaprun>&ext;</nmaprun>',
])
def test_refuses_non_nmap_and_entities(data):
    from src.core.recon.nmap_xml import NmapXmlError, parse_nmap_xml

    with pytest.raises(NmapXmlError, match="[A-Z].+\\."):
        parse_nmap_xml(data)


def test_structured_scripts_preserve_duplicates_mixed_and_empty():
    from src.core.recon.nmap_xml import parse_nmap_xml

    data = b'''<nmaprun><prescript><script id="structure"><table key="mixed">
    <elem key="same">a</elem><elem>b</elem><elem key="same">c</elem></table>
    <table key="duplicates"><elem key="k">a</elem><elem key="k">b</elem></table>
    <table key="empty"/><elem key="blank"/></script></prescript>
    <runstats><finished/></runstats></nmaprun>'''
    assert parse_nmap_xml(data).pre_scripts[0].data == {
        "mixed": [{"same": "a"}, "b", {"same": "c"}],
        "duplicates": [{"k": "a"}, {"k": "b"}], "empty": [], "blank": "",
    }


def test_bad_numbers_warn_and_other_hosts_survive():
    from src.core.recon.nmap_xml import parse_nmap_xml

    scan = parse_nmap_xml(b'''<nmaprun start="invalid"><host starttime="bad"><ports>
    <port portid="bad"><state reason_ttl="bad"/><service conf="bad"/></port></ports>
    <trace port="bad"><hop ttl="bad" rtt="NaN"/></trace></host>
    <host><address addr="192.0.2.8" addrtype="ipv4"/></host>
    <runstats><finished elapsed="inf"/><hosts up="bad"/></runstats></nmaprun>''')
    assert len(scan.hosts) == 2
    assert scan.started_at is None and scan.hosts_up is None and scan.elapsed_s is None
    assert scan.hosts[0].ports[0].port is None
    assert scan.hosts[0].trace.hops[0].rtt_ms is None
    assert len(scan.warnings) == 10


def test_progress_and_limits(monkeypatch):
    from src.core.recon import nmap_xml

    monkeypatch.setattr(nmap_xml, "MAX_HOSTS", 1)
    monkeypatch.setattr(nmap_xml, "MAX_PORTS", 1)
    monkeypatch.setattr(nmap_xml, "MAX_SCRIPT_BYTES", 8)
    feed = nmap_xml.NmapXmlFeed()
    feed.feed(b'<nmaprun><taskprogress task="Scan" percent="12.5" remaining="4"/>')
    assert (feed.progress.task, feed.progress.percent, feed.progress.remaining_s) == (
        "Scan", 12.5, 4,
    )
    feed.feed(b'<host><ports><port portid="1"/><port portid="2"/></ports><hostscript>')
    feed.feed(b'<script output="1234567890"><elem>more text</elem></script></hostscript></host>')
    feed.feed(b'<host/><runstats><finished/></runstats></nmaprun>')
    scan = feed.close()
    assert len(scan.hosts) == 1 and len(scan.hosts[0].ports) == 1
    assert scan.hosts[0].scripts[0].output == "12345678"
    assert all(any(word in warning for warning in scan.warnings)
               for word in ("host limit", "port limit", "script text limit"))


def test_unicode_script_limit_is_bytes(monkeypatch):
    from src.core.recon import nmap_xml

    monkeypatch.setattr(nmap_xml, "MAX_SCRIPT_BYTES", 5)
    scan = nmap_xml.parse_nmap_xml(
        '<nmaprun><prescript><script output="ééé"/></prescript></nmaprun>'.encode(),
    )
    assert scan.pre_scripts[0].output == "éé"
    assert any("script text limit" in warning for warning in scan.warnings)


def test_unicode_element_truncation_independent_of_chunk_size(monkeypatch):
    from src.core.recon import nmap_xml

    monkeypatch.setattr(nmap_xml, "MAX_SCRIPT_BYTES", 3)
    data = '<nmaprun><prescript><script><elem>ééx</elem></script></prescript></nmaprun>'.encode()
    feed = nmap_xml.NmapXmlFeed()
    for byte in data:
        feed.feed(bytes([byte]))
    assert feed.close() == nmap_xml.parse_nmap_xml(data)


def nested_scan(levels):
    structure = (b'<table key="deep">' + b'<table>' * (levels - 2)
                 + b'<elem>leaf</elem>' + b'</table>' * (levels - 1))
    script = (b'<script output="plain"><elem key="shallow">keep</elem>'
              + structure + b'</script>')
    return (b'<nmaprun><host><address addr="192.0.2.1" addrtype="ipv4"/></host>'
            b'<host><hostscript>' + script * 2 + b'</hostscript></host>'
            b'<host><address addr="192.0.2.3" addrtype="ipv4"/></host>'
            b'<runstats><finished/></runstats></nmaprun>')


@pytest.mark.parametrize("levels", [33, 1100])
def test_deep_script_cut_keeps_hosts_siblings_and_output(levels):
    from src.core.recon.model import scan_from_json, scan_to_json
    from src.core.recon.nmap_xml import parse_nmap_xml

    scan = parse_nmap_xml(nested_scan(levels))
    assert len(scan.hosts) == 3 and scan.state == "done"
    for script in scan.hosts[1].scripts:
        assert script.output == "plain" and script.data["shallow"] == "keep"
        assert "leaf" not in repr(script.data)
    assert scan.warnings == ["Script output nested deeper than 32 levels was cut."]
    assert scan_from_json(scan_to_json(scan)) == scan


def test_depth_32_round_trips_through_store_with_raw_xml(tmp_path):
    from datetime import datetime, timezone

    from src.core.recon.scan_store import ScanStore

    store = ScanStore(tmp_path)
    data = nested_scan(32)
    scan = store.import_xml(data, "nested.xml", datetime(2026, 11, 11, tzinfo=timezone.utc))
    assert not scan.warnings
    assert "leaf" in repr(scan.hosts[1].scripts[0].data)
    assert store.load(scan.id) == scan
    assert store.raw_xml_path(scan.id).read_bytes() == data


@pytest.mark.parametrize("leaf", [b'<elem key="leaf">value</elem>', b'<table key="leaf"/>'])
def test_depth_32_mixed_siblings_round_trip_through_store(tmp_path, leaf):
    from datetime import datetime, timezone

    from src.core.recon.scan_store import ScanStore

    nested = leaf + b'<elem>sibling</elem>'
    for _ in range(31):
        nested = b'<table key="key">' + nested + b'</table><elem>sibling</elem>'
    data = (b'<nmaprun><prescript><script>' + nested
            + b'</script></prescript><runstats><finished/></runstats></nmaprun>')
    store = ScanStore(tmp_path)
    scan = store.import_xml(data, "mixed.xml", datetime(2026, 11, 11, tzinfo=timezone.utc))
    assert not scan.warnings
    assert store.load(scan.id) == scan
