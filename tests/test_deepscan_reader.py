import sys
from types import SimpleNamespace

from src.core import tool_process
from src.core.field.hub import FieldHub
from src.core.hostradio import deepscan
from tests.test_survey_security_label import beacon, tshark_line


def test_capture_lines_are_read_from_a_real_pipe(monkeypatch):
    line = tshark_line(beacon())
    script = f"import sys, time\nfor _ in range(3):\n    print({line!r}, flush=True)\ntime.sleep(1.5)\n"
    started = []
    owned_tree = tool_process.OwnedTree

    def child(argv, env, *, own):
        started.append(argv)
        return owned_tree([sys.executable, "-c", script], None)

    monkeypatch.setattr(deepscan.tool_process, "OwnedTree", child)
    monkeypatch.setattr(deepscan.service._owners, "claim", lambda radio, owner: None)
    monkeypatch.setattr(deepscan._Listener, "mode", lambda self: SimpleNamespace(name="managed"))
    monkeypatch.setattr(deepscan._Listener, "restore",
                        lambda self, *calls: self.release("verified"))
    hub = FieldHub()
    seen = []
    hub.subscribe("observation", seen.append)
    scan = deepscan.DeepScan(SimpleNamespace(hub=hub))
    worker = deepscan._Listener(dict(interface="wlan1", bands=["2.4"]), [])
    scan._run(worker, "tshark", None)
    assert started and started[0][0] == "tshark"
    assert worker.error == "Capture process stopped"
    assert worker.frames == 3
    assert [row.auth for row in seen] == ["[WPA2-PSK-CCMP][ESS]"] * 3
