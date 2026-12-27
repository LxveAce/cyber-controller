"""Person-initiated public text over the current standalone LoRa turn."""

import shutil
import sys
import time
from dataclasses import replace
from hashlib import sha256
from threading import Event, RLock

from src.config.settings_schema import rejected_in

from .. import safety, tool_process
from ..field.files import BoundedTable, LiveRing
from ..field.mesh import MeshMessage
from . import frames_out, identity, plans

_BUDGET = {"US": 360, "CA": 360, "MX": 360, "AU": 360,
           "NZ": 360, "BR": 360, "GB": 180, "DE": 180, "FR": 180,
           "AT": 180, "BE": 180, "BG": 180, "HR": 180, "CY": 180,
           "CZ": 180, "DK": 180, "EE": 180, "FI": 180, "GR": 180,
           "HU": 180, "IS": 180, "IE": 180, "IT": 180, "LV": 180,
           "LI": 180, "LT": 180, "LU": 180, "MT": 180, "NL": 180,
           "NO": 180, "PL": 180, "PT": 180, "RO": 180, "SK": 180,
           "SI": 180, "ES": 180, "SE": 180, "CH": 180}


def _turn(status, network):
    current = status.get("current") or {}
    if network == "meshtastic" and current.get("network") == "meshtastic":
        return current
    for turn in status.get("turns", ()):
        if turn.get("network") == network or (
            network.lower() in ("longfast", "longturbo")
            and turn.get("label", "").lower() == network.lower()
        ):
            return turn
    return None


def _regional_turn(country, turn):
    for candidate in plans.plan_for(country, [turn["label"]]):
        if all(candidate.get(key) == turn.get(key) for key in
               ("network", "label", "freq_hz", "sf", "bw_hz", "cr", "sync_word", "preamble")):
            return True
    return False


class Sender:
    def __init__(self, service, ctx):
        self._service, self._ctx = service, ctx
        self._lock = RLock()
        self._cancel = Event()
        self._busy = False
        self._pending = None
        self._closed = False
        self._radio_key = None
        self._confirmed = False
        self._announced = {}
        self._ledger = []
        self._last_group = 0.0
        self._serial = 0
        self._messages = BoundedTable(100, lambda row: (row["time_utc"], row["id"]))
        self._wire = BoundedTable(100, lambda row: (row["time_utc"], row["id"]))
        self._relays = BoundedTable(100, lambda row: (row["time_utc"], row["id"]))
        self._packet_ids = LiveRing(64)
        self._unsubscribe = ctx.hub.subscribe("mesh_packet", self._heard)
        if service is not None:
            service.set_transmit_hook(self._idle)

    def _heard(self, packet):
        wire = packet.decoded.get("id")
        relay = packet.decoded.get("relay")
        if not wire or not relay:
            return
        with self._lock:
            row = self._wire.get((packet.network, wire))
            if not row:
                return
            message = self._messages.get(row["id"])
            if message and message["state"] in ("sent", "heard"):
                seen = self._relays.get(row["id"])
                peers = seen["peers"] if seen else frozenset()
                if relay in peers:
                    return
                peers = peers | {relay}
                self._relays.put(row["id"], {"id": row["id"],
                                                   "time_utc": row["time_utc"], "peers": peers})
                updated = replace(MeshMessage.from_json(message), state="heard", repeats=len(peers),
                                  detail="A relay copy was heard; delivery is unconfirmed")
                self._messages.put(updated.id, updated.to_json())

    def _reset_session(self, radio):
        if radio is not self._radio_key:
            self._radio_key = radio
            self._confirmed = False
            self._announced = {}

    def permission(self, network):
        settings = self._ctx.load_settings()
        opts = settings.get("lora", {})
        country = str(opts.get("country", "")).upper()
        status = self._service.status() if self._service else {}
        radio = self._service.radio() if self._service else None
        with self._lock:
            self._reset_session(radio)
            now = time.monotonic()
            self._ledger = [(at, seconds) for at, seconds in self._ledger if now - at < 3600]
            used = sum(seconds for _, seconds in self._ledger)
        reason = ""
        turn = _turn(status, network) if isinstance(network, str) else None
        if opts.get("sending") is not True:
            reason = "disabled"
        elif not country or country not in _BUDGET:
            reason = "unavailable region"
        elif not status.get("running") or radio is None or status.get("session_id") is not None:
            reason = "radio"
        elif turn is None or turn.get("network") not in ("meshtastic", "meshcore"):
            reason = "no turn"
        elif turn.get("receive_only") or not 868_000_000 <= turn["freq_hz"] - turn["bw_hz"] / 2 or (
            turn["freq_hz"] + turn["bw_hz"] / 2 > 923_200_000
        ):
            reason = "band"
        elif not _regional_turn(country, turn):
            reason = "band"
        return {"ok": not reason, "reason": reason, "danger": safety.LAB_ONLY,
                "frequency_hz": turn["freq_hz"] if turn else None,
                "allowed_s": _BUDGET.get(country, 0), "used_s": used,
                "confirm_required": not self._confirmed or safety.confirmation_required(safety.LAB_ONLY, settings)}

    def _identity(self, opts):
        data = identity.load()
        mt, mc = data["meshtastic"], data["meshcore"]
        changed = False
        for key, setting, limit in (("long_name", "alias_mt", 39),
                                    ("short_name", "short_mt", 4)):
            raw = opts.get(setting)
            if raw:
                value = identity.clean(raw, limit)
                if value != mt[key]:
                    mt[key] = value
                    changed = True
        if opts.get("alias_mc"):
            value = identity.clean(opts["alias_mc"], 31, colon=False)
            if value != mc["name"]:
                mc["name"] = value
                changed = True
        if changed:
            identity.save(data)
        return data, changed

    def _clock(self):
        now = time.time()
        position = self._ctx.service("position")
        fix = position.current() if position else None
        if fix and abs(fix.time_utc - now) <= 2:
            return int(fix.time_utc)
        if now < 1704067200:
            return None
        if sys.platform.startswith("linux") and shutil.which("timedatectl"):
            result = tool_process.capture(
                tool_process.Command(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                                     tool_process.Touch.COMPUTER),
                whole=1)
            if result.code is not tool_process.Cut.NOT_STARTED and result.stdout.strip() == "yes":
                return int(now)
        return None

    def _packet_id(self):
        import secrets

        recent = self._packet_ids.items()
        for _ in range(128):
            packet_id = secrets.randbits(32)
            if packet_id and packet_id not in recent:
                self._packet_ids.add(packet_id)
                return packet_id
        raise RuntimeError("packet identifiers unavailable")

    def submit(self, network, text, *, user, confirmed=False, stopped=None):
        permission = self.permission(network)
        if not permission["ok"]:
            return {"ok": False, "error": permission["reason"], **permission}
        if not user:
            return {"ok": False, "error": "permission"}
        try:
            body = identity.clean_message(text)
            if not body or len(body) > 240:
                raise ValueError("message length")
            view = self._ctx.load_settings()
            if rejected_in(view, "lora.alias_mc", "lora.alias_mt"):
                return {"ok": False, "error": "identity or text"}
            profile, renamed = self._identity(view.get("lora", {}))
        except (ValueError, OSError, UnicodeError):
            return {"ok": False, "error": "identity or text"}
        with self._lock:
            if self._closed or self._busy:
                return {"ok": False, "error": "queue full"}
            if permission["confirm_required"] and confirmed is not True:
                return {"ok": False, "status": 409, "error": "confirm_required",
                        "level": safety.LAB_ONLY,
                        "notes": [f'transmits on {permission["frequency_hz"] / 1_000_000:g} MHz']}
            self._busy = True
            self._cancel.clear()
            # A stop after this check stays visible to the worker.
            if stopped is not None and stopped():
                self._busy = False
                return {"ok": False, "status": 409, "error": safety.STOPPED_FIRST.format("message")}
            self._confirmed = True
        result = self._send(network, body, profile, renamed)
        if not result.get("id"):
            with self._lock:
                self._busy = False
        if profile.get("_regenerated"):
            result["identity_notice"] = "A new public identity replaced invalid saved data"
        return result

    def _send(self, network, body, profile, renamed):
        status = self._service.status()
        turn = _turn(status, network)
        if turn is None:
            return {"ok": False, "error": "no turn"}
        is_mt = turn["network"] == "meshtastic"
        if is_mt and renamed:
            with self._lock:
                self._announced = {}
        node = int(profile["meshtastic"]["node"], 16)
        epoch = self._clock() if not is_mt else None
        if not is_mt and epoch is None:
            return {"ok": False, "error": "clock not confirmed"}
        try:
            if is_mt:
                frames = []
                owed = renamed or time.monotonic() - self._announced.get(turn["label"], -11000) >= 10800
                if owed:
                    frames.append(frames_out.build_mt_nodeinfo(
                        node, profile["meshtastic"]["long_name"],
                        profile["meshtastic"]["short_name"], turn["label"], self._packet_id()))
                packet_id = self._packet_id()
                frames.append(frames_out.build_mt_text(node, body, turn["label"], packet_id))
                wire_id = f"{node:08x}{packet_id:08x}"
                sender = profile["meshtastic"]["long_name"]
            else:
                frame = frames_out.build_mc_public(profile["meshcore"]["name"], body, epoch)
                frames = [frame]
                wire_id = sha256(frame[2:]).hexdigest()[:16]
                sender = profile["meshcore"]["name"]
        except (ImportError, ValueError, RuntimeError):
            return {"ok": False, "error": "frame"}
        durations = [plans.airtime_s(len(frame), turn["sf"], turn["bw_hz"],
                                     turn["cr"], turn["preamble"]) for frame in frames]
        total = sum(durations)
        with self._lock:
            used = sum(value for _, value in self._ledger)
            allowed = self.permission(network)["allowed_s"]
            if used + total > allowed:
                return {"ok": False, "error": "budget", "used_s": used, "allowed_s": allowed}
            self._serial += 1
            token = f"mine-{self._serial}"
            message = MeshMessage(token, turn["network"], 0, sender,
                                  f"{node:08x}" if is_mt else None, body,
                                  time.time(), True, "queued", 0, "")
            self._messages.put(token, message.to_json())
            self._wire.put((turn["network"], wire_id), {"id": token, "time_utc": message.time_utc})
            reservation = (time.monotonic(), total)
            self._ledger.append(reservation)
            self._pending = (turn, frames, durations, message, reservation, wire_id)
        self._ctx.audit("lora_send", network=turn["network"],
                        frequency_hz=turn["freq_hz"], bytes=len(body.encode("utf-8")))
        self._service.remember_sent(turn["network"], wire_id)
        return {"ok": True, "id": token, "state": "queued", "message": message.to_json()}

    def _idle(self, radio, turn, remaining):
        with self._lock:
            pending = self._pending
            if pending is None:
                return
            selected, frames, durations, message, reservation, _ = pending
            expiry = 60 if len(self._service.status()["turns"]) == 1 else 90
            if time.monotonic() - reservation[0] > expiry:
                self._settle(pending, 0, "expired")
                return
            if (selected["network"], selected["label"], selected["freq_hz"]) != (
                turn["network"], turn["label"], turn["freq_hz"]
            ):
                return
            if time.monotonic() - self._last_group < 3:
                return
            if remaining < 1.5 * sum(durations) + 0.2 * len(frames):
                return
        permission = self.permission(selected["label"] if selected["network"] == "meshtastic" else "meshcore")
        if not permission["ok"] or self._service.radio() is not radio or self._cancel.is_set():
            self._settle(pending, 0, "stopped" if self._cancel.is_set() else "permission")
            return
        with self._lock:
            if self._pending is not pending:
                return
            self._messages.put(message.id, replace(message, state="sending").to_json())
        sent = 0
        reason = ""
        attempted = 0
        try:
            view = self._ctx.load_settings()
            power = view.get("lora", {}).get("tx_dbm", 17)
            if rejected_in(view, "lora.tx_dbm") or type(power) is not int or power not in (10, 17, 22):
                power = 10
            power = min(power, getattr(radio, "_max_dbm", 10))
            for frame, duration in zip(frames, durations):
                if self._cancel.is_set():
                    reason = "stopped"
                    break
                started = time.monotonic()
                result = radio.transmit(frame, power, max(0.1, 1.5 * duration + 0.1),
                                        cancel=self._cancel)
                if not result.get("sent"):
                    reason = result.get("reason", "unknown")
                    if reason == "timeout":
                        attempted = 1.5 * duration
                    elif result.get("left"):
                        attempted = min(1.5 * duration, time.monotonic() - started)
                    break
                sent += 1
        except (OSError, RuntimeError, ValueError):
            reason = "unknown"
            attempted = durations[sent] if sent < len(durations) else 0
        self._settle(pending, sent, reason, attempted)

    def _settle(self, pending, sent, reason, attempted=0):
        turn, frames, durations, message, reservation, _ = pending
        with self._lock:
            charged = sum(durations[:sent]) + attempted
            self._ledger = [entry for entry in self._ledger if entry is not reservation]
            if charged:
                self._ledger.append((time.monotonic(), charged))
                self._last_group = time.monotonic()
            if turn["network"] == "meshtastic" and sent > 0 and len(frames) > 1:
                self._announced[turn["label"]] = time.monotonic()
            state = "sent" if not reason else "unknown" if reason == "unknown" else "failed"
            current = self._messages.get(message.id)
            final = replace(MeshMessage.from_json(current), state=state, detail=reason)
            self._messages.put(message.id, final.to_json())
            if self._pending is pending:
                self._pending = None
                self._busy = False

    def messages(self):
        with self._lock:
            rows = self._messages.rows()
        return [MeshMessage.from_json(row) for row in rows]

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self._busy

    def cancel_all(self):
        self._cancel.set()
        with self._lock:
            pending = self._pending
        if pending is not None and self._messages.get(pending[3].id)["state"] == "queued":
            self._settle(pending, 0, "stopped")

    def close(self):
        with self._lock:
            self._closed = True
        self.cancel_all()
        if self._service is not None:
            self._service.set_transmit_hook(None)
        self._unsubscribe()


def build(ctx):
    return Sender(ctx.service("lora"), ctx)
