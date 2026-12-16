"""Bounded radiotap and IEEE 802.11 metadata decoders."""

from __future__ import annotations

from .field_registry import ByteSpan, DispatchKey, Field, FieldRegistry, Layer, Payload


_RADIOTAP_FIELDS = {
    0: (8, 8, "tsft", False),
    1: (1, 1, "flags", False),
    2: (1, 1, "rate_half_mbps", False),
    3: (2, 4, "frequency_mhz", False),
    4: (2, 2, "fhss", False),
    5: (1, 1, "signal_dbm", True),
    6: (1, 1, "noise_dbm", True),
    7: (2, 2, "lock_quality", False),
    8: (2, 2, "tx_attenuation", False),
    9: (2, 2, "tx_attenuation_db", False),
    10: (1, 1, "tx_power_dbm", True),
    11: (1, 1, "antenna", False),
    12: (1, 1, "signal_db", False),
    13: (1, 1, "noise_db", False),
}


def _tail(data: bytes, offset: int, namespace: str) -> tuple[Payload, ...]:
    if offset >= len(data):
        return ()
    return (Payload(DispatchKey(namespace, "body"), ByteSpan(offset, len(data) - offset)),)


def _channel(frequency: int) -> int | None:
    if frequency == 2484:
        return 14
    if 2412 <= frequency <= 2472 and (frequency - 2407) % 5 == 0:
        return (frequency - 2407) // 5
    if 5000 <= frequency <= 5895 and frequency % 5 == 0:
        return (frequency - 5000) // 5
    return None


def _radiotap(data: bytes) -> Layer | None:
    if len(data) < 8 or data[0] != 0:
        return None
    length = int.from_bytes(data[2:4], "little")
    if length < 8 or length > len(data):
        return None
    words = []
    cursor = 4
    for _ in range(8):
        if cursor + 4 > length:
            return None
        word = int.from_bytes(data[cursor:cursor + 4], "little")
        words.append(word)
        cursor += 4
        if not word & 0x80000000:
            break
    else:
        if words[-1] & 0x80000000:
            return None

    fields = [Field("header_length", length, ByteSpan(2, 2))]
    supported = True
    for word_index, word in enumerate(words):
        for bit in range(31):
            if not word & (1 << bit):
                continue
            spec = _RADIOTAP_FIELDS.get(word_index * 32 + bit)
            if spec is None:
                supported = False
                break
            align, size, name, signed = spec
            cursor += (-cursor) % align
            if cursor + size > length:
                supported = False
                break
            value = int.from_bytes(data[cursor:cursor + size], "little", signed=signed)
            if name == "frequency_mhz":
                value &= 0xFFFF
                fields.append(Field(name, value, ByteSpan(cursor, 2)))
                channel = _channel(value)
                if channel is not None:
                    fields.append(Field("channel", channel, ByteSpan(cursor, 2)))
            else:
                fields.append(Field(name, value, ByteSpan(cursor, size)))
            cursor += size
        if not supported:
            break
    return Layer(tuple(fields), (Payload(DispatchKey("wifi", "frame"), ByteSpan(length, len(data) - length)),) if length < len(data) else ())


def _safe_name(raw: bytes) -> str | None:
    if not raw or len(raw) > 32:
        return None
    try:
        name = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return None
    if not all(char.isprintable() and char not in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069" for char in name):
        return None
    return name


def _information_elements(data: bytes, offset: int) -> tuple[list[Field], tuple[Payload, ...]]:
    fields = []
    cursor = offset
    count = 0
    limit = min(len(data), offset + 4096)
    while cursor + 2 <= limit and count < 256:
        kind, size = data[cursor], data[cursor + 1]
        end = cursor + 2 + size
        if end > limit:
            break
        if kind == 0:
            name = _safe_name(data[cursor + 2:end])
            if name is not None:
                fields.append(Field("ssid", name, ByteSpan(cursor + 2, size)))
        elif kind == 3 and size == 1:
            fields.append(Field("channel", data[cursor + 2], ByteSpan(cursor + 2, 1)))
        cursor = end
        count += 1
    return fields, _tail(data, cursor, "wifi.undecoded")


def _frame(data: bytes) -> Layer | None:
    if len(data) < 2:
        return None
    control = int.from_bytes(data[:2], "little")
    kind = (control >> 2) & 3
    subtype = (control >> 4) & 15
    if kind == 3:
        return None
    frame_class = ("management", "control", "data")[kind]
    protected = bool(control & 0x4000)
    fields = [
        Field("class", frame_class, ByteSpan(0, 1)),
        Field("subtype", subtype, ByteSpan(0, 1)),
        Field("protected", protected, ByteSpan(1, 1)),
    ]
    header = (10 if subtype in (12, 13) else 16) if kind == 1 else 24
    if kind == 2:
        if control & 0x0300 == 0x0300:
            header += 6
        if subtype & 0x08:
            header += 2
        if control & 0x8000:
            header += 4
    if len(data) < header:
        return Layer(tuple(fields), _tail(data, 2, "wifi.undecoded"))
    if protected:
        return Layer(tuple(fields), _tail(data, header, "wifi.protected"))
    if kind == 0 and subtype in (5, 8):
        fixed_end = header + 12
        if len(data) < fixed_end:
            return Layer(tuple(fields), _tail(data, header, "wifi.undecoded"))
        more, trailing = _information_elements(data, fixed_end)
        return Layer(tuple((*fields, *more)), trailing)
    return Layer(tuple(fields), _tail(data, header, "wifi.undecoded"))


def register_wifi_decoders(registry: FieldRegistry) -> None:
    """Install link types 105 (802.11) and 127 (radiotap)."""
    registry.register(
        "radiotap", 1, (DispatchKey("link", 127),),
        {"header_length": int, **{spec[2]: int for spec in _RADIOTAP_FIELDS.values()}, "channel": int},
        _radiotap,
    )
    registry.register(
        "wifi", 1, (DispatchKey("link", 105), DispatchKey("wifi", "frame")),
        {"class": str, "subtype": int, "protected": bool, "ssid": str, "channel": int},
        _frame,
    )
