"""What a Wi-Fi security label means, whichever source wrote it.

Sources write the label in their own words: WiGLE brackets from the host sweep, deep scan and
scanner nodes ("[WPA2-PSK-CCMP][ESS]", "[ESS]" for open), and the firmware's own word from a
board ("WPA2_PSK", "OPEN", "None", "WPA2/WPA3"). Anything else, an empty label included, is
unknown, and unknown is never taken for open.
"""

import enum
import re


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
_OPEN = {"OPEN", "NONE", "OPN"}
# A WiGLE label of an open network carries only its network type and WPS.
_BARE = {"ESS", "IBSS", "WPS"}


def parse_security(text) -> Security:
    if not isinstance(text, str) or not text.strip():
        return Security.UNKNOWN
    label = text.strip().upper()
    if label == "-":
        return Security.OPEN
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


def keep_label(current: str, new: str) -> str:
    """The label to keep for a network after a new sighting: the newest, unless it says less."""
    if not new or (not parse_security(new).known and parse_security(current).known):
        return current
    return new
