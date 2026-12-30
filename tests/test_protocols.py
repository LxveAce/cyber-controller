"""Parser dispatch and event types use sample lines only. No device is needed."""

from __future__ import annotations

import pytest

protocols = pytest.importorskip("src.protocols")

from src.protocols.base import ParsedEvent  # noqa: E402  (after importorskip)
from src.protocols.events import Event  # noqa: E402
from src.protocols.marauder import MarauderProtocol  # noqa: E402
from src.protocols.ghost_esp import GhostESPProtocol  # noqa: E402
from src.protocols.bruce import BruceProtocol  # noqa: E402
from src.protocols.flipper import FlipperProtocol  # noqa: E402
from src.protocols.halehound import HaleHoundProtocol  # noqa: E402
from src.protocols.meshtastic import MeshtasticProtocol  # noqa: E402
from src.protocols.dragon_detector import DragonDetectorProtocol  # noqa: E402
from src.protocols.quartermaster_node import QuartermasterNodeProtocol  # noqa: E402


@pytest.mark.parametrize(
    "name, cls",
    [
        ("marauder", MarauderProtocol),
        ("ghost-esp", GhostESPProtocol),
        ("bruce", BruceProtocol),
        ("flipper", FlipperProtocol),
        ("halehound", HaleHoundProtocol),
        ("meshtastic", MeshtasticProtocol),
        ("quartermaster-node", QuartermasterNodeProtocol),
        ("quartermaster_node", QuartermasterNodeProtocol),
        ("dragon-detector", DragonDetectorProtocol),
    ],
)
def test_get_protocol_returns_expected_class(name: str, cls: type) -> None:
    assert isinstance(protocols.get_protocol(name), cls)


def test_get_protocol_unknown_falls_back_to_generic() -> None:
    proto = protocols.get_protocol("no-such-firmware")
    assert isinstance(proto, protocols.GenericProtocol)
    assert proto.protocol_name == "generic"


def test_get_protocol_empty_falls_back_to_generic() -> None:
    assert isinstance(protocols.get_protocol(""), protocols.GenericProtocol)


def test_get_protocol_underscore_alias_resolves() -> None:
    assert isinstance(protocols.get_protocol("ghost_esp"), GhostESPProtocol)


# (firmware name, sample serial line, expected event_type)
_SAMPLES = [
    (
        "marauder",
        "AP: CoffeeShop BSSID: AA:BB:CC:DD:EE:FF Ch: 6 RSSI: -42",
        "ap_found",
    ),
    (
        "ghost-esp",
        "SSID: HomeNet | BSSID: AA:BB:CC:DD:EE:FF | CH: 6 | RSSI: -42",
        "ap_found",
    ),
    (
        # Bruce uses a Flipper-style CLI. Other output counts as information rather than a
        # structured access point event.
        "bruce",
        "[WIFI] AP: CoffeeShop | BSSID: AA:BB:CC:DD:EE:FF | CH: 1 | RSSI: -50 | AUTH: WPA2",
        "info",
    ),
    (
        "flipper",
        "BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF | RSSI: -55",
        "info",
    ),
    (
        "halehound",
        "[GUARDIAN] ROGUE AP: EvilTwin | BSSID: AA:BB:CC:DD:EE:FF | CH: 6 | RSSI: -30",
        "rogue_ap",
    ),
    (
        "meshtastic",
        "Node: !a1b2c3d4 | Name: BaseCamp | SNR: 9.5 | Battery: 92%",
        "info",
    ),
    (
        "quartermaster-node",
        "@W,7,120,AA:BB:CC:DD:EE:FF,-61,6,2437,3,4,4,0002,436f66666565*3D",
        "ap_found",
    ),
]


@pytest.mark.parametrize(
    "name, line, expected_type",
    _SAMPLES,
    ids=[s[0] for s in _SAMPLES],
)
def test_parse_line_event_type(name: str, line: str, expected_type: str) -> None:
    from src.protocols.events import ApSeen, LineKind, TextLine
    from src.protocols.flipper import Format, Lookalike
    from src.protocols.quartermaster_node import NAME

    proto = protocols.get_protocol(name)
    event = proto.parse_line(line)
    if name in ("bruce", "meshtastic"):
        assert event == TextLine(kind=LineKind.INFO, text=line)
    elif name == "flipper":
        assert event == Lookalike(message=line, looks_like=Format.BT)
    elif name == NAME:
        assert isinstance(event, ApSeen) and event.name == "Coffee"
    elif name in ("ghost-esp", "halehound"):
        # A record holds no line. The reader of the port hands the line on beside it.
        assert isinstance(event, Event)
    else:
        assert isinstance(event, ParsedEvent)
        assert event.raw == line
    assert event.event_type == expected_type


def test_parse_line_empty_returns_none() -> None:
    for name, _line, _t in _SAMPLES:
        assert protocols.get_protocol(name).parse_line("   ") is None


def test_generic_parse_line_emits_info() -> None:
    from src.protocols.events import LineKind, TextLine

    event = protocols.get_protocol("raw").parse_line("anything at all")
    assert event == TextLine(kind=LineKind.INFO, text="anything at all")
    assert event.event_type == "info"
