"""Offline replay of mesh observations and recorder health."""

from src.core.field.mesh import MeshPacket
from src.core.toolkit.mesh_history import MeshHistory, MeshSession
from src.core.toolkit.tunnel_file import TunnelSummary


def packet(at, sender, *, event_id=None, hops=None, rssi=-90, mqtt=False, seq=1):
    decoded = {"via_mqtt": mqtt}
    if event_id is not None:
        decoded["id"] = event_id
    return MeshPacket(seq, at, "meshtastic", 906_000_000, 7, 125_000,
                      rssi, 3.0, 24, sender, "Packet", decoded, hops)


def summary(*, dropped=0, state="closed"):
    return TunnelSummary("synthetic-receiver", "1.2", 4,
                         dropped if state == "closed" else None,
                         0 if state == "closed" else None, state)


def test_two_sessions_keep_edge_sources_and_explicit_loss_only():
    a = MeshSession("morning", "receiver-a", summary(dropped=2), (
        packet(10, "00000001", event_id="public-1", hops=0, seq=1),
        packet(11, "00000001", event_id="public-1", hops=0, seq=2),
        packet(12, "00000002", event_id="public-2", hops=2, seq=4),
        packet(13, "00000003", hops=None, seq=5),
    ))
    b = MeshSession("evening", "receiver-b", summary(), (
        packet(20, "00000001", event_id="public-1", hops=0, rssi=-110, seq=1),
        packet(21, "00000004", hops=None, seq=8),
        packet(22, "00000005", hops=0, mqtt=True, seq=9),
    ))
    history = MeshHistory((a, b))

    early = history.at(12)
    assert [(edge.receiver, edge.sender, edge.path, edge.at) for edge in early.edges] == [
        ("receiver-a", "00000001", "direct", 10),
        ("receiver-a", "00000002", "reported", 12),
    ]
    assert early.identified_events == 2
    assert early.unidentified_observations == 0

    complete = history.at(22)
    assert len(complete.edges) == 6
    assert complete.identified_events == 2
    assert complete.unidentified_observations == 3
    assert complete.receivers == ("receiver-a", "receiver-b")
    assert [(edge.sender, edge.path) for edge in complete.edges][-2:] == [
        ("00000004", "unknown"), ("00000005", "unknown")]
    assert [item.explicit_drops for item in complete.health] == [2, 0]
    assert all(item.recorder_version == "1.2" for item in complete.health)
    assert not hasattr(complete, "routes")
    assert not hasattr(complete, "locations")
    assert not hasattr(complete.edges[0], "rssi")


def test_missing_event_id_does_not_create_a_drop_or_a_route():
    session = MeshSession("torn", "receiver-a", summary(state="torn"), (
        packet(10, "00000001", seq=1, rssi=-20),
        packet(20, "00000001", seq=100, rssi=-120),
    ))
    graph = MeshHistory((session,)).at(20)
    assert graph.identified_events == 0
    assert graph.unidentified_observations == 2
    assert [edge.path for edge in graph.edges] == ["unknown", "unknown"]
    assert graph.health[0].explicit_drops is None
    assert graph.health[0].close_state == "torn"


def test_rejects_reused_session_name():
    session = MeshSession("same", "receiver-a", summary(), ())
    try:
        MeshHistory((session, session))
    except ValueError as error:
        assert "unique" in str(error)
    else:
        raise AssertionError("Expected duplicate session rejection")
