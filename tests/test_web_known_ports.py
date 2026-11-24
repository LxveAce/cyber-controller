"""A request that names many ports looks at the system's ports once.

A port is known when a board is registered on it or when the system lists it as present. Listing
the system's ports is slow, so a request that names many ports the app has not registered lists
them once for all of them, and not once for each.
"""
from __future__ import annotations

import pytest

pytest.importorskip("flask")

from src.models.device import Device
from tests.test_web_broadcast_intents import system_ports
from tests.test_web_target_actions import _creds, safety_settings, ws  # noqa: F401

#: The most ports a request names, none of them registered, all of them plugged in.
PRESENT = [f"COM{100 + n}" for n in range(64)]


def signature_of(client, verb, ports):
    answer = client.get("/api/broadcast/intents", query_string={"ports": ",".join(ports)})
    assert answer.status_code == 200, answer.get_json()
    return next(intent["signature"] for intent in answer.get_json() if intent["verb"] == verb)


def test_the_list_of_intents_for_ports_not_registered_lists_the_system_s_ports_once(
        ws, monkeypatch):  # noqa: F811
    ws.board()
    ws.start()
    listed = system_ports(ws, monkeypatch, *PRESENT)

    answer = ws.client.get("/api/broadcast/intents", query_string={"ports": ",".join(PRESENT)})

    assert answer.status_code == 200
    assert len(listed) == 1


@pytest.mark.parametrize("verb", ["find_aps", "stop_all"])
def test_an_intent_for_ports_not_registered_lists_the_system_s_ports_once(
        ws, monkeypatch, verb):  # noqa: F811
    conn = ws.board()
    ws.start()
    listed = system_ports(ws, monkeypatch, *PRESENT)
    signature = signature_of(ws.client, verb, PRESENT)
    listed.clear()

    answer = ws.post("/api/broadcast/intent", {"verb": verb, "ports": PRESENT,
                                               "signature": signature})

    assert answer.status_code == 409, "none of the ports named has a board that is connected"
    assert len(listed) == 1
    assert conn.wire == []


def test_ports_that_are_all_registered_list_the_system_s_ports_not_at_all(
        ws, monkeypatch):  # noqa: F811
    ws.board("COM7")
    ws.board("COM8")
    ws.start()
    listed = system_ports(ws, monkeypatch, "COM5")

    answer = ws.client.get("/api/broadcast/intents", query_string={"ports": "COM7,COM8"})

    assert answer.status_code == 200
    assert listed == []


def test_the_first_port_known_neither_way_is_named(ws, monkeypatch):  # noqa: F811
    ws.board()
    ws.start()
    listed = system_ports(ws, monkeypatch, "COM5")

    answer = ws.client.get("/api/broadcast/intents",
                           query_string={"ports": "COM7,COM5,COM99,COM98"})

    assert (answer.status_code, answer.get_json()) == (
        400, {"error": "ports names a port the app does not know: COM99"})
    assert len(listed) == 1


def test_a_typed_command_for_ports_not_registered_lists_the_system_s_ports_once(
        ws, monkeypatch):  # noqa: F811
    conn = ws.board()
    ws.start()
    listed = system_ports(ws, monkeypatch, *PRESENT)

    answer = ws.post("/api/broadcast", {"command": "scanall", "ports": PRESENT})

    assert answer.status_code == 200
    assert answer.get_json()["results"] == [
        {"port": port, "error": "no active connection"} for port in PRESENT]
    assert len(listed) == 1
    assert conn.wire == []


def test_a_typed_command_answers_for_each_port_named_in_its_order(ws, monkeypatch):  # noqa: F811
    seven, eight = ws.board("COM7"), ws.board("COM8")
    ws.start()
    listed = system_ports(ws, monkeypatch, "COM5")

    answer = ws.post("/api/broadcast", {
        "command": "scanall", "ports": ["COM99", "COM8", "COM5", "COM7", "COM98", "COM8"]})

    assert answer.get_json()["results"] == [
        {"port": "COM99", "error": "unknown/unregistered port"},
        {"port": "COM8", "status": "sent"},
        {"port": "COM5", "error": "no active connection"},
        {"port": "COM7", "status": "sent"},
        {"port": "COM98", "error": "unknown/unregistered port"},
        {"port": "COM8", "status": "sent"}]
    assert len(listed) == 1
    assert (seven.wire, eight.wire) == (["scanall\n"], ["scanall\n"] * 2)


def times_listed(dm, monkeypatch):
    """Gives the list of the times the registered boards of *dm* are listed from now on."""
    listed, original = [], dm.list_devices

    def list_devices():
        listed.append(1)
        return original()
    monkeypatch.setattr(dm, "list_devices", list_devices)
    return listed


@pytest.mark.parametrize("ask", [
    lambda rig, ports: rig.client.get("/api/broadcast/intents",
                                      query_string={"ports": ",".join(ports)}),
    lambda rig, ports: rig.post("/api/broadcast", {"command": "scanall", "ports": ports}),
], ids=["the list of intents", "a typed command"])
def test_the_registered_boards_are_listed_as_often_for_64_ports_as_for_one(
        ws, monkeypatch, ask):  # noqa: F811
    ws.board()
    for port in PRESENT[1:]:
        ws.dm.add_device(Device(port=port, firmware="marauder"))
    ws.start()
    listed = times_listed(ws.dm, monkeypatch)
    times = []

    for ports in (["COM7"], ["COM7", *PRESENT[1:]]):
        listed.clear()
        assert ask(ws, ports).status_code == 200
        times.append(len(listed))

    assert times[0] == times[1]


def test_a_port_known_either_way_is_known_to_a_route_that_takes_one(ws, monkeypatch):  # noqa: F811
    ws.board()
    ws.start()
    listed = system_ports(ws, monkeypatch, "COM5")

    registered = ws.post("/api/command", {"port": "COM7", "command": "scanap"})
    assert (registered.status_code, listed) == (200, [])
    present = ws.post("/api/command", {"port": "COM5", "command": "scanap"})
    absent = ws.post("/api/command", {"port": "COM99", "command": "scanap"})

    assert present.get_json() != absent.get_json()
    assert absent.get_json() == {"error": "Unknown/unregistered port: COM99"}
    assert len(listed) == 2
