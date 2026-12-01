"""DeviceManager connection ownership + hotplug-during-connect hardening (bug-hunt #8, #27).

Uses a fake SerialConnection (monkeypatched) so no real serial port is opened."""

from __future__ import annotations

import pytest

#: What a board's parser adds to a word that answers a question the app sent it. A word that
#: would make the app less careful is taken only so (LxveOSProtocol.note_command).
ANSWER = {"answer": {}}


class _FakeConn:
    def __init__(self, port, baud=115200, line_ending="\n", dtr=False):
        self.port = port
        self.line_ending = line_ending
        self._open = False
        self.disconnected = 0
        self._state_cbs = []

    def on_state_change(self, cb):
        self._state_cbs.append(cb)

    def on_line(self, cb):
        pass

    def _fire(self):
        for cb in list(self._state_cbs):
            cb(self._open)

    def connect(self):
        self._open = True
        self._fire()

    def disconnect(self):
        self._open = False
        self.disconnected += 1
        self._fire()

    @property
    def is_connected(self):
        return self._open


def _dm(monkeypatch):
    import src.core.device_manager as DM
    from src.models.device import Device
    monkeypatch.setattr(DM, "SerialConnection", _FakeConn)
    dm = DM.DeviceManager()
    dm.add_device(Device(port="COM7"))
    return dm


def test_shared_connection_survives_until_last_owner_releases(monkeypatch):
    dm = _dm(monkeypatch)
    c1 = dm.open_connection("COM7", owner="devices_tab")
    c2 = dm.open_connection("COM7", owner="pterm")
    assert c1 is c2 and c1.is_connected  # one shared connection, two owners

    dm.close_connection("COM7", owner="pterm")  # one owner releases
    assert c1.is_connected                      # still alive — devices_tab still owns it
    assert dm.get_device("COM7").connected is True

    dm.close_connection("COM7", owner="devices_tab")  # last owner releases
    assert not c1.is_connected
    assert dm.get_device("COM7").connected is False


def test_concurrent_open_same_port_builds_one_connection(monkeypatch):
    """Two threads opening the SAME port at once must share ONE connection — not both build one and
    have the second overwrite (leak) the first. A per-port build lock serializes build+connect."""
    import threading
    import time

    import src.core.device_manager as DM
    from src.models.device import Device

    built: list[object] = []
    gate = threading.Event()

    class _SlowConn(_FakeConn):
        def __init__(self, port, baud=115200, line_ending="\n", dtr=False):
            super().__init__(port, baud, line_ending)
            built.append(self)

        def connect(self):
            gate.wait(2.0)  # hold the in-flight build so a second concurrent opener overlaps it
            super().connect()

    monkeypatch.setattr(DM, "SerialConnection", _SlowConn)
    dm = DM.DeviceManager()
    dm.add_device(Device(port="COM7"))

    results: dict[str, object] = {}

    def opener(name):
        results[name] = dm.open_connection("COM7", owner=name)

    t1 = threading.Thread(target=opener, args=("a",))
    t2 = threading.Thread(target=opener, args=("b",))
    t1.start()
    t2.start()
    time.sleep(0.15)  # both threads are now past the fast top-check; one holds build_lock, one waits
    gate.set()        # let the single in-flight connect() complete
    t1.join(3.0)
    t2.join(3.0)

    assert results["a"] is results["b"]              # one shared connection
    assert len(built) == 1                           # only ONE SerialConnection ever built (no leak)
    assert results["a"].disconnected == 0            # the single conn was never orphaned/disconnected
    assert dm._conn_owners.get("COM7") == {"a", "b"}  # both owners registered on the shared conn


def test_close_without_owner_force_closes(monkeypatch):
    dm = _dm(monkeypatch)
    c = dm.open_connection("COM7", owner="devices_tab")
    dm.close_connection("COM7")  # shutdown/hotplug path -> force close regardless of owners
    assert not c.is_connected and dm.get_device("COM7").connected is False


def test_an_attack_seen_running_is_kept_apart_when_the_connection_ends(monkeypatch):
    # The app cannot see a stop it was not connected for, so it keeps what it saw start.
    dm = _dm(monkeypatch)
    dm.open_connection("COM7", owner="devices_tab")
    dm.open_connection("COM7", owner="pterm")
    dev = dm.get_device("COM7")
    dev.apply_attack_seen({"started": "the evil portal"})
    dm.close_connection("COM7", owner="pterm")
    assert (dev.seen_running, dev.running_when_ended) == (("the evil portal",), ())
    dm.close_connection("COM7", owner="devices_tab")
    assert (dev.seen_running, dev.running_when_ended) == ((), ("the evil portal",))


def _lose(conn):
    """The link drops on its own: the connection says so, and is not closed by anyone."""
    conn._open = False
    conn._fire()


def _closed(dm, conn):
    dm.close_connection("COM7", owner="devices_tab")


def _lost(dm, conn):
    _lose(conn)


@pytest.mark.parametrize("end", [_closed, _lost])
def test_what_a_board_said_of_its_gate_holds_for_that_connection_only(monkeypatch, end):
    dm = _dm(monkeypatch)
    conn = dm.open_connection("COM7", owner="devices_tab")
    dev = dm.get_device("COM7")
    dev.apply_arm_state({"state": "pending", "window": 45, **ANSWER})
    dev.apply_arm_state({"state": "armed"})
    dev.attack_sent_at = dev.arm_state_since
    said = dev.arm_said

    end(dm, conn)

    assert (dev.arm_state, dev.arm_state_at, dev.arm_state_since, dev.attack_sent_at,
            dev.arm_window_s) == ("", None, None, None, None)
    assert dev.armed_when_ended is True
    assert dev.arm_said == said, "a step waiting for an answer must not take the end for one"


@pytest.mark.parametrize("end", [_closed, _lost])
def test_the_window_of_a_code_goes_with_its_connection(monkeypatch, end):
    dm = _dm(monkeypatch)
    conn = dm.open_connection("COM7", owner="devices_tab")
    dev = dm.get_device("COM7")
    dev.apply_arm_state({"state": "pending", "window": 45, **ANSWER})
    assert dev.arm_window_s == 45

    end(dm, conn)

    assert (dev.arm_state, dev.arm_window_s, dev.armed_when_ended) == ("", None, False)


@pytest.mark.parametrize("end", [_closed, _lost])
def test_why_an_answer_was_not_taken_goes_with_its_connection(monkeypatch, end):
    dm = _dm(monkeypatch)
    conn = dm.open_connection("COM7", owner="devices_tab")
    dev = dm.get_device("COM7")
    dev.apply_arm_state({"state": "safe", "answer": {"printing": True}})
    assert dev.not_taken == "printing"

    end(dm, conn)

    assert dev.not_taken == ""


@pytest.mark.parametrize("end", [_closed, _lost])
def test_attacks_seen_running_are_kept_apart_when_the_link_ends(monkeypatch, end):
    dm = _dm(monkeypatch)
    conn = dm.open_connection("COM7", owner="devices_tab")
    dev = dm.get_device("COM7")
    dev.apply_attack_seen({"started": "the BLE keyboard"})
    dev.apply_attack_seen({"started": "the evil portal"})

    end(dm, conn)

    assert (dev.seen_running, dev.running_when_ended) == (
        (), ("the BLE keyboard", "the evil portal"))


def test_a_board_whose_last_word_was_not_armed_did_not_end_armed(monkeypatch):
    dm = _dm(monkeypatch)
    dm.open_connection("COM7", owner="devices_tab")
    dev = dm.get_device("COM7")
    dev.apply_arm_state({"state": "armed"})
    dev.apply_arm_state({"state": "safe", **ANSWER})
    dm.close_connection("COM7", owner="devices_tab")
    assert dev.armed_when_ended is False


def test_ended_armed_holds_through_a_connection_in_which_the_board_said_nothing(monkeypatch):
    dm = _dm(monkeypatch)
    dev = dm.get_device("COM7")
    dm.open_connection("COM7", owner="devices_tab")
    dev.apply_arm_state({"state": "armed"})
    dm.close_connection("COM7", owner="devices_tab")
    dm.open_connection("COM7", owner="devices_tab")
    dev.apply_attack_seen({"started": "the evil portal"})
    dm.close_connection("COM7", owner="devices_tab")
    assert dev.armed_when_ended is True
    assert dev.running_when_ended == ("the evil portal",)

    dm.open_connection("COM7", owner="devices_tab")
    # The portal from before prints from the air: the answer counts once the app sent its stop.
    dev.apply_arm_state({"state": "safe", "answer": {"stopped": ["the evil portal"]}})
    dm.close_connection("COM7", owner="devices_tab")
    assert dev.armed_when_ended is False


def test_what_ran_when_two_connections_ended_is_named_once(monkeypatch):
    dm = _dm(monkeypatch)
    dev = dm.get_device("COM7")
    for _ in range(2):
        dm.open_connection("COM7", owner="devices_tab")
        dev.apply_attack_seen({"started": "the evil portal"})
        dm.close_connection("COM7", owner="devices_tab")
    assert dev.running_when_ended == ("the evil portal",)


def test_a_state_change_that_leaves_the_link_up_keeps_what_the_board_said(monkeypatch):
    dm = _dm(monkeypatch)
    conn = dm.open_connection("COM7", owner="devices_tab")
    dev = dm.get_device("COM7")
    dev.apply_arm_state({"state": "armed"})

    conn._fire()

    assert (dev.connected, dev.arm_state) == (True, "armed")


def test_a_link_the_app_did_not_open_forgets_what_the_board_said_when_it_is_lost():
    import src.core.device_manager as DM
    from src.models.device import Device
    dm = DM.DeviceManager()
    link = _FakeConn("NODE1")
    link.connect()
    dev = Device(port="NODE1", firmware="lxveos")
    dm.attach_connection(dev, link)
    dev.apply_arm_state({"state": "armed"})

    _lose(link)

    assert (dev.connected, dev.arm_state, dev.armed_when_ended) == (False, "", True)


def test_one_owner_letting_go_ends_no_connection(monkeypatch):
    dm = _dm(monkeypatch)
    dm.open_connection("COM7", owner="devices_tab")
    dm.open_connection("COM7", owner="pterm")
    dev = dm.get_device("COM7")
    dev.apply_arm_state({"state": "armed"})
    dm.close_connection("COM7", owner="pterm")
    assert (dev.arm_state, dev.armed_when_ended) == ("armed", False)


def test_open_connection_hotplug_during_connect_raises_and_cleans_up(monkeypatch):
    import src.core.device_manager as DM
    from src.models.device import Device
    dm = DM.DeviceManager()
    dm.add_device(Device(port="COM9"))

    class _RemovingConn(_FakeConn):
        def connect(self):
            super().connect()
            dm.remove_device("COM9")  # simulate a hot-unplug mid-connect (releases the registry entry)

    monkeypatch.setattr(DM, "SerialConnection", _RemovingConn)
    with pytest.raises(KeyError):
        dm.open_connection("COM9", owner="devices_tab")
    # The freshly opened orphan conn must be disconnected, not leaked, and no zombie left in the registry.
    assert dm.get_connection("COM9") is None


def test_error_state_reflects_in_device_connected(monkeypatch):
    """A mid-session serial ERROR (not a full unplug) must flip Device.connected False, so the UI stops
    showing 'connected' and the AutoRouter stops silently dropping routed commands to a dead port."""
    import src.core.device_manager as DM
    from src.core.serial_handler import ConnectionState
    from src.models.device import Device

    class _StatefulFake:
        def __init__(self, port, baud=115200, line_ending="\n", dtr=False):
            self.port = port
            self.line_ending = line_ending
            self._state = ConnectionState.DISCONNECTED
            self._cbs = []

        def on_state_change(self, cb):
            self._cbs.append(cb)

        def on_line(self, cb):
            pass

        def _set(self, s):
            self._state = s
            for cb in list(self._cbs):
                cb(s)

        def connect(self):
            self._set(ConnectionState.CONNECTED)

        def disconnect(self):
            self._set(ConnectionState.DISCONNECTED)

        def fail(self):
            self._set(ConnectionState.ERROR)  # transient glitch / reboot in the reader loop

        @property
        def is_connected(self):
            return self._state == ConnectionState.CONNECTED

    monkeypatch.setattr(DM, "SerialConnection", _StatefulFake)
    dm = DM.DeviceManager()
    dm.add_device(Device(port="COM7"))
    conn = dm.open_connection("COM7", owner="devices_tab")
    assert dm.get_device("COM7").connected is True
    conn.fail()
    assert conn.is_connected is False
    assert dm.get_device("COM7").connected is False  # indicator no longer lies
