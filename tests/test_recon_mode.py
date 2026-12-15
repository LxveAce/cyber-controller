import time
from types import SimpleNamespace

from src.core.alerts.classify import Verdict
from src.core.alerts.recon import ReconMode


class Hub:
    def __init__(self):
        self.listeners = {}
        self.alerts = []

    def subscribe(self, channel, callback):
        self.listeners[channel] = callback
        return lambda: self.listeners.pop(channel, None)

    def publish(self, channel, item):
        if channel == "alert":
            self.alerts.append(item)


class Source:
    def __init__(self):
        self.started = []
        self.stopped = 0

    def status(self):
        return {"running": False}

    def start(self, session, request):
        self.started.append((session, request))
        return {"ok": True}

    def stop(self):
        self.stopped += 1


class Context:
    def __init__(self, sources=None, drive=None):
        self.hub = Hub()
        self.sources = sources or {}
        self.drive = drive

    def service(self, name):
        if name == "drive":
            return self.drive
        return self.sources.get(name)

    def load_settings(self):
        return {"alerts": {"recon_categories": ["camera"], "recon_display_min": "low",
                           "recon_alert_min": "medium"}}


def test_running_drive_refuses_without_starting_source():
    source = Source()
    ctx = Context({"hostradio": source}, SimpleNamespace(state=lambda: {"state": "running"}))
    recon = ReconMode(ctx)

    result = recon.start({"sources": ["hostradio"]})

    assert result["ok"] is False
    assert source.started == []


def test_alert_evidence_and_source_ownership(tmp_path, monkeypatch):
    monkeypatch.setattr("src.core.alerts.recon.install.alerts_dir", lambda: tmp_path)
    source = Source()
    ctx = Context({"hostradio": source})
    recon = ReconMode(ctx)
    assert recon.start({"sources": ["hostradio"]})["running"]
    sighting = SimpleNamespace(kind="ble", address="AA:BB:CC:DD:EE:FF", address_type="public",
                               name="Camera", rssi=-45, heard_at=time.time(), source=None,
                               lat=None, lon=None, auth="", channel=None, frequency_mhz=None, band="",
                               advertisement_hex=None, mfgr_id=0x0C19)

    ctx.hub.listeners["observation"](sighting)
    recon.stop()

    state = recon.state()
    assert state["flagged"] == state["alerts"] == 1
    assert recon.devices()[0]["category"] == "camera"
    assert len(ctx.hub.alerts) == 1
    assert len(list((tmp_path / "recon").glob("recon_*.jsonl"))) == 1
    assert source.started == [(None, {"sources": ["hostradio"]})]
    assert source.stopped == 1


def test_device_limit_prefers_retiring_unflagged(tmp_path, monkeypatch):
    monkeypatch.setattr("src.core.alerts.recon.install.alerts_dir", lambda: tmp_path)
    ctx = Context({"hostradio": Source()})
    recon = ReconMode(ctx)
    recon.start({"sources": ["hostradio"]})
    recon._log.append = lambda alert: True
    hit = Verdict("camera", "Camera", "high", "Camera signature")
    recon._consider("ble", "AA:BB:CC:00:00:00", "public", "Camera", -50, time.time(), None,
                    None, "", None, None, "", [hit])
    for index in range(1, 3001):
        recon._consider("ble", f"AA:BB:CC:{index >> 16:02X}:{index >> 8 & 255:02X}:{index & 255:02X}",
                        "public", "", -80, time.time(), None, None, "", None, None, "", [])
    recon.stop()

    assert recon.state()["devices"] == 3000
    assert recon.state()["dropped"] == 1
    assert recon.detail("ble:public:AA:BB:CC:00:00:00")["flagged"]


def test_co_travel_stays_tentative(tmp_path, monkeypatch):
    monkeypatch.setattr("src.core.alerts.recon.install.alerts_dir", lambda: tmp_path)
    ctx = Context({"hostradio": Source()})
    recon = ReconMode(ctx)
    recon.start({"sources": ["hostradio"]})
    recon._log.append = lambda alert: True
    hit = Verdict("camera", "Camera", "high", "Camera signature")
    start = time.time()
    for seconds, lat in ((0, 40.0), (300, 40.004), (700, 40.009)):
        recon._consider("ble", "AA:BB:CC:DD:EE:FF", "public", "Camera", -55,
                        start + seconds, None, {"lat": lat, "lon": -74.0}, "", None, None, "", [hit])
    recon.stop()

    assert recon.detail("ble:public:AA:BB:CC:DD:EE:FF")["follow"] is True
    assert recon.state()["alerts"] == 2
    assert "Possible co-travel" in recon.state()["history"][0]["evidence"][1]
