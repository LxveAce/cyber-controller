import pytest

from src.core.toolkit.field_registry import (
    ByteSpan,
    DispatchKey,
    Field,
    FieldRegistry,
    Layer,
    Opaque,
    Payload,
    ProtocolNode,
)

ROOT = DispatchKey("link", 7)
READING = DispatchKey("envelope.kind", 7)


def envelope(data: bytes) -> Layer | None:
    if len(data) < 2:
        return None
    return Layer(
        fields=(Field("kind", data[0], ByteSpan(0, 1)),),
        payloads=(Payload(DispatchKey("envelope.kind", data[0]), ByteSpan(1, len(data) - 1)),),
    )


def reading(data: bytes) -> Layer | None:
    if len(data) != 3:
        return None
    return Layer(
        fields=(
            Field("valid", bool(data[0] & 1), ByteSpan(0, 1)),
            Field("count", int.from_bytes(data[1:], "big"), ByteSpan(1, 2)),
        )
    )


@pytest.fixture
def registry():
    registry = FieldRegistry()
    registry.register("envelope", 1, (ROOT,), {"kind": int}, envelope)
    registry.register("reading", 2, (READING,), {"valid": bool, "count": int}, reading)
    return registry


def test_nested_fields_address_the_original_bytes(registry):
    data = b"\x07\x01\x02\x03"
    root = registry.decode(ROOT, data)
    assert isinstance(root, ProtocolNode)
    assert (root.protocol, root.version, root.span) == ("envelope", 1, ByteSpan(0, 4))
    assert root.fields == (Field("kind", 7, ByteSpan(0, 1)),)
    (child,) = root.children
    assert (child.protocol, child.version, child.span) == ("reading", 2, ByteSpan(1, 3))
    valid, count = child.fields
    assert valid.value is True
    assert valid.span == ByteSpan(1, 1)
    assert count == Field("count", 515, ByteSpan(2, 2))
    assert data[count.span.offset : count.span.end] == b"\x02\x03"


def test_siblings_each_get_the_full_remaining_depth():
    registry = FieldRegistry(max_depth=2)
    pair = Layer(payloads=(Payload(ROOT, ByteSpan(1, 2)), Payload(ROOT, ByteSpan(3, 2))))
    registry.register("pair", 1, (READING,), {}, lambda data: pair)
    registry.register("envelope", 1, (ROOT,), {"kind": int}, envelope)
    first, second = registry.decode(READING, b"\x00\x07a\x07b").children
    assert first.children == (Opaque(READING, ByteSpan(2, 1), b"a", "depth"),)
    assert second.children == (Opaque(READING, ByteSpan(4, 1), b"b", "depth"),)


def test_aliases_share_a_snapshot_of_the_field_types():
    registry = FieldRegistry()
    alias = DispatchKey("link", 8)
    fields = {"kind": int}
    registry.register("envelope", 1, (ROOT, alias), fields, envelope)
    fields["kind"] = str
    assert registry.lookup(alias) is registry.lookup(ROOT)
    assert registry.lookup(alias).fields == {"kind": int}


def test_conflicting_registration_installs_no_keys_or_schema(registry):
    other = DispatchKey("link", 8)
    with pytest.raises(ValueError, match="dispatch"):
        registry.register("reading", 3, (other, ROOT), {"kind": int}, envelope)
    assert registry.lookup(other) is None
    assert registry.lookup(ROOT).protocol == "envelope"
    registry.register("reading", 3, (other,), {"kind": int}, envelope)
    assert registry.lookup(other).version == 3
    assert registry.lookup(READING).fields == {"valid": bool, "count": int}


def test_duplicate_keys_and_protocol_versions_are_rejected(registry):
    other = DispatchKey("link", 8)
    with pytest.raises(ValueError, match="dispatch"):
        registry.register("other", 1, (other, other), {}, envelope)
    with pytest.raises(ValueError, match="version"):
        registry.register("reading", 2, (other,), {}, envelope)
    assert registry.lookup(other) is None


def test_opaque_input_keeps_exact_bytes_and_location(registry):
    unknown = DispatchKey("envelope.kind", 9)
    raw = b"\xff\x00\x80"
    assert registry.decode(unknown, raw) == Opaque(unknown, ByteSpan(0, 3), raw, "unknown")
    root = registry.decode(ROOT, b"\x09" + raw)
    assert root.children == (Opaque(unknown, ByteSpan(1, 3), raw, "unknown"),)
    short = registry.decode(ROOT, b"\x07\xff")
    assert short.children == (Opaque(READING, ByteSpan(1, 1), b"\xff", "undecoded"),)


@pytest.mark.parametrize("limit", [0, 1, 4])
def test_same_bytes_cannot_recurse_past_limit(limit):
    calls = []

    def repeat(data):
        calls.append(data)
        return Layer(payloads=(Payload(ROOT, ByteSpan(0, len(data))),))

    registry = FieldRegistry(max_depth=limit)
    registry.register("repeat", 1, (ROOT,), {}, repeat)
    node = registry.decode(ROOT, b"abc")
    assert calls == [b"abc"] * limit
    for _ in range(limit):
        (node,) = node.children
    assert node == Opaque(ROOT, ByteSpan(0, 3), b"abc", "depth")


@pytest.mark.parametrize("limit", [-1, 0.5, 10000])
def test_invalid_depth(limit):
    with pytest.raises(ValueError, match="depth"):
        FieldRegistry(max_depth=limit)


@pytest.mark.parametrize("offset, length", [(-1, 1), (0, -1), (0.5, 1)])
def test_invalid_byte_span(offset, length):
    with pytest.raises(ValueError):
        ByteSpan(offset, length)


@pytest.mark.parametrize(
    "layer",
    [
        Layer(fields=(Field("kind", True, ByteSpan(0, 1)),)),
        Layer(fields=(Field("missing", 1, ByteSpan(0, 1)),)),
        Layer(fields=(Field("kind", 1, ByteSpan(1, 2)),)),
        Layer(payloads=(Payload(READING, ByteSpan(1, 2)),)),
        Layer(payloads=(Payload(READING, ByteSpan(0, 2)), Payload(ROOT, ByteSpan(1, 1)))),
    ],
)
def test_invalid_decoder_output_is_rejected(layer):
    registry = FieldRegistry()
    registry.register("broken", 1, (ROOT,), {"kind": int}, lambda data: layer)
    with pytest.raises(ValueError):
        registry.decode(ROOT, b"ab")
