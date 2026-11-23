"""The mesh card's route in the real app, over the real hub with boards that are stand-ins.

Each board is a connection the test drives: the hub's own Meshtastic backend is fed the frames a
node sends after the config request. No port is opened and nothing is written by the route.
"""
from __future__ import annotations

import time

import pytest

pytest.importorskip("flask")

from src.core.flash_engine import FlashEngine  # noqa: E402
from src.ui.web.app import create_app  # noqa: E402
from tests.test_mesh_status_api import OWN, _burst  # noqa: E402
from tests.test_meshtastic_hub_wireup import _bare_hub, _plug  # noqa: E402

NO_NODE = "No Meshtastic node is connected and identified."
CHOOSE = "More than one Meshtastic node is connected. Choose one."
NOT_A_MESH_PORT = "That port has no Meshtastic node the app has identified."


@pytest.fixture
def mesh_app(monkeypatch, tmp_path, request):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    hub = _bare_hub(request)
    app, _ = create_app(hub.dm, FlashEngine(), hub.bus, hub.pool)
    app.config["cc_hub"] = hub
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
    return app, client, hub


def _status(client, query=""):
    response = client.get("/api/mesh/status" + query)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    return response.get_json()


def test_the_only_node_is_read_without_a_port(mesh_app):
    _, client, hub = mesh_app
    conn = _plug(hub, "COM-MESH")
    _burst(conn)
    r = _status(client)
    assert r["available"] is True and r["port"] == "COM-MESH"
    assert r["identity"]["num"] == OWN and r["identity"]["hardware"] == "HELTEC_V3"
    assert r["radio"] == {"region": "EU_868", "preset": "MEDIUM_FAST", "custom": False}
    assert r["mesh"] == {"nodes_known": 0, "heard_directly": 0}
    assert isinstance(r["freshness"]["age_s"], int)
    empty = _status(client, "?port=")          # an empty port is no port
    assert empty["available"] is True and empty["port"] == "COM-MESH"


def test_two_nodes_ask_for_a_port_and_each_port_answers_for_itself(mesh_app):
    _, client, hub = mesh_app
    _burst(_plug(hub, "COM-B"))
    _plug(hub, "COM-A")                       # connected, still waiting for its config
    r = _status(client)
    assert r["available"] is False and r["reason"] == "port-required"
    assert r["message"] == CHOOSE and r["ports"] == ["COM-A", "COM-B"]
    assert "identity" not in r and "port" not in r

    b = _status(client, "?port=COM-B")
    assert b["available"] is True and b["port"] == "COM-B"
    a = _status(client, "?port=COM-A")
    assert a["available"] is False and a["port"] == "COM-A"
    assert a["reason"] == "owner-not-admitted"
    assert a["message"] == "The node is still sending its settings and its node list."


@pytest.mark.parametrize("port", ["COM-MARAUDER", "COM-NOWHERE", "<b>x</b>", "x" * 300])
def test_a_port_without_a_mesh_node_is_not_repeated_back(mesh_app, port):
    _, client, hub = mesh_app
    _burst(_plug(hub, "COM-MESH"))
    _plug(hub, "COM-MARAUDER", firmware="marauder")
    response = client.get("/api/mesh/status", query_string={"port": port})
    r = response.get_json()
    assert r["available"] is False and r["reason"] == "not-a-mesh-port"
    assert r["message"] == NOT_A_MESH_PORT
    assert port not in response.get_data(as_text=True)
    assert "COM-MESH" not in response.get_data(as_text=True)


def test_no_node_and_no_hub_say_so(mesh_app):
    app, client, hub = mesh_app
    _plug(hub, "COM-NOT-IDENTIFIED", identify=False)
    for r in (_status(client), _status(client, "?port=")):
        assert r["available"] is False and r["reason"] == "no-mesh-node"
        assert r["message"] == NO_NODE and "ports" not in r and "port" not in r
    del app.config["cc_hub"]
    r = _status(client)
    assert (r["reason"], r["message"]) == ("no-mesh-node", NO_NODE)
    r = _status(client, "?port=COM-NOT-IDENTIFIED")
    assert (r["reason"], r["message"]) == ("not-a-mesh-port", NOT_A_MESH_PORT)


def test_the_readme_says_what_the_app_does_with_a_meshtastic_node_and_what_not(repo_root):
    readme = (repo_root / "README.md").read_text(encoding="utf-8")
    row = next(line for line in readme.splitlines() if line.startswith("| **Meshtastic node** |"))
    assert "link SNR" not in row and "no production transport provider" not in row
    assert "Messages are not in it" not in row
    for done in ("status card", "list of nodes and channels", "sent and received while it runs",
                 "in memory", "sends a message", "no page yet"):
        assert done in row, done
    for not_done in ("positions of other nodes are not shown", "does not confirm delivery",
                     "gone when the app closes"):
        assert not_done in row, not_done


def test_no_other_line_of_the_readme_calls_the_mesh_unfinished(repo_root):
    readme = (repo_root / "README.md").read_text(encoding="utf-8")
    for unfinished in ("Mesh integration", "Mesh provider"):
        assert unfinished not in readme, unfinished
    observe = next(line for line in readme.splitlines()
                   if line.startswith("| **Observe connected devices** |"))
    assert "Meshtastic node" in observe and "no page" in observe
    ahead = readme[readme.index("Current development priorities"):]
    assert "A page for the Meshtastic node list and messages" in ahead


def test_the_app_reads_the_status_by_its_own_clock(mesh_app):
    _, client, hub = mesh_app
    before = int(time.time())
    for r in (_status(client), _status(client, "?port=COM-NOWHERE")):
        assert before <= r["read_at_epoch"] <= time.time()
    _burst(_plug(hub, "COM-MESH"))
    f = _status(client)["freshness"]
    assert before <= f["last_word_epoch"] <= f["read_at_epoch"] <= time.time()


def test_every_answer_of_the_route_is_read_at_the_clock_it_was_handed(request):
    from flask import Flask

    from src.core.mesh_messages import MeshMessages
    from src.ui.web import mesh_api

    hub = _bare_hub(request)
    clock = {"now": 1_000_000.6}
    app = Flask(__name__)
    mesh_api.register(app, hub=lambda: hub, requires_auth=lambda view: view,
                      requires_csrf=lambda view: view, now=lambda: clock["now"],
                      store=MeshMessages(), device_manager=hub.dm, emit=print, body=dict,
                      audit=print,
                      limited=lambda: False, known_port=lambda _: True)
    client = app.test_client()

    def answer(query=""):
        return client.get("/api/mesh/status" + query).get_json()

    for r in (answer(), answer("?port=COM-NOWHERE")):
        assert (r["read_at_epoch"], r["transport"]) == (1_000_000, "unknown")
    _burst(_plug(hub, "COM-A"))
    _plug(hub, "COM-B")
    r = answer()
    assert (r["reason"], r["read_at_epoch"], r["transport"]) == ("port-required", 1_000_000,
                                                                 "unknown")
    heard = hub.mesh_snapshot("COM-A")["last_word_epoch"]
    clock["now"] = heard + 7.5
    assert answer("?port=COM-A")["freshness"] == {
        "last_word_epoch": heard, "age_s": 7, "read_at_epoch": heard + 7}


def test_the_route_needs_a_signed_in_session_and_writes_nothing(mesh_app):
    app, client, hub = mesh_app
    conn = _plug(hub, "COM-MESH")
    _burst(conn)
    written = list(conn.written)
    assert app.test_client().get("/api/mesh/status").status_code == 401
    _status(client)
    _status(client, "?port=COM-MESH")
    assert client.post("/api/mesh/status").status_code in (400, 405)
    assert conn.written == written
