"""Receive public mesh traffic and publish sightings to the field hub."""

import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from importlib.util import find_spec
from threading import Event, RLock, Thread, current_thread

from ..field.codec import Page, number
from ..field.files import LiveRing
from ..field.geo import placement_accuracy
from ..field.mesh import LoraOperator, MeshMessage, MeshPacket, MeshPeer, MeshPoint
from . import companion_feed, lorawan, meshcore, meshtastic_air, plans, radios
from .ch341 import RadioTransportError
from .sx1262 import RxFrame, Sx1262


def _prefer(old, new, *, weak=False):
    def rank(point):
        hops = 8 if point.hops is None else point.hops
        return hops, point.rssi if weak else -point.rssi

    if new is None or old is not None and rank(old) <= rank(new):
        return old
    return new


def _combine(old: MeshPeer, new: MeshPeer) -> MeshPeer:
    return replace(
        new, first_seen=min(old.first_seen, new.first_seen),
        last_seen=max(old.last_seen, new.last_seen), heard=old.heard + new.heard,
        public_key=new.public_key or old.public_key, name=new.name or old.name,
        short_name=new.short_name or old.short_name, role=new.role or old.role,
        best=_prefer(old.best, new.best), closest=_prefer(old.closest, new.closest),
        furthest=_prefer(old.furthest, new.furthest, weak=True),
        reported=new.reported or old.reported,
    )


def _sighting(packet: MeshPacket, fix, received_at) -> MeshPeer:
    data = packet.decoded
    point = MeshPoint(packet.rssi, packet.snr, packet.hops,
                      fix.lat if fix else None, fix.lon if fix else None,
                      placement_accuracy(fix, received_at, air=False), packet.time_utc)
    reported = None
    if "position" in data:
        lat, lon = data["position"]
        reported = {"lat": lat, "lon": lon, "time": packet.time_utc}
    placed = point if fix else None
    return MeshPeer(
        packet.network, packet.node_id, data.get("public_key", ""), data.get("name", "")[:40],
        data.get("short_name", "")[:8], data.get("role", "")[:16],
        packet.time_utc, packet.time_utc, 1, point, placed, placed, reported, "air", False,
    )


def _kind(network, data, payload):
    if "text" in data:
        return "Message"
    if network == "meshcore":
        if "kind" in data:
            return data["kind"]
        if payload and payload[0] < 64:
            return meshcore._KINDS.get(payload[0] >> 2, "Packet")
        return "Packet"
    if not data:
        return "Unreadable"
    if data.get("via_mqtt"):
        return "From the internet"
    if "role" in data:
        return "Node info"
    if "position" in data:
        return "Position"
    return "Packet"


def _page(ring, cursor, limit):
    page = ring.since(cursor)
    rows = list(reversed(page.rows))[:max(1, min(limit, 500))]
    return Page(rows, page.next_cursor, page.dropped + len(page.rows) - len(rows))


def _relay_id(network: str, payload: bytes, hops: int | None) -> str | None:
    """Read relay evidence only from a decoded copy of a local message."""
    if network == "meshtastic":
        if hops or payload[15] != payload[4]:
            return payload[15:16].hex()
    elif network == "meshcore" and hops:
        offset = 5 if payload[0] & 3 == 0 else 1
        width = 1 + (payload[offset] >> 6)
        end = offset + 1 + width * hops
        return payload[end - width:end].hex()
    return None


class _Feed:
    def __init__(self, own_id=None, *, sent=None):
        self.own_id = own_id
        self.sent = sent
        self.peers = {}
        self.changes = 0
        self.dropped = 0
        self.tracker = lorawan.OperatorTracker()
        self.operators = {}
        self.packets = LiveRing(200)
        self.messages = LiveRing(100)
        self.ids = LiveRing(200)
        self.received = self.incoming = 0

    def remember(self, peer: MeshPeer) -> MeshPeer | None:
        if peer.via_mqtt or peer.node_id == self.own_id:
            return None
        key = peer.network, peer.node_id
        if key in self.peers:
            peer = _combine(self.peers[key][1], peer)
        elif len(self.peers) >= 20_000:
            self.dropped += 1
            return None
        self.changes += 1
        self.peers[key] = self.changes, peer
        return peer

    def _message(self, packet, data, known):
        wire_id = packet.network + "-" + data["id"]
        if wire_id in self.ids.items():
            return
        self.ids.add(wire_id)
        sender = (data.get("name") or data.get("short_name") or known or data.get("sender")
                  or (f"!{packet.node_id}" if packet.node_id else "Unknown"))
        message = MeshMessage(wire_id, packet.network, 0, sender, packet.node_id, data["text"],
                              packet.time_utc, False, "heard", 0, "")
        self.messages.add(dict(message.to_json(), to=data.get("to"), rssi=packet.rssi,
                               snr=packet.snr, hops=packet.hops))
        self.incoming += 1

    def _operator(self, payload, rssi, now):
        hit = self.tracker.observe(payload, rssi, time.monotonic())
        if not hit:
            return {}
        key = hit["net_id"]
        old = self.operators.get(key)
        self.operators[key] = LoraOperator(
            key, hit["operator"], hit["exact"], old.first_seen if old else now, now,
            old.count + 1 if old else 1, max(old.rssi_best, rssi) if old else rssi, True,
        )
        return hit

    def receive(self, frame: RxFrame, turn, received_at, fix, attached, offset=0):
        payload = frame.payload
        now = received_at + offset
        try:
            rssi, snr = number(frame.rssi_dbm), number(frame.snr_db)
        except ValueError:
            return None, None
        network = turn["network"]
        if network == "lorawan":
            data = self._operator(payload, rssi, now)
            if not data:
                return None, None
            kind = "Uplink" if payload[0] >> 5 in (2, 4) else "Downlink"
        else:
            if network == "meshtastic":
                data = meshtastic_air.decode(payload, include_text=attached) or {}
            elif not attached and payload and payload[0] >> 2 == 5:
                data = {}
            else:
                data = meshcore.decode(payload) or {}
            kind = _kind(network, data, payload)

        node = data.get("node")
        size = 8 if network == "meshtastic" else 16
        if not isinstance(node, str) or len(node) != size or not re.fullmatch("[0-9a-f]+", node):
            node = None
        old = self.peers.get((network, node))
        known = (old[1].name or old[1].short_name) if old else ""
        # Packets may be journalled. Only the in-memory chat holds message bodies.
        decoded = {k: data[k] for k in ("name", "short_name", "role", "public_key", "position",
                                        "via_mqtt", "id", "net_id", "operator", "exact") if k in data}
        echo = ("id" in data and self.sent is not None
                and (network, data["id"]) in self.sent.items())
        if echo:
            decoded["relay"] = _relay_id(network, payload, data.get("hops"))
        self.received += 1
        packet = MeshPacket(
            self.received, now, network, turn["freq_hz"], turn["sf"], turn["bw_hz"],
            rssi, snr, len(payload), node, kind, decoded, data.get("hops"),
        )
        name = data.get("name") or data.get("short_name") or known or data.get("sender", "")
        self.packets.add(dict(packet.to_json(), name=name))
        if echo:
            return packet, None
        if attached and data.get("text"):
            self._message(packet, data, known)
        if not node or data.get("via_mqtt"):
            return packet, None
        return packet, self.remember(_sighting(packet, fix, received_at))


def _no_usb() -> str:
    """Which library no USB radio can be opened without, or nothing when none is missing.

    Setup is named only in the copy it installed: no other copy can get the package from it.
    """
    packaged = find_spec("usb") is not None
    fault = radios.library_fault()
    if packaged and not fault:
        return ""
    from ..self_update import installed_kind

    from_setup = sys.platform == "win32" and installed_kind() == "onedir"
    if packaged and fault == "broken":
        return ("USB radio support could not be loaded. Run Setup again and tick USB radio support."
                if from_setup else
                "PyUSB is installed here but could not be loaded. Install it again.")
    if packaged:
        return ("USB radios need the libusb 1.0 library, and it was not found on this computer. "
                "Add it, then restart Cyber Controller."
                + (" Setup does not install it." if from_setup else ""))
    if from_setup:
        return ("USB radio support is not installed here. "
                "Run Setup again and tick USB radio support.")
    return "USB radios need the optional PyUSB package."


_OPEN_FAULTS = {
    "driver": ("This computer has no driver that lets the app open the radio. "
               "On Windows, bind the WinUSB driver to it, then refresh."),
    "unsupported": "This USB adapter did not answer as a LoRa radio.",
}


_RETRY_DELAYS = (1, 2, 4)
_RX_COUNTS = ("received", "header_errors", "crc_errors", "rx_timeouts", "empty_buffers")


@dataclass(frozen=True)
class _Selection:
    port: str
    serial: str
    kind: str
    product: str

    @classmethod
    def identify(cls, info, devices):
        serial = info.get("serial") or ""
        if not serial.strip(" 0") or sum(item.get("serial") == serial for item in devices) != 1:
            return None
        return cls(info["port"], serial, info.get("kind", ""), info.get("product", ""))


class _Reservation:
    """Keep one receiver claim across the short-lived USB handles of a listener."""

    def __init__(self, owner):
        self.owner = owner
        self.held = None
        self.recovering = False

    def claim(self, receiver_id, job_id):
        if self.held is None:
            self.held = self.owner.claim(receiver_id, job_id)
        elif self.held.receiver_id != receiver_id or self.held.cancel.is_set():
            raise radios.RadioOpenError("busy")
        return self.held

    def release(self, claim):
        if not self.recovering and claim is self.held:
            self.held = None
            self.owner.release(claim)

    def close(self):
        self.recovering = False
        if self.held is not None:
            self.release(self.held)


def _find(radio_id):
    devices = radios.list_radios()
    for info in devices:
        canonical = f'lora:{info["bus"]}-{info["address"]}'
        if radio_id in ("auto", canonical, info["port"], "lora-usb:" + info["port"]):
            return info, canonical, _Selection.identify(info, devices)
    raise radios.RadioOpenError("absent")


def _open(radio_id, owner, selected=None, *, reviewed=None):
    info, canonical, identity = _find(radio_id)
    changed = "Radio changed. Select a radio to listen."
    if (selected is not None and identity != selected) or (reviewed is not None and info != reviewed):
        raise radios.RadioOpenError(changed)
    try:
        radio = radios.open_radio(info, owner)
    except radios.RadioOpenError as exc:
        if exc.reason in ("missing", "backend"):
            raise radios.RadioOpenError(_no_usb() or exc.reason) from exc
        if exc.reason in _OPEN_FAULTS:
            raise radios.RadioOpenError(_OPEN_FAULTS[exc.reason]) from exc
        raise
    try:
        if identity is not None or reviewed is not None:
            found, address, current = _find(info["port"])
            if address != canonical or current != identity or (reviewed is not None and found != reviewed):
                raise radios.RadioOpenError(changed)
        return radio, canonical, identity
    except (OSError, RuntimeError):
        _close_radio(radio)
        raise


def _totals(previous, radio):
    if radio is None:
        return {name: previous.get(name) for name in _RX_COUNTS}
    try:
        counts = radio.counters()
    except (AttributeError, OSError, RuntimeError):
        counts = None
    totals = {}
    for name in _RX_COUNTS:
        value = counts.get(name) if isinstance(counts, dict) else None
        before = previous.get(name, 0)
        totals[name] = (before + value if before is not None and type(value) is int
                        and value >= 0 else None)
    return totals


def _close_radio(radio):
    try:
        radio.close()
    except (OSError, RadioTransportError):
        # A disconnected bridge may fail its final standby command.
        pass


def _configure(radio, turn):
    radio.configure(turn["freq_hz"], turn["sf"], turn["bw_hz"], turn["cr"],
                    turn["sync_word"], turn["preamble"])


def _turns(request):
    networks = request.get("networks", [])
    if isinstance(networks, str):
        networks = [networks]
    country = request.get("country", "")
    if not isinstance(country, str) or not isinstance(networks, (tuple, list)):
        return []
    if not all(isinstance(item, str) for item in networks):
        return []
    names = [item for item in networks if item.strip().lower() != "lorawan"]
    if request.get("lorawan") is True:
        names.append("lorawan")
    return plans.plan_for(country, names)


class LoraService:
    def __init__(self, owner, position, ctx):
        self._owner, self._position, self._ctx = owner, position, ctx
        self._lock = RLock()
        self._lifecycle = RLock()
        self.radio_lock = RLock()
        self.submission_lock = RLock()
        self._reservation = _Reservation(owner)
        self._selected = None
        self._completed = {}
        self._signal = None
        self._losses = self._attempts = self._resumes = 0
        self._transmit_hook = None
        # Late relays can arrive after the panel has closed and reopened.
        self._sent = LiveRing(100)
        self._feed = _Feed(sent=self._sent)
        self._thread = self._radio = self._turn = self._session_id = None
        self._radio_id = self._reason = ""
        self._turns = []
        self._closed = self._located = False
        self._attached_until = 0
        self._stop = Event()
        self.stops = 0
        self._unsubscribe = companion_feed.subscribe(ctx.event_bus, self._companion)

    def _companion(self, peer):
        with self._lock:
            if self._closed or self._waiting():
                return
            updated = self._feed.remember(peer)
        if updated:
            self._ctx.hub.publish("mesh_node", updated)

    def _waiting(self):
        return self._session_id is not None and not self._located

    def start(self, session_id, request, *, reviewed=None, stops=None, stopped=None):
        with self._lifecycle:
            if stopped and (stopped() or self.stops != stops):
                return {"ok": False, "reason": "Stopped before listening started."}
            if self._closed:
                return {"ok": False, "reason": "closed"}
            if self._thread and self._thread.is_alive():
                if reviewed is not None:
                    return {"ok": False, "reason": "busy"}
                return self.status()
            turns = _turns(request)
            if not turns:
                return {"ok": False, "reason": "no plan"}
            if self._owner is None:
                return {"ok": False, "reason": "receiver owner unavailable"}
            radio_id = request.get("radio_id", "auto")
            if self._losses > self._resumes and radio_id == "auto" and session_id is None:
                return {"ok": False, "reason": "Select a radio after losing reception."}
            settings = self._ctx.load_settings().get("lora", {})
            own = settings.get("mt_node_id")
            own_id = f"{own:08x}" if type(own) is int and own else None
            radio = selected = None
            try:
                radio, radio_id, selected = _open(radio_id, self._reservation, reviewed=reviewed)
                _configure(radio, turns[0])
                if stopped and (stopped() or self.stops != stops):
                    _close_radio(radio)
                    self._reservation.close()
                    return {"ok": False, "reason": "Stopped during radio setup."}
            except radios.RadioOpenError as exc:
                self._reservation.close()
                if session_id is None or radio_id != "auto" or exc.reason != "absent":
                    # Without its library no radio is listed, plugged in or not.
                    unlisted = _no_usb() if exc.reason == "absent" else ""
                    return {"ok": False, "reason": unlisted or exc.reason}
            except (OSError, RuntimeError, ValueError):
                if radio:
                    _close_radio(radio)
                self._reservation.close()
                return {"ok": False, "reason": "radio setup failed"}

            with self._lock:
                self._feed = _Feed(own_id, sent=self._sent)
                self._session_id, self._radio_id = session_id, radio_id
                self._turns, self._turn = turns, turns[0]
                self._located = False
                self._attached_until = 0
                self._radio = radio
                self._selected = selected
                self._completed = {}
                self._signal = None
                self._losses = self._attempts = self._resumes = 0
                self._reason = "" if radio else "waiting for radio"
                self._stop.clear()
                self._thread = Thread(target=self._listen, name="LoRa listener", daemon=True)
                try:
                    self._thread.start()
                except RuntimeError:
                    self._thread = None
                    self._finish("listener unavailable")
                return self.status()

    def set_transmit_hook(self, hook: Callable[[Sx1262, dict, float], None] | None) -> None:
        """Offer the sender an idle radio, the active profile and seconds left in this turn."""
        with self._lock:
            self._transmit_hook = hook

    def remember_sent(self, network: str, wire_id: str) -> None:
        """Keep an outgoing text's wire ID out of incoming chat, including late echoes."""
        self._sent.add((network, wire_id))

    def _listen(self):
        reason = ""
        try:
            while self._radio is None:
                if self._stop.wait(4):
                    return
                try:
                    radio, radio_id, selected = _open("auto", self._reservation)
                except radios.RadioOpenError as exc:
                    if exc.reason == "absent":
                        continue
                    raise
                with self._lock:
                    self._radio, self._radio_id = radio, radio_id
                    self._selected = selected
                    self._reason = ""
                _configure(radio, self._turn)

            plan = plans.ListeningPlan()
            started = time.monotonic()
            plan.replan(self._turns, started)
            offset = 0
            while not self._stop.is_set():
                with self.radio_lock:
                    now = time.monotonic()
                    turn = plan.current(now)
                    try:
                        if turn is not self._turn:
                            started = now
                            _configure(self._radio, turn)
                            with self._lock:
                                self._turn = turn
                        frame = self._radio.receive(0.2)
                    except (OSError, RadioTransportError):
                        if self._stop.is_set() or not self._recover(turn):
                            break
                        started = time.monotonic()
                        continue
                    if frame is None:
                        self._idle(turn, started)
                    else:
                        try:
                            signal = number(frame.rssi_dbm), number(frame.snr_db)
                        except ValueError:
                            continue
                        with self._lock:
                            self._signal = signal
                if self._stop.is_set():
                    break
                if frame is None and not self._waiting():
                    continue
                received_at = time.time()
                fix = self._position.current() if self._position else None
                if fix and not self._located:
                    status = self._position.status()
                    if status.get("utc") is not None:
                        offset = status["utc"] - fix.time_utc
                    with self._lock:
                        self._located = True
                if frame is None or self._waiting():
                    continue
                with self._lock:
                    attached = self._session_id is None or time.monotonic() < self._attached_until
                    packet, peer = self._feed.receive(frame, turn, received_at, fix, attached, offset)
                if packet:
                    self._ctx.hub.publish("mesh_packet", packet)
                if peer:
                    self._ctx.hub.publish("mesh_node", peer)
        except radios.RadioOpenError as exc:
            reason = exc.reason
        except (OSError, RuntimeError, ValueError):
            reason = "reception failed"
        finally:
            self._finish(reason)

    def _cancel_pending(self):
        sender = self._ctx.service("lora_sender")
        if sender:
            sender.cancel_all()

    def _recover(self, turn):
        with self.submission_lock:
            with self._lock:
                radio, self._radio = self._radio, None
                self._completed = _totals(self._completed, radio)
                self._losses += 1
                self._reason = "Reception paused. Waiting for the selected radio."
            self._reservation.recovering = True
            try:
                self._cancel_pending()
            finally:
                _close_radio(radio)

        if self._selected is None:
            raise radios.RadioOpenError("Radio identity is uncertain. Select a radio to listen.")
        while self._attempts < len(_RETRY_DELAYS):
            if self._stop.wait(_RETRY_DELAYS[self._attempts]):
                return False
            with self._lock:
                self._attempts += 1
            radio = None
            try:
                radio, radio_id, _ = _open(self._selected.port, self._reservation, self._selected)
                if self._stop.is_set():
                    return False
                _configure(radio, turn)
                with self._lock:
                    if self._stop.is_set():
                        return False
                    self._radio, self._radio_id = radio, radio_id
                    self._turn = turn
                    self._resumes += 1
                    self._reason = ""
                    self._reservation.recovering = False
                    return True
            except radios.RadioOpenError as exc:
                if exc.reason not in ("absent", "busy"):
                    raise
                reason = "Radio busy" if exc.reason == "busy" else "Selected radio absent"
            except (OSError, RadioTransportError):
                reason = "Radio did not respond"
            finally:
                if radio is not None and radio is not self._radio:
                    _close_radio(radio)
            with self._lock:
                self._reason = f"Reception paused. {reason}."
        raise radios.RadioOpenError("Retry limit reached. Select a radio to listen.")

    def _idle(self, turn: dict, started: float) -> None:
        with self._lock:
            hook = self._transmit_hook
            radio = self.radio()
        if hook is None or radio is None or turn.get("receive_only"):
            return
        dwell = turn["dwell_s"]
        remaining = started + dwell - time.monotonic() if dwell else float("inf")
        if remaining > 0:
            hook(radio, dict(turn), remaining)

    def _finish(self, reason):
        with self._lock:
            radio, self._radio = self._radio, None
            self._completed = _totals(self._completed, radio)
            self._turn = self._session_id = None
            self._reason = reason
        try:
            if radio:
                with self.radio_lock:
                    _close_radio(radio)
                if reason:
                    with self.submission_lock:
                        self._cancel_pending()
        finally:
            self._reservation.close()

    def stop(self, *, standalone=False):
        # A stop invalidates offers even when it reaches the listener ahead of the start.
        self.stops += 1
        with self._lifecycle:
            if standalone and self._session_id is not None:
                return {"ok": False, "reason": "Drive controls this radio."}
            if standalone and not self._thread:
                return {"ok": True}
            if self._thread:
                self._stop.set()
                with self.submission_lock:
                    self._cancel_pending()
                if self._thread is not current_thread():
                    self._thread.join()
                    self._thread = None
            with self._lock:
                self._feed = _Feed(sent=self._sent)
                return {"ok": True, "reason": self._reason}

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self._turn is not None and not self._stop.is_set()

    def cancel_all(self):
        self.stop()

    def close(self):
        with self._lifecycle:
            if not self._closed:
                self._closed = True
                self.set_transmit_hook(None)
                self._unsubscribe()
                self.stop()

    def radio(self) -> Sx1262 | None:
        with self._lock:
            if self._session_id is not None or self._stop.is_set():
                return None
            return self._radio

    def status(self):
        with self._lock:
            feed = self._feed
            running = self._turn is not None and not self._stop.is_set()
            labels = {"meshtastic": "Meshtastic", "meshcore": "MeshCore"}
            listened = [f'{labels[t["network"]]} {t["label"]} {t["freq_hz"] / 1e6:g} MHz'
                        for t in self._turns if t["network"] in labels]
            reason = self._reason
            # No radio can come while a USB library is absent, so that is said in place of the wait.
            if self._radio is None and reason in ("", "waiting for radio"):
                reason = _no_usb() or reason
            phase = "listening" if self._radio is not None else "waiting"
            if not running:
                phase = "selection" if self._losses > self._resumes else "stopped"
            elif self._losses > self._resumes:
                phase = "paused"
            rssi, snr = self._signal or (None, None)
            health = dict(phase=phase, losses=self._losses, resumes=self._resumes,
                          attempts=self._attempts, limit=len(_RETRY_DELAYS),
                          rssi_dbm=rssi, snr_db=snr,
                          counters=_totals(self._completed, self._radio))
            return dict(
                ok=running or not self._reason, reason=reason, running=running,
                health=health,
                session_id=self._session_id, radio_id=self._radio_id, waiting_for_fix=self._waiting(),
                turns=[dict(t) for t in self._turns],
                current=dict(self._turn) if phase == "listening" else None,
                listened=listened, nodes=len(feed.peers), dropped=feed.dropped,
                packets=feed.received, incoming=feed.incoming, operators=len(feed.operators),
            )

    def _attach(self):
        # The panel polls once a second only while visible. An unattended drive skips chat.
        self._attached_until = time.monotonic() + 3

    def nodes(self, cursor=0, limit=500, *, attach=True) -> Page:
        with self._lock:
            if attach:
                self._attach()
            feed = self._feed
            peers = [peer for seq, peer in feed.peers.values() if seq > cursor]
            end, dropped = feed.changes, feed.dropped
        peers.sort(key=lambda peer: peer.last_seen, reverse=True)
        rows = [peer.to_json() for peer in peers[:max(1, min(limit, 500))]]
        return Page(rows, end, dropped)

    def packets(self, cursor=0, limit=200) -> Page:
        with self._lock:
            self._attach()
            return _page(self._feed.packets, cursor, limit)

    def chat(self, cursor=0, limit=100) -> Page:
        with self._lock:
            self._attach()
            return _page(self._feed.messages, cursor, limit)

    def operators(self) -> list[LoraOperator]:
        with self._lock:
            return sorted(self._feed.operators.values(), key=lambda op: op.last_seen, reverse=True)


def build(ctx):
    return LoraService(ctx.service("receiver_owner"), ctx.service("position"), ctx)
