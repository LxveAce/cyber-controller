"""LxveOS protocol — serial parser for the LxveOS headless control surface.

LxveOS (``LxveAce/lxveos``) is an ESP-IDF security-panel OS. Its esp_console CLI is the headless
control surface on every board. Two machine-readable surfaces feed the Cyber Controller bridge, both
using the ``LXVEOS/<v>`` framing (see the firmware ``docs/EVENT-PROTOCOL.md`` +
``LXVEOS-CC-CONTROL-SPEC.md``):

1. The ``status`` line — one versioned identity/telemetry line, always available, polled for the header:

       LXVEOS/1 status board=bare_esp32_headless chip=esp32 ui=headless fw=0.1.0-m0 panel=none \
           caps=0x007 ops=12/3/6 heap=184988 arm=safe

2. Event lines — emitted by the recon/defense/capture/arm ops when the operator (or CC) runs ``bridge on``:

       LXVEOS/1 ap bssid=de:ad:be:ef:00:01 ssid=4d794e6574 ch=6 rssi=-42 auth=wpa2
       LXVEOS/1 hs kind=pmkid line=WPA*01*<pmkid>*<ap>*<sta>*<essid_hex>***
       LXVEOS/1 arm state=pending token=123456789 window=30

Free-text / arbitrary-byte fields (SSIDs, BLE names) are HEX-encoded on the wire so a space in an SSID
can't break the space-split line; this parser decodes them back to text (keeping the raw hex as
``<field>_hex``). Every line keys on FIELD NAMES, not position, and unknown event types / unknown keys
are surfaced rather than dropped — so a newer firmware never breaks an older CC.

The ``info`` command still prints a four-line human summary, accumulated into one ``device_info``.
"""

from __future__ import annotations

import re
import time
from dataclasses import replace

from src.core.crack_pipeline import is_wpa_hashline
from src.core.esp_console import console_words
from src.core.hearing import Hearing, Hears, Stop
from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent

# General CC bridge line: `LXVEOS/<v> <type> <space-separated key=value>`. `status` is one type; the
# recon/defense/capture/arm ops emit other types (ap/sta/probe/ble/hs/pcap/arm/alert/bridge/done/snapshot).
# Digit runs are bounded (\d{1,20}, not \d+): a hostile 4301-digit run would otherwise hit Python's
# ~4300-digit str->int limit and raise ValueError out of the parse. 20 digits fits any 64-bit value;
# an over-long run fails to match here (dropped clean) while a real version parses — and a legit
# up-to-10-digit arm token is never truncated.
_RE_EVENT = re.compile(r"^LXVEOS/(\d{1,20})\s+(\w+)\s*(.*)$")
# key=value pairs; value may be EMPTY (e.g. a hidden SSID emits `ssid=`), so `\S*` not `\S+`.
_RE_KV = re.compile(r"(\w+)=(\S*)")
# An event line as the firmware builds it, whole: the tag, one space, the type, then only
# ` key=value` tokens (lxveos_evt.c:37-83). The board prints a network's name first in its scan
# row (lxveos_cli.c:473), so a name that begins like an event line leaves the rest of its row
# after it, and that is no event line.
_RE_GRAMMAR = re.compile(r"LXVEOS/\d{1,20} \w+(?: \w+=\S*)*")

# `info` command lines: `key<pad>: value` (the firmware left-pads the key to a fixed width).
_RE_INFO_FW = re.compile(r"^fw\s*:\s*LxveOS\s+(\S+)\s*$")
_RE_INFO_BOARD = re.compile(r"^board\s*:\s*(\S+)\s*$")
_RE_INFO_CHIP = re.compile(r"^chip\s*:\s*(\S+)\s*$")
_RE_INFO_UI = re.compile(r"^ui\s*:\s*(\S+)\s*$")

# The linenoise REPL prompt.
_RE_PROMPT = re.compile(r"(?:lxveos> ?|\x1b\[0;32mlxveos> \x1b\[0m)")

# Arm gate (LXVEOS-CC-CONTROL-SPEC §4) — the human-prose replies of the `arm`/`disarm` commands, parsed to
# arm_state events for the ARM/SAFE UI. (The firmware ALSO emits a structured `LXVEOS/1 arm state=..` event
# when the bridge is on; that path is handled by the general dispatch — this is the fallback for the prose.)
# Each rule is a whole line as lxveos_cli.c and lxveos_arm.c print it. The board also prints
# names other people choose (a scan's networks, probed names, what a portal's visitor typed),
# and those can carry the same words anywhere in a line.
_DASH = r"\s+\S{0,3}\s+"  # the firmware's U+2014, or what a wrong decoding made of it
_COLOUR = r"(?:\x1b\[[0-9;]*m)?"  # what ESP-IDF puts before a log line when it colours it
_WARN_LOG = _COLOUR + r"W \([^)]*\) "  # an ESP_LOGW, coloured or not, up to its TAG
_GATE_LOG = _WARN_LOG + r"lxveos_arm: "
_LOG_END = r"(?:\x1b\[0m)?"
# The lines that name LxveOS when the app asks a board what it runs: the locked line a locked
# board answers every command with (lxveos_cli.c:109), and its boot log (main/lxveos_main.c:29,
# lxveos_cli.c:2947-2951).
_CLI_LOG = r"\([^)]*\) lxveos_cli: "
_RE_OWN = re.compile(
    r"locked" + _DASH + r"type 'agree' to accept the authorized-use terms "
    r"\(see RESPONSIBLE-USE\.md\) first\."
    r"|" + _COLOUR + r"(?:I \([^)]*\) lxveos: LxveOS \S+" + _DASH + r"by LxveLabs, built by LxveAce"
    r"|I " + _CLI_LOG + r"LxveOS ready on '[^']*' \(ui: [^,]*, boot #\d+\)\."
    r"|W " + _CLI_LOG + r"Authorized, lawful security research & education only\. No jammer\. "
    r"See RESPONSIBLE-USE\.md\."
    r"|W " + _CLI_LOG + r"First run: commands are LOCKED until you type 'agree' to accept the "
    r"authorized-use terms\.)" + _LOG_END)
_RE_ARM_REQUEST = re.compile(r"^arm requested\. Confirm within \d+s:  arm (\d{1,20})$")
_RE_ARM_TXOFF = re.compile(r"^offensive TX is compiled OUT of this build \(LXVEOS_TX_DISABLE set\)"
                           + _DASH + r"nothing to arm\.$")
_RE_ARM_STATE = re.compile(r"^arm state: (\w+)$")
# A code that was wrong, late or not asked for: the reply names the state the board is left in.
_RE_ARM_CONFIRM_FAILED = re.compile(
    r"^arm confirm failed \([^)]*\)" + _DASH
    + r"state now (safe|pending|armed)\. Re-run 'arm' to start over\.$")
_RE_ARM_DISARMED = re.compile(
    r"^(?:disarmed" + _DASH + r"state SAFE\. Offensive TX not permitted\."
    r"|" + _GATE_LOG + r"disarmed" + _LOG_END + r")$")
_RE_ARM_ARMED = re.compile(
    r"^(?:ARMED" + _DASH + r"offensive-TX ops permitted until 'disarm' or inactivity timeout\."
    r"|already ARMED" + _DASH + r"offensive TX permitted\. Run 'disarm' to return to SAFE "
    r"\(also auto-disarms after inactivity\)\."
    r"|" + _GATE_LOG + r"ARMED" + _DASH + r"offensive TX permitted until disarm/timeout"
    + _LOG_END + r")$")

# The attacks that go on after their command, by the lines that start and stop them (lxveos_cli.c
# cmd_evilportal and cmd_badble). A disarm does not end them. The karma access point is the evil
# portal under a probed name, so the portal's stop ends it too. A start line carries a name that
# can hold a line end, so a start is read from its opening words: a start makes the app more
# careful, never less. The portal also logs its own start (lxveos_evilportal.c:339-340).
_PORTAL = "the evil portal"
_KARMA = "the karma access point"
_KEYBOARD = "the BLE keyboard"
_ATTACK_LINES = (
    (re.compile(r'^evil-portal up: OPEN AP "'), {"started": _PORTAL}),
    (re.compile(r'^karma AP up as "'), {"started": _KARMA}),
    (re.compile("^" + _WARN_LOG + r"lxveos_evilportal: evil-portal up: OPEN AP '"),
     {"started": _PORTAL}),
    (re.compile(r"^evil-portal stopped \(\d+ credential\(s\) captured\)$"),
     {"stopped": (_PORTAL, _KARMA)}),
    (re.compile(r"^badble: advertising as BLE keyboard "), {"started": _KEYBOARD}),
    (re.compile(r"^badble stopped$"), {"stopped": (_KEYBOARD,)}),
    # A build whose capability is not active says so to every line of the command, its stop
    # too, and runs nothing (:1961-1963, :2044-2046): the thing cannot run there.
    (re.compile(r"^wifi capability is not active on this build" + _DASH
                + r"cannot run evil-portal$"), {"stopped": (_PORTAL, _KARMA)}),
    (re.compile(r"^ble capability is not active on this build" + _DASH
                + r"cannot run HID injection$"), {"stopped": (_KEYBOARD,)}),
)

# The board prints names other devices chose as they came: a scan's networks (lxveos_cli.c:474),
# a station's network (:699), what a portal's visitor typed (:1944). A name can hold a line end,
# and then a piece of it is a whole line. So a line that would make the app less careful about
# a board's gate counts as the board's only as the answer to a question the app sent: a name
# from the air can write any line, but it cannot make the app ask.
#: How long after the app asks the board something a line still counts as its answer. A step of
#: the arm gate waits as long for it.
ANSWER_WAIT_S = 1.5
#: How long the board must have printed nothing before the app asks it something, for the answer
#: to count: what a command was still printing cannot stand in it then.
QUIET_S = 1.0
#: What answers a question about the gate: a line that says its state.
_GATE = "the arm gate"
HEARS = Hears(
    questions={("arm",): _GATE, ("disarm",): _GATE, ("status",): _GATE},
    # Each ends what it ends when the board's answer says so (lxveos_cli.c:1965-1969,
    # :2048-2051).
    stops={("evilportal", "stop"): Stop(frozenset({_PORTAL, _KARMA}), by_writing=False),
           ("badble", "stop"): Stop(frozenset({_KEYBOARD}), by_writing=False)},
    # A running portal logs what its visitors submit, at any time (lxveos_cli.c:2028), and the
    # karma access point is that portal. Each is learnt from its start line.
    from_air=frozenset({_PORTAL, _KARMA}), starts={}, at_connect="",
    quiet_s=QUIET_S, wait_s=ANSWER_WAIT_S,
    # LxveOS prints a network's name, a station's network and what a portal's visitor typed as
    # they are (lxveos_cli.c:473, :699, :1944, :2028), so a name with a line end in it writes a
    # whole line of the board's, at a moment its sender chooses. No rule of when a line counts
    # tells that line from the board's answer. That can change only when the firmware's answer
    # carries something the app sent, which no device nearby knows.
    air_writes=True,
    # `reboot` calls esp_restart() (lxveos_cli.c:270-280).
    restarts=frozenset({("reboot",)}))

# LxveOS capability bitmask -> slug, in the EXACT bit order of the firmware's `lxveos_cap_t` enum
# (components/lxveos_caps: WIFI=bit0, BLE=1, BT_CLASSIC=2, DISPLAY=3, STORAGE=4, GPS=5, IR_RX=6,
# SUBGHZ=7, NRF24=8, NFC=9, WIFI_5GHZ=10, IR_TX=11). IR splits into ir_rx (bit 6, the old `ir` slot)
# and ir_tx (bit 11, appended so no existing bit moves) -- a board can have an IR receiver but no
# emitter. Verified against source and a live board (COM23 caps=0x007 -> wifi/ble/bt_classic).
_CAP_SLUGS = (
    "wifi", "ble", "bt_classic", "display", "storage", "gps", "ir_rx", "subghz", "nrf24", "nfc",
    "wifi_5ghz", "ir_tx",
)

# Event type -> (CC event_type, int-typed fields, hex-encoded free-text fields). MAC-shaped fields
# (bssid/mac/ap/addr/sta) stay strings — the `aa:bb:..` form is already parse-safe. Any type not here is
# surfaced as a forward-compat `info` event rather than dropped.
_EVENT_MAP: dict[str, tuple[str, "frozenset[str]", "frozenset[str]"]] = {
    "ap":       ("ap_found",           frozenset({"ch", "rssi"}),                    frozenset({"ssid"})),
    "sta":      ("client_found",       frozenset({"rssi", "frames", "random"}),      frozenset({"essid"})),
    "probe":    ("probe_request",      frozenset({"rssi", "seen"}),                  frozenset({"ssid"})),
    "sniff":    ("wifi_sniff",         frozenset({"total", "mgmt", "data", "ctrl", "misc", "dwells"}), frozenset()),
    "ble":      ("ble_found",          frozenset({"rssi", "appr", "company", "fp", "tracker"}), frozenset({"name"})),
    # `hs` emits only `kind` + `line` (the hashcat-22000 artifact); the ESSID is hex-encoded inside
    # `line` (field 5) and lifted out below — no separate `essid=` field on the wire, so no hex_fields.
    "hs":       ("handshake_captured", frozenset(),                                  frozenset()),
    "pcap":     ("pcap_saved",         frozenset({"bytes"}),                         frozenset()),
    "arm":      ("arm_state",          frozenset({"token", "window"}),               frozenset()),
    # `tracker/flock/meta/flipper/skimmer` are the kind=surveil sweep subcounts; `handshakes` is the
    # kind=pwnagotchi tally and `likely` the kind=flock subset — all typed int here (not str), per
    # docs/EVENT-PROTOCOL.md alert kind-specific fields.
    "alert":    ("alert",              frozenset({"count", "bssids", "rate", "deauth", "disassoc",
                                                   "open", "enc", "grade", "wps", "uniq", "rssi",
                                                   "tracker", "flock", "meta", "flipper", "skimmer",
                                                   "handshakes", "likely"}),
                                        frozenset({"ssid", "name"})),
    "bridge":   ("bridge_state",       frozenset(),                                  frozenset()),
    "done":     ("batch_done",         frozenset({"n"}),                             frozenset()),
    "snapshot": ("snapshot",           frozenset({"aps", "open", "wps", "bles", "trackers"}),
                                        frozenset()),
}


def _decode_caps(mask: int) -> list[str]:
    """Expand the ``caps`` bitmask into capability slugs (firmware bit order). A set bit beyond the
    known range is surfaced as ``capN`` rather than dropped, so a future capability the firmware
    reports isn't silently lost (same forward-compat posture as the unknown-key handling)."""
    out = []
    bit = 0
    while (1 << bit) <= mask:
        if mask & (1 << bit):
            out.append(_CAP_SLUGS[bit] if bit < len(_CAP_SLUGS) else f"cap{bit}")
        bit += 1
    return out


def _hex_field(val: str) -> tuple[str, str]:
    """Decode a hex-encoded event field to (text, raw_hex). SSIDs/names are hex on the wire; decode
    best-effort to UTF-8 text (undecodable bytes -> U+FFFD) and keep the raw hex alongside. A value that
    isn't valid hex is returned unchanged for both (forward-compat with a future non-hex field)."""
    try:
        raw = bytes.fromhex(val)
    except ValueError:
        return val, val
    return raw.decode("utf-8", "replace"), val


def _coerce_status_field(key: str, val: str):
    """Type the known ``status`` fields; leave any unknown (future) key as a raw string."""
    if key == "caps":  # hex capability bitmask, e.g. 0x007
        try:
            mask = int(val, 16)
        except ValueError:
            return val
        # A real caps bitmask is a few bits. A hostile/spoofed device can send a 64 KiB caps= hex string,
        # and _decode_caps is O(bits^2) big-int work on the serial reader thread (DoS). Cap at 64 bits
        # (ample for forward-compat capN); an over-large value stays a raw string.
        if mask < 0 or mask.bit_length() > 64:
            return val
        return mask
    if key == "heap":  # free-heap bytes (decimal)
        try:
            return int(val)
        except ValueError:
            return val
    if key == "ops":  # ready/planned/(attachable+unavailable) operation tally. The firmware folds the
        # attachable ops (runnable once an add-on module is wired) into the 3rd number so the tuple stays
        # three fields for older hosts; the separate `ops_attach=` field breaks out the attachable part.
        parts = val.split("/")
        # len<=20 bounds int() against a hostile 4301-digit run (isdigit() alone imposes no length
        # limit, so a huge run would pass the guard and raise ValueError on int()).
        if len(parts) == 3 and all(p.isdigit() and len(p) <= 20 for p in parts):
            return {"ready": int(parts[0]), "planned": int(parts[1]),
                    "attachable_unavailable": int(parts[2])}
        return val
    if key == "ops_attach":  # of the ops= 3rd number, how many are attachable (wire an add-on module)
        if val.isdigit() and len(val) <= 20:  # same length guard as ops= against a hostile digit run
            return int(val)
        return val
    if key == "arm":  # runtime arm-gate state. A build-time TX-lockout shows up as tx=0, so arm= is
        # one of the three runtime states. The allow-list documents the known set; an unknown/future
        # token still passes through raw so a newer firmware never breaks an older CC.
        if val not in ("safe", "pending", "armed"):
            return val  # forward-compat: surface an unrecognised state verbatim, don't drop it
        return val
    if key == "tx":  # offensive-TX build flag: 1 = compiled in (can arm), 0 = stripped (LXVEOS_TX_DISABLE)
        if val in ("0", "1"):
            return val == "1"  # bool: the TX-lockout UI needs "can this unit ever transmit" distinct from arm=
        return val
    return val


class LxveOSProtocol(BaseProtocol):
    """Parser + command formatter for LxveOS's headless esp_console surface."""

    # LxveOS reports its real capabilities at RUNTIME via the status line's `caps=` bitmask; no static
    # capability tokens are claimed here (declaring e.g. "wifi" would be a guess). Consumers read caps from
    # the parsed device_info.
    capabilities: "frozenset[str]" = frozenset()
    driver_type = "text-cli"
    supports_arm = True  # LxveOS implements the two-factor arm/token/disarm handshake (arm_state events).
    HEARS = HEARS

    def __init__(self) -> None:
        # `info` prints four separate lines with no terminator line, so accumulate them across parse_line
        # calls and emit one device_info on the closing `ui :` line (the last field).
        self._info_record: dict = {}
        # The record of this connection begins with it, on this module's clock, with the quiet
        # time as it stands when the connection opens.
        self.hearing = Hearing(replace(HEARS, quiet_s=QUIET_S), lambda: time.monotonic())

    @property
    def protocol_name(self) -> str:
        return "lxveos"

    def note_command(self, command: str) -> None:
        """The app is about to write *command* to the board, whose console splits it into its
        words. Called before the write: the answer can be read before the write returns."""
        self.hearing.note(command, console_words(command) or [])

    def _answers(self, ev: ParsedEvent | None) -> str | None:
        """The kind of the app's question *ev* answers, a line that says the gate's state or
        that something stopped, or None. A start is taken from any line, and answers nothing."""
        if ev is None:
            return None
        if ev.event_type == "attack_seen" and "started" in ev.data:
            self.hearing.started(ev.data["started"])
            return None
        if ev.event_type == "attack_seen":
            return HEARS.stop_lines[ev.data["stopped"][0]]
        if ev.event_type == "arm_state" or (ev.event_type == "device_info" and "arm" in ev.data):
            return _GATE
        return None

    # ── Parsing ──────────────────────────────────────────────────────

    def parse_line(self, line: str) -> ParsedEvent | None:
        ev = self._read(line)
        # The line is heard, and marked with what the record knows of it as an answer.
        fields = self.hearing.doubt(self._answers(ev), time.monotonic())
        if fields is not None:
            ev.data.update(fields)
        return ev

    def _read(self, given: str) -> ParsedEvent | None:
        line = given.strip()
        if not line:
            return None

        # Any `LXVEOS/<v> <type> ...` line — status (identity) or a recon/defense/capture/arm event.
        m = _RE_EVENT.match(line)
        if m:
            return self._parse_event(int(m.group(1)), m.group(2), m.group(3), line)

        # Multi-line `info` output. Fields arrive on separate lines; accumulate and emit one device_info on
        # the closing `ui :` line. A stray board/chip/ui with no in-progress record is ignored (falls through
        # to benign info) rather than emitting a half-built identity.
        m = _RE_INFO_FW.match(line)
        if m:
            self._info_record = {"fw": m.group(1), "source": "info_cmd"}
            return None
        m = _RE_INFO_BOARD.match(line)
        if m and self._info_record:
            self._info_record["board"] = m.group(1)
            return None
        m = _RE_INFO_CHIP.match(line)
        if m and self._info_record:
            self._info_record["chip"] = m.group(1)
            return None
        m = _RE_INFO_UI.match(line)
        if m and self._info_record:
            rec, self._info_record = self._info_record, {}
            rec["ui"] = m.group(1)
            return ParsedEvent(event_type="device_info", data=rec, raw=line)

        # The REPL prompt — a readiness signal, not noise.
        if _RE_PROMPT.fullmatch(given):
            return ParsedEvent(event_type="status", data={"prompt": True}, raw=line)

        # Arm-gate prose (spec §4) -> arm_state, so the ARM/SAFE UI tracks state even without `bridge on`.
        m = _RE_ARM_REQUEST.search(line)
        if m:
            return ParsedEvent("arm_state", {"state": "pending", "token": int(m.group(1)), "window": 30}, line)
        if _RE_ARM_TXOFF.search(line):
            return ParsedEvent("arm_state", {"state": "tx_disabled"}, line)
        m = _RE_ARM_STATE.match(line)
        if m:
            return ParsedEvent("arm_state", {"state": m.group(1)}, line)
        m = _RE_ARM_CONFIRM_FAILED.search(line)
        if m:
            return ParsedEvent("arm_state", {"state": m.group(1)}, line)
        if _RE_ARM_DISARMED.search(line):
            return ParsedEvent("arm_state", {"state": "safe"}, line)
        if _RE_ARM_ARMED.search(line):
            return ParsedEvent("arm_state", {"state": "armed"}, line)
        for rule, seen in _ATTACK_LINES:
            # The board prints a start from a line's first column, and a name first in its row
            # two blanks in (lxveos_cli.c:473, :778): a start is held to the line as given.
            if rule.match(given if "started" in seen else line):
                return ParsedEvent("attack_seen", dict(seen), line)

        # Anything else (boot log, help text, ack-gate messages) — surfaced as benign info.
        return ParsedEvent(event_type="info", data={"message": line}, raw=line)

    def _parse_event(self, version: int, etype: str, rest: str, raw: str) -> ParsedEvent:
        """Dispatch one `LXVEOS/<version> <etype> <rest>` line to a typed event."""
        kv = dict(_RE_KV.findall(rest))

        if version > 1:
            # Forward-compat contract (the firmware's EVENT-PROTOCOL.md "Versioning"): additive changes
            # (new type / new key) stay LXVEOS/1; the major only bumps on a BREAKING change to an existing
            # field. So a newer major means CC can't trust the v1 field layout — surface it as benign info
            # rather than mis-typing it (e.g. a repurposed key coerced to the wrong type). Refuse, don't guess.
            return ParsedEvent(event_type="info",
                               data={"lxveos_event": etype, "fields": kv, "proto_version": version,
                                     "unsupported_major": True}, raw=raw)
        if not _RE_GRAMMAR.fullmatch(raw):
            return ParsedEvent(event_type="info", data={"message": raw}, raw=raw)

        if etype == "status":
            data: dict = {"proto_version": version, "source": "status_line"}
            for key, val in kv.items():
                data[key] = _coerce_status_field(key, val)
            if isinstance(data.get("caps"), int):
                data["caps_tokens"] = _decode_caps(data["caps"])
            return ParsedEvent(event_type="device_info", data=data, raw=raw)

        mapping = _EVENT_MAP.get(etype)
        if mapping is None:
            # Forward-compat: unknown event type — keep it (name + fields) rather than dropping.
            return ParsedEvent(
                event_type="info",
                data={"lxveos_event": etype, "fields": kv, "proto_version": version},
                raw=raw,
            )
        if etype == "hs":
            # The firmware gives `kind` and the hashline only (lxveos_cli.c:584): the network is
            # the hashline's own, and without a hashline there is nothing captured.
            kv.pop("bssid", None)
            if not is_wpa_hashline(kv.get("line", "")):
                return ParsedEvent(event_type="info", data={"message": raw}, raw=raw)
        if etype == "pcap":
            # `id` and `bytes` (EVENT-PROTOCOL.md:46): the file is on the board, not on this
            # computer. One with no id names no file.
            kv.pop("path", None)
            if not kv.get("id"):
                return ParsedEvent(event_type="info", data={"message": raw}, raw=raw)

        cc_type, int_fields, hex_fields = mapping
        data = {"proto_version": version}
        for key, val in kv.items():
            if key in int_fields:
                try:
                    data[key] = int(val)
                except ValueError:
                    data[key] = val
            elif key in hex_fields:
                text, raw_hex = _hex_field(val)
                data[key] = text
                data[key + "_hex"] = raw_hex
            else:
                data[key] = val
        # `hs` carries the raw hashcat-22000 `line` (kept verbatim for Crack Lab); surface its ESSID for a
        # human display name. Format: WPA*<01|02>*<pmkid|mic>*<ap>*<sta>*<essid_hex>*... — field 5 is the
        # SSID, hex-encoded, empty for a hidden network.
        if etype == "hs":
            essid_hex = data["line"].split("*")[5]
            if essid_hex:
                data["essid"], data["essid_hex"] = _hex_field(essid_hex)
        return ParsedEvent(event_type=cc_type, data=data, raw=raw)

    # ── Commands ─────────────────────────────────────────────────────

    def get_commands(self) -> list[CommandInfo]:
        """The full LxveOS command surface (LXVEOS-CC-CONTROL-SPEC §5). Offensive ops carry
        ``danger="lab-only"``; LxveOS ships NO interference emitter, so nothing is ``illegal-tx``. The
        multi-purpose radio commands (subghz/nrf24/nfc/ir) stay danger-free at the command level — their
        offensive SUBcommands (replay/mousejack/clone) are caught by safety.classify's keyword scan on the
        actual line sent."""
        C = CommandInfo
        return [
            # System / housekeeping
            C("help", "System", "List all registered commands"),
            C("agree", "System", "Accept the authorized-use terms (unlocks the command set this session)"),
            C("info", "System", "Human-readable fw/board/chip/ui summary"),
            C("status", "System", "One machine-readable status line (CC bridge format)"),
            C("bridge", "System", "Toggle LXVEOS/1 event emission for the CC bridge", args="on|off|status"),
            C("caps", "System", "List the active capability registry"),
            C("features", "System", "Operation catalog (ready/planned/attachable/unavailable per op)"),
            C("sysinfo", "System", "Chip / reset-reason / heap system details"),
            C("loglevel", "System", "Set ESP-IDF log verbosity", args="<tag|*> <level>"),
            C("nvs", "System", "Operator key/value store",
              args="get | set <key> [value] | export | import <blob>"),
            C("reboot", "System", "Reboot the device"),
            # Recon — Wi-Fi (passive, listen-only)
            C("scan", "Recon-WiFi", "Passive Wi-Fi AP scan"),
            # stream=True: a continuous packet monitor -> high-bandwidth. Gated on a LoRa/compact relay
            # link (LxveNode) where the link can't carry it; unaffected on USB/Wi-Fi.
            C("sniff", "Recon-WiFi", "Passive packet monitor (frame-type tally)", args="[seconds] [channel]",
              stream=True),
            C("stations", "Recon-WiFi", "Passive client-station scan", args="[seconds] [channel]"),
            C("probes", "Recon-WiFi", "Probe-request SSID logger", args="[seconds] [channel]"),
            # stream=True: live EAPOL/PMKID capture (produces a pcap firehose) — gated on a LoRa relay link.
            C("capture", "Recon-WiFi", "EAPOL/PMKID capture -> hashcat 22000", args="[seconds] [channel]",
              stream=True),
            # stream=True: a wardrive CSV tail streams a row per AP seen — gated on a LoRa relay link.
            C("wardrive", "Recon-WiFi", "Wardrive CSV export (bssid,ssid,ch,rssi,auth)", stream=True),
            # Recon — BLE / add-on radios
            C("blescan", "Recon-BLE", "BLE device scan (+vendor/appearance/service-UUIDs)", args="[seconds]"),
            C("blewardrive", "Recon-BLE", "BLE wardrive CSV (addr,name,rssi,vendor,tracker)", stream=True),
            C("subghz", "Recon-Radio", "CC1101 sub-GHz (add-on module)",
              args="begin <sclk> <miso> <mosi> <cs> | rssi <mhz> | capture <gdo0> <mhz> [s] | replay <gdo0> | decode | end"),
            C("nrf24", "Recon-Radio", "nRF24 2.4GHz (add-on module)",
              args="begin <sck> <miso> <mosi> <csn> <ce> | scan [sweeps] | sniff | mousejack <text> | end"),
            C("nfc", "Recon-Radio", "PN532 NFC (add-on module)",
              args="begin <sda> <scl> | read [seconds] | clone <8hexUID> | end"),
            C("ir", "Recon-Radio", "IR capture + replay (universal remote)",
              args="recv <rx_gpio> [s] | send <tx_gpio> | show"),
            # Defense (passive detectors)
            C("defend", "Defense", "Deauth/disassoc attack detector", args="[seconds] [channel]"),
            C("pwnwatch", "Defense", "Pwnagotchi-presence detector", args="[seconds] [channel]"),
            C("eviltwin", "Defense", "Evil-twin / rogue-AP detector"),
            C("apaudit", "Defense", "AP security audit (open/WEP/legacy-WPA/WPS)"),
            C("bleflood", "Defense", "BLE advert-flood/spam detector", args="[seconds]"),
            C("btracker", "Defense", "BLE item-tracker/stalking detector", args="[seconds]"),
            C("flipper", "Defense", "Flipper Zero detector (BLE service-UUID)", args="[seconds]"),
            C("meta", "Defense", "Meta / Ray-Ban + Oculus detector (BLE)", args="[seconds]"),
            C("skimmer", "Defense", "Card-skimmer heuristic (HC-0x BT-serial)", args="[seconds]"),
            C("flock", "Defense", "Flock camera heuristic (BLE, experimental)", args="[seconds]"),
            C("surveil", "Defense", "Counter-surveillance BLE sweep", args="[seconds]"),
            C("blehid", "Defense", "Flag nearby BLE HID devices (rogue keyboards/injectors)", args="[seconds]"),
            C("airspace", "Defense", "Airspace occupancy summary (APs, open/WPS, BLE, trackers)"),
            C("watch", "Defense", "Watchlist — flag when a watched BSSID/BLE-addr is present",
              args="add <mac> [label] | del <mac> | list | clear | scan [seconds]"),
            # Arm gate (the safety mechanism itself transmits nothing)
            C("arm", "Offensive", "Two-factor enable for offensive-TX ops", args="[token|status]"),
            C("disarm", "Offensive", "Hard-disarm: return to SAFE"),
            # Offensive (need arm; lab-only — never illegal-tx, LxveOS ships no interference emitter)
            C("evilportal", "Offensive", "Rogue AP + captive portal (needs arm)",
              args="[ssid|karma|template <id>|templates|creds|stop]", danger="lab-only"),
            C("badble", "Offensive", "BLE HID keystroke injection (needs arm)",
              args='"<duckyscript>" | stop | status', danger="lab-only"),
            # Each stop ends what its verb started, armed or not, and transmits nothing. An exact
            # name wins over the verb's prefix, so these read safe and the rest of the verb
            # does not.
            C("evilportal stop", "Offensive", "Stop the evil portal"),
            C("badble stop", "Offensive", "Stop BLE HID injection"),
        ]

    # ── Formatting ───────────────────────────────────────────────────

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{cmd} {arg_str}"
        return cmd

    # ── Auto-detection ───────────────────────────────────────────────

    def identify(self, line: str) -> bool:
        """True for a whole line of LxveOS's own: an event line, the ``lxveos>`` prompt, the
        locked line or the boot log.

        A board prints names other people chose, so a word found in a line names nothing. A real
        locked board answers ``status`` with only the locked line and the prompt (HW-confirmed),
        so the locked line names it."""
        stripped = line.strip()
        return any(rule.fullmatch(stripped) for rule in (_RE_GRAMMAR, _RE_PROMPT, _RE_OWN))


# --- Unified Action Broadcast capability map (verb -> (pre_commands, command)), from lxveos_cli.c.
# A scan prints its findings as LXVEOS/1 lines only with the bridge on, which is off at every
# start, so each turns it on first and leaves it on. STOP ALL ends a running evil portal and BLE
# keyboard, which a disarm leaves running, then disarms. No attack verb. ---
from src.core.broadcast import BroadcastVerb  # noqa: E402  (bottom import avoids a cycle)

BROADCAST_CAPABILITIES = {
    BroadcastVerb.FIND_APS:           (("bridge on",), "scan"),
    BroadcastVerb.SCAN_STATIONS:      (("bridge on",), "stations"),
    BroadcastVerb.BLE_SCAN:           (("bridge on",), "blescan"),
    BroadcastVerb.CAPTURE_HANDSHAKES: (("bridge on",), "capture"),
    BroadcastVerb.STOP_ALL:           (("evilportal stop", "badble stop"), "disarm"),
}
