"""Feed parsed serial observations into the shared TargetPool. TargetIngestor.attach installs a
line callback that uses the connected device's protocol parser. Discovered access points and
clients can trigger target.added events for AutoRouter.
"""
from __future__ import annotations

import logging
import threading
import time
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
from src.core.node_link import NodeLink
from src.core.observe.bridge import OldView, typed
from src.core.observe.feed import Closing, EventFeed, Heard, Link, _raised_at
from src.core.wifi_analyzer import client_assoc_bssid
from src.models.capture import CaptureRecord
from src.models.target import Target, TargetType
from src.protocols.events import Event

# Only look up vendors for IEEE MACs. A hexadecimal tag serial or frequency could match an
# unrelated manufacturer. ALPR already supplies a vendor.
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


def _fault(error: BaseException) -> str:
    """A fault as the log may hold it: its kind and where it rose. Its own words may quote a
    line or a record's field, and so may a traceback, so neither is given."""
    return f"{type(error).__name__} at {_raised_at(error)}"


def _link_of(conn: Any) -> Link:
    """How the board behind *conn* is reached: through a node, or on its own cable."""
    return Link.NODE if isinstance(conn, NodeLink) else Link.WIRED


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
        # Observers get the full event after routing. Some BLE adverts use addr instead of mac
        # and carry tracker and company fields the pool does not retain.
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
        # The caller owns the journal's lifetime and storage. These counters measure
        # admission, not durability.
        self._journal = journal
        self._journal_lock = threading.Lock()
        self._journal_projection_rejected = 0
        self._journal_submit_exceptions = 0
        self._journal_receipts = {name: 0 for name in (*SUBMIT_RECEIPTS, RECEIPT_UNKNOWN)}
        self._journal_last_result: str | None = None
        # Each sighting is also published here once, as a record, beside the route the
        # observers are on. It starts no thread until a reader registers a mailbox.
        self.feed = EventFeed()
        #: What shutting the feed down left behind, once ``close`` has shut it: the records
        #: it lost and the calls still running. None until then.
        self.feed_closing: Closing | None = None

    def attach(self, conn: Any, protocol: Any) -> Callable[[str], None]:
        """Register an on_line handler on *conn* that parses each line with *protocol* and adds any
        discovered AP/client to the pool. *protocol* is any object with ``parse_line(line) -> ParsedEvent
        | None`` (e.g. ``src.protocols.marauder.MarauderProtocol``). Returns the callback (for detach)."""
        with self._callbacks.activity():
            with self._attachment_lock:
                callback, ended = self._attach(conn, protocol)
            self._forget_numbers(getattr(conn, "port", "?"))
            self._wait_out(ended)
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
                callback, ended = self._attach(conn, protocol, is_current=is_current)
            self._forget_numbers(port)
            self._wait_out(ended)
            return callback

    @staticmethod
    def _wait_out(ended: Closing | None) -> None:
        """Wait until no handler on a reader's thread is running for a session the feed has
        closed. The caller has released the shared lock, which such a handler may be
        waiting for."""
        if ended is not None:
            ended.wait()

    def _remove_pending(self, entry: tuple[Any, Callable]) -> None:
        conn, callback = entry
        remove = getattr(conn, "remove_line_callback", None)
        if callable(remove):
            remove(callback)
        self._pending_removals.remove(entry)

    def _attach(self, conn: Any, protocol: Any, *,
                is_current=None) -> tuple[Callable[[str], None] | None, Closing | None]:
        """Attach *conn* and give its callback, with what closing the session it replaced on
        the port left to wait for. Each is None where there is none. The caller waits once
        the lock is released."""
        port = getattr(conn, "port", "?")
        prev = self._attached.get(port)
        with self._ble_lock:
            previous_session = self._ble_sessions.get(port)
            self._ble_epoch += 1
            connection_epoch = self._ble_epoch
        # Capture the parser family, port and connection epoch before callbacks can change
        # them. Within a journal run, a new connection_id may mean only a parser switch.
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

        link = _link_of(conn)
        counting = threading.Lock()
        published = 0

        def heard_now() -> Heard:
            """Where and when the next record of this attachment was heard, with its number."""
            nonlocal published
            with counting:
                published += 1
                seq = published
            at = getattr(conn, "heard_at", None)
            if isinstance(at, bool) or not isinstance(at, (int, float)):
                at = time.monotonic()
            return Heard(session=connection_epoch, seq=seq, port=port, firmware=firmware,
                         link=link, at=float(at), wall=time.time())

        def publish(event: Event, heard: Heard, line: str) -> None:
            # An error that escapes here stops the reader and loses every later line on the
            # port, so a fault in the feed costs this one record.
            try:
                # The reader marks a line it cut at its cap by its class, and a mailbox keeps
                # the object it is handed. It is handed the text and nothing of the reader's.
                self.feed.publish(event, heard, line if type(line) is str else str.__str__(line))
            except Exception as error:
                log.error("TargetIngestor: feed error on %s: %s", port, _fault(error))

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
            snapshot = None
            bridged = not isinstance(ev, Event)
            if bridged:
                # The route's callbacks can change the event, so its record is made before
                # them. A report waits for its row in the list below, which holds its run.
                try:
                    if ev.event_type != "ble_observation":
                        snapshot = typed(ev.event_type, ev.data)
                except Exception as error:
                    log.error("TargetIngestor: record error on %s: %s", port, _fault(error))
            else:
                # A record the parser made goes out before the old route, so that what a
                # board says of itself never waits for it. The feed's own check of the
                # session stands in for the second check of the attachment below: the
                # session closes in the lock hold that gives the port up, so a record
                # published after that is late.
                heard = heard_now()
                publish(ev, heard, line)
                try:
                    ev = OldView(ev, heard, line)
                except Exception as error:
                    log.error("TargetIngestor: record error on %s: %s", port, _fault(error))
                    return
            # A routing exception can stop the serial reader and lose later lines on this
            # port. Isolate downstream failures just as we do parser failures.
            with self._attachment_lock:
                if not current_attachment():
                    return
                retained = None
                addressed_fact = None
                # Pool callbacks can change the event type or data synchronously. Capture both
                # before routing so the journal cannot drop or misclassify the original
                # observation.
                eligible_kind = ev.event_type
                try:
                    if eligible_kind == "ble_observation":
                        retained = self._retain_ble_observation(ev, port, connection_epoch)
                        if not retained:
                            return
                        # The list read the scan's number when it kept the row, and that is
                        # the only read of it: the record's run is its row's, whenever a new
                        # scan is written. A fault here must not keep the route from running.
                        if bridged:
                            try:
                                snapshot = typed(eligible_kind, ev.data,
                                                 int(retained["scan_epoch"]))
                            except Exception as error:
                                log.error("TargetIngestor: record error on %s: %s", port,
                                          _fault(error))
                    elif eligible_kind == "ble_found" and self._journal is not None:
                        addressed_fact = project_addressed(ev.data, source_ctx)
                    self._route(ev, port)
                    # Journal only after live admission. A sink failure must not disrupt
                    # observers or later events.
                    if self._journal is not None:
                        if eligible_kind == "ble_observation":
                            self._offer_to_journal(project_report(retained, source_ctx))
                        elif eligible_kind == "ble_found":
                            self._offer_to_journal(addressed_fact)
                except Exception:
                    log.exception("TargetIngestor: routing error on %s", port)
                # Observer failures remain isolated from routing and from other observers.
                self._notify_observers(ev, port)
            # The old route still decides for a sighting, so its record goes out last, and
            # with the lock released: no handler and no full mailbox is ever met inside it.
            # A port given up in between has closed the session, and the feed then counts
            # the record late though the route took it.
            if snapshot is not None:
                publish(snapshot, heard_now(), line)

        on_line = self._callbacks.guard(on_line)
        # Install before retiring the prior parser. Until the commit below, a new callback
        # is inert; append-then-raise cannot publish an event or lose cleanup ownership.
        pending = (conn, on_line)
        self._pending_removals.append(pending)
        try:
            conn.on_line(on_line)
            if is_current is not None and not is_current():
                self._remove_pending(pending)
                return None, None
            # Opened last, where nothing after it can fail before the commit below. No line
            # is published for the session earlier, since the new callback is inert until then.
            self.feed.open(connection_epoch)
        except BaseException as original:
            try:
                self._remove_pending(pending)
            except BaseException as cleanup_error:
                raise original from cleanup_error
            raise
        self._pending_removals.remove(pending)
        with self._ble_lock:
            self._ble_sessions[port] = (connection_epoch, connection_epoch, conn)
        # A session is open in the feed exactly while its attachment is the port's: this
        # one opened above and the old one closes here, both in the lock hold that changes
        # whose the port is. A record an old parse publishes after this is for a closed
        # session and is counted late. So the feed's own check is the admission, and
        # nothing is decided twice. This close waits for nothing: the caller waits, with
        # this lock released, for the calls a reader's thread is inside for the old session.
        # What a mailbox still holds of it follows that mailbox's policy.
        ended = None if previous_session is None else self.feed.close(previous_session[0])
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
        return on_line, ended

    def fence(self) -> None:
        self._callbacks.fence()

    def in_callback(self) -> bool:
        """Whether the calling thread is inside a call that a close would wait for: a line of a
        board, with the observers it reaches, or a handler of the feed."""
        return self._callbacks.in_callback() or self.feed.in_handler()

    def close(self, timeout: float | None = 5.0) -> None:
        """Fence pending line callbacks, detach each connection owned by this ingestor, then
        shut its feed down. *timeout* is one deadline for all of it: a mailbox that drains is
        given what is left of it by then. Once the fence has closed the feed is shut down on
        every way out, and an error from an earlier step is the one that leaves.

        A call the close would wait for cannot ask for it. It is refused with a
        ``RuntimeError`` before anything has changed."""
        # Asked before the fence. Left to its shutdown, the feed would refuse a handler on
        # a mailbox's thread with the fence closed by then, and stay up behind it.
        if self.in_callback():
            raise RuntimeError(
                "the ingestor cannot close from inside a callback its close would wait for")
        began = time.monotonic()
        try:
            self._callbacks.close(timeout)
            with self._ble_lock:
                connections = [session[2] for session in self._ble_sessions.values()]
            for conn in connections:
                self.detach(conn, strict=True)
            with self._attachment_lock:
                for entry in list(self._pending_removals):
                    self._remove_pending(entry)
            self._event_observers.clear()
        except BaseException as original:
            # A close refused outright leaves the fence open and lines still read, and the
            # feed stays up with them. Once the fence has closed no line is read again.
            if self._callbacks.closed:
                try:
                    self._shut_feed(began, timeout)
                except BaseException as shut_error:
                    raise original from shut_error
            raise
        self._shut_feed(began, timeout)

    def _shut_feed(self, began: float, timeout: float | None) -> None:
        """Shut the feed down with what is left of a close's deadline, and keep what that
        left behind. A loss is logged once, by its counts and the names the listenings
        were registered under, which hold nothing of a record."""
        left = 5.0 if timeout is None else max(0.0, timeout - (time.monotonic() - began))
        closing = self.feed.shutdown(deadline_s=left)
        if self.feed_closing is not None:
            return
        self.feed_closing = closing
        lost, running, names = closing.lost, closing.in_flight, closing.names
        if lost or names:
            log.warning("TargetIngestor: the feed shut down with %d records lost and %d calls "
                        "still running, not resolved: %s", lost, running,
                        ", ".join(names) or "none")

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
        # Only plain strings are safe to look up. A subclass can run arbitrary code in
        # __hash__ or __eq__. Count other receipts once as unknown without coercion or retry.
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
        ended = None
        try:
            with self._attachment_lock:
                with self._ble_lock:
                    current = self._ble_sessions.get(port)
                    if current is not None and current[2] is not conn:
                        return
                    self._ble_sessions.pop(port, None)
                if current is not None:
                    # Closed in the lock hold that took the attachment off the port, as
                    # where one is replaced.
                    ended = self.feed.close(current[0])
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
                    log.exception(
                        "TargetIngestor: detached callback cleanup will be retried on close")
        finally:
            # Once the session was popped it is gone from the port on every way out, also
            # when a cleanup raised. So the calls a reader's thread is inside for it are
            # waited for on each of them, with the lock released.
            self._wait_out(ended)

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
            self._invalidate_pool_index(port, TargetType.CLIENT)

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
                # A large synthetic index can contain enough hex digits to pass OUI
                # normalization. Never assign a vendor to an addressless target.
                target.vendor = oui.lookup_vendor(target.mac)
            self._pool.add(target)  # publishes 'target.added' -> AutoRouter
        # A scan found doubtful marks the rows it listed before, as well as the one just added.
        data = getattr(ev, "data", {}) or {}
        if data.get("doubt") and data.get("run") is not None:
            self._pool.mark_doubt(port, data["run"], data["doubt"])
        # A saved file can belong in the capture log even without a target.
        if self._captures is not None:
            cap = self._event_to_capture(ev, port)
            if cap is not None:
                self._captures.add(cap)  # publishes 'capture.added' -> Crack Lab Captures list
        # Only a device registry can apply a firmware's identity and capabilities to a live
        # device.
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
                # Some boards report only a scan index and SSID. Include the port because
                # different boards can reuse the same index. Without either a BSSID or an
                # index the row has no usable identity.
                if idx is None:
                    return None
                mac = f"idx:{port}:{idx}"
            t = Target(
                mac=mac, target_type=TargetType.AP,
                ssid="" if d.get("name_incomplete") else str(d.get("ssid", "")),
                rssi=int(d.get("rssi", 0) or 0), channel=int(d.get("channel", 0) or 0),
                # Missing encryption data must stay unknown across all firmware spellings.
                encryption=str(d.get("encryption") or d.get("enc") or d.get("auth") or ""),
                device_source=port,
            )
            if idx is not None:
                # Scan indices belong to the reporting board. Never infer an index when the
                # parser supplies none.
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
            # Several remotes can share one frequency. Include protocol and payload to
            # distinguish signals while merging repeat sightings. Receivers that report only
            # frequency keep that key. The raw frequency stays in extra.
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
                # Prefer the tag type over a numeric SAK when both are available.
                ssid=str(d.get("nfc_type") or d.get("type") or d.get("sak", "")),
                device_source=port,
                extra={"atqa": d.get("atqa", ""), "sak": d.get("sak", "")},
            )

        if et == "rfid_found":
            # Flipper's 125 kHz RFID tags use serial numbers and must stay separate from NFC.
            serial = str(d.get("uid") or d.get("data") or "").strip()
            if not serial:
                return None
            return Target(
                mac=serial, target_type=TargetType.RFID,
                ssid=str(d.get("rfid_type", "")), device_source=port,
                extra={"data": d.get("data", "")},
            )

        if et == "alpr_found":
            # Flock-You identifies cameras by Wi-Fi OUI and probe-request fingerprint. No
            # protocol offers default ALPR actions, though an explicit wildcard rule can still
            # match.
            mac = str(d.get("mac") or d.get("mac_address") or "").strip().lower()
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
            for extra_key in ("oui", "detection_method"):
                if d.get(extra_key):
                    t.extra[extra_key] = d[extra_key]
            try:
                frequency = int(d.get("frequency") or 0)
            except (TypeError, ValueError, OverflowError):
                frequency = 0
            if frequency:
                t.extra["frequency"] = frequency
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
                # The record may be the only source of the network name when the pool has seen
                # no beacon.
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
            # Keep a standalone file under the empty BSSID key. Without a path there is no
            # evidence of a capture.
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
