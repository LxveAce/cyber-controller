"""What a Wi-Fi security label means, whichever source wrote it.

Sources write the label in their own words: WiGLE brackets from the host sweep, deep scan and
scanner nodes ("[WPA2-PSK-CCMP][ESS]", "[ESS]" for open), and the firmware's own word from a
board ("WPA2_PSK", "OPEN", "None", "WPA2/WPA3"). Anything else, an empty label included, is
unknown, and unknown is never taken for open.
"""

import enum
import re
from dataclasses import dataclass


class Security(enum.Enum):
    UNKNOWN = "unknown"
    OPEN = "open"
    WEP = "wep"
    WPA = "wpa"
    WPA2 = "wpa2"
    WPA3 = "wpa3"
    ENTERPRISE = "enterprise"
    WAPI = "wapi"

    @property
    def known(self) -> bool:
        return self is not Security.UNKNOWN

    @property
    def is_open(self) -> bool:
        return self is Security.OPEN

    @property
    def is_protected(self) -> bool:
        return self not in (Security.OPEN, Security.UNKNOWN)


_ENTERPRISE = {"EAP", "ENTERPRISE", "ENT", "802.1X", "MGT"}
_WPA3 = {"WPA3", "SAE", "OWE", "DPP"}
_WPA2 = {"WPA2", "RSN"}
_WPA = {"WPA", "WPA1"}
_OPEN = {"OPEN", "NONE"}
# A WiGLE label of an open network carries only its network type and WPS.
_BARE = {"ESS", "IBSS", "WPS"}


def parse_security(text) -> Security:
    if not isinstance(text, str) or not text.strip():
        return Security.UNKNOWN
    label = text.strip().upper()
    words = set(re.split(r"[^A-Z0-9.]+", label)) - {""}
    if words & _ENTERPRISE:
        return Security.ENTERPRISE
    if words & _WPA3:
        return Security.WPA3
    if words & _WPA2:
        return Security.WPA2
    if words & _WPA:
        return Security.WPA
    if "WAPI" in words:
        return Security.WAPI
    if "WEP" in words:
        return Security.WEP
    if words & _OPEN:
        return Security.OPEN
    if re.fullmatch(r"(\[[A-Z]*\])+", label) and words <= _BARE:
        return Security.OPEN
    return Security.UNKNOWN


@dataclass(frozen=True, slots=True)
class SecurityLabel:
    text: str
    means: Security

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise TypeError("Security label text must be a string")
        if self.means is not parse_security(self.text):
            raise ValueError("Security label meaning does not match its text")

    @classmethod
    def of(cls, text: object) -> "SecurityLabel":
        value = text if isinstance(text, str) else ""
        return cls(value, parse_security(value))

    def after(self, newer: "SecurityLabel") -> "SecurityLabel":
        if not newer.text or (not newer.known and self.known):
            return self
        return newer

    @property
    def known(self) -> bool:
        return self.means.known

    @property
    def is_open(self) -> bool:
        return self.means.is_open

    @property
    def is_protected(self) -> bool:
        return self.means.is_protected

    @property
    def grade(self) -> str:
        e = self.text.strip().lower()
        if not e:
            return "unknown"
        if self.is_open:
            return "open"
        if "wep" in e or "wps" in e:
            return "weak"
        if "wpa3" in e or "sae" in e or "wpa2" in e or "rsn" in e:
            return "strong"
        if "wpa" in e:
            return "weak"
        return "unknown"

    @property
    def report_mode(self) -> str:
        auth = self.text.upper()
        if "EAP" in auth or "ENTERPRISE" in auth:
            return "EAP"
        if "OWE" in auth:
            return "OWE"
        if "WEP" in auth:
            return "WEP"
        if "WPA3" in auth or "SAE" in auth or "WPA2/3" in auth:
            mixed = "WPA2" in auth or ("SAE" in auth and "PSK" in auth)
            return "WPA2/3" if mixed else "WPA3"
        if "WPA2" in auth or "RSN" in auth:
            return "WPA2"
        if "WPA" in auth:
            return "WPA"
        return "Open" if self.is_open else "Unknown"

    @property
    def summary_word(self) -> str:
        auth = self.text
        if auth == "[ESS]":
            return "OPEN"
        modes = [mode for mode in ("WPA3", "WPA2", "WPA", "WEP", "OWE")
                 if f"[{mode}-" in auth or f"[{mode}]" in auth]
        return "/".join(modes) or auth


def keep_label(current: str, new: str) -> str:
    """The label to keep for a network after a new sighting: the newest, unless it says less."""
    return SecurityLabel.of(current).after(SecurityLabel.of(new)).text
