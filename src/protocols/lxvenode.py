"""LxveNode (``LxveAce/lxvenode``) is a symmetric ESP32-S3 + Wio-SX1262 (LoRa 915) relay
node. At boot the same firmware takes the base, relay or middle repeater role. Wi-Fi,
ESP-NOW and LoRa cover increasing distances with automatic failover.

One port carries link reports and the remote console. The base reports role, health,
failover and backpressure. Wi-Fi and ESP-NOW pass console text unchanged. For LoRa the
base reconstructs compact LXVEOS/1 events as hex payloads in rx frames. Give the
original text to _target_proto in either case.

Read fields by name, accept empty values and preserve unknown keys and types. Free text
is hex. Bound digit runs and capability decoding.

No bench verification. LxveNode-Relay-Protocol.md §7 uses LXNODE/1 while
LxveNode-in-Cyber-Controller.md §3a uses LXVENODE/1. Accept both prefixes and their
combined event types to avoid missing reports. Reconcile the firmware and specifications
before hardware validation. Check _NODE_CAP_SLUGS against lxvenode_cap_t and confirm the
documented field names, types and units on a board.
"""

from __future__ import annotations

import re

from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent

# Firmware and the wire specification use different prefixes. Accept both. A 20-digit limit
# covers 64-bit versions and prevents oversized values from raising during integer conversion.
_RE_EVENT = re.compile(r"^LX(?:VE)?NODE/(\d{1,20})\s+(\w+)\s*(.*)$")
# key=value pairs; value may be EMPTY (e.g. a hidden peer emits `peer=`), so `\S*` not `\S+`.
_RE_KV = re.compile(r"(\w+)=(\S*)")
# Where the serial reader cuts a board's output into lines (SerialConnection's reader loop).
_LINE_ENDS = re.compile(r"[\r\n]+")

# LxveNode capability bitmask -> slug, in the DESIGN bit order (see TODO(HW) above): WIFI=bit0, BLE=1,
# ESPNOW=2, LORA=3, NRF24=4, GPS=5. A set bit beyond this range surfaces as `capN` (forward-compat).
_NODE_CAP_SLUGS = ("wifi", "ble", "espnow", "lora", "nrf24", "gps")

# Link updates share one event. Keep the subtype so the UI can distinguish routine updates from
# failover, backpressure and aborts.
_LINK_TYPES = frozenset({"link", "tier", "stats", "tele", "role", "resync", "busy", "abort", "pair"})

# Integer-typed fields across the node line vocabulary. rssi/snr are signed (leading '-'), handled by
# _to_int. MAC-shaped / enum / string fields (tier/mode/reason/role/kind/state/dr/peer/from/to/of) stay
# strings. Any field not listed stays a raw string (forward-compat).
_INT_FIELDS = frozenset({
    "rssi", "snr", "latency_ms", "rtt_ms", "sf", "batt", "peers", "seq", "sid", "n",
    "conoutq", "evtq", "cmdq", "dropped_evt", "dropped_conout", "airtime_pct",
    "conout_ack", "cmd_ack", "tele_ack",
})
# 1/0 boolean flags. A non-0/1 value stays raw (forward-compat).
_BOOL_FIELDS = frozenset({"up", "vbus"})
# Keep the original hex alongside decoded text. The wrapped payload has its own parser.
_HEX_FIELDS = frozenset({"tgt_status"})


def _decode_caps(mask: int) -> list[str]:
    """Expand the ``caps`` bitmask into node capability slugs (firmware bit order). A set bit beyond the
    known range is surfaced as ``capN`` rather than dropped (same forward-compat posture as lxveos.py)."""
    out = []
    bit = 0
    while (1 << bit) <= mask:
        if mask & (1 << bit):
            out.append(_NODE_CAP_SLUGS[bit] if bit < len(_NODE_CAP_SLUGS) else f"cap{bit}")
        bit += 1
    return out


def _hex_field(val: str) -> tuple[str, str]:
    """Return (text, raw_hex). Hex keeps spaces in names and digests from splitting
    fields. Replace invalid UTF-8 with U+FFFD. Return non-hex values unchanged in both
    slots for compatibility.
    """
    try:
        raw = bytes.fromhex(val)
    except ValueError:
        return val, val
    return raw.decode("utf-8", "replace"), val


def _to_int(val: str):
    """Coerce a decimal (optionally signed) field to int, else leave it raw. len<=20 bounds int() against a
    hostile 4301-digit run (isdigit() alone imposes no length limit). A non-numeric value passes through
    unchanged so a future non-int field is never corrupted."""
    body = val[1:] if val[:1] in "+-" else val
    if body.isdigit() and len(body) <= 20:
        return int(val)
    return val


def _to_bool(val: str):
    """Coerce a 1/0 flag to bool; anything else stays raw (forward-compat)."""
    if val in ("0", "1"):
        return val == "1"
    return val


def _coerce_field(key: str, val: str):
    """Type one node-line field by NAME. caps is decoded by the caller (it also emits caps_tokens)."""
    if key == "caps":
        try:
            mask = int(val, 16)
        except ValueError:
            return val
        # Decoding large masks takes quadratic time on the reader thread. Leave values wider
        # than 64 bits as text.
        if mask < 0 or mask.bit_length() > 64:
            return val
        return mask
    if key in _INT_FIELDS:
        return _to_int(val)
    if key in _BOOL_FIELDS:
        return _to_bool(val)
    return val


class LxveNodeProtocol(BaseProtocol):
    """Parse LXVENODE/1 reports and pass unwrapped rx payloads and bare console lines to
    _target_proto so relayed events retain their original meaning.
    """

    # Only the node's reported flags establish which radios are present.
    capabilities: "frozenset[str]" = frozenset()
    driver_type = "text-cli"          # a line shell over USB-CDC (or TCP via a future NetConnection)
    line_ending = "\n"

    def __init__(self) -> None:
        # The DEMUX target parser. Lazily defaulted to the generic passthrough so a node with an unknown /
        # unset relayed firmware still surfaces the target's console as `info` (never dropped).
        # Set by CC from the firmware a person chose via set_target_protocol().
        self._target_proto: BaseProtocol | None = None
        self._target_name: str = ""

    @property
    def protocol_name(self) -> str:
        return "lxvenode"

    def _target(self) -> BaseProtocol:
        """The inner target parser, defaulting to the generic passthrough on first use. Lazy import keeps
        this module free of a circular dependency on the ``src.protocols`` package __init__."""
        if self._target_proto is None:
            from src.protocols import (
                get_protocol,  # lazy: avoids protocols/__init__ <-> this circular
            )
            self._target_proto = get_protocol("generic")
            self._target_name = "generic"
        return self._target_proto

    def set_target_protocol(self, proto) -> None:
        """Point the demux at the relayed target's firmware. Accepts an internal name (``"marauder"``) or a
        ready parser instance (anything with ``parse_line``). Called by CC with the relayed firmware
        the operator picked, never from a line. Idempotent: setting the same name again is a no-op
        (keeps the existing parser instance + its per-connection scan ordinals)."""
        if isinstance(proto, str):
            name = proto.strip().lower()
            if not name or name == self._target_name:
                return
            from src.protocols import get_protocol  # lazy (see _target)
            self._target_proto = get_protocol(name)
            self._target_name = name
        elif hasattr(proto, "parse_line"):
            self._target_proto = proto
            self._target_name = getattr(proto, "protocol_name", "custom")

    @property
    def target_protocol_name(self) -> str:
        """The internal name of the currently-bound relayed target firmware (``""`` until first used)."""
        return self._target_name

    def frames(self, line: str, *, payloads: bool = False) -> list[str]:
        """The records of one line. An ``rx`` line's payload is text the far board printed, and
        a name in it can hold a line end the reader never saw. It is cut where the reader would
        cut it, and each part that is not empty is a ``rx`` line of its own, read by the far
        board's parser alone. With *payloads*, give the parts as bare text to the gate watch,
        keeping their line ends so it can join a part split across frames."""
        m = _RE_EVENT.match(line.strip())
        if m is None or m.group(2) != "rx":
            return [line]
        payload = dict(_RE_KV.findall(m.group(3))).get("payload", "")
        if not payload:
            return [line]
        text, _hex = _hex_field(payload)
        if payloads:
            return re.findall(r"[^\r\n]+(?:[\r\n]+|$)", text)
        return [f"LXNODE/{m.group(1)} rx payload={part.encode().hex()}"
                for part in _LINE_ENDS.split(text) if part]

    def parse_line(self, line: str) -> ParsedEvent | None:
        stripped = line.strip()
        if not stripped:
            return None

        # Outer layer: a `LXVENODE/<v> <type> ...` node line.
        m = _RE_EVENT.match(stripped)
        if m:
            return self._parse_event(int(m.group(1)), m.group(2), m.group(3), stripped)

        # Nearby links can pass target lines through unchanged. Preserve the first column
        # because the target parser may require a marker there.
        return self._target().parse_line(line)

    def _parse_event(self, version: int, etype: str, rest: str, raw: str) -> ParsedEvent | None:
        """Dispatch one `LXVENODE/<version> <etype> <rest>` node line."""
        kv = dict(_RE_KV.findall(rest))

        if etype == "node":
            data: dict = {"proto_version": version, "source": "node_frame"}
            for key, val in kv.items():
                if key in _HEX_FIELDS:
                    text, raw_hex = _hex_field(val)
                    data[key] = text
                    data[key + "_hex"] = raw_hex
                else:
                    data[key] = _coerce_field(key, val)
            if isinstance(data.get("caps"), int):
                data["caps_tokens"] = _decode_caps(data["caps"])
            # The node has no arm gate, and the far board's arm words come through its own
            # parser. A name the far board prints can write this line, so its arm word is
            # kept as the node's and applied to nothing.
            if "arm" in data:
                data["node_arm"] = data.pop("arm")
            # For the same reason what the node says it relays is only shown: the far board's
            # parser is the one a person chose.
            if "target" in data:
                data["target_said"] = data.pop("target")
            return ParsedEvent(event_type="device_info", data=data, raw=raw)

        # An empty payload is a keepalive. Otherwise the target parser owns the wrapped line.
        if etype == "rx":
            payload = kv.get("payload", "")
            if not payload:
                return ParsedEvent(event_type="info", data={"node_event": "rx", "fields": kv,
                                                             "proto_version": version}, raw=raw)
            text, _hex = _hex_field(payload)
            return self._target().parse_line(text)

        # link / tier / stats / tele / role / resync / busy / abort / pair -> one `link_state` event. A new
        # Device.apply_link_state stores Device.link = {tier, rssi, snr, latency_ms, dr, mode, role, peer,
        # up, ...} in the guarded shape of apply_arm_state; TargetIngestor._route gains one branch (see
        # INTEGRATION.md). `link_event` names the sub-type so the Link strip renders the right thing.
        if etype in _LINK_TYPES:
            data = {"proto_version": version, "link_event": etype}
            for key, val in kv.items():
                if key in _HEX_FIELDS:
                    text, raw_hex = _hex_field(val)
                    data[key] = text
                    data[key + "_hex"] = raw_hex
                else:
                    data[key] = _coerce_field(key, val)
            return ParsedEvent(event_type="link_state", data=data, raw=raw)

        # Relay acknowledgements and batch markers are informational.
        if etype in ("txack", "done"):
            data = {"node_event": etype, "proto_version": version}
            for key, val in kv.items():
                data[key] = _coerce_field(key, val)
            return ParsedEvent(event_type="info", data=data, raw=raw)

        # Keep unfamiliar types and fields for newer firmware.
        return ParsedEvent(
            event_type="info",
            data={"node_event": etype, "fields": kv, "proto_version": version},
            raw=raw,
        )

    def get_commands(self) -> list[CommandInfo]:
        """The NODE command surface (driving the node itself, not the relayed target). None are ``danger``
        at the node level — the node transmits nothing offensive; ``target flash`` is bulk and gated by CC's
        existing Flash owner-gate, not the danger class. The RELAYED TARGET's command grid comes from its
        OWN protocol (via the demux), unchanged.

        NOTE (drop-in): these deliberately do NOT pass a ``stream=`` kwarg — that CommandInfo field is a
        FLEET add (see INTEGRATION.md) and would break against today's CommandInfo. No Node verb is a
        high-bandwidth stream, so none needs it; the ``stream`` gate applies to the TARGET protocols' grids.
        """
        C = CommandInfo
        return [
            C("nodeinfo", "Node", "Query node identity + telemetry (role/fw/board/batt/caps/peers)"),
            C("link", "Node", "Show the current link tier + quality (rssi/snr/dr/latency/mode)", args="status"),
            C("tier", "Node", "Pin the link tier for a range test, or return to auto-failover",
              args="auto|wifi|espnow|lora"),
            C("peers", "Node", "List paired peers / repeater hops"),
            C("pair", "Node", "Manage node pairing (out-of-band key provisioning)", args="open|status|clear"),
            C("stats", "Node", "Dump link queue depths + honest drop counters (conout/evt/cmd, airtime)"),
            # Target-link control over the relay (scoped to J3). reset/boot are tiny CTRL commands that work
            # on any tier incl. LoRa; flash is Wi-Fi-only BULK and is refused on LoRa by the transport.
            C("target", "Node", "Target-link control over the relay: reset/enter-bootloader/status",
              args="reset|boot|status"),
            C("target flash", "Node",
              "Proxy an esptool reflash of the TARGET over Wi-Fi (near only; refused on LoRa). "
              "Gated by CC's Flash owner-gate — confirm required.", args="<profile>"),
        ]

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{cmd} {arg_str}"
        return cmd

    def identify(self, line: str) -> bool:
        """Return True if the line looks like LxveNode output. Matches the node's own banner/lines; the
        connect-time probe + post-probe re-autodetect route the port to this parser (the LxveOS path)."""
        stripped = line.strip()
        return (
            stripped.startswith("LXVENODE/")
            or stripped.startswith("LXNODE/")   # Wire specification prefix
            or "LxveNode" in line
        )
