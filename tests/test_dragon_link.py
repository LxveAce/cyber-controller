from types import SimpleNamespace

from src.core.alerts.dragon import _CATEGORIES, DragonLink, _grade
from src.core.device_manager import Origin
from src.protocols import dragon_detector
from src.protocols.dragon_detector import DragonDetectorProtocol


class Ingestor:
    def __init__(self):
        self.parser = DragonDetectorProtocol()
        self.observer = None

    def add_event_observer(self, callback):
        self.observer = callback

    def remove_event_observer(self, callback):
        self.observer = None

    def parser_for(self, port):
        return self.parser


class Manager:
    def __init__(self):
        self.connection = object()
        self.device = SimpleNamespace(port="COM4", firmware="dragon-detector")
        self.sent = []

    def on_connection_opened(self, callback):
        self.opened = callback

    def on_device_changed(self, callback):
        self.changed = callback

    def on_device_disconnected(self, callback):
        self.disconnected = callback

    def remove_connection_opened_callback(self, callback):
        assert callback is self.opened
        self.opened = None

    def remove_device_changed_callback(self, callback):
        assert callback is self.changed
        self.changed = None

    def remove_device_disconnected_callback(self, callback):
        assert callback is self.disconnected
        self.disconnected = None

    def get_device(self, port):
        return self.device

    def bind(self, port):
        return SimpleNamespace(conn=self.connection)

    def send_text(self, port, command, *, origin, bound):
        self.sent.append((port, command, origin, bound.conn))
        return True


class Hub:
    def __init__(self):
        self.rows = []
        self.notices = []

    def publish(self, channel, item):
        if channel == "detector":
            self.rows.append((channel, item))
        else:
            self.notices.append((channel, item))


def test_every_known_title_reaches_detector_gate():
    ingestor, manager, hub = Ingestor(), Manager(), Hub()
    link = DragonLink(ingestor, manager, hub)
    for title in _CATEGORIES:
        event = ingestor.parser.parse_line(f"ALERT {title}: Detector / -57 dBm / payload marker")
        assert isinstance(event, dragon_detector.DragonAlert)
        ingestor.observer(event, "COM4")
    assert len(hub.rows) == len(_CATEGORIES)
    assert all(channel == "detector" for channel, _ in hub.rows)
    assert all(alert.transport == "dragon" and alert.sources[0].family == "dragon"
               for _, alert in hub.rows)
    assert link.status()["alerts"] == len(_CATEGORIES)
    assert manager.sent == [("COM4", "badge info", Origin.AUTOMATIC, manager.connection)]
    assert hub.notices == [("status", {"source": "dragon", "port": "COM4", "state": "connected"})]
    link.close()
    assert manager.opened is manager.changed is manager.disconnected is None


def test_long_and_unknown_lines_are_discarded():
    ingestor, manager, hub = Ingestor(), Manager(), Hub()
    link = DragonLink(ingestor, manager, hub)
    assert ingestor.parser.parse_line("ALERT Flock: -55 dBm / " + "x" * 500) is None
    assert ingestor.parser.dropped == 1
    event = ingestor.parser.parse_line("ALERT Unknown: -55 dBm / clue")
    ingestor.observer(event, "COM4")
    assert link.status()["unknown"] == 1
    assert hub.rows == []
    link.close()


def test_version_query_once_per_connection():
    ingestor, manager, hub = Ingestor(), Manager(), Hub()
    link = DragonLink(ingestor, manager, hub)
    manager.opened("COM4", manager.connection)
    manager.changed(manager.device)
    event = ingestor.parser.parse_line("BADGE_INFO 1.2.3")
    assert event == dragon_detector.DragonInfo(version="1.2.3")
    ingestor.observer(event, "COM4")
    assert link.status()["versions"] == {"COM4": "1.2.3"}
    assert len(manager.sent) == 1
    manager.connection = object()
    manager.opened("COM4", manager.connection)
    assert len(manager.sent) == 2
    link.close()


def test_evidence_grade_uses_recon_clues_conservatively():
    assert _grade("Flock", "Flock accessory service; camera identity unverified") == "high"
    assert _grade("Body cameras (axon)", "Axon hotspot name pattern; spoofable") == "low"
    assert _grade("iBeacon", "Apple iBeacon format; beacon purpose unverified") == "low"
    assert _grade("WATCH LIST HIT", "unknown") == "high"
    assert _grade("Disconnect burst (deauth)", "unknown") == "medium"
    assert _grade("Dragon fox", "unknown") == "low"
    assert _grade("Flock", "unknown") == "medium"


def test_alert_extremes_and_detector_byte_limit():
    parser = DragonDetectorProtocol()
    for rssi in (-999, 999):
        line = f"ALERT Test: {rssi} dBm / clue"
        assert parser.parse_line(line) == dragon_detector.DragonAlert(
            title="Test", name="", rssi=rssi, evidence="clue")
    for rssi in (-1000, 1000):
        assert parser.parse_line(f"ALERT Test: {rssi} dBm / clue") is None

    for prefix in ("BADGE_INFO ", "ALERT Test: -1 dBm / "):
        line = (prefix + "é").ljust(511, "x")
        assert len(line.encode()) == 512
        assert parser.parse_line(line) is not None
        assert parser.parse_line(line + "x") is None
    assert parser.dropped == 2
