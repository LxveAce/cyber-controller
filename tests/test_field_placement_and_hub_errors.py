import logging
from types import SimpleNamespace

from src.core.field.geo import Fix
from src.core.field.hub import FieldHub
from src.core.field.source import SourceRef
from src.core.qmnode.feed import NodeFeed
from src.core.qmnode.wire import WifiSeen

NODE = SourceRef("qm_node", "0123456789ab", via="", hops=None, air=False)
LAST_FIX = Fix(1000.0, 1, 2, None, None, None, None, None, "3d", 4, "manual", True)


def node_sighting(heard_at):
    hub = FieldHub()
    seen = []
    hub.subscribe("observation", seen.append)
    position = SimpleNamespace(nearest=lambda when: LAST_FIX)
    NodeFeed(hub, position).on_record(
        NODE, WifiSeen(1, 0, "10:20:30:40:50:60", -60, 1, 2412, 3, 4, 4, 0, "net"), heard_at)
    (row,) = seen
    return row


def test_node_sighting_long_after_the_last_fix_is_unplaced():
    assert node_sighting(1002.0).lat == 1
    row = node_sighting(1010.0)
    assert row.lat is None and row.lon is None and row.accuracy_m is None


def test_failing_subscriber_is_logged_once_and_counted(caplog):
    hub = FieldHub()

    def broken(item):
        raise RuntimeError("cannot record")

    unsubscribe = hub.subscribe("status", broken)
    with caplog.at_level(logging.ERROR, logger="src.core.field.hub"):
        hub.publish("status", {})
        hub.publish("status", {})
    logged = [record for record in caplog.records if record.name == "src.core.field.hub"]
    assert len(logged) == 1 and logged[0].exc_info is not None
    assert "broken" in logged[0].getMessage() and "status" in logged[0].getMessage()
    assert "cannot record" in caplog.text
    (error,) = hub.errors()
    assert (error.channel, error.count, error.error_type) == ("status", 2, "RuntimeError")
    assert "broken" in error.subscriber
    assert "cannot record" not in repr(error)
    unsubscribe()
    assert hub.errors() == []
