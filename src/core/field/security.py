"""What a Wi-Fi security label means, whichever source wrote it.

Sources write the label in their own words: WiGLE brackets from the host sweep, deep scan and
scanner nodes ("[WPA2-PSK-CCMP][ESS]", "[ESS]" for open), and the firmware's own word from a
board ("WPA2_PSK", "OPEN", "None", "WPA2/WPA3"). Anything else, an empty label included, is
unknown, and unknown is never taken for open.
"""

import enum
import re
from dataclasses import MISSING, dataclass, field

from .radio_units import AUTH_NAMES, CIPHER_NAMES


class Security(enum.Enum):
    UNKNOWN = "unknown"
    OPEN = "open"
    WEP = "wep"
    WPA = "wpa"
    WPA2 = "wpa2"
    WPA3 = "wpa3"
    ENTERPRISE = "enterprise"
    WAPI = "wapi"
    PROTECTED = "protected"

    @property
    def known(self) -> bool:
        return self is not Security.UNKNOWN

    @property
    def is_open(self) -> bool:
        return self is Security.OPEN

    @property
    def is_protected(self) -> bool:
        return self not in (Security.OPEN, Security.UNKNOWN)


# Priority matters when one label advertises several authentication methods.
_MODES = (
    (Security.OPEN, "Open", {"OPEN", "NONE"}),
    (Security.ENTERPRISE, "EAP", {"EAP", "ENTERPRISE", "ENT", "802.1X", "MGT"}),
    (Security.WPA3, "OWE", {"OWE"}),
    (Security.WPA3, "WPA3", {"WPA3", "SAE", "DPP"}),
    (Security.WPA2, "WPA2", {"WPA2", "RSN"}),
    (Security.WPA, "WPA", {"WPA", "WPA1"}),
    (Security.WAPI, "WAPI", {"WAPI"}),
    (Security.WEP, "WEP", {"WEP"}),
)
_JOINED = {
    "WPAPSK": "WPA PSK", "WPA1PSK": "WPA1 PSK", "WPA2PSK": "WPA2 PSK",
    "WPAWPA2": "WPA WPA2", "WPAWPA2PSK": "WPA WPA2 PSK",
    "RSNA": "RSN", "RSNAPSK": "RSN PSK", "RSNPSK": "RSN PSK",
    "WPA2WPA3": "WPA2 WPA3", "WPA2WPA3PSK": "WPA2 WPA3 PSK",
    "WPA3SAE": "WPA3 SAE", "WPA3PSK": "WPA3 PSK",
    "WAPIPSK": "WAPI PSK", "WAPICERT": "WAPI CERT",
    "WPAEAP": "WPA EAP", "WPA2EAP": "WPA2 EAP", "WPA3EAP": "WPA3 EAP",
    "WPA2ENTERPRISE": "WPA2 ENTERPRISE", "WPA3ENTERPRISE": "WPA3 ENTERPRISE",
    "IEEE802.1X": "802.1X",
}
_PROTECTED = set().union(*(tokens for meaning, _, tokens in _MODES if meaning.is_protected))
_FLAGS = {"ESS", "IBSS", "WPS"}
_CIPHERS = {"TKIP", "CCMP", "GCMP", "AES"}
_WORDS = _FLAGS.union(_CIPHERS, *(tokens for _, _, tokens in _MODES), {
    "PSK", "PERSONAL", "CERT", "MIXED", "MODE", "EXT", "FT", "IEEE", "192",
    "256", "SHA256", "SHA384",
})
_PART = r"[A-Z0-9.]+(?:[ /+_-]+[A-Z0-9.]+)*"
_FORMAT = re.compile(rf"{_PART}|(?:\[[^\[\]\x00-\x1f]+\])+")
_OPEN_WORD = re.compile(r"(?<![A-Z0-9])(?:OPEN|NONE)(?![A-Z0-9])")
_UNKNOWN = Security.UNKNOWN, "Unknown", frozenset()


def _tokens(part: str) -> list[str]:
    result = []
    for token in re.split(r"[ /+_-]+", part):
        result.extend(_JOINED.get(token, token).split())
    return result


def _bracket_words(label: str) -> tuple[frozenset[str], bool]:
    parts = label[1:-1].split("][")
    if label in ("[ESS]", "[IBSS]", "[WPS][ESS]", "[WPS][IBSS]", "[ESS][WPS]", "[IBSS][WPS]"):
        return frozenset(parts) | {"OPEN"}, False
    if parts[0] in ("OPEN", "NONE") and set(parts[1:]) <= _FLAGS:
        return frozenset(parts), False
    if _OPEN_WORD.search(label):
        return frozenset(), False
    words = set()
    unidentified = False
    for part in parts:
        tokens = _tokens(part)
        if part in _FLAGS:
            words.add(part)
        elif tokens[0] in _CIPHERS:
            words.update(_CIPHERS.intersection(tokens))
        elif tokens[0] in _PROTECTED:
            suite = set(tokens)
            # A number in the RSN method slot is a selector, even when the same
            # number describes a mode (WPA3-192) or a cipher (CCMP-256) elsewhere.
            selector = len(tokens) > 1 and tokens[1].isdigit()
            if tokens[0] == "RSN" and (selector or not suite <= _WORDS) and "PSK" not in suite:
                unidentified = True
                suite.remove("RSN")
            words.update(suite & _WORDS)
    return frozenset(words), unidentified


def _read(text: str) -> tuple[Security, str, frozenset[str]]:
    label = text.strip().upper()
    if not _FORMAT.fullmatch(label):
        return _UNKNOWN
    label = re.sub(r"\bWPA/2\b", "WPA WPA2", label)
    label = re.sub(r"\bWPA2/3\b", "WPA2 WPA3", label)
    if label.startswith("["):
        words, unidentified = _bracket_words(label)
        if unidentified and words.isdisjoint(_PROTECTED):
            return Security.PROTECTED, "Protected (method unknown)", words
    else:
        tokens = _tokens(label)
        words = frozenset(tokens)
        if not words <= _WORDS or (len(tokens) > 1 and words & {"OPEN", "NONE"}):
            return _UNKNOWN
    for meaning, mode, markers in _MODES:
        if words.isdisjoint(markers):
            continue
        # RSN also carries pure SAE. Only WPA2 or PSK alongside SAE signals a transition.
        if mode == "WPA3" and ("WPA2" in words or {"SAE", "PSK"} <= words):
            mode = "WPA2/3"
        return meaning, mode, words
    return _UNKNOWN


def parse_security(text) -> Security:
    return _read(text)[0] if isinstance(text, str) else Security.UNKNOWN


_SUITES = (
    ("WPA-PSK", {2, 4}),
    ("WPA2-PSK", {3, 4, 7}),
    ("WPA2-EAP", {5, 10, 14, 15}),
    ("RSN-SAE", {6, 7, 11, 12}),
    ("RSN-OWE", {9}),
    ("RSN-DPP", {13}),
    ("WPA-EAP", {16}),
    ("WAPI-PSK", {8}),
)


@dataclass(frozen=True, slots=True, init=False)
class SecurityLabel:
    text: str
    means: Security
    report_mode: str = field(init=False)
    _words: frozenset[str] = field(init=False, repr=False)

    def __init__(self, text: str, means=MISSING) -> None:
        if not isinstance(text, str):
            raise TypeError("Security label text must be a string")
        meaning, mode, words = _read(text)
        if means is not MISSING and means is not meaning:
            raise ValueError("Security label meaning does not match its text")
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "means", meaning)
        object.__setattr__(self, "report_mode", mode)
        object.__setattr__(self, "_words", words)

    @classmethod
    def of(cls, text: object) -> "SecurityLabel":
        return cls(text if isinstance(text, str) else "")

    @classmethod
    def from_suites(
        cls, suites, *, privacy: bool = False, wps: bool = False, ibss: bool = False
    ) -> "SecurityLabel":
        tokens = []
        for protocol, methods, cipher in suites:
            for method in methods or [""]:
                if method in ("PSK", "EAP"):
                    label = "WPA2" if protocol == "RSN" else "WPA"
                else:
                    label = protocol
                tokens.append("-".join(filter(None, (label, method, cipher))))
        if privacy and not tokens:
            tokens.append("WEP")
        if wps:
            tokens.append("WPS")
        tokens.append("IBSS" if ibss else "ESS")
        result = ""
        for token in dict.fromkeys(tokens):
            if len(result) + len(token) <= 146 or token in ("WPS", "IBSS", "ESS"):
                result += f"[{token}]"
        return cls.of(result)

    @classmethod
    def from_esp_auth(cls, auth: int, pairwise: int, *, wps: bool) -> "SecurityLabel":
        cipher = CIPHER_NAMES.get(pairwise, "CCMP")
        name = AUTH_NAMES.get(auth, "UNKNOWN")
        security = f"[{name}]" if name in ("WEP", "UNKNOWN") else "".join(
            f"[{suite}-{cipher}]" for suite, modes in _SUITES if auth in modes
        )
        return cls.of(security + ("[WPS][ESS]" if wps else "[ESS]"))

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
    def wps(self) -> bool:
        return "WPS" in self._words

    @property
    def tkip_without_ccmp(self) -> bool:
        return "TKIP" in self._words and "CCMP" not in self._words

    @property
    def grade(self) -> str:
        if self.is_open:
            return "open"
        if self.means is Security.PROTECTED:
            return "unknown"
        if self.wps or "WEP" in self._words:
            return "weak"
        if self._words & {"WPA3", "SAE", "WPA2", "RSN"}:
            return "strong"
        if self._words & {"WPA", "WPA1"}:
            return "weak"
        return "unknown"

    @property
    def summary_word(self) -> str:
        if not self.known:
            return self.text
        auth = self.text
        if auth == "[ESS]":
            return "OPEN"
        modes = [mode for mode in ("WPA3", "WPA2", "WPA", "WEP", "OWE")
                 if f"[{mode}-" in auth or f"[{mode}]" in auth]
        return "/".join(modes) or auth


def keep_label(current: str, new: str) -> str:
    """The label to keep for a network after a new sighting: the newest, unless it says less."""
    return SecurityLabel.of(current).after(SecurityLabel.of(new)).text
