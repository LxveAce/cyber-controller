"""Receive-only partner sessions over the hub's decoded relay records."""

import re
import time
from dataclasses import dataclass

from . import wire
from .feed import filter_reason

# The firmware field is reported by the relay. It cannot establish membership.
FORMATS = {
    "biscuit": ("Biscuit", "Biscuit"),
    "jcmk": ("JCMK", "Dual Band Wardriver"),
    "jcmk6g": ("JCMK", "Dual Band Wardriver 6 GHz"),
    "piglet": ("JCMK", "Piglet"),
}
CONTACT_SECONDS = 30


def validate(mode, label):
    if mode not in ("Biscuit", "JCMK"):
        raise ValueError("Select Biscuit or JCMK.")
    if (not isinstance(label, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,31}", label)
            or label != label.strip()):
        raise ValueError("Use 1 to 32 letters, digits, spaces, underscores or hyphens. Start with a letter or digit.")


@dataclass
class Receiver:
    firmware: str
    via: str
    accepted: int = 0
    quarantined: int = 0
    last_contact: float | None = None
    last_kind: str = ""
    last_seq: int | None = None
    lost: bool = False

    def observe(self, record, at):
        if (filter_reason(record, True, at) or not -127 <= record.rssi <= 0
                or isinstance(record, wire.WifiSeen) and not 1 <= record.channel <= 233
                or self.last_contact is not None and at < self.last_contact):
            self.quarantined += 1
            return
        self.accepted += 1
        self.last_contact = at
        self.last_kind = "Wi-Fi" if isinstance(record, wire.WifiSeen) else "Bluetooth"
        self.last_seq = record.seq
        self.lost = False

    def summary(self, origin, active, linked, now):
        mode, name = FORMATS[self.firmware]
        if not active:
            state = "Stopped"
        elif self.lost or not linked:
            state = "Contact lost"
        elif self.last_contact is None:
            state = "Waiting"
        elif now - self.last_contact >= CONTACT_SECONDS:
            state = "Contact lost"
        else:
            state = "In contact"
        return dict(origin=origin, via=self.via, mode=mode, source=name, state=state,
                    accepted=self.accepted, quarantined=self.quarantined,
                    last_contact=self.last_contact, kind=self.last_kind, seq=self.last_seq)


class Partners:
    """The owning hub serializes commands and link events under its lock."""

    def __init__(self):
        self.revision = 0
        self.mode = None
        self.label = ""
        self.active = False
        self.foreign: dict[str, str] = {}
        self.receivers: dict[tuple[str, str, str], Receiver] = {}

    def start(self, mode, label):
        validate(mode, label)
        if self.active:
            raise ValueError("Stop the partner session before changing the local identity.")
        self.revision += 1
        self.mode, self.label = mode, label
        self.active = True
        self.receivers = {}

    def stop(self):
        self.revision += 1
        self.active = False

    def disconnect(self):
        for receiver in self.receivers.values():
            receiver.lost = True
        self.foreign = {}

    def lost(self, origin):
        for (node, _, _), receiver in self.receivers.items():
            if node == origin:
                receiver.lost = True

    def relay(self, origin, record, via, linked, at):
        if isinstance(record, wire.Hello):
            if self.foreign.get(origin) != record.firmware:
                self.lost(origin)
            if record.firmware not in FORMATS:
                self.foreign.pop(origin, None)
                return False
            self.foreign[origin] = record.firmware
        firmware = self.foreign.get(origin)
        if not firmware:
            return False
        if not self.active or FORMATS[firmware][0] != self.mode:
            return True
        if not linked:
            self.lost(origin)
            return True
        key = origin, via, firmware
        if key not in self.receivers:
            self.receivers[key] = Receiver(firmware, via)
        if isinstance(record, (wire.WifiSeen, wire.BleSeen)):
            self.receivers[key].observe(record, at)
        return True

    def status(self, linked):
        now = time.time()
        rows = [receiver.summary(origin, self.active, linked, now)
                for (origin, _, _), receiver in sorted(self.receivers.items())]
        return dict(revision=self.revision, mode=self.mode, label=self.label, active=self.active,
                    linked=linked, receivers=rows, checked_at=now)
