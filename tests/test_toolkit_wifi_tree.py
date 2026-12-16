import struct

from src.core.toolkit.field_registry import ByteSpan, DispatchKey, FieldRegistry, Opaque
from src.core.toolkit.wifi_tree import register_wifi_decoders


def registry():
    result = FieldRegistry()
    register_wifi_decoders(result)
    return result


def beacon(elements=b"", *, protected=False):
    control = 0x4080 if protected else 0x0080
    return struct.pack("<H", control) + b"\x00" * 22 + b"\x00" * 12 + elements


def radiotap(body, *, frequency=2412, signal=-42):
    present = (1 << 3) | (1 << 5)
    header = struct.pack("<BBHI", 0, 0, 14, present)
    return header + struct.pack("<HHb", frequency, 0, signal) + b"\x00" + body


def values(node):
    return {field.name: field.value for field in node.fields}


def test_radiotap_beacon_has_channel_signal_and_bounded_name():
    body = beacon(b"\x00\x04Cafe\x03\x01\x06")
    data = radiotap(body)
    root = registry().decode(DispatchKey("link", 127), data)
    assert root.protocol == "radiotap"
    assert values(root)["channel"] == 1
    assert values(root)["signal_dbm"] == -42
    (frame,) = root.children
    assert frame.span == ByteSpan(14, len(body))
    assert values(frame) == {
        "class": "management", "subtype": 8, "protected": False,
        "ssid": "Cafe", "channel": 6,
    }
    assert frame.children == ()


def test_protected_frame_body_stays_opaque():
    body = beacon(b"\x00\x04secret", protected=True)
    root = registry().decode(DispatchKey("link", 105), body)
    assert values(root) == {"class": "management", "subtype": 8, "protected": True}
    assert root.children == (
        Opaque(DispatchKey("wifi.protected", "body"), ByteSpan(24, len(body) - 24), body[24:], "unknown"),
    )


def test_broken_element_keeps_partial_fields_and_rest_opaque():
    body = beacon(b"\x03\x01\x0b\x00\x06abc")
    root = registry().decode(DispatchKey("link", 105), body)
    assert values(root)["channel"] == 11
    assert "ssid" not in values(root)
    assert root.children == (
        Opaque(DispatchKey("wifi.undecoded", "body"), ByteSpan(39, 5), b"\x00\x06abc", "unknown"),
    )


def test_invalid_names_do_not_become_fields():
    for raw in (b"bad\x00name", b"\xff", b"A" * 33, b"\xe2\x80\xae"):
        body = beacon(bytes((0, len(raw))) + raw + b"\x03\x01\x06")
        root = registry().decode(DispatchKey("link", 105), body)
        assert "ssid" not in values(root)
        assert values(root)["channel"] == 6


def test_short_header_keeps_partial_class_and_tail():
    body = b"\x80\x00abc"
    root = registry().decode(DispatchKey("link", 105), body)
    assert values(root)["class"] == "management"
    assert root.children[0].span == ByteSpan(2, 3)


def test_radiotap_unknown_field_keeps_frame_location():
    body = beacon(b"\x00\x01A")
    header = struct.pack("<BBHI", 0, 0, 8, 1 << 14)
    root = registry().decode(DispatchKey("link", 127), header + body)
    assert root.children[0].protocol == "wifi"
    assert values(root.children[0])["ssid"] == "A"
