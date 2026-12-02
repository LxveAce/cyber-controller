"""Target ingestion — the glue that completes the cross-device routing loop.

The pieces existed separately: per-firmware serial parsers (`src/protocols/*.parse_line` → ParsedEvent),
the shared `TargetPool` (→ `target.added`), and the `AutoRouter` (→ a command on another device). What
was missing was the wire between a connected device's serial output and the pool. `TargetIngestor.attach`
registers an `on_line` callback on a `SerialConnection` that runs the device's protocol parser and feeds
discovered APs/clients into the pool — so a scan on device A becomes a `target.added` event that the
AutoRouter can act on by commanding device B. That is the "one device gets an AP, another executes on it"
cross-resource path, end to end.
"""
from __future__ import annotations

import logging
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable

from src.core import oui
from src.core.ble_fact_projection import (
    RECEIPT_UNKNOWN,
    SUBMIT_RECEIPTS,
    project_addressed,
    project_report,
)
from src.core.crack_pipeline import bssid_from_hashline, essid_from_hashline, is_wpa_hashline
from src.core.wifi_analyzer import client_assoc_bssid
from src.models.capture import CaptureRecord
from src.models.target import Target, TargetType

# Target types whose key is a real IEEE MAC, so an OUI→vendor lookup is meaningful. SubGHz (freq
# key), NFC/RFID (tag serials) and ALPR (already carries a vendor) are excluded — a serial that
# happened to be hex must never resolve to a phantom manufacturer.
_MAC_TARGET_TYPES = (TargetType.AP, TargetType.CLIENT, TargetType.BLE)

#: What a board's scan row says of an access point besides its number, kept in ``extra``: the
#: run of the list it came in, what makes that run doubtful, and an address the line printed
#: that is not taken as the access point's.
ROW_FACTS = ("run", "doubt", "said_bssid")

#: The most BLE reports the list shows. At the limit the oldest goes for a new one.
BLE_REPORTS_KEPT = 200


def reports_went(state: dict) -> str | None:
    """What a person is told of the BLE reports that went because the list was full, true of
    *state* as :meth:`TargetIngestor.ble_observations_state` gives it, or None while none went.
    Only a full list that no person took a report from since it was last cleared shows the
    newest: any other says how many went."""
    dropped, limit = state["dropped"], state["limit"]
    if not dropped:
        return None
    if state["full"] and not state["removed_since_cleared"]:
        return (f"The list shows the {limit:,} newest scan report{'' if limit == 1 else 's'}. "
                f"{dropped:,} {'older one has' if dropped == 1 else 'older ones have'} gone from "
                "the list since it was last cleared.")
    return (f"Since the list was last cleared, {dropped:,} older scan "
            f"report{'' if dropped == 1 else 's'} went from it while it was full.")


log = logging.getLogger(__name__)

#: The events that update the connected Device of their port (a firmware that reports its identity,
#: arm state, the attacks it started, alerts, airspace or link over serial), and the Device method
#: that takes each. Additive to the pool and the capture log; dropped when no registry was given.
_DEVICE_UPDATES = {
    "device_info": "apply_device_info",
    "arm_state": "apply_arm_state",
    "attack_seen": "apply_attack_seen",
    "alert": "apply_alert",
    "snapshot": "apply_snapshot",
    "link_state": "apply_link_state",
}


class TargetIngestor:
    """Bridges connected devices' serial output into a shared :class:`TargetPool` (and, when given a
    :class:`~src.core.capture_store.CaptureStore`, the shared capture log too)."""

    def __init__(self, pool: Any, captures: Any = None, devices: Any = None,
                 journal: Any = None) -> None:
        from src.core.lifecycle import CallbackScope

        self._callbacks = CallbackScope()
        self._attachment_lock = threading.RLock()
        self._pending_removals: list[tuple[Any, Callable]] = []
        self._current_checks: dict[str, Callable[[], bool] | None] = {}
        self._pool = pool
        self._captures = captures     # optional CaptureStore; None on the Devices-tab ingestor
        # Optional device registry (has get_device(port) -> Device|None, e.g. DeviceManager).
        # When given, a firmware that reports its own identity over serial (LxveOS status/info ->
        # device_info) updates its Device's live identity + runtime caps. None -> dropped, as
        # before (a device_info is neither a pool target nor a capture).
        self._devices = devices
        self._attached: dict[str, Callable[[str], None]] = {}  # port -> on_line cb (for detach)
        self._parsers: dict[str, Any] = {}  # port -> protocol instance (command sink resets it)
        # port -> the record of its parser's connection, and whether that is still the port's
        # connection as it is now. One entry, so the two are always read together.
        self._records: dict[str, tuple[Any, Callable[[], bool]]] = {}
        self._recent_capture: dict[str, str] = {}  # port -> last capture key (for pcap_saved)
        # Observers of the full parsed-event stream (ev, port), notified after routing — so a view
        # can tap fields the pool Target drops. (The Target keeps mac/name/rssi and reads the mac
        # key, so LxveOS BLE adverts, keyed addr, with tracker/company, never reach it.)
        self._event_observers: list[Callable[[Any, str], None]] = []
        # Addressless BLE output is observation history, not a Target identity. The newest
        # BLE_REPORTS_KEPT records are kept in memory, and those that went for newer ones are
        # counted. Raw serial data is never persisted.
        self._ble_lock = threading.Lock()
        self._ble_reports: deque[dict] = deque(maxlen=BLE_REPORTS_KEPT)
        self._ble_dropped = 0
        self._ble_removed = False  # whether a person removed one since the list was last cleared
        self._ble_sessions: dict[str, tuple[int, int, Any]] = {}
        self._ble_epoch = 0
        self._ble_sequence = 0
        # Optional caller-owned BLE journal sink (adapter slice 1). Default None -> the ingestor
        # behaves exactly as before. The caller owns its construction, start, close and filesystem
        # policy; this class never creates, starts, paths or persists it. Counters are adapter
        # observations only, not core durability.
        self._journal = journal
        self._journal_lock = threading.Lock()
        self._journal_projection_rejected = 0
        self._journal_submit_exceptions = 0
        self._journal_receipts = {name: 0 for name in (*SUBMIT_RECEIPTS, RECEIPT_UNKNOWN)}
        self._journal_last_result: str | None = None

    def attach(self, conn: Any, protocol: Any) -> Callable[[str], None]:
        """Register an on_line handler on *conn* that parses each line with *protocol* and adds any
        discovered AP/client to the pool. *protocol* is any object with ``parse_line(line) -> ParsedEvent
        | None`` (e.g. ``src.protocols.marauder.MarauderProtocol``). Returns the callback (for detach)."""
        with self._callbacks.activity():
            with self._attachment_lock:
                callback = self._attach(conn, protocol)
            self._forget_numbers(getattr(conn, "port", "?"))
            return callback

    def reconcile(self, conn: Any, protocol: Any, *, is_current: Callable[[], bool]) -> Any:
        """Keep a current parser's state, replacing it only when its connection/type changes."""
        with self._callbacks.activity():
            with self._attachment_lock:
                if not is_current():
                    return None
                port = getattr(conn, "port", "?")
                current = self._ble_sessions.get(port)
                previous_check = self._current_checks.get(port)
                if (current and current[2] is conn
                        and type(self._parsers.get(port)) is type(protocol)
                        and (previous_check is None or previous_check())):
                    return self._attached[port]
                callback = self._attach(conn, protocol, is_current=is_current)
            self._forget_numbers(port)
            return callback

    def _remove_pending(self, entry: tuple[Any, Callable]) -> None:
        conn, callback = entry
        remove = getattr(conn, "remove_line_callback", None)
        if callable(remove):
            remove(callback)
        self._pending_removals.remove(entry)

    def _attach(self, conn: Any, protocol: Any, *, is_current=None) -> Callable[[str], None] | None:
        port = getattr(conn, "port", "?")
        prev = self._attached.get(port)
        with self._ble_lock:
            previous_session = self._ble_sessions.get(port)
            self._ble_epoch += 1
            connection_epoch = self._ble_epoch
        # Immutable journal provenance (rule 5), captured NOW before any callback can replace the
        # device/parser: the parser-family name, port and this attachment's connection epoch.
        # connection_id is LOCAL attachment provenance (a parser switch bumps the epoch), scoped by
        # the journal's own run id — not a new-physical-device claim; never a later device lookup.
        try:
            firmware = protocol.protocol_name
        except Exception:  # noqa: BLE001 — an unavailable parser name is unknown provenance, not fatal
            firmware = ""
        if type(firmware) is not str:
            firmware = ""
        source_ctx = {"port": port, "firmware": firmware, "connection_id": str(connection_epoch)}
        hearing = getattr(protocol, "hearing", None)
        device = None
        bind = None
        bound = None
        if hearing is not None:
            device = None if self._devices is None else self._devices.get_device(port)
            if firmware == "flipper" and self._devices is not None:
                bind = getattr(self._devices, "bind", None)
                if bind is not None:
                    bound = bind(port)
            # What the app saw run on the board and has not seen stopped, in this connection
            # or before it.
            running = () if device is None else device.seen_running + device.running_when_ended
            # A serial connection stamps every read that brought bytes, a line end or not.
            hearing.seed(running, lambda: getattr(conn, "heard_at", None))

        def current_attachment() -> bool:
            current = self._ble_sessions.get(port)
            return (current is not None and current[0] == connection_epoch
                    and current[2] is conn and (is_current is None or is_current()))

        def this_connection() -> bool:
            # A board that came back is a new connection, and its record is the one attached
            # to that connection, seeded with what the app saw run before.
            if not current_attachment() or not getattr(conn, "is_connected", False):
                return False
            if firmware != "flipper":
                return True
            if bound is None:
                return device is not None and not device.firmware_forced and bind is None
            wire = bound.wire
            return (wire is not None and wire.epoch == bound.epoch
                    and wire.answered_on == bound.epoch)

        def on_line(line: str) -> None:
            # A firmware that prints some records with no line end hands several over in one
            # line. Its protocol tells them apart, and each is then read as a line of its own.
            try:
                records = protocol.frames(line) if hasattr(protocol, "frames") else [line]
            except Exception:
                log.exception("TargetIngestor: framing error on %s", port)
                records = [line]
            for record in records:
                on_record(record)

        def on_record(line: str) -> None:
            # A publisher may have copied a callback before removal. Check before parsing,
            # and again before routing if a replacement arrived while parsing was in flight.
            with self._attachment_lock:
                if not current_attachment():
                    return
            if hearing is not None:
                hearing.heard(line)  # whatever the parser makes of the line
            try:
                ev = protocol.parse_line(line)
            except Exception:
                log.exception("TargetIngestor: parser error on %s", port)
                return
            if ev is None:
                return
            # Invariant: ONE bad line/event must never break serial ingestion for the port — an
            # exception here would propagate into the serial reader and drop every LATER line.
            # parse_line is already guarded above; guard the downstream routing the same way, so a
            # raising _event_to_target (bad numeric coercion), a pool/capture add, or a device-info
            # update is logged and swallowed instead of killing the callback (_apply_to_device
            # keeps its own inner guards too).
            with self._attachment_lock:
                if not current_attachment():
                    return
                retained = None
                addressed_fact = None
                # Capture the event kind (and its projected fact) from the pristine event BEFORE
                # _route: _route's synchronous pool callbacks can mutate ev.event_type and ev.data
                # (e.g. flip a sighting to device_info or ble_observation), so the single later
                # journal offer is decided by this captured kind, so a mutated event can never drop
                # or mis-file the captured fact. Live routing and observers still see the event.
                eligible_kind = ev.event_type
                try:
                    if eligible_kind == "ble_observation":
                        retained = self._retain_ble_observation(ev, port, connection_epoch)
                        if not retained:
                            return
                    elif eligible_kind == "ble_found" and self._journal is not None:
                        addressed_fact = project_addressed(ev.data, source_ctx)
                    self._route(ev, port)
                    # Passive journal sink (slice 1): offer the pre-route projected fact AFTER live
                    # admission; _offer_to_journal never affects retention/pool/observer handling or
                    # later events.
                    if self._journal is not None:
                        if eligible_kind == "ble_observation":
                            self._offer_to_journal(project_report(retained, source_ctx))
                        elif eligible_kind == "ble_found":
                            self._offer_to_journal(addressed_fact)
                except Exception:
                    log.exception("TargetIngestor: routing error on %s", port)
                # Observer failures remain isolated from routing and from other observers.
                self._notify_observers(ev, port)

        on_line = self._callbacks.guard(on_line)
        # Install before retiring the prior parser. Until the commit below, a new callback
        # is inert; append-then-raise cannot publish an event or lose cleanup ownership.
        pending = (conn, on_line)
        self._pending_removals.append(pending)
        try:
            conn.on_line(on_line)
            if is_current is not None and not is_current():
                self._remove_pending(pending)
                return None
        except BaseException as original:
            try:
                self._remove_pending(pending)
            except BaseException as cleanup_error:
                raise original from cleanup_error
            raise
        self._pending_removals.remove(pending)
        with self._ble_lock:
            self._ble_sessions[port] = (connection_epoch, connection_epoch, conn)
        self._attached[port] = on_line
        self._parsers[port] = protocol
        if hearing is None:
            self._records.pop(port, None)
        else:
            self._records[port] = (hearing, this_connection)
        self._current_checks[port] = is_current
        self._recent_capture.pop(port, None)
        if prev is not None and previous_session is not None:
            retired = (previous_session[2], prev)
            self._pending_removals.append(retired)
            try:
                self._remove_pending(retired)
            except Exception:
                log.exception("TargetIngestor: retired callback cleanup will be retried on close")
        log.info("TargetIngestor attached to %s via %s", port, type(protocol).__name__)
        return on_line

    def fence(self) -> None:
        self._callbacks.fence()

    def close(self, timeout: float | None = 5.0) -> None:
        """Fence pending line callbacks, then detach each connection owned by this ingestor."""
        self._callbacks.close(timeout)
        with self._ble_lock:
            connections = [session[2] for session in self._ble_sessions.values()]
        for conn in connections:
            self.detach(conn, strict=True)
        with self._attachment_lock:
            for entry in list(self._pending_removals):
                self._remove_pending(entry)
        self._event_observers.clear()

    def ble_observations(self) -> list[dict]:
        """Detached oldest-to-newest snapshot of the BLE observations the list keeps.

        Rows are reports, not unique devices: labels and reported list indices do
        not convey an address or selection authority. Epochs are local provenance
        for a connection and observed sent scan/list-clear/reboot command, not proof
        that firmware cleared its list or that two sightings share an identity.
        History is memory-only and bounded; explicit-address events still use the
        existing TargetPool. No raw lines, commands or credentials are retained.
        """
        return self.ble_observations_state()["observations"]

    def ble_observations_state(self) -> dict:
        """The BLE reports the list keeps, as ``ble_observations`` gives them, with how many it
        keeps, its limit, how many older reports went for newer ones since it was last cleared,
        whether it is full, and whether a person removed one since then, all read at one
        moment."""
        with self._ble_lock:
            rows = [dict(row) for row in self._ble_reports]
            dropped, removed = self._ble_dropped, self._ble_removed
        return {"observations": rows, "kept": len(rows), "limit": BLE_REPORTS_KEPT,
                "dropped": dropped, "full": len(rows) >= BLE_REPORTS_KEPT,
                "removed_since_cleared": removed}

    def remove_ble_observation(self, observation_id: str) -> bool:
        """Remove the BLE report with *observation_id* from the list, for a person who asked.
        False when the list holds no such report."""
        with self._ble_lock:
            for at, row in enumerate(self._ble_reports):
                if row["observation_id"] == observation_id:
                    del self._ble_reports[at]
                    self._ble_removed = True
                    return True
        return False

    def clear_ble_observations(self) -> int:
        """Empty the BLE report list, its count of reports that went and the mark of a person's
        remove, for a person who asked. Gives the number of reports removed."""
        with self._ble_lock:
            removed = len(self._ble_reports)
            self._ble_reports.clear()
            self._ble_dropped = 0
            self._ble_removed = False
        return removed

    def _retain_ble_observation(self, ev: Any, port: str, connection_epoch: int) -> dict | None:
        data = getattr(ev, "data", None)
        if type(data) is not dict or type(port) is not str or len(port) > 512:
            return None
        label, rssi = data.get("label"), data.get("rssi")
        index, record_format = data.get("reported_index"), data.get("format")
        truncated = data.get("label_truncated", False)
        if (type(label) is not str or not label or len(label) > 256
                or type(rssi) is not int or not -128 <= rssi <= 127
                or type(truncated) is not bool or data.get("addressable") is not False
                or type(record_format) is not str or record_format not in ("live", "list")
                or (index is not None and (type(index) is not int or not 0 <= index <= 999999999))
                or (record_format == "live" and index is not None)
                or (record_format == "list" and index is None)):
            return None
        with self._ble_lock:
            current = self._ble_sessions.get(port)
            if current is None or current[0] != connection_epoch:
                return None  # A retained callback from an earlier connection is stale.
            self._ble_sequence += 1
            record = {
                "observation_id": str(self._ble_sequence),
                "label": label, "rssi": rssi, "reported_index": index,
                "format": record_format, "label_truncated": truncated,
                "addressable": False, "device_source": port,
                "connection_epoch": str(current[0]), "scan_epoch": str(current[1]),
                "observed_at": datetime.now(timezone.utc).isoformat(),
            }
            # A full list lets its oldest go for the new report.
            if len(self._ble_reports) >= BLE_REPORTS_KEPT:
                self._ble_dropped += 1
            self._ble_reports.append(record)
        return record

    def _offer_to_journal(self, fact) -> None:
        """Submit one projected BLE fact to the caller-owned journal, at most once per eligible
        event and never affecting live report/pool/observer handling. A None fact is a counted
        projection rejection; an ordinary submit failure is counted and swallowed (never retried);
        a control exception keeps its original identity. Passive sink: it never creates,
        paths, or persists the journal."""
        journal = self._journal
        if journal is None:
            return
        if fact is None:
            with self._journal_lock:
                self._journal_projection_rejected += 1
            return
        try:
            receipt = journal.submit(fact)
        except Exception:  # noqa: BLE001 — an ordinary sink failure must not break live handling; no retry
            log.exception("TargetIngestor: BLE journal submit failed (not retried)")
            with self._journal_lock:
                self._journal_submit_exceptions += 1
            return
        # Recognize only an exact str receipt (a type check, not isinstance) before the membership
        # test: a str subclass may define a custom __hash__/__eq__ (side effects, raises, or being
        # unhashable) and the exact-primitive contract must never invoke it. Every non-exact-str
        # return is counted once as the constant RECEIPT_UNKNOWN -- no coercion, no call, no retry.
        known = type(receipt) is str and receipt in self._journal_receipts
        key = receipt if known else RECEIPT_UNKNOWN
        with self._journal_lock:
            self._journal_receipts[key] += 1
            self._journal_last_result = key

    def journal_status(self) -> dict:
        """Read-only snapshot of this adapter's BLE-journal admission accounting (slice 1):
        whether a sink is attached, projection rejections, submit receipts by category, submit
        exceptions and the last receipt. These are adapter observations, NOT core durability."""
        with self._journal_lock:
            return {
                "sink": self._journal is not None,
                "projection_rejected": self._journal_projection_rejected,
                "submit_exceptions": self._journal_submit_exceptions,
                "receipts": dict(self._journal_receipts),
                "last_result": self._journal_last_result,
            }

    def add_event_observer(self, cb: "Callable[[Any, str], None]") -> None:
        """Register *cb*, called cb(parsed_event, port) for every parsed serial event after it is
        routed. Unlike the reduced pool Target, this hands the observer the full ParsedEvent, so a
        view can read fields the Target drops (LxveOS BLE addr/tracker/company). It fires on the
        SERIAL READER thread, so a Qt consumer MUST marshal to the GUI thread (e.g. a pyqtSignal).
        Duplicate registrations are kept (idempotency is the caller's concern)."""
        self._event_observers.append(cb)

    def remove_event_observer(self, cb: "Callable[[Any, str], None]") -> None:
        """Best-effort removal of a previously-registered event observer (no-op if not present)."""
        try:
            self._event_observers.remove(cb)
        except ValueError:
            pass

    def _notify_observers(self, ev: Any, port: str) -> None:
        """Fan a parsed event out to every observer, each guarded so one failure can't break
        ingestion for the port (the same invariant that wraps routing)."""
        for cb in self._event_observers:
            try:
                cb(ev, port)
            except Exception:
                log.exception("TargetIngestor: event observer error on %s", port)

    def detach(self, conn: Any, *, strict: bool = False) -> None:
        """Best-effort removal of the on_line handler for *conn*."""
        port = getattr(conn, "port", "?")
        with self._attachment_lock:
            with self._ble_lock:
                current = self._ble_sessions.get(port)
                if current is not None and current[2] is not conn:
                    return
                self._ble_sessions.pop(port, None)
            cb = self._attached.pop(port, None)
            self._parsers.pop(port, None)
            self._records.pop(port, None)
            self._current_checks.pop(port, None)
            self._recent_capture.pop(port, None)
            if cb is None:
                return
            pending = (conn, cb)
            self._pending_removals.append(pending)
            try:
                self._remove_pending(pending)
            except Exception:
                if strict:
                    raise
                log.exception("TargetIngestor: detached callback cleanup will be retried on close")

    def parser_for(self, port: str) -> Any:
        """The protocol/parser instance the ingestor attached for *port* (or None). Lets the command
        sink reset a parser's scan ordinals when a device list-clear (`clearlist -a`/reboot) fires —
        the ordinals live on the per-connection parser, invisible to the pool."""
        return self._parsers.get(port)

    def prints_from_air(self, port: str) -> tuple[str, ...] | None:
        """What the board on *port* itself said it started, on its connection, since the last
        sign that it restarted, that prints what other devices send and was not seen to end
        since, by name (:meth:`Hearing.prints_from_air`): empty when it is known that nothing
        such runs, None when that is not known.

        Not known is the answer for a port with no parser, a parser with no record or no table
        (a relay's parser among them, whose inner board's parser holds the record), and a
        record that is not of the port's current connection. A record is the current
        connection's while its attachment is the port's last one, the attachment's owner still
        holds it for the port (the hub: the device manager's connection of the port is this
        one, open), and the connection says it is connected. So the first line of a new
        connection, read before the ingestor attaches to it, finds nothing known. A board that
        restarts while its port stays open is still that connection: what it showed before is
        no longer named only after a sign of the restart, and a restart that gives none is not
        seen. It takes no lock of the ingestor's, so it never waits on a line being read."""
        record = self._records.get(port)
        if record is None:
            return None
        hearing, current = record
        return hearing.prints_from_air() if current() else None

    def note_command_writing(self, port: str, command: str) -> Callable[[], None] | None:
        """Tell the ingestor that *command* is about to be written to *port*.

        A parser that follows the board's own echo of each command (Marauder) has to know what
        the host really sent, and it has to know before the board can answer: the echo can be
        read before the write returns. A command the parser says starts the board's list again
        (``restarts_list``, the BW16's `AT+SCAN`) starts it in the parser then, and the port's
        access points and clients lose their numbers: the board can print its new list before the
        write returns. Returns a function that takes the parser's note back, for a write that did
        not happen, or ``None`` when the port's parser keeps no notes."""
        parser = self._parsers.get(port)
        note = getattr(parser, "note_command", None)
        forget = getattr(parser, "forget_command", None)
        if not callable(note) or not callable(forget):
            return None
        note(command)
        restarts_list = getattr(parser, "restarts_list", None)
        if callable(restarts_list) and restarts_list(command):
            self._forget_numbers(port)
        return lambda: forget(command)

    def note_command_sent(self, port: str, command: str) -> None:
        """Tell the ingestor a *command* was just written to *port* by ANY send path, so the port's
        parser can flush its scan ordinals when the command clears the device's list (`clearlist -a`
        / `-s`) or reboots it. Then the NEXT scan restarts `select ... {index}` at 0 and a Deauth-AP
        index binds to the right row. This lives on the ingestor (which owns the per-port parser) so
        EVERY door into the device shares it: the routed command sink (`CrossCommHub.send_to_port`)
        AND the Devices-tab terminal Send — a hand-typed clear would otherwise leave the ordinals
        stale (the same `select -a {index}` mis-bind, via a second write path). Never reset on a UI
        pool wipe: that sends no device command, so the on-device list is untouched and a reset
        would desync it. Parsers lacking a given reset method are skipped."""
        parser = self._parsers.get(port)
        if parser is None:
            return
        norm = " ".join(command.strip().lower().split())
        is_reboot = norm == "reboot" or norm.startswith("reboot ")
        if is_reboot or norm == "sniffbt" or norm.startswith("sniffbt ") or norm == "clearlist -b":
            with self._ble_lock:
                current = self._ble_sessions.get(port)
                if current is not None:
                    self._ble_epoch += 1
                    self._ble_sessions[port] = (current[0], self._ble_epoch, current[2])
        if is_reboot or norm.startswith("clearlist -a"):
            fn = getattr(parser, "reset_scan_index", None)
            if callable(fn):
                fn()
            # Resetting the parser ordinal isn't enough: this port's pool AP targets seen before the
            # clear keep a stale extra['index'] mapping to a DIFFERENT row. Invalidate it so a
            # Deauth-AP {index} action is dropped until the AP is re-seen (which re-assigns a fresh
            # ordinal). Not-re-seen rows would otherwise mis-bind `select ap {index}` to a wrong AP.
            self._invalidate_pool_index(port, TargetType.AP)
            # A client is acted on through its AP (`select -a {index}` on Marauder and GhostESP),
            # so the index a client carries points into the AP list that was just cleared.
            self._invalidate_pool_index(port, TargetType.CLIENT)
        if is_reboot or norm.startswith("clearlist -s"):
            fn = getattr(parser, "reset_station_index", None)
            if callable(fn):
                fn()
            self._invalidate_pool_index(port, TargetType.CLIENT)  # station-list stale-index fix

    def _forget_numbers(self, port: str) -> None:
        """Drop the list positions this port's access points and clients carry. Called when a
        new parser takes the port, which knows none, and when the board's list starts again:
        a number from before points into a list that may no longer be there."""
        self._invalidate_pool_index(port, TargetType.AP)
        self._invalidate_pool_index(port, TargetType.CLIENT)

    def _invalidate_pool_index(self, port: str, target_type: Any) -> None:
        """Clear the stale per-device scan index on this port's pool targets after its list was
        cleared (see note_command_sent). Guarded so a pool without invalidate_index (a stub) is a
        no-op, and any pool error is logged, never propagated into the send path."""
        fn = getattr(self._pool, "invalidate_index", None)
        if not callable(fn):
            return
        try:
            fn(port, target_type)
        except Exception:
            log.exception("TargetIngestor: pool index invalidation failed on %s", port)

    def _route(self, ev: Any, port: str) -> None:
        """Route one parsed event to the pool / capture log / device identity. Extracted from the
        ``on_line`` callback so a single try/except there enforces the "a bad event never breaks
        ingestion" invariant across the whole downstream path, not just ``parse_line``. Same
        branches, same order as the inline routing it replaced."""
        if getattr(ev, "event_type", "") == "ap_list_restarted":
            self._forget_numbers(port)
        target = self._event_to_target(ev, port)
        if target is not None:
            if (not target.vendor and target.target_type in _MAC_TARGET_TYPES
                    and not target.mac.startswith("idx:")):
                # OUI→vendor enrichment; "" for unknown / randomized MACs (never fabricated). Skip
                # the MAC-less synthetic idx:{port}:{index} key: normalize_oui's 12-hex floor still
                # passes for a large index (idx:COM4:1000000000 -> "DC4100"), so a lookup could
                # fabricate a vendor for a MAC-less target — the no-phantom-vendor invariant.
                target.vendor = oui.lookup_vendor(target.mac)
            self._pool.add(target)  # publishes 'target.added' -> AutoRouter
        # A scan found doubtful marks the rows it listed before, as well as the one just added.
        data = getattr(ev, "data", {}) or {}
        if data.get("doubt") and data.get("run") is not None:
            self._pool.mark_doubt(port, data["run"], data["doubt"])
        # Capture log — runs in addition to the target branch (a pcap_saved line has no Target
        # but still registers a capture). Only when a CaptureStore is given (the hub ingestor).
        if self._captures is not None:
            cap = self._event_to_capture(ev, port)
            if cap is not None:
                self._captures.add(cap)  # publishes 'capture.added' -> Crack Lab Captures list
        # Device identity — a firmware that reports itself over serial (LxveOS status/info ->
        # device_info) refreshes its Device's live identity + runtime capabilities. Additive to
        # the branches above (device_info is neither a target nor a capture). Only when a device
        # registry was given; otherwise dropped, as before.
        apply_name = _DEVICE_UPDATES.get(getattr(ev, "event_type", ""))
        if self._devices is not None and apply_name:
            self._apply_to_device(ev, port, apply_name)

    def _apply_to_device(self, ev: Any, port: str, apply_name: str) -> None:
        """Hand an event's data to the method *apply_name* of the connected Device of *port*. The
        registry lookup and the update are each guarded, so a bad line or an exotic registry can
        never break serial ingestion."""
        try:
            dev = self._devices.get_device(port)
        except Exception:
            log.exception("TargetIngestor: device lookup failed on %s", port)
            return
        apply = getattr(dev, apply_name, None)
        if callable(apply):
            try:
                apply(getattr(ev, "data", {}) or {})
            except Exception:
                log.exception("TargetIngestor: %s failed on %s", apply_name, port)

    @staticmethod
    def _event_to_target(ev: Any, port: str) -> Target | None:
        """Map a ParsedEvent to a Target for the shared pool.

        Covers the identifier-bearing discovery events across all firmwares so a
        HaleHound / DIV / Marauder / BW16 device can feed the AutoRouter, not just
        WiFi APs: ap_found + Guardian rogue_ap -> AP; client_found -> CLIENT;
        ble_found -> BLE; subghz_found -> SUBGHZ (keyed by frequency+protocol+
        signal, since SubGHz has no MAC and one band carries many distinct
        signals); nfc_found -> NFC (keyed by UID). Events with no stable
        identifier (nrf24/mousejack/iot) stay terminal-only — they aren't pool
        targets. Unknown/info events return None.
        """
        d = getattr(ev, "data", {}) or {}
        et = getattr(ev, "event_type", "")

        if et in ("ap_found", "rogue_ap"):
            mac = str(d.get("bssid", "")).strip()
            idx = d.get("index")
            if not mac:
                # No BSSID (e.g. the BW16 Vampire scan prints index + SSID only). If the device gave a
                # per-scan index, keep the AP under a synthetic, SOURCE-TAGGED key so it can still be acted
                # on by THAT device's index-based actions (BW16 AT+DEAUTHIDX); otherwise it is unroutable
                # by MAC -> drop. (The synthetic key includes the port so two devices' indices never collide.)
                if idx is None:
                    return None
                mac = f"idx:{port}:{idx}"
            t = Target(
                mac=mac, target_type=TargetType.AP,
                ssid="" if d.get("name_incomplete") else str(d.get("ssid", "")),
                rssi=int(d.get("rssi", 0) or 0), channel=int(d.get("channel", 0) or 0),
                # Firmwares spell it differently (encryption / enc / auth); a missing value stays "" (honest,
                # never invented) — without this the Hunt Enc column and the "Open" security tile were dead.
                encryption=str(d.get("encryption") or d.get("enc") or d.get("auth") or ""),
                device_source=port,
            )
            if idx is not None:
                # Parser-supplied scan index (e.g. BW16's AT list ordinal). Enables this device's own
                # {index}-based TARGET_ACTIONS (source-restricted in the resolver). Firmwares that don't
                # emit an index leave this unset, so their index actions are dropped rather than guessed.
                t.extra["index"] = idx
                t.extra.update((fact, d[fact]) for fact in ROW_FACTS if fact in d)
            if d.get("name_incomplete"):
                t.extra["name_incomplete"] = True
            if et == "rogue_ap":
                t.extra["rogue"] = True  # HaleHound Guardian flagged this as a rogue/evil-twin
            return t

        if et == "client_found":
            mac = str(d.get("client_mac") or d.get("mac") or "").strip()
            if not mac:
                return None
            t = Target(
                mac=mac, target_type=TargetType.CLIENT, ssid="",
                rssi=int(d.get("rssi", 0) or 0), device_source=port,
            )
            idx = d.get("index")
            if idx is not None:
                # Parser-supplied station index -> enables the source-restricted {index} "Deauth Client"
                # action. Firmwares that don't emit an index leave it unset (the action is dropped, not
                # fired on a guessed index).
                t.extra["index"] = idx
            ap = client_assoc_bssid(d)
            if ap is not None:
                t.extra["ap_mac"] = ap      # the access point the station was seen with
            return t

        if et == "ble_found":
            # Accept mac (Marauder/Ghost/Flipper/DIV) OR addr (LxveOS keys BLE by addr), so a LxveOS
            # BLE advert also becomes a pool/AutoRouter target instead of being silently dropped.
            mac = str(d.get("mac") or d.get("addr") or "").strip()
            if not mac:
                return None
            # LxveOS reports its address type as `type`. Keep only a bounded explicit value; the
            # address bytes/name do not establish public/random identity, and omission remains unknown.
            address_type = d.get("type")
            extra = {}
            if type(address_type) is str and 0 < len(address_type) <= 32 and address_type.isprintable():
                extra["address_type"] = address_type
            return Target(
                mac=mac, target_type=TargetType.BLE, ssid=str(d.get("name", "")),
                rssi=int(d.get("rssi", 0) or 0), device_source=port, extra=extra,
            )

        if et == "subghz_found":
            freq = str(d.get("frequency", "")).strip()
            if not freq:
                return None
            # Firmwares disagree on field names: HaleHound emits 'modulation'/'data', the Flipper
            # emits 'protocol'/'key'. Fall back across both so a Flipper SubGHz capture keeps its
            # decoded protocol label AND its Key payload (the field that identifies the signal)
            # instead of landing in the pool blank.
            proto = str(d.get("modulation") or d.get("protocol") or "")
            sig = str(d.get("data") or d.get("key") or "")
            # Key by frequency + protocol + signal payload, NOT frequency alone. A single band
            # (433.92 MHz is shared by countless remotes) carries many distinct signals; keying on
            # freq alone collapsed every one into a single target, so a second remote's capture
            # merely "updated" the first and vanished. Composing the identity keeps distinct signals
            # distinct while a genuine re-observation of the SAME signal still dedupes. Empty parts
            # drop out, so a freq-only device degrades to the old freq key (backward compatible), and
            # the raw frequency stays available in extra['frequency'] for any freq-only consumer.
            mac = ":".join(p for p in (freq, proto, sig) if p)
            return Target(
                mac=mac, target_type=TargetType.SUBGHZ,
                ssid=proto,
                rssi=int(d.get("rssi", 0) or 0), device_source=port,
                extra={"data": sig, "frequency": freq},
            )

        if et == "nfc_found":
            uid = str(d.get("uid", "")).strip()
            if not uid:
                return None
            return Target(
                mac=uid, target_type=TargetType.NFC,
                # Parsers emit 'nfc_type' (Flipper/HaleHound); keep 'type' as a tolerant fallback,
                # then degrade to the SAK byte — so the label is the tag type, not "08".
                ssid=str(d.get("nfc_type") or d.get("type") or d.get("sak", "")),
                device_source=port,
                extra={"atqa": d.get("atqa", ""), "sak": d.get("sak", "")},
            )

        if et == "rfid_found":
            # 125 kHz RFID (Flipper) — keyed by the tag serial (no MAC, like SubGHz keys on frequency),
            # routed to TargetType.RFID so the resolver picks 'rfid emulate' (not the NFC path).
            serial = str(d.get("uid") or d.get("data") or "").strip()
            if not serial:
                return None
            return Target(
                mac=serial, target_type=TargetType.RFID,
                ssid=str(d.get("rfid_type", "")), device_source=port,
                extra={"data": d.get("data", "")},
            )

        if et == "alpr_found":
            # Flock-style ALPR surveillance camera, detected by Flock-You (WiFi OUI + probe-request IE
            # fingerprint). Keyed by the camera's MAC. Awareness-first: NO protocol declares TARGET_ACTIONS
            # for TargetType.ALPR, so the right-click / graph-node action MENUS offer zero actions on it — it
            # is a node you *see*, not a preset attack surface. (A user's own explicit AutoRouter wildcard
            # rule can still match any target type; consistent with the project's "label, never block" stance
            # it is unrouted by default rather than hard-blocked.)
            mac = str(d.get("mac") or d.get("mac_address") or "").strip()
            if not mac:
                return None
            t = Target(
                mac=mac, target_type=TargetType.ALPR,
                # Prefer the camera's SSID; fall back to the detection method so the row is never blank.
                ssid=str(d.get("ssid") or d.get("detection_method") or ""),
                rssi=int(d.get("rssi", 0) or 0), channel=int(d.get("channel", 0) or 0),
                device_source=port,
                vendor="Flock Safety (OUI/IE match)",
            )
            for extra_key in ("oui", "detection_method", "frequency"):
                if d.get(extra_key):
                    t.extra[extra_key] = d[extra_key]
            return t

        return None

    def _event_to_capture(self, ev: Any, port: str) -> CaptureRecord | None:
        """Map a ParsedEvent to a :class:`CaptureRecord` for the shared capture log — the WPA/WPA2
        handshake & PMKID capture events the firmwares emit but :meth:`_event_to_target` drops (not
        routable targets). Joins ssid/channel/rssi from the pool by BSSID so a captured handshake
        carries the network name it was advertising. Returns None for non-capture events.

        Only real crackable-material captures are logged: ``handshake_captured`` (EAPOL 4-way),
        ``pmkid_captured`` (an inline, directly-crackable PMKID) and ``pcap_saved`` (a written file,
        attached to the most-recent capture). GhostESP's ``capture`` event is an evil-portal
        CREDENTIAL grab (username/password), NOT a handshake, so it is deliberately excluded.
        """
        d = getattr(ev, "data", {}) or {}
        et = getattr(ev, "event_type", "")
        raw = getattr(ev, "raw", "") or ""

        if et == "handshake_captured":
            # LxveOS's `hs` op emits a COMPLETE hashcat-22000 line verbatim in data["line"] (the STA
            # MAC baked in → a valid, directly-crackable line). Capture it so the Crack Lab can
            # materialize + crack it with no file. Marauder/ESP32-DIV EAPOL events carry no `line`
            # and keep the plain eapol record exactly as before (no regression).
            line = str(d.get("line", "")).strip()
            kind = str(d.get("kind", "")).strip().lower()
            bssid = str(d.get("bssid", "")).strip()
            valid_line = is_wpa_hashline(line)
            if valid_line and not bssid:
                bssid = bssid_from_hashline(line)   # the AP MAC lives inside the hashline (field 3)
            rec = CaptureRecord(bssid=bssid,
                                capture_type="pmkid" if kind == "pmkid" else "eapol",
                                hc22000_line=line if valid_line else "",
                                device_source=port, raw=raw)
            self._join_from_pool(rec)
            if not rec.ssid and valid_line:
                # The pool never saw a beacon for this AP (a `hs` on an un-scanned BSSID), but the ESSID
                # is baked into the hashline. Lift it so the record carries its real network name — that
                # lets the Crack Lab hand-off resolve this capture from a sibling AP row by SSID instead
                # of silently finding nothing (P3 flow B silent-no-op fix, ingest half).
                rec.ssid = essid_from_hashline(line)
            self._recent_capture[port] = rec.key
            return rec

        if et == "pmkid_captured":
            rec = CaptureRecord(bssid=str(d.get("bssid", "")).strip(), capture_type="pmkid",
                                pmkid=str(d.get("pmkid", "")).strip(), device_source=port, raw=raw)
            self._join_from_pool(rec)
            self._recent_capture[port] = rec.key
            return rec

        if et == "pcap_saved":
            path = str(d.get("path", "")).strip()
            recent_key = self._recent_capture.get(port)
            if recent_key and self._captures is not None:
                # Attach the file to the capture it belongs to (the handshake that just preceded it
                # on this port). One-shot: pop the key so a LATER unrelated pcap can't clobber this
                # record's pcap_path, and use attach_file so the write doesn't bump times_seen.
                # The file of a capture the list did not keep, or no longer holds, goes to no row.
                self._captures.attach_file(recent_key, pcap_path=path)
                self._recent_capture.pop(port, None)
                return None
            # No preceding capture on the port: a bare pcap with no announced BSSID. Log it so
            # the file is tracked/crackable (it collapses under the empty key — accepted edge case).
            # With no path it names nothing, and an empty row would pass for a capture.
            if not path:
                return None
            return CaptureRecord(bssid="", capture_type="eapol", pcap_path=path,
                                 device_source=port, raw=raw)

        return None

    def _join_from_pool(self, rec: CaptureRecord) -> None:
        """Fill ssid/channel/rssi on a capture from the matching pool AP (case-insensitive BSSID
        match), so a captured handshake carries the network it was seen advertising. Best-effort: a
        capture whose AP was never scanned just keeps its empty fields."""
        if not rec.bssid or self._pool is None:
            return
        try:
            aps = self._pool.by_type(TargetType.AP)
        except Exception:  # noqa: BLE001 — a non-standard pool must never break capture logging
            return
        want = rec.bssid.lower()
        for ap in aps:
            if str(getattr(ap, "mac", "")).lower() == want:
                if getattr(ap, "ssid", ""):
                    rec.ssid = ap.ssid
                if getattr(ap, "channel", 0):
                    rec.channel = ap.channel
                if getattr(ap, "rssi", 0):
                    rec.rssi = ap.rssi
                break
