"""Identify firmware on an open serial link. Device.connected alone proves neither liveness nor
support for a text CLI. A short ``help`` probe sets device.health and device.fw_banner and
records which known commands the board advertises, since commands vary by version.

A probe types into the board. At a Dead Man's Switch prompt a typed line can count as a wrong
password, so this module never decides to write: every write is handed to the caller's
``admitted`` wrapper, which runs it only if its rules allow it at that moment (see
``DeviceManager.identify``).

Control-map nodes get ``no-cli`` without a write. I/O errors must never reach the caller or
change health. Reply parsing needs no hardware. Live probes still need verification on each
firmware.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

log = logging.getLogger(__name__)

# Every supported text CLI answers help with its current command list.
DEFAULT_PROBE_COMMANDS = ("help", "status")


def _safe_probe_log(level: int, message: str, *args: object) -> None:
    """Keep diagnostics from changing an already-established probe outcome."""
    try:
        log.log(level, message, *args)
    except Exception:
        pass


#: What an ``admitted`` wrapper returns when it did not run the write it was given.
NOT_WRITTEN = object()

#: Identify's note for an answer that named another firmware on a port that showed itself an
#: LxveNode on this connection (:meth:`HandshakeResult.not_taken`).
NODE_KEPT_ITS_NAME = (
    "{port} showed itself an LxveNode on this connection: it printed a node's own line, or "
    "printed while the app knew it as a node. Identify's answer looked like another firmware, "
    "and the app did not take it as the board's name, because a nearby device can write such an "
    "answer. The board is not identified. If you put other firmware on this board, choose that "
    "firmware for it, then disconnect and connect.")


@dataclass
class HandshakeResult:
    """Outcome of a probe. Three facts are kept apart, because only one of them is proof:

    ``alive``: something came back. A gate prompt, a boot log and an echo all do that.
    ``identified``: a line only this firmware prints came back, in answer to this probe.
    ``gated``: the board showed its Dead Man's Switch gate. That overrides the other two.

    ``sent`` counts the probe lines or frames that were written, or may have been. A result with
    none written proves nothing, whatever the board printed meanwhile. ``stale`` marks a result
    that was dropped because the connection or the firmware choice changed while the probe ran:
    it says nothing about the board, and still says what was written. ``health`` is the same
    vocabulary as ``Device.health``, plus ``"gated"`` and ``"stale"``. ``note`` is a sentence
    for a person when there is more to say than these. ``not_sure`` says why the answer is
    doubtful: ``"no-cli"``, a line of it names a firmware with no command line, and the board
    has one with a command line all the same; ``"two"``, it named two firmwares with a command
    line; else ``""``. ``proof_ended``: the answer proved no firmware, and a firmware other than
    the one the board had claims a line of it, so it ends a proof the connection held of that
    one. :meth:`DeviceManager.identify` leaves it set only where it ended one."""

    health: str
    banner: str = ""
    live_commands: "frozenset[str]" = frozenset()
    lines: "tuple[str, ...]" = ()
    alive: bool = False
    identified: bool = False
    gated: bool = False
    firmware: str = ""
    sent: int = 0
    stale: bool = False
    note: str = ""
    not_sure: str = ""
    proof_ended: bool = False

    def dropped(self) -> "HandshakeResult":
        """This result once it no longer applies: only the count of what was written is kept."""
        return HandshakeResult(health="stale", sent=self.sent, stale=True)

    def at_gate(self) -> "HandshakeResult":
        """The result for a probe the gate answered: nothing it printed is a banner or proof."""
        return HandshakeResult(health="gated", lines=self.lines, gated=True, sent=self.sent)

    def not_taken(self, port: str) -> "HandshakeResult":
        """The result for an answer that named another firmware on *port*, which showed itself
        an LxveNode: what the board printed, nothing it would prove, and why."""
        return HandshakeResult(health=self.health, lines=self.lines, alive=self.alive,
                               sent=self.sent, note=NODE_KEPT_ITS_NAME.format(port=port))


def _protocol_for(device):
    fw = getattr(device, "firmware", "") or ""
    if not fw:
        return None
    try:
        from src.protocols import get_protocol
        return get_protocol(fw)
    except Exception:  # noqa: BLE001
        return None


def probe_commands_for(device) -> list[str]:
    """Return probe commands, or none for stream and control-map nodes. They have no text
    channel to probe, so nothing is written.
    """
    if getattr(device, "driver_type", "text-cli") != "text-cli":
        return []
    return list(DEFAULT_PROBE_COMMANDS)


#: Said when an answer has a line of a firmware with no command line, and the app kept the
#: firmware with a command line the board was known to run (``KEPT``), or took one (``TOOK``).
NAMES_NO_COMMAND_LINE = (
    "{port} printed a line that names {firmware}, which has no command line. A device nearby "
    "can send a name that looks like such a line. The app {did}.")
KEPT = "kept {firmware}"
TOOK = "took {firmware}"
#: Said when an answer has lines of two firmwares with a command line, so the app took neither:
#: to a board it knew no firmware of, and to one that keeps the firmware it was known to run.
NAMES_TWO_TOOK_NEITHER = (
    "{port} printed lines that name both {first} and {second}. A device nearby can send a name "
    "that looks like a firmware's own line, so the app took neither. STOP ALL sends this board "
    "nothing until it is named. Identify can name it when its answer names one firmware.")
NAMES_TWO_KEPT = (
    "{port} printed lines that name both {first} and {second}. A device nearby can send a name "
    "that looks like a firmware's own line, so the app took neither and kept {had}. This answer "
    "does not prove it.")


# A firmware with its own text lines adds their starts here; test_identify_own_line_starts.py
# holds this table against the protocol registry.
OWN_LINE_STARTS = {
    "esp32-div": ("[div]", "esp32-div", "cifertech"),
    "halehound": ("[guardian]", "[mousejack]", "[nrf24]", "[iot]", "[wifi_sta]", "halehound"),
    "bluejammer": ("bluejammer", "bluej-v2", "@emensta", "noconn1337", "nrf24"),
    "nrf-bluenullifier2": (),  # Its protocol claims no identifiable text line.
    "flock-you": ("[flockyou]",),
    "drone-mesh": ("drone:",),
    "csi-sensor": ("csi presence=",),
    "meshtastic": ("meshtastic", "toradio", "fromradio"),
    "lxvenode": ("lxvenode/", "lxnode/"),
    "lxveos": ("lxveos/",),
    "ghost-esp": ("ghostesp", "[ghost]", "ghost esp"),
    "bw16": ("[vampire deauther ready]", "rtl_halblemacinit", "rltk_wlan", "amebad"),
    "quartermaster-node": ("@h,1,",),
    # A detector's alert names the firmware of what it heard, so no other firmware may claim it.
    "dragon-detector": ("alert ", "badge_info "),
}


def _own_line(line: str) -> str:
    start = line.strip().lower()
    for firmware, prefixes in OWN_LINE_STARTS.items():
        if start.startswith(prefixes):
            return firmware
    return ""


def _said(lines, sent) -> "list[str]":
    """The lines of a reply that say something: not blank, and no echo of a probe command."""
    echoes = {str(command).strip().lower() for command in sent}
    said = [ln.strip() for ln in lines if ln and ln.strip()]
    return [ln for ln in said if ln.lstrip("#>$ ").strip().lower() not in echoes]


def firmware_proof(lines, device, sent=()) -> "tuple[str, str]":
    """Pure. ``(firmware, banner)`` when a reply line proves what the board runs, else ``("", "")``.

    Proof is a line a firmware's own ``protocol.identify()`` claims. If a person picked the
    device's firmware by hand it is the only one asked: the choice is kept and still has to be
    proven. Otherwise an answer whose lines two firmwares with a command line claim proves
    nothing, whatever the board was known to run: a name another device sent can hold either
    line. Else the firmware already set on the device is asked first, and then
    :func:`detect_firmware` names the board, so a firmware remembered from an earlier connection
    gives way to what the board says now, but never to a firmware with no command line when the
    one remembered has one. A line that only repeats a probe command is an echo, not an
    answer."""
    said = _said(lines, sent)
    chosen = getattr(device, "firmware_forced", False)
    if not said or not chosen and _contested(_claims(said)):
        return ("", "")

    def claimed_by(proto, name: str) -> str:
        for ln in said:
            try:
                if _own_line(ln) in ("", name) and proto.identify(ln):
                    return ln[:120]
            except Exception:  # noqa: BLE001
                pass
        return ""

    had = getattr(device, "firmware", "") or ""
    known = had if _has_known_firmware(had) else ""
    if known:
        proto = _protocol_for(device)
        banner = claimed_by(proto, known) if proto is not None else ""
        if banner:
            return (known, banner)
        if chosen:
            return ("", "")
    detected = detect_firmware(said)
    if not detected or (known and _has_a_command_line(known)
                        and not _has_a_command_line(detected)):
        return ("", "")
    try:
        from src.protocols import get_protocol
        return (detected, claimed_by(get_protocol(detected), detected))
    except Exception:  # noqa: BLE001
        return ("", "")


def _has_known_firmware(firmware: str) -> bool:
    fw = firmware.strip().lower()
    return bool(fw) and fw not in ("generic", "raw", "unknown")


def _claims(lines) -> "dict[str, int]":
    """Pure. Each firmware whose ``identify()`` claims a line of *lines*, with how many it
    claims, in ``PROTOCOLS`` order."""
    from src.protocols import PROTOCOLS

    counts: dict[str, int] = {}
    for name, cls in PROTOCOLS.items():
        proto = cls()
        score = 0
        for ln in lines:
            try:
                if ln and _own_line(ln) in ("", name) and proto.identify(ln):
                    score += 1
            except Exception:  # noqa: BLE001 -- a parser that chokes on a line claims nothing
                pass
        if score:
            counts[name] = score
    return counts


def _has_a_command_line(firmware: str) -> bool:
    from src.protocols import driver_type_for

    return driver_type_for(firmware) == "text-cli"


def _contested(named: "dict[str, int]") -> bool:
    """Pure. Whether two or more firmwares with a command line are among those that claimed lines
    (*named*): a name can hold either line, and the count cannot tell which is the board's own."""
    return sum(_has_a_command_line(name) for name in named) > 1


def detect_firmware(lines) -> "str | None":
    """The firmware the probe-reply *lines* name: the one whose ``identify()`` claims the most
    lines, ties to the first in ``PROTOCOLS``, or ``None``. This is how a shared-VID ESP32 board
    is identified from what it actually prints, instead of trusting the USB VID alone. A firmware
    with no command line cannot answer a probe, and a name another device sent can hold its line,
    so its lines count only when no firmware with a command line claims a line. Lines of two
    firmwares with a command line name neither (:func:`_contested`)."""
    named = _claims(lines)
    if _contested(named):
        return None
    with_cli = {name: n for name, n in named.items() if _has_a_command_line(name)}
    counted = with_cli or named
    return max(counted, key=counted.__getitem__) if counted else None


def _doubt(named: "dict[str, int]", firmware: str, *, had: str, chosen: bool,
           port: str) -> "tuple[str, str]":
    """Pure. Why an answer whose lines *named* these firmwares, and that proved *firmware* on a
    board that had *had*, *chosen* by a person or not, is doubtful, and the sentence for a
    person: ``("", "")`` when it is not. An answer whose lines two firmwares with a command line
    claim proved nothing on a board no person chose a firmware for (:func:`firmware_proof`): it
    names both, the one most lines name first, and says that the app took neither, and that the
    board kept what it had if it had one. A firmware a person
    chose has its own note. A board that keeps what it had, proven or not, was known to run a
    firmware with a command line: lines of a firmware with none did not rename it, and that is
    said. So is such a line beside the lines of a firmware with a command line that the app
    took."""
    from src.protocols import PROTOCOL_DISPLAY_NAMES

    def most(of) -> str:
        """Return the firmware claiming most lines, ties in PROTOCOLS order."""
        return max(of, key=named.__getitem__)

    def shown(of) -> str:
        """Display name for the firmware chosen by most(of)."""
        name = most(of)
        return PROTOCOL_DISPLAY_NAMES.get(name, name)

    if not chosen and _contested(named):
        with_cli = [name for name in named if _has_a_command_line(name)]
        first = most(with_cli)
        both = {"port": port, "first": shown([first]),
                "second": shown([name for name in with_cli if name != first])}
        if _has_known_firmware(had):
            return "two", NAMES_TWO_KEPT.format(had=PROTOCOL_DISPLAY_NAMES.get(had, had), **both)
        return "two", NAMES_TWO_TOOK_NEITHER.format(**both)
    if firmware in ("", had):
        did = KEPT.format(firmware=PROTOCOL_DISPLAY_NAMES.get(had, had))
    elif not _has_a_command_line(firmware):
        return "", ""
    else:
        did = TOOK.format(firmware=shown([firmware]))
    no_cli = [name for name in named if not _has_a_command_line(name)]
    if no_cli:
        return "no-cli", NAMES_NO_COMMAND_LINE.format(port=port, firmware=shown(no_cli), did=did)
    return "", ""


def learn_vocabulary(lines, device) -> "frozenset[str]":
    """Return the known commands advertised in the reply. Match whole tokens so ``scan`` misses
    ``scanap``. Unknown firmware or no matches gives an empty result.
    """
    proto = _protocol_for(device)
    if proto is None:
        return frozenset()
    try:
        names = {ci.name.split()[0] for ci in proto.cached_commands() if getattr(ci, "name", "")}
    except Exception:  # noqa: BLE001
        return frozenset()
    if not names:
        return frozenset()
    blob = "\n".join(lines)
    present = {
        name for name in names
        if re.search(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", blob)
    }
    return frozenset(present)


def _probe_meshtastic_stream(conn, *, admitted, timeout: float = 1.2) -> bool:
    """Meshtastic ignores ``help`` and has no steady serial text marker, but answers a framed
    want_config on the protobuf StreamAPI. Text CLIs never emit a valid 0x94/0xC3 FromRadio
    frame. Send once in raw byte mode and restore the previous mode on exit. Never raises.

    The frame carries no line terminator. At a Dead Man's Switch prompt its bytes would sit
    in the gate's line buffer and corrupt the next line, a person's password included. So it
    is never a fallback for a board that did not answer text: it runs only for a device whose
    driver is the stream driver, and the write goes through *admitted* like every other.
    """
    try:
        receipt_writer = getattr(conn, "write_bytes_receipt", None)
        # Do not inspect an obsolete adapter property when the typed writer is usable; a hostile
        # legacy descriptor must not disable the modern one-attempt path.
        legacy_writer = (
            getattr(conn, "write_bytes", None) if receipt_writer is None else None
        )
        on_bytes = getattr(conn, "on_bytes", None)
        remove_bytes = getattr(conn, "remove_byte_callback", None)
        prev_raw = getattr(conn, "raw", False)
        from src.protocols import meshtastic_proto as mp
        from src.protocols.stream_framer import StreamFramer

        framer = StreamFramer()
    except Exception:  # noqa: BLE001 -- a probe must never raise
        return False
    if (
        (receipt_writer is None and legacy_writer is None)
        or on_bytes is None
        or remove_bytes is None
    ):
        return False
    frames: list[bytes] = []

    def _collect(data: bytes) -> None:
        try:
            frames.extend(framer.feed(data))
        except Exception:  # noqa: BLE001
            pass

    def _cleanup_probe(*, preserve_active_control: bool) -> None:
        first_control: BaseException | None = None
        try:
            conn.raw = prev_raw
        except Exception:  # noqa: BLE001 -- best-effort adapter cleanup
            pass
        except BaseException as cleanup_exc:
            if not preserve_active_control:
                first_control = cleanup_exc
        try:
            remove_bytes(_collect)
        except Exception:  # noqa: BLE001 -- best-effort adapter cleanup
            pass
        except BaseException as cleanup_exc:
            if not preserve_active_control and first_control is None:
                first_control = cleanup_exc
        if first_control is not None:
            raise first_control

    config_id = 0x63636363
    try:
        on_bytes(_collect)
        conn.raw = True
        payload = StreamFramer.frame(mp.encode_want_config(config_id))

        def put() -> None:
            del frames[:]  # what the node sent before it was asked is not its answer
            if receipt_writer is not None:
                if not callable(receipt_writer):
                    raise TypeError("receipt writer is not callable")
                receipt_writer(payload)
            else:
                if not callable(legacy_writer):
                    raise TypeError("legacy writer is not callable")
                legacy_writer(payload)

        written = True
        try:
            written = admitted(put) is not NOT_WRITTEN
        except Exception:  # noqa: BLE001 -- bytes may be in flight; observe once, never replay
            _safe_probe_log(
                logging.DEBUG,
                "Meshtastic probe write failed; observing without replay",
            )
        if not written:
            del frames[:]  # nothing was asked, so nothing that arrived is an answer
        deadline = time.monotonic() + (timeout if written else 0.0)
        while time.monotonic() < deadline and not _is_meshtastic_reply(frames, config_id):
            time.sleep(0.05)
    except Exception:  # noqa: BLE001 — a probe must never raise
        _cleanup_probe(preserve_active_control=False)
        return False
    except BaseException:
        _cleanup_probe(preserve_active_control=True)
        raise
    else:
        _cleanup_probe(preserve_active_control=False)
    try:
        return _is_meshtastic_reply(frames, config_id)
    except Exception:  # noqa: BLE001 -- final classification is also best-effort
        return False


def _is_meshtastic_reply(frames, config_id: int) -> bool:
    """Reject echoes of want_config. Some ESP32 shells echo the ToRadio field 3 varint, which
    decodes as FromRadio my_info with my_node_num=None.

    Require node_info, channel or a text packet (fields 4, 10 or 2, absent from our request),
    config_complete_id matching our id (field 7), or a MyNodeInfo submessage with a real
    my_node_num in field 3.
    """
    try:
        from src.protocols import meshtastic_proto as mp
    except Exception:  # noqa: BLE001 -- malformed/optional protocol support is not fatal
        return False

    for f in frames:
        try:
            res = mp.decode_fromradio(f)
            if res.kind in ("node_info", "channel", "text"):
                return True
            if res.kind == "config_complete" and res.config_complete_id == config_id:
                return True
            if res.kind == "my_info" and res.my_node_num is not None:
                return True
        except Exception:  # noqa: BLE001 -- hostile/malformed frames are ignored
            continue
    return False


def _probe_write_completed(conn, command: str) -> bool:
    """Try once and report only complete host delivery. Adapters with ``write_receipt`` must
    return a ``WriteReceipt``. A disposition label alone proves nothing. For legacy
    connections only a normal return from ``write`` signals success.

    Handshake probing must not replay either failure: even a command that was definitely not
    written can become unsafe to retry after the connection's state changes. Keep commands
    and exception details out of logs so future probes cannot leak payloads.
    """
    try:
        receipt_writer = getattr(conn, "write_receipt", None)
    except Exception:  # noqa: BLE001 -- transport adapters are best-effort here
        _safe_probe_log(
            logging.DEBUG,
            "handshake probe transport lookup failed; stopping retries",
        )
        return False

    if receipt_writer is not None:
        if not callable(receipt_writer):
            _safe_probe_log(
                logging.DEBUG,
                "handshake probe receipt writer is unavailable; stopping retries",
            )
            return False
        try:
            receipt = receipt_writer(command)
        except Exception:  # noqa: BLE001 -- outcome may be uncertain; never replay
            _safe_probe_log(
                logging.DEBUG,
                "handshake probe receipt write failed; stopping retries",
            )
            return False

        try:
            # Legacy adapters need no extra imports. Probes always send text, so an
            # empty-operation receipt cannot justify a retry.
            from .serial_handler import WriteDisposition, WriteReceipt

            host_write_complete = (
                type(receipt) is WriteReceipt
                and receipt.disposition is WriteDisposition.HOST_WRITE_COMPLETE
                and type(receipt.bytes_requested) is int
                and receipt.bytes_requested > 0
                and type(receipt.bytes_reported) is int
                and receipt.bytes_reported == receipt.bytes_requested
                and receipt.safe_error_code is None
            )
        except Exception:  # noqa: BLE001 -- malformed receipts fail closed
            _safe_probe_log(
                logging.DEBUG,
                "handshake probe receipt was unreadable; stopping retries",
            )
            return False
        if host_write_complete:
            return True
        _safe_probe_log(
            logging.DEBUG,
            "handshake probe write was not host-complete; stopping retries",
        )
        return False

    try:
        conn.write(command)
    except Exception:  # noqa: BLE001 -- legacy failures may follow an accepted write
        _safe_probe_log(
            logging.DEBUG,
            "handshake probe legacy write failed; stopping retries",
        )
        return False
    return True


def probe_device(conn, device, *, admitted, timeout: float = 0.8,
                 settle: float = 0.15, expect=None) -> HandshakeResult:
    """Probe an OPEN connection. Sets ``device.health`` and ``device.fw_banner``, and the firmware
    when the reply proves one.

    *admitted* is the caller's write gate: called with a function that performs one write, it runs
    that function and returns its result if a write may go to the board at that moment, or returns
    :data:`NOT_WRITTEN` without running it. It is asked again for every line.

    A text board is sent ``help``. ``status`` follows only once the board has answered: a line
    that drew no answer is never followed by another, and nothing is ever sent twice. So one probe
    puts at most one line into a board that stays silent. A stream device gets one framed request.
    A control-map node is marked ``"no-cli"`` with no write. Best-effort: never raises on I/O
    trouble.

    *expect* asks for one firmware by a question only it can answer: the firmware's name, the one
    line to send, and a check of a whole line of the answer. Then only that line is sent, the
    wait ends when such a line comes or at *timeout*, and that line is the only proof. It is kept
    as no banner, because it holds what was asked."""
    wrote: list[bool] = []

    def counted(put):
        """The caller's gate, with a count of the writes it let through."""
        outcome = admitted(put)
        if outcome is not NOT_WRITTEN:
            wrote.append(True)
        return outcome

    driver = getattr(device, "driver_type", "text-cli")
    if driver == "stream":
        if _probe_meshtastic_stream(conn, admitted=counted) and wrote:
            device.health = "no-cli"
            device.fw_banner = "meshtastic/firmware (StreamAPI)"
            return HandshakeResult(
                health="no-cli", banner=device.fw_banner, alive=True, identified=True,
                firmware=getattr(device, "firmware", "") or "", sent=len(wrote))
        device.health = "no-reply"
        device.fw_banner = ""
        return HandshakeResult(health="no-reply", sent=len(wrote))
    if not probe_commands_for(device):
        device.health = "no-cli"
        return HandshakeResult(health="no-cli")

    lines: list[str] = []
    cb = lines.append  # bind once so remove_line_callback gets the exact same object we registered
    try:
        conn.on_line(cb)
    except Exception:  # noqa: BLE001 — can't observe the stream, so we can't probe; leave health as-is
        # Registration can fail after adding the callback. Don't leave it attached.
        try:
            conn.remove_line_callback(cb)
        except Exception:  # noqa: BLE001 -- best-effort adapter cleanup
            pass
        return HandshakeResult(health=getattr(device, "health", "unknown"))
    except BaseException:
        # Registration may have added the callback. Preserve the original interruption if
        # cleanup fails.
        try:
            conn.remove_line_callback(cb)
        except BaseException:
            pass
        raise

    sent: list[str] = []
    # How many lines had arrived at the moment each probe line was written. It is taken inside
    # the write the caller admitted, not before: a write can wait for its turn on the port, and
    # what the board prints during that wait is not an answer to it.
    written_at: list[int] = []

    def write(cmd: str):
        def put():
            written_at.append(len(lines))
            return _probe_write_completed(conn, cmd)
        return admitted(put)

    commands = probe_commands_for(device)
    expected, until = "", None
    if expect is not None:
        expected, question, until = expect
        commands = [question]
    try:
        for cmd in commands:
            if sent and len(lines) <= written_at[0]:
                break  # the line before drew no answer: nothing more goes into the silence
            outcome = write(cmd)
            if outcome is NOT_WRITTEN:
                break  # the caller's rules stopped it, for one a gate that just showed
            sent.append(cmd)
            # The bytes may have reached the wire. Wait once for a reply without retrying or
            # sending another probe.
            _wait_for_reply(lines, seen=written_at[-1], timeout=timeout, settle=settle,
                            until=until)
            if outcome is not True:
                break
    except Exception:
        # Only a control-flow exception from cleanup can supersede an ordinary probe failure.
        try:
            conn.remove_line_callback(cb)
        except Exception:  # noqa: BLE001 -- preserve the active ordinary failure
            pass
        raise
    except BaseException:
        # A failing cleanup hook must not mask an interruption of the probe.
        try:
            conn.remove_line_callback(cb)
        except BaseException:
            pass
        raise
    else:
        try:
            conn.remove_line_callback(cb)
        except Exception:  # noqa: BLE001 -- ordinary best-effort cleanup behavior is unchanged
            pass

    # Only what followed the first probe line is its answer. What the board printed before it
    # was asked, or while no line could be written at all, shows that something is there and
    # nothing more.
    alive = any(ln and ln.strip() for ln in lines)
    answers = lines[written_at[0]:] if sent else []
    not_sure = note = ""
    proof_ended = False
    if expect is None:
        firmware, banner = firmware_proof(answers, device, sent)
        named = _claims(_said(answers, sent))
        proof_ended = not firmware and any(name != device.firmware for name in named)
        not_sure, note = _doubt(named, firmware, had=device.firmware or "",
                                chosen=getattr(device, "firmware_forced", False), port=device.port)
        if getattr(device, "firmware_forced", False) and not firmware and not note:
            others = {name: count for name, count in named.items() if name != device.firmware}
            if others:
                from src.protocols import PROTOCOL_DISPLAY_NAMES

                other = max(others, key=others.__getitem__)
                chosen = PROTOCOL_DISPLAY_NAMES.get(device.firmware, device.firmware)
                shown = PROTOCOL_DISPLAY_NAMES.get(other, other)
                note = (f"The answer named {shown}, but you chose {chosen}. Your choice is "
                        "unverified and remains in use. A name the board prints from the air "
                        "could have supplied that answer.")
    else:
        banner = ""
        firmware = expected if any(until(ln) for ln in answers) else ""
    if firmware and firmware != (getattr(device, "firmware", "") or ""):
        device.firmware = firmware
        try:
            from src.models.device import Protocol
            device.protocol = Protocol(firmware)
        except ValueError:
            pass  # the firmware string is the truth. Some names have no Protocol member
    if firmware and getattr(device, "driver_type", "text-cli") == "stream":
        # A text line named a stream firmware (a Meshtastic node logs its name as it boots). It
        # has no text CLI: the canonical banner is what the rest of the app matches on.
        device.health = "no-cli"
        device.fw_banner = "meshtastic/firmware (StreamAPI)"
        return HandshakeResult(
            health="no-cli", banner=device.fw_banner, lines=tuple(lines), alive=True,
            identified=True, firmware=firmware, sent=len(sent))

    health = "alive" if alive else "no-reply"
    vocab = learn_vocabulary(answers, device)
    device.health = health
    device.fw_banner = banner
    _safe_probe_log(
        logging.INFO,
        "handshake %s: %s (identified=%s, banner=%r, %d live commands)",
        getattr(device, "port", "?"),
        health,
        bool(firmware),
        banner,
        len(vocab),
    )
    return HandshakeResult(
        health=health, banner=banner, live_commands=vocab, lines=tuple(lines), alive=alive,
        identified=bool(firmware), firmware=firmware, sent=len(sent), note=note,
        not_sure=not_sure, proof_ended=proof_ended)


def _wait_for_reply(lines, *, seen: int = 0, timeout: float, settle: float,
                    until=None) -> None:
    """Wait up to *timeout* for a line beyond the first *seen*, then a short *settle* window for
    the rest of a multi-line reply (help output arrives as many lines). Returns as soon as the
    reply stops growing. With *until*, wait instead up to *timeout* for a line beyond the first
    *seen* that it accepts: a pause in the reply does not end that wait."""
    deadline = time.monotonic() + timeout
    if until is not None:
        while time.monotonic() < deadline and not any(until(ln) for ln in lines[seen:]):
            time.sleep(0.01)
        return
    while time.monotonic() < deadline and len(lines) <= seen:
        time.sleep(0.01)
    if len(lines) <= seen:
        return
    settle_deadline = time.monotonic() + settle
    while time.monotonic() < settle_deadline:
        n = len(lines)
        time.sleep(0.02)
        if len(lines) == n:  # a quiet window -> the reply has stopped
            break
