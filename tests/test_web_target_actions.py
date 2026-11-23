"""What a board can do to a target, listed and run from the workspace.

The routes go through the real app, a real hub and a real target pool, over the stand-in serial
port of the send gate's tests. A run goes through the core's run of one action, so every check is
made before anything is written, and each line goes to the connection the run began on.
"""
from __future__ import annotations

import copy

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings
from src.core import safety
from src.core.cross_comm_hub import CrossCommHub
from src.core.flash_engine import FlashEngine
from src.models.target import Target, TargetType
from src.ui.web import app as webapp
from tests.ports import identified
from tests.test_web_send_gate import HDR, Rig

BSSID = "AA:BB:CC:DD:EE:01"
DEAUTH = ["select -a 3", "attack -t deauth"]
PMKID = ["channel -s 6", "sniffpmkid"]


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture
def safety_settings(monkeypatch):
    """What the two Safety switches say. Confirmations are asked for unless a test turns them
    off."""
    state = copy.deepcopy(app_settings.DEFAULTS)
    monkeypatch.setattr(app_settings, "load_settings", lambda: copy.deepcopy(state))

    def set_(confirm=True):
        state["safety"] = {**state["safety"], "confirm_dangerous": confirm}
    set_()
    return set_


class Workspace(Rig):
    """The app over stand-in ports, with the hub the web runtime puts on it, and the flash
    engine whose busy ports it asks about."""

    def __init__(self, monkeypatch, apps):
        super().__init__(monkeypatch, apps)
        self.engine = FlashEngine()
        self.hub = None

    def start(self, hub=True, **kwargs):
        self.app, self.sio = webapp.create_app(
            self.dm, self.engine, self.bus, self.pool, audit=self.audit, **kwargs)
        self._apps.append(self.app)
        if hub:
            self.hub = CrossCommHub(self.dm, self.bus, self.pool)
            self.app.config["cc_hub"] = self.hub
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
        return self.client

    def board(self, port="COM7", firmware="marauder"):
        """A board on *port*, connected and identified, as Identify leaves it."""
        conn = self.open(port, firmware)
        identified(self.dm, port)
        return conn

    def found(self, port="COM7", index=3, mac=BSSID) -> str:
        """The access point *mac* that the board on *port* found as number *index*. Gives its
        key."""
        seen = Target(mac=mac, target_type=TargetType.AP, ssid="Lab", channel=6,
                      device_source=port, extra={"index": index})
        self.pool.add(seen)
        return seen.key

    def actions(self, key):
        return self.client.get("/api/targets/actions", query_string={"target": key})


@pytest.fixture
def ws(monkeypatch, safety_settings):
    apps: list = []
    workspace = Workspace(monkeypatch, apps)
    yield workspace
    if workspace.hub is not None:
        workspace.hub.close()
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


def _action(board, name):
    return next(action for action in board["actions"] if action["name"] == name)


# -- the list ---------------------------------------------------------------------------------

def test_a_network_lists_what_the_board_that_found_it_can_do(ws):
    ws.board()
    ws.start()
    key = ws.found()

    answer = ws.actions(key)

    assert answer.status_code == 200
    body = answer.get_json()
    assert (body["target"], body["none"]) == (key, "")
    [board] = body["boards"]
    assert (board["port"], board["firmware"]) == ("COM7", "marauder")
    deauth = _action(board, "Deauth AP")
    assert (deauth["category"], deauth["lines"], deauth["danger"]) == ("attack", DEAUTH, "lab-only")
    assert deauth["label"] == safety.lab_only_warning_text("select -a 3 ; attack -t deauth",
                                                           "lab-only")
    assert (deauth["uses_index"], deauth["needs_argument"]) == (True, False)
    assert deauth["description"].startswith("Disconnect all clients from this AP.")
    pmkid = _action(board, "Sniff PMKID")
    assert (pmkid["category"], pmkid["lines"], pmkid["danger"], pmkid["label"]) == (
        "capture", PMKID, "", "")
    assert pmkid["uses_index"] is False


def test_the_list_is_given_only_to_a_session_that_signed_in(ws):
    ws.board()
    ws.start()
    key = ws.found()
    stranger = ws.app.test_client()

    assert stranger.get("/api/targets/actions", query_string={"target": key}).status_code == 401


def test_a_window_with_no_device_layer_says_so(ws):
    ws.board()
    ws.start(hub=False)

    answer = ws.actions(ws.found())

    assert answer.status_code == 503
    assert answer.get_json() == {"error": "The device layer is not running in this window."}


def test_a_device_layer_whose_actions_did_not_load_says_so(ws):
    ws.board()
    ws.start()
    ws.hub.action_resolver = None

    answer = ws.actions(ws.found())

    assert answer.status_code == 503
    assert answer.get_json() == {
        "error": "Target actions could not be loaded in this run. The log says why."}


def test_a_target_no_longer_in_the_list_is_said_to_be_gone(ws):
    ws.board()
    ws.start()

    answer = ws.actions("ap:" + BSSID)

    assert answer.status_code == 404
    assert answer.get_json() == {"error": "That target is no longer in the list. Scan again."}


@pytest.mark.parametrize("key", ["", "ap:" + "A" * 298], ids=["missing", "one too long"])
def test_a_key_that_is_missing_or_too_long_is_refused(ws, key):
    ws.board()
    ws.start()

    answer = ws.actions(key)

    assert answer.status_code == 400
    assert "target" in answer.get_json()["error"]


def test_a_key_of_the_longest_length_taken_is_looked_for(ws):
    ws.board()
    ws.start()

    assert ws.actions("ap:" + "A" * 297).status_code == 404


def test_with_no_board_connected_the_list_says_so(ws):
    ws.start()

    body = ws.actions(ws.found()).get_json()

    assert body == {"target": "ap:" + BSSID, "boards": [], "none": "No board is connected."}


def test_with_no_board_that_has_an_action_for_it_the_list_says_so(ws):
    ws.board(firmware="meshtastic")
    ws.start()

    body = ws.actions(ws.found()).get_json()

    assert body["boards"] == []
    assert body["none"] == "No connected board has an action for this kind of target."


def test_only_the_board_that_found_a_network_offers_its_numbered_actions(ws):
    ws.board("COM7")
    ws.board("COM8")
    ws.start()

    boards = {board["port"]: board for board in ws.actions(ws.found("COM7")).get_json()["boards"]}

    assert "Deauth AP" in {action["name"] for action in boards["COM7"]["actions"]}
    assert "Deauth AP" not in {action["name"] for action in boards["COM8"]["actions"]}
    assert "Sniff PMKID" in {action["name"] for action in boards["COM8"]["actions"]}
