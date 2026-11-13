"""The Recon inventory: hosts across scans, sightings across surveys, and the link between a
host and a sighting that carry one hardware address."""
from __future__ import annotations

from src.core.recon import inventory
from src.core.recon.model import Address, Host, Hostname, Port, Scan
from src.core.recon.radio_model import Sighting

OLD, MID, NEW = "20261110-100000-aaaa", "20261111-100000-bbbb", "20261112-100000-cccc"
T = {OLD: "2026-11-10T10:00:00+00:00", MID: "2026-11-11T10:00:00+00:00",
     NEW: "2026-11-12T10:00:00+00:00"}
MAC = "02:00:00:cc:dd:01"


def host(ip="", *ports, mac="", name="", status="up") -> Host:
    addresses = [Address(ip, "ipv4")] if ip else []
    if mac:
        addresses.append(Address(mac, "mac"))
    return Host(status=status, addresses=addresses,
                hostnames=[Hostname(name, "PTR")] if name else [],
                ports=[Port(protocol="tcp", port=port, state="open") for port in ports])


def scan(scan_id, *hosts, engine="builtin") -> Scan:
    return Scan(id=scan_id, engine=engine, state="done", started_at=T[scan_id], hosts=list(hosts))


def seen(kind="station", address=MAC, name="", rows=1, when=T[OLD], **more) -> Sighting:
    return Sighting(kind, address, name, rows=rows, first_seen=when, last_seen=when, **more)


# -- hosts ----------------------------------------------------------------------------------------

def test_a_host_of_two_scans_is_one_host_as_the_newest_scan_found_it():
    built = inventory.build([(scan(OLD, host("10.0.0.5", 22, 80)), []),
                             (scan(NEW, host("10.0.0.5", 443)), [])])

    (known,) = built.hosts
    assert known.key == "10.0.0.5" and [port.port for port in known.host.ports] == [443]
    assert known.scans == [NEW, OLD]
    assert (known.first_seen, known.last_seen) == (T[OLD], T[NEW])


def test_the_order_the_scans_are_given_in_does_not_matter():
    one = (scan(OLD, host("10.0.0.5", 22)), [])
    two = (scan(NEW, host("10.0.0.5", 443)), [])

    assert inventory.build([one, two]) == inventory.build([two, one])


def test_hosts_are_listed_newest_first_and_each_scan_s_own_stay_in_its_order():
    built = inventory.build([(scan(OLD, host("10.0.0.9"), host("10.0.0.1")), []),
                             (scan(NEW, host("10.0.0.7"), host("10.0.0.9")), [])])

    assert [known.key for known in built.hosts] == ["10.0.0.7", "10.0.0.9", "10.0.0.1"]


def test_a_host_with_no_address_is_known_by_its_hardware_address_and_then_by_its_name():
    built = inventory.build([(scan(OLD, host(mac="AA:BB:CC:00:11:22"), host(name="printer.lan"),
                                   host()), [])])

    assert [known.key for known in built.hosts] == ["AA:BB:CC:00:11:22", "printer.lan"]


def test_a_host_that_was_down_in_the_newest_scan_is_shown_as_down():
    built = inventory.build([(scan(OLD, host("10.0.0.5", 22)), []),
                             (scan(NEW, host("10.0.0.5", status="down")), [])])

    assert built.hosts[0].host.status == "down" and built.hosts[0].scans == [NEW, OLD]


def test_a_hardware_address_a_host_has_in_two_scans_is_listed_once():
    built = inventory.build([(scan(OLD, host("10.0.0.5", mac=MAC)), [seen()]),
                             (scan(NEW, host("10.0.0.5", mac=MAC.upper())), [])])

    assert built.hosts[0].macs == [MAC]
    assert [(link.host, link.address) for link in built.links] == [("10.0.0.5", MAC)]


def test_every_hardware_address_a_host_ever_had_is_kept_for_the_link():
    built = inventory.build([(scan(OLD, host("10.0.0.5", mac="AA:BB:CC:00:11:22")), []),
                             (scan(MID, host("10.0.0.5")), []),
                             (scan(NEW, host("10.0.0.5", mac="02:00:00:CC:DD:01")), [])])

    assert built.hosts[0].macs == [MAC, "aa:bb:cc:00:11:22"]
    assert [a.addr for a in built.hosts[0].host.addresses] == ["10.0.0.5", "02:00:00:CC:DD:01"]


# -- sightings ------------------------------------------------------------------------------------

def test_a_sighting_of_two_surveys_is_one_with_both_counted():
    first = seen("ap", "02:00:00:aa:bb:01", "HomeNet", rows=3, when=T[OLD], rssi=-70, rssi_best=-60)
    again = seen("ap", "02:00:00:aa:bb:01", "HomeNet", rows=2, when=T[NEW], rssi=-50, rssi_best=-50)

    built = inventory.build([(scan(OLD, engine="radio"), [first]),
                             (scan(NEW, engine="radio"), [again])])

    (known,) = built.sightings
    assert known.scans == [NEW, OLD]
    assert (known.sighting.rows, known.sighting.rssi, known.sighting.rssi_best) == (5, -50, -50)
    assert (known.sighting.first_seen, known.sighting.last_seen) == (T[OLD], T[NEW])


def test_sightings_that_differ_in_what_makes_them_one_stay_apart():
    kept = [seen("station", MAC, ap="02:00:00:aa:bb:01"),
            seen("station", MAC, ap="02:00:00:aa:bb:02"),
            seen("probe", MAC, "Cafe"), seen("probe", MAC, "Home"), seen("ap", MAC),
            seen("ble_report", "", "Tracker"), seen("ble_device", MAC, "Tracker")]

    built = inventory.build([(scan(OLD, engine="radio"), kept)])

    assert len(built.sightings) == 7 and all(known.scans == [OLD] for known in built.sightings)


# -- the link -------------------------------------------------------------------------------------

def test_a_host_and_a_sighting_with_one_hardware_address_are_linked_by_it():
    built = inventory.build([(scan(NEW, host("10.0.0.5", mac="02:00:00:CC:DD:01")), []),
                             (scan(OLD, engine="radio"), [seen("station", MAC)])])

    assert built.links == [inventory.Link("10.0.0.5", "station", MAC, "mac")]


def test_a_link_is_made_for_each_sighting_that_carries_the_address():
    kept = [seen("station", MAC, ap="02:00:00:aa:bb:01"), seen("probe", MAC, "Cafe"),
            seen("ble_device", MAC, "Phone"), seen("ap", "02:00:00:aa:bb:01")]

    built = inventory.build([(scan(NEW, host("10.0.0.5", mac=MAC)), []),
                             (scan(OLD, engine="radio"), kept)])

    assert [(link.kind, link.address) for link in built.links] == [
        ("station", MAC), ("probe", MAC), ("ble_device", MAC)]


def test_a_host_with_no_hardware_address_and_a_report_with_none_are_linked_to_nothing():
    built = inventory.build([
        (scan(NEW, host("10.0.0.5"), host(name=MAC)), []),
        (scan(OLD, engine="radio"), [seen("station", MAC), seen("ble_report", "", MAC)])])

    assert built.links == []


def test_an_address_the_host_had_in_an_older_scan_still_links_it():
    built = inventory.build([(scan(OLD, host("10.0.0.5", mac=MAC)), []),
                             (scan(NEW, host("10.0.0.5")), []),
                             (scan(MID, engine="radio"), [seen("station", MAC)])])

    assert [(link.host, link.address) for link in built.links] == [("10.0.0.5", MAC)]


def test_nothing_kept_is_an_empty_inventory():
    assert inventory.build([]) == inventory.Inventory([], [], [])
