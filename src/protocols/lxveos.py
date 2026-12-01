"""LxveOS (``LxveAce/lxveos``) is an ESP-IDF security-panel OS. All boards use
esp_console. The header polls the versioned status line for identity and telemetry. With
the bridge enabled, event lines use the same LXVEOS/<v> framing. See
docs/EVENT-PROTOCOL.md and LXVEOS-CC-CONTROL-SPEC.md.

Read fields by name and preserve unknown keys and event types for newer firmware. Hex
encoding keeps spaces in SSIDs and BLE names from splitting fields. Keep the original
hex as <field>_hex alongside decoded text. Collect the four human-readable info lines
into one device_info event.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from src.core.hearing import Hears, Stop
from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent

# Twenty decimal digits cover a 64-bit value and a full arm token. Reject longer fields before
# integer conversion can raise on untrusted input.
_RE_EVENT = re.compile(r"^LXVEOS/(\d{1,20})\s+(\w+)\s*(.*)$")
# key=value pairs; value may be EMPTY (e.g. a hidden SSID emits `ssid=`), so `\S*` not `\S+`.
_RE_KV = re.compile(r"(\w+)=(\S*)")

# `info` command lines: `key<pad>: value` (the firmware left-pads the key to a fixed width).
_RE_INFO_FW = re.compile(r"^fw\s*:\s*LxveOS\s+(\S+)\s*$")
_RE_INFO_BOARD = re.compile(r"^board\s*:\s*(\S+)\s*$")
_RE_INFO_CHIP = re.compile(r"^chip\s*:\s*(\S+)\s*$")
_RE_INFO_UI = re.compile(r"^ui\s*:\s*(\S+)\s*$")

# The linenoise REPL prompt.
_RE_PROMPT = re.compile(r"^lxveos>\s*$")

# Without the bridge, the UI relies on the firmware's plain text arm replies. Match complete
# lines from lxveos_cli.c and lxveos_arm.c. Names and visitor input can contain the same words.
# The bridge reports structured events separately.
_DASH = r"\s+\S{0,3}\s+"  # the firmware's U+2014, or what a wrong decoding made of it
_GATE_LOG = r"(?:\x1b\[[0-9;]*m)?W \([^)]*\) lxveos_arm: "  # ESP_LOGW of the gate, coloured or not
_LOG_END = r"(?:\x1b\[0m)?"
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
# portal under a probed name, so the portal's stop ends it too.
_PORTAL = "the evil portal"
_KARMA = "the karma access point"
_KEYBOARD = "the BLE keyboard"
_ATTACK_LINES = (
    (re.compile(r'^evil-portal up: OPEN AP ".*"' + _DASH
                + r"captive login at http://192\.168\.4\.1/  \(armed\)$"), {"started": _PORTAL}),
    (re.compile(r'^karma AP up as ".*"' + _DASH
                + r"captive login at http://192\.168\.4\.1/ \(armed\)$"), {"started": _KARMA}),
    (re.compile(r"^evil-portal stopped \(\d+ credential\(s\) captured\)$"),
     {"stopped": (_PORTAL, _KARMA)}),
    (re.compile(r'^badble: advertising as BLE keyboard "LxveOS-KB"' + _DASH
                + r"pair a target within 60s to inject \(armed\)$"), {"started": _KEYBOARD}),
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
HEARS = Hears(
    questions={("arm",): "the arm gate", ("disarm",): "the arm gate",
               ("status",): "the arm gate"},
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
    air_writes=True)
_ASKS_THE_GATE = tuple(words[0] for words in HEARS.questions)
_STOPS = {words: stop.ends for words, stop in HEARS.stops.items()}
#: The line that stops each of them, by its name.
STOP_LINE = HEARS.stop_lines
PRINTS_FROM_AIR = HEARS.from_air


def console_words(line: str) -> list[str] | None:
    """The words of *line* as the board's console splits them (esp_console_split_argv, as
    ESP-IDF's esp_console.h documents it): at spaces; a word in double quotes keeps its spaces
    and loses its quotes; a backslash before a backslash, a quote or a space stands for that
    character. None for a line that documentation does not say how it splits: a quote left
    open, a quote inside a word, any other backslash."""
    words: list[str] = []
    word: str | None = None
    quoted = False
    at = 0
    while at < len(line):
        char = line[at]
        if char == "\\":
            if line[at + 1:at + 2] not in ("\\", '"', " "):
                return None
            word = (word or "") + line[at + 1]
            at += 2
            continue
        if quoted and char == '"':
            if line[at + 1:at + 2] not in ("", " "):
                return None
            words.append(word)
            word, quoted = None, False
        elif quoted:
            word += char
        elif char == '"':
            if word is not None:
                return None
            word, quoted = "", True
        elif char == " ":
            if word is not None:
                words.append(word)
            word = None
        else:
            word = (word or "") + char
        at += 1
    if quoted:
        return None
    return words if word is None else words + [word]


@dataclass(frozen=True)
class _Asked:
    """A line the app sent that asks the board something: its gate, or a stop."""

    line: str
    at: float
    gate: bool
    #: What it stops.
    stops: frozenset
    #: The board had printed nothing for ``QUIET_S`` before it, or it came in a run of questions
    #: that began so.
    quiet: bool
    #: What the app's stops on this connection had ended by then.
    stopped: frozenset
    #: What this line itself added to them.
    newly: frozenset

# Match the bit order in lxveos_cap_t. IR receive stays at bit 6 and transmit at bit 11 because
# some boards only receive. A live board reported 0x007 for Wi-Fi, BLE and classic Bluetooth.
_CAP_SLUGS = (
    "wifi", "ble", "bt_classic", "display", "storage", "gps", "ir_rx", "subghz", "nrf24", "nfc",
    "wifi_5ghz", "ir_tx",
)

# Entries give the event type, integer keys and hex text keys. MAC addresses stay strings.
# Preserve unknown types as information.
_EVENT_MAP: dict[str, tuple[str, "frozenset[str]", "frozenset[str]"]] = {
    "ap":       ("ap_found",           frozenset({"ch", "rssi"}),                    frozenset({"ssid"})),
    "sta":      ("client_found",       frozenset({"rssi", "frames", "random"}),      frozenset({"essid"})),
    "probe":    ("probe_request",      frozenset({"rssi", "seen"}),                  frozenset({"ssid"})),
    "sniff":    ("wifi_sniff",         frozenset({"total", "mgmt", "data", "ctrl", "misc", "dwells"}), frozenset()),
    "ble":      ("ble_found",          frozenset({"rssi", "appr", "company", "fp", "tracker"}), frozenset({"name"})),
    # The firmware embeds the network name in the record instead of sending a separate field.
    "hs":       ("handshake_captured", frozenset(),                                  frozenset()),
    "pcap":     ("pcap_saved",         frozenset({"bytes"}),                         frozenset()),
    "arm":      ("arm_state",          frozenset({"token", "window"}),               frozenset()),
    # EVENT-PROTOCOL.md defines these alert counts as integers. The applicable counters depend
    # on the alert kind.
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
    """Return (text, raw_hex) for names and SSIDs. Replace invalid UTF-8 with U+FFFD.
    Preserve non-hex values in both slots for compatibility.
    """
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
        # Decoding large masks takes quadratic time on the reader thread. Leave values wider
        # than 64 bits as text.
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

    # Wait for the status bitmask before reporting hardware capabilities.
    capabilities: "frozenset[str]" = frozenset()
    driver_type = "text-cli"
    supports_arm = True  # LxveOS implements the two-factor arm/token/disarm handshake (arm_state events).
    HEARS = HEARS

    def __init__(self) -> None:
        # `info` prints four separate lines with no terminator line, so accumulate them across parse_line
        # calls and emit one device_info on the closing `ui :` line (the last field).
        self._info_record: dict = {}
        # What the app asked the board on this connection, newest last, while an answer can still
        # come. The connection's start counts as a line heard: what the board printed before it
        # is not known.
        self._asked: list[_Asked] = []
        self._heard_at = time.monotonic()
        # The end of the wait of the last question in a run that began on a quiet line, while
        # the app has sent nothing but questions.
        self._run_until: float | None = None
        # What the app's stops ended on this connection, each since it was last seen to start.
        self._stopped: frozenset = frozenset()
        self._asked_lock = threading.Lock()

    @property
    def protocol_name(self) -> str:
        return "lxveos"

    def note_command(self, command: str) -> None:
        """The app is about to write *command* to the board. Called before the write: the
        answer can be read before the write returns."""
        words = console_words(command) or []
        gate = bool(words) and words[0] in _ASKS_THE_GATE
        stops = frozenset(_STOPS.get(tuple(words[:2]), ()))
        now = time.monotonic()
        with self._asked_lock:
            if not gate and not stops:
                # Anything else can print what other devices chose.
                self._run_until = None
                return
            quiet = (now - self._heard_at >= QUIET_S
                     or (self._run_until is not None and now <= self._run_until))
            self._run_until = now + ANSWER_WAIT_S if quiet else None
            newly = stops - self._stopped
            self._stopped |= newly
            self._asked.append(_Asked(command, now, gate, stops, quiet, self._stopped, newly))

    def forget_command(self, command: str) -> None:
        """Take back the newest note of *command*: it was not written after all."""
        with self._asked_lock:
            self._run_until = None
            for at in range(len(self._asked) - 1, -1, -1):
                if self._asked[at].line == command:
                    self._stopped -= self._asked.pop(at).newly
                    return

    def _answer(self, now: float, asks: Callable[[_Asked], bool]) -> dict | None:
        """What the parser knows of a line read at *now*, as the answer to the newest question
        still within its wait that *asks* it, which the answer uses up: ``printing`` when the
        board had printed within ``QUIET_S`` before the question, and ``stopped``, what the
        app's stops on this connection had ended by then and that was not seen to start since.
        ``None`` when no such question waits for its answer."""
        self._asked = [asked for asked in self._asked if now - asked.at <= ANSWER_WAIT_S]
        at = next((at for at in range(len(self._asked) - 1, -1, -1) if asks(self._asked[at])),
                  None)
        if at is None:
            return None
        # One question takes one answer: a line after it in the same wait, which a name from
        # the air can be, answers nothing.
        asked = self._asked.pop(at)
        answer: dict = {}
        if not asked.quiet:
            answer["printing"] = True
        stopped = asked.stopped & self._stopped
        if stopped:
            answer["stopped"] = sorted(stopped)
        return answer

    def _mark(self, ev: ParsedEvent, now: float) -> None:
        """Mark *ev*, a line that says the gate's state or that something stopped, as the
        answer to the app's question that asks it. A start takes what started out of what the
        app's stops ended."""
        if ev.event_type == "attack_seen" and "started" in ev.data:
            self._stopped -= {ev.data["started"]}
            return
        if ev.event_type == "attack_seen":
            stopped = frozenset(ev.data["stopped"])
            answer = self._answer(now, lambda asked: asked.stops == stopped)
        elif ev.event_type == "arm_state" or (ev.event_type == "device_info"
                                              and "arm" in ev.data):
            answer = self._answer(now, lambda asked: asked.gate)
        else:
            return
        if answer is not None:
            ev.data["answer"] = answer

    def parse_line(self, line: str) -> ParsedEvent | None:
        ev = self._read(line)
        now = time.monotonic()
        with self._asked_lock:
            if ev is not None:
                self._mark(ev, now)
            self._heard_at = now
        return ev

    def _read(self, line: str) -> ParsedEvent | None:
        line = line.strip()
        if not line:
            return None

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

        # The shell prompt signals readiness.
        if _RE_PROMPT.match(line):
            return ParsedEvent(event_type="status", data={"prompt": True}, raw=line)

        # Plain replies keep the indicator current when the bridge is off.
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
            if rule.match(line):
                return ParsedEvent("attack_seen", dict(seen), line)

        return ParsedEvent(event_type="info", data={"message": line}, raw=line)

    def _parse_event(self, version: int, etype: str, rest: str, raw: str) -> ParsedEvent:
        """Dispatch one `LXVEOS/<version> <etype> <rest>` line to a typed event."""
        kv = dict(_RE_KV.findall(rest))

        if version > 1:
            # EVENT-PROTOCOL.md allows new keys and types within version 1. A new major version
            # can change existing fields, so display those records without interpreting them.
            return ParsedEvent(event_type="info",
                               data={"lxveos_event": etype, "fields": kv, "proto_version": version,
                                     "unsupported_major": True}, raw=raw)

        if etype == "status":
            data: dict = {"proto_version": version, "source": "status_line"}
            for key, val in kv.items():
                data[key] = _coerce_status_field(key, val)
            if isinstance(data.get("caps"), int):
                data["caps_tokens"] = _decode_caps(data["caps"])
            return ParsedEvent(event_type="device_info", data=data, raw=raw)

        mapping = _EVENT_MAP.get(etype)
        if mapping is None:
            return ParsedEvent(
                event_type="info",
                data={"lxveos_event": etype, "fields": kv, "proto_version": version},
                raw=raw,
            )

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
        # SSID, hex-encoded. Best-effort: a malformed line just leaves essid unset.
        if etype == "hs" and isinstance(data.get("line"), str):
            parts = data["line"].split("*")
            if len(parts) > 5 and parts[5]:
                data["essid"], data["essid_hex"] = _hex_field(parts[5])
        return ParsedEvent(event_type=cc_type, data=data, raw=raw)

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
            # Wi-Fi monitoring is passive.
            C("scan", "Recon-WiFi", "Passive Wi-Fi AP scan"),
            # stream=True: a continuous packet monitor -> high-bandwidth. Gated on a LoRa/compact relay
            # link (LxveNode) where the link can't carry it; unaffected on USB/Wi-Fi.
            C("sniff", "Recon-WiFi", "Passive packet monitor (frame-type tally)", args="[seconds] [channel]",
              stream=True),
            C("stations", "Recon-WiFi", "Passive client-station scan", args="[seconds] [channel]"),
            C("probes", "Recon-WiFi", "Probe-request SSID logger", args="[seconds] [channel]"),
            # Continuous capture can overwhelm a LoRa relay and requires a gate.
            C("capture", "Recon-WiFi", "EAPOL/PMKID capture -> hashcat 22000", args="[seconds] [channel]",
              stream=True),
            # Each sighting adds a row to the stream. Apply the LoRa relay gate.
            C("wardrive", "Recon-WiFi", "Wardrive CSV export (bssid,ssid,ch,rssi,auth)", stream=True),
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
            # These operations require arming and lab authorization. The firmware has no
            # interference emitter.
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

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{cmd} {arg_str}"
        return cmd

    def identify(self, line: str) -> bool:
        """Return True if the line looks like LxveOS output.

        Beyond the ``LXVEOS/1`` machine line, the ``LxveOS`` banner, and the ``lxveos>`` prompt, also match the
        definitive lock/consent line ("type 'agree' to accept the authorized-use terms" / "RESPONSIBLE-USE.md")
        — a real locked LxveOS board answers ``info``/``caps``/``status`` with only that line + the prompt (no
        ``LxveOS`` banner), so without it a locked board can fall through to a weaker false match (HW-confirmed).
        """
        stripped = line.strip()
        if line.startswith("LXVEOS/") or "LxveOS" in line or _RE_PROMPT.match(stripped):
            return True
        low = line.lower()
        return "authorized-use terms" in low or "responsible-use.md" in low


# The bridge starts disabled and must be on for structured scan results. Disarming alone leaves
# the portal and BLE keyboard running, so STOP ALL must stop both first. The broadcast map
# includes no attacks.
from src.core.broadcast import BroadcastVerb  # noqa: E402  (bottom import avoids a cycle)

BROADCAST_CAPABILITIES = {
    BroadcastVerb.FIND_APS:           (("bridge on",), "scan"),
    BroadcastVerb.SCAN_STATIONS:      (("bridge on",), "stations"),
    BroadcastVerb.BLE_SCAN:           (("bridge on",), "blescan"),
    BroadcastVerb.CAPTURE_HANDSHAKES: (("bridge on",), "capture"),
    BroadcastVerb.STOP_ALL:           (("evilportal stop", "badble stop"), "disarm"),
}
