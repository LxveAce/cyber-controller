from src.core import cross_comm_hub, update_checker
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import _build_web_runtime
from src.ui.web.workspace.kit.web_context import OBSERVED, extension
from tests.test_analysis_runtime import Stream


class Hub:
    captures = router = sensing = None

    def __init__(self, *_args, **_kwargs):
        self.ingestor = Stream()
        self.store = object()

    def initialize(self, *, journal=None):
        pass

    def fence(self):
        pass

    def close(self):
        pass

    def in_callback(self):
        return False


def test_factory_attaches_to_its_hub_and_detaches_on_close(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setattr(cross_comm_hub, "CrossCommHub", Hub)
    monkeypatch.setattr(update_checker.UpdateChecker, "start", lambda self: True)
    app, _, runtime = _build_web_runtime(
        DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
        host="127.0.0.1", port=12345, audit=None, desktop_token=None)
    hub = app.config["cc_hub"]
    try:
        assert app.extensions["cc_observed"] is hub.store
        with app.app_context():
            assert extension(OBSERVED) is hub.store
        assert len(hub.ingestor.analyzers) == 1
        hub.ingestor.emit("ble_found", {"addr": "aa:bb:cc:dd:ee:ff", "rssi": -40})
        assert app.extensions["cc_analyzers"].ble.device_count == 1
    finally:
        runtime.begin_close()
        runtime.close()
    assert hub.ingestor.observers == []
