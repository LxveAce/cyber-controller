"""Safety engine — danger classification + warning-gate logic for the UI.

This is a **pure-Python** module (no PyQt, no serial, no disk I/O) so it can be
fully unit-tested without hardware or heavy optional dependencies.  The Qt UI
calls into it to decide *whether* to show a confirmation and *what text* to show;
the UI is responsible only for the actual dialog widgets.

Three concerns live here:

1. **Classification** — given a raw command string (and optionally the
   :class:`~src.protocols.base.CommandInfo` that produced it), return a danger
   level: ``""`` (safe), ``"lab-only"`` (RF transmit / deauth / jam / brute /
   spam that must only be run in an authorized, controlled environment), or
   ``"illegal-tx"`` (transmission that is illegal in most jurisdictions, e.g.
   broadband jamming).  When a ``CommandInfo.danger`` is supplied and non-empty
   it is authoritative; otherwise we fall back to a conservative keyword scan of
   the raw string (unknown -> ``""``).

2. **Gating** — pure predicates over a settings dict (the same shape produced by
   :mod:`src.config.settings`) that tell the UI when to confirm a dangerous
   command and when to show the one-time first-run legal disclaimer.  These
   functions never touch disk; the caller loads/saves settings.

3. **Text** — the human-readable bodies for the first-run legal disclaimer and
   the per-command "controlled lab only" confirmation.

Design notes / invariants (reliability-first):

* Unknown input is treated as **safe** for classification (we do not invent
  danger), but the *first-run disclaimer* is shown unconditionally at least once
  regardless of any warning-suppression setting — suppressing per-command
  warnings must never silently skip the one-time legal acknowledgement.
* ``illegal-tx`` is a strict superset of severity over ``lab-only``: any keyword
  in the illegal set also implies lab-only, so a command is never *down*graded.
* All helpers tolerate ``None``/partial settings dicts and missing sections so a
  config written by an older build still behaves safely (fail toward warning).
"""

from __future__ import annotations

import logging
import re
from typing import Any

from src.protocols.base import BaseProtocol, CommandInfo, _normalized

log = logging.getLogger(__name__)

STOPPED_FIRST = ("STOP ALL was pressed before this {} could start. It was not started "
                 "and sent nothing.")
STOPPED_BOARD = ("A stop for {} came before this {} could start. It was not started "
                 "and sent nothing.")

#: No confirmation required.
SAFE: str = ""
#: RF transmission, deauth, jamming, brute force and spam are restricted to authorized
#: controlled labs.
LAB_ONLY: str = "lab-only"
#: Transmission illegal in most jurisdictions (e.g. broadband jamming).
ILLEGAL_TX: str = "illegal-tx"

#: Ordered by ascending severity, used to pick the "worst" of two levels.
_SEVERITY: dict[str, int] = {SAFE: 0, LAB_ONLY: 1, ILLEGAL_TX: 2}


# Firmware uses different spellings for the same operation. Match case-insensitive substrings
# when CommandInfo lacks a danger level and take the highest severity across all matches.

#: Substrings that imply at least lab-only (RF TX / deauth / jam / brute / spam).
_LAB_ONLY_KEYWORDS: tuple[str, ...] = (
    "deauth",
    "jam",          # also caught by the illegal set; keep here so partials match
    "jammer",
    "at+beacon",
    "spam",
    "brute",
    "sourapple",
    "sour_apple",
    "protokill",
    "attack",
    "karma",        # rogue or evil-twin AP transmits
    "rickroll",     # beacon-spam variant
    "cinder",       # HaleHound BLE attack
    "mousejack",    # keystroke injection over RF
    "replay",       # SubGHz replay TX
    "clone",        # NFC card cloning copies an access credential
)

# Match beacon controls at a command boundary. A listener can name the same frames.
_BEACON_CONTROL = re.compile(r"(?:^|[;&|\r\n])\s*beacon(?:add|clear|remove|show)?(?=$|[\s=;&|])")

#: Substrings whose transmission is illegal in most jurisdictions.
#: A match here forces the :data:`ILLEGAL_TX` level (strictly worse than lab).
_ILLEGAL_TX_KEYWORDS: tuple[str, ...] = (
    "broadband",
    # The disclaimer cites 47 U.S.C. 333 and FCC rules on jamming. Match all jam variants at
    # ILLEGAL_TX, including compound names.
    "jam",
    "jammer",
    "jam_reader",
    "tag_disrupt",
    "protokill",
    # A typed BlueStress command can lack CommandInfo. Apply its illegal-tx classification to
    # the command text too. Descriptions use a narrower rule below.
    "flood",
)

#: In descriptions, "flood" can describe a lab-only operation. It does not by itself identify
#: BlueStress's disruption command.
_DESC_ILLEGAL_TX_KEYWORDS: tuple[str, ...] = tuple(
    kw for kw in _ILLEGAL_TX_KEYWORDS if kw != "flood"
)


def _keyword_level(cmd: str) -> str:
    """Return the worst danger level implied by keyword scanning *cmd*.

    Case-insensitive substring match.  Unknown / benign input returns
    :data:`SAFE` (``""``) — we never invent danger.

    The illegal-tx set is checked such that it *upgrades* the result: a command
    that matches both tables (e.g. ``"jammer"`` / ``"protokill"``) resolves to
    :data:`ILLEGAL_TX`, never the milder lab-only.
    """
    if not cmd:
        return SAFE
    low = cmd.lower()

    level = SAFE
    if _BEACON_CONTROL.search(low) or any(kw in low for kw in _LAB_ONLY_KEYWORDS):
        level = LAB_ONLY
    if any(kw in low for kw in _ILLEGAL_TX_KEYWORDS):
        level = ILLEGAL_TX
    return level


# Some names reveal danger only through the description or category. Metadata can raise the
# warning level but must never lower it. Stop commands share terms with the activity they end,
# and passive listeners often name the attacks they detect. Only unambiguous active terms
# count in descriptions.

#: Danger keywords unambiguous enough to match inside a free-text DESCRIPTION.
_DESC_LAB_ONLY_KEYWORDS: tuple[str, ...] = (
    "deauth", "brute", "spam", "flood", "mousejack", "sourapple", "sour_apple",
)

#: These categories require at least a lab warning unless the command stops an operation.
_OFFENSIVE_CATEGORIES: frozenset[str] = frozenset(
    {"attack", "attacks", "portal", "evil portal", "jam", "jamming", "spam"}
)

#: Exempt stop and clear commands from metadata escalation. A bare "off" would also match
#: "offset" and "offline".
_CEASE_PREFIXES: tuple[str, ...] = ("stop", "disable", "clear")


def _is_cease(name: str) -> bool:
    """True for a stop/clear/disable command — never escalated by metadata."""
    return (name or "").strip().lower().startswith(_CEASE_PREFIXES)


#: These exact verbs name attacks they monitor or stop. Their firmware handlers were checked
#: for transmission and send nothing. Keep the keyword checks for every other verb, including
#: active scans. Explicit danger metadata still takes precedence.
_PASSIVE_RX_VERBS: frozenset[str] = frozenset({
    "stopspam",         # ghost_esp stops beacon spam. No transmit call is reachable.
    "stopdeauth",       # ghost_esp teardown gates transmission on running flags
    "stopsaeflood",     # ghost_esp stops the SAE flood without transmitting
    "stopattack",       # esp32_div_serial stops the attack without transmitting
    "capture -deauth",  # ghost_esp: RX pcap of deauth frames (promiscuous MGMT filter), no send
    "capture -beacon",  # ghost_esp: RX pcap of beacon frames, no broadcast
    "sniffbeacon",      # marauder: WIFI_SCAN_AP monitor (WIFI_MODE_NULL promiscuous RX), no TX
    "sniffdeauth",      # marauder: WIFI_SCAN_DEAUTH monitor, RX-only
    "bleflood",         # lxveos uses passive BLE discovery to detect advert floods
    "defend",           # lxveos detects deauth and disassociation via a read-only STA callback
})


def _is_passive_rx(name: str) -> bool:
    """True for a verb on the proven-passive allowlist — a monitor/detector/cease whose only danger
    signal is a keyword in a passive context. Suppresses escalation ONLY for these exact, per-verb-
    verified names (never a prefix/heuristic, so a real attack can't slip through)."""
    return (name or "").strip().lower() in _PASSIVE_RX_VERBS


def _description_level(desc: str) -> str:
    """Worst danger implied by a command's free-text description (narrow, unambiguous set)."""
    if not desc:
        return SAFE
    low = desc.lower()
    level = SAFE
    if any(kw in low for kw in _DESC_LAB_ONLY_KEYWORDS):
        level = LAB_ONLY
    if any(kw in low for kw in _DESC_ILLEGAL_TX_KEYWORDS):
        level = ILLEGAL_TX
    return level


def _metadata_level(info: CommandInfo) -> str:
    """Extra danger implied by a CommandInfo's description + category. Returns :data:`SAFE` for a
    cease/stop command (which shares offensive vocabulary but is itself safe)."""
    if info is None or _is_cease(getattr(info, "name", "")):
        return SAFE
    category = (getattr(info, "category", "") or "").strip().lower()
    category_level = LAB_ONLY if category in _OFFENSIVE_CATEGORIES else SAFE
    return worst_of(_description_level(getattr(info, "description", "") or ""), category_level)


def classify(cmd: str, info: CommandInfo | None = None) -> str:
    """Classify the danger of a command.

    Args:
        cmd: Raw command string about to be sent (may be empty).
        info: Optional :class:`~src.protocols.base.CommandInfo` for this command.
            When provided and its ``danger`` field is non-empty, that value is
            authoritative (the protocol author has explicitly annotated it).

    Returns:
        One of :data:`SAFE` (``""``), :data:`LAB_ONLY`, or :data:`ILLEGAL_TX`.

    Resolution order:
        1. ``info.danger`` when ``info`` is supplied and ``info.danger`` is a
           non-empty string -> returned verbatim (normalised/stripped). An
           explicit annotation is authoritative and is never widened below.
        2. Otherwise the worst of a keyword scan of ``cmd`` AND — when ``info``
           is supplied — the danger implied by its description + category
           (:func:`_metadata_level`). This catches an offensive command whose
           name carries no keyword (e.g. ``probe`` / ``iot_recon`` /
           ``startportal``). It only ever *adds* a warning; a cease/stop command
           and a passive listen are not escalated (see :func:`_metadata_level`).
    """
    if info is not None:
        danger = getattr(info, "danger", "") or ""
        danger = danger.strip()
        if danger:
            return danger
    # Only exact, verified passive verbs bypass keyword escalation.
    if _is_passive_rx(cmd):
        return SAFE
    level = _keyword_level(cmd)
    if info is not None:
        level = worst_of(level, _metadata_level(info))
    return level


#: Command prefixes that transmit or disrupt. Most also carry a danger keyword; the rest (``probe``,
#: ``startportal``, ``evilportal``, ``subghz tx``, ``nfc emulate``, ``rfid emulate``) are labelled
#: only by their firmware's catalog, so this floor covers them when no catalog entry names the
#: command. Over-flagging costs one confirmation. Missing a real attack is not acceptable.
_TRANSMIT_PREFIXES: tuple[str, ...] = (
    "attack", "deauth", "at+deauth", "blespam", "spam", "rickroll", "karma", "probe",
    "startportal", "evilportal", "sourapple", "jam", "subghz tx", "nfc emulate", "rfid emulate",
    "wifi_deauth", "ble_cinder", "cinder", "subghz_replay", "replay", "mousejack", "protokill",
    "tag_disrupt",
)

#: Flags that make a command that only listens transmit, by the command's first word. A firmware
#: looks for such a flag among all the words of the line, so its place does not matter. The app
#: sends none of these forms itself. This floor covers a line a person types.
_TRANSMIT_FLAGS: dict[str, frozenset[str]] = {
    # marauder: -d starts the PMKID sniff that deauthenticates stations (CommandLine.cpp:1153-1159)
    "sniffpmkid": frozenset({"-d"}),
}


def _has_transmit_flag(typed: str) -> bool:
    """True when *typed* (normalized) is a listening command with a flag that makes it transmit."""
    verb, *rest = typed.split() or [""]
    return not _TRANSMIT_FLAGS.get(verb, frozenset()).isdisjoint(rest)



def command_danger(command: str, firmware: str = "", relayed: str = "") -> str:
    """Danger class of the exact text about to be sent to a device running *firmware*. Every
    gate of a line to a port asks this.

    The firmware's catalog entry for the command supplies its label (see
    :meth:`~src.protocols.base.BaseProtocol.command_info`); :func:`classify` adds the keyword
    scan. A command that is not itself a catalog name also gets the transmit-prefix floor, so
    typing more after a short safe entry (``nfc`` then ``emulate ...``) is not read as that entry.

    *relayed* is the firmware a person said runs on the board an LxveNode passes the line on to
    (:attr:`~src.models.device.Device.relays`). To an LxveNode, a command that firmware's catalog
    has is judged as that firmware judges it, as it would be on that board connected directly.
    Any other line to an LxveNode may reach a board the app does not know, so the most dangerous
    reading of every firmware's catalog holds, the node's own among them. To any other board, a
    line is judged as the worse of *firmware*'s reading and *relayed*'s, however it is written.
    """
    from src.protocols import get_protocol, resolve_protocol_name

    if resolve_protocol_name(firmware) == "lxvenode":
        if relayed:
            protocol = get_protocol(relayed)
            if protocol.command_info(command) is not None:
                return _line_reading(command, protocol)
        return worst_catalog_danger(command)
    own = _line_reading(command, get_protocol(firmware))
    if not relayed:
        return own
    return worst_of(own, command_danger(command, relayed))


def device_danger(command: str, device: Any) -> str:
    """Danger class of *command* sent to *device*, as every line to a known board is judged:
    a typed send, a broadcast, a rule when it is added and again when it fires.

    *device* is read for its ``firmware``, ``name`` and ``relays`` only. A board whose firmware
    is not set but whose name is a firmware the app knows is judged by the worse of the generic
    reading and that firmware's. The worse, because on some lines a firmware's catalog reads
    safer than the generic floor. With no device, the generic reading holds.
    """
    from src.protocols import resolve_protocol_name

    if device is None:
        return command_danger(command)
    today = command_danger(command, device.firmware, device.relays)
    named = device.firmware or resolve_protocol_name(device.name) or ""
    if named == device.firmware:
        return today
    return worst_of(today, command_danger(command, named, device.relays))


def typed_danger(command: str, device: Any) -> str:
    """The danger class a line sent to one board is asked by: :func:`device_danger`, or "" for a
    line that only ends something and stands in the catalog of the board's own firmware. A
    catalog labels some stops with what they end, and a stop is never held for a question. Where
    the firmware is not known, what the line does there is not known either, so it is asked."""
    from src.protocols import get_protocol, resolve_protocol_name

    danger = device_danger(command, device)
    own = danger and device is not None and resolve_protocol_name(device.relays or device.firmware)
    if not own or not ends_something(command):
        return danger
    catalog = get_protocol(own)
    known = all(catalog.folded_command_info(_normalized(part)) is not None
                for part in _SEPARATORS.split(command) if part.strip())
    return "" if known else danger


def worst_catalog_danger(command: str) -> str:
    """The most dangerous reading of a line across every registered firmware's catalog."""
    from src.protocols import PROTOCOLS

    return worst_of(*(_line_reading(command, cls()) for cls in dict.fromkeys(PROTOCOLS.values())))


#: Where a shell may end one command and start another. No firmware's table or parser says which
#: of them its command line takes, so a line is cut at every one.
_SEPARATORS = re.compile(r"[;&|]")


_END_WORDS = frozenset("""
    stop off disarm disable disconnect commdisconnect reboot restart reset rst poweroff unpair
    forget end close kill cancel exit quit
""".split())
_END_LINES = {"sleep", "power sleep", "at+blescan=0", "at+bleinit=0", "#usb"}
_NOT_ENDS = {"webauth off", "webuiap off", "settings reset", "apps reset"}


def _ending_argument(word: str) -> bool:
    return word in _END_WORDS or word.endswith(("_stop", "-stop"))


def _ends_in_catalog(words: list[str], entry: CommandInfo) -> bool:
    if entry.description.casefold().startswith("stop"):
        return True
    name = _normalized(entry.name).split()
    for index, (word, field) in enumerate(zip(words, name)):
        if not index or not _ending_argument(word):
            continue
        if word == field:
            return True
        if field.startswith("<") and field.endswith(">"):
            choices = field[1:-1]
            if ("|" in choices or "/" in choices) and word in re.split(r"[|/]", choices):
                return True

    # Forms name the first argument, sometimes in place of a final <state>.
    position = len(name) - int(name[-1].startswith("<"))
    if position >= len(words) or not _ending_argument(words[position]):
        return False
    forms = _normalized(entry.args)
    if forms.startswith("[") and forms.endswith("]"):
        forms = forms.removeprefix("[").removesuffix("]")
    forms = re.sub(r"<[^>]*>", "<>", forms)
    return any(form.strip().partition(" ")[0] == words[position] for form in forms.split("|"))


def _far_line(line: str) -> str:
    """The command inside ``#to,<node>,<command>``, or "" when it names no node. Any other line
    is itself."""
    while line.startswith("#to,"):
        node, _, line = line[4:].partition(",")
        if not node.strip():
            return ""
        line = line.strip()
    return line


def _ends_one(line: str) -> bool:
    from src.protocols import PROTOCOLS

    line = _far_line(line)
    if not line:
        return False
    words = line.split()
    if " ".join(words[:2]) in _NOT_ENDS:
        return False
    verb = re.split(r"[=,*]", words[0], maxsplit=1)[0].removeprefix("at+").removeprefix("#")
    if verb in _END_WORDS or verb.startswith("stop") or verb.endswith("stop"):
        return True
    if line in _END_LINES or re.fullmatch(r"gpio set \S+ 0", line):
        return True

    known = False
    for protocol in dict.fromkeys(PROTOCOLS.values()):
        entry = protocol().folded_command_info(line)
        if entry is not None:
            known = True
            if _ends_in_catalog(words, entry):
                return True
    return not known and len(words) == 2 and _ending_argument(words[1])


def ends_something(line: str) -> bool:
    """Only an entirely stopping line may follow a STOP ALL that overtook it."""
    from src.core.device_manager import CTRL_C, presses_in

    if presses_in(line):
        return True
    line = line.replace(CTRL_C, "")
    parts = [_normalized(part) for part in _SEPARATORS.split(line) if part.strip()]
    return bool(parts) and all(_ends_one(part) for part in parts)


#: What a typed line can change on a board, most serious first, and the words it is asked with.
CHANGES: tuple[str, ...] = ("update", "reset", "join", "restart")
CHANGE_WORDS: dict[str, str] = {
    "update": "This line starts a firmware update on the board.",
    "reset": "This line resets the board's saved settings.",
    "join": "This line joins the board to a network.",
    "restart": "This line restarts the board. What it was doing ends.",
}

#: Flags that make a line change the board, by its first word. The firmware looks for them among
#: all the words of the line, so a catalog name, which has one order, does not cover them.
_CHANGE_FLAGS: dict[str, dict[str, str]] = {
    # marauder: -r restores the defaults (CommandLine.cpp:884-890, CommandLine.h:153)
    "settings": {"-r": "reset"},
    "join": {"-a": "join", "-s": "join"},  # marauder: CommandLine.cpp:1872-1896
    "update": {"-s": "update"},
}

#: Starts of lines that change the board and stand in no firmware's catalog.
_CHANGE_PREFIXES: dict[str, str] = {
    "at+cwjap=": "join",  # ESP-AT's join (src/core/command_secrets.py)
}


def _changes_one(line: str, protocols: list[BaseProtocol]) -> set[str]:
    far = _far_line(line)
    if not far:
        return set()
    # A hub passes a command on without the "#" its catalog name has.
    spellings = (far,) if far == line else (far, "#" + far.removeprefix("#"))
    kinds = {entry.changes for protocol in protocols for spelling in spellings
             if (entry := protocol.folded_command_info(spelling)) is not None}
    verb, *rest = far.split()
    flags = _CHANGE_FLAGS.get(verb, {})
    kinds.update(flags[word] for word in rest if word in flags)
    kinds.update(kind for start, kind in _CHANGE_PREFIXES.items() if far.startswith(start))
    return kinds


def board_change(command: str, device: Any = None) -> str:
    """What *command*, typed to *device*, changes on it: "" or the first of :data:`CHANGES` that
    any part of the line reads as.

    *device* is read as :func:`device_danger` reads it. Every catalog is asked for a board whose
    firmware is not known, and for a node whose far board is not. A line that ends something is
    never held for this, except one that restarts the board."""
    from src.core.device_manager import presses_in
    from src.protocols import PROTOCOLS, get_protocol, resolve_protocol_name

    if presses_in(command):
        return ""
    names: set[str | None] = set()
    if device is not None:
        names = {resolve_protocol_name(name)
                 for name in (device.firmware, device.name, device.relays)} - {None}
    if not names or ("lxvenode" in names and not device.relays):
        protocols = [cls() for cls in dict.fromkeys(PROTOCOLS.values())]
    else:
        protocols = [get_protocol(name) for name in names]
    kinds: set[str] = set()
    for part in _SEPARATORS.split(command):
        if part.strip():
            kinds |= _changes_one(_normalized(part), protocols)
    if ends_something(command):
        kinds &= {"restart"}
    return next((kind for kind in CHANGES if kind in kinds), "")


def change_text(command: str, kind: str) -> str:
    """What is asked before a typed line that changes the board goes."""
    return f"{CHANGE_WORDS[kind]}\n\nCommand:  {command.strip()}"


def _line_reading(command: str, protocol: BaseProtocol) -> str:
    """Danger class of *command* under *protocol*'s catalog: the worst of the line read as it is
    written and each part of it, cut at ``;``, ``&`` and ``|``, read as the command it spells in
    another case or with other blanks. Whether a firmware runs a command written that way, or a
    second command after a separator, is not known, so the reading takes the worst."""
    parts = [part for part in _SEPARATORS.split(command) if part.strip()]
    return worst_of(_reading(command, protocol.command_info(command)),
                    *(_reading(part, protocol.folded_command_info(part)) for part in parts))


def _reading(command: str, info: CommandInfo | None) -> str:
    """Danger class of *command* by its catalog entry *info*, with the transmit floors."""
    typed = _normalized(command)
    danger = classify(command, info)
    is_catalog_name = info is not None and _normalized(info.name) == typed
    if not danger and not is_catalog_name and typed.startswith(_TRANSMIT_PREFIXES):
        return LAB_ONLY
    if not danger and _has_transmit_flag(typed):
        return LAB_ONLY
    return danger


def worst_of(*levels: str) -> str:
    """Return the highest-severity danger level among *levels*.

    Useful when a single user action expands into several commands (e.g. a macro
    or a batch) and the UI wants a single gate for the whole action.  **Unknown
    levels are treated as the MOST severe (fail-closed):** a stray value or a
    future danger tier that isn't in :data:`_SEVERITY` can never *lower* the
    result below a real danger, nor slip a fan-out (e.g. ``/api/broadcast``) past
    the confirm gate.  This matches :func:`should_confirm`, which gates on ANY
    non-empty danger — so the only level that scores as safe is the empty-string
    :data:`SAFE` (and the other known levels below the ceiling).
    """
    best = SAFE
    best_rank = 0
    for lvl in levels:
        # An unrecognised label ranks above every known level (len(_SEVERITY)), so it wins as
        # "worst" and the combined action still gates. Known levels keep their defined order.
        rank = _SEVERITY.get(lvl, len(_SEVERITY))
        if rank > best_rank:
            best, best_rank = lvl, rank
    return best


#: Keep these keys in sync with the defaults in src/config/settings.py. The disclaimer flag
#: belongs at the top level, outside the safety section.
SAFETY_SECTION: str = "safety"
KEY_CONFIRM_DANGEROUS: str = "confirm_dangerous"
KEY_SUPPRESS_ALL: str = "suppress_all_warnings"
KEY_DISCLAIMER_ACK: str = "_disclaimer_ack"


def _safety_section(settings: dict[str, Any] | None) -> dict[str, Any]:
    """Return the ``safety`` sub-dict from *settings*, or an empty dict."""
    if not isinstance(settings, dict):
        return {}
    section = settings.get(SAFETY_SECTION)
    return section if isinstance(section, dict) else {}


def should_confirm(danger: str, settings: dict[str, Any] | None) -> bool:
    """Return True iff the UI must pop a confirmation before sending.

    True exactly when **all** of:
        * ``danger`` is non-empty (the command is dangerous), AND
        * ``safety.confirm_dangerous`` is not False, AND
        * ``safety.suppress_all_warnings`` is not True.

    A safe command (``danger == ""``) never needs confirmation.  When the safety
    section is missing entirely we fail *toward* a warning: ``confirm_dangerous``
    defaults to True and ``suppress_all_warnings`` to False, so a dangerous
    command on a partial/legacy config is still gated.
    """
    if not danger:
        return False
    section = _safety_section(settings)
    confirm = section.get(KEY_CONFIRM_DANGEROUS) is not False
    suppressed = section.get(KEY_SUPPRESS_ALL) is True
    return confirm and not suppressed


def confirmation_required(danger: str, settings: dict[str, Any] | None) -> bool:
    """Whether a person must confirm a command of this danger class before it is sent.

    :func:`should_confirm`, except that "suppress all warnings" takes effect only once the
    one-time notice has been acknowledged (:func:`needs_first_run_disclaimer`). Every send path
    that reaches a device asks this, so the two settings mean the same thing everywhere.
    """
    if needs_first_run_disclaimer(settings):
        settings = {SAFETY_SECTION: {**_safety_section(settings), KEY_SUPPRESS_ALL: False}}
    return should_confirm(danger, settings)


def asking(settings: dict[str, Any] | None) -> bool:
    """Whether the app asks before a send. A question with no danger class of its own, such as the
    one before a line that restarts a board, follows this, so it needs no switch of its own."""
    return confirmation_required(LAB_ONLY, settings)


def tx_hard_block(danger: str, supports_arm: bool, arm_state: str) -> bool:
    """Whether an offensive-TX command must be HARD-BLOCKED (refused outright, not just confirmed).

    The Operate console's armed-lockout only applies to firmwares that actually implement an ARM
    handshake (``supports_arm``): there, a dangerous verb is refused unless the device is ``"armed"``.
    A firmware with no arm concept (Marauder / ESP32-DIV / GhostESP / Bruce / …) has nothing to arm, so
    hard-blocking would leave every offensive button permanently dead. For those, this returns False —
    the command is instead gated by the standard confirm dialog (:func:`should_confirm`) at send time,
    the same posture the Devices tab uses. This is for authorized lab use.

    Returns True only when the command is dangerous AND the firmware arms AND it is not currently armed.
    """
    if not danger:
        return False
    if not supports_arm:
        return False
    return arm_state != "armed"


def needs_first_run_disclaimer(settings: dict[str, Any] | None) -> bool:
    """Return True iff the one-time legal disclaimer has not been acknowledged.

    This is the top-level ``_disclaimer_ack`` flag and is **independent of**
    ``safety.suppress_all_warnings``: suppressing per-command warnings must never
    skip the one-time legal/authorized-use acknowledgement.  Returns True until
    ``_disclaimer_ack`` is True (the UI sets it after the user accepts).
    """
    if not isinstance(settings, dict):
        return True
    return settings.get(KEY_DISCLAIMER_ACK) is not True


def legal_disclaimer_text() -> str:
    """Return the one-time first-run legal / authorized-use disclaimer body.

    Shown exactly once (gated by :func:`needs_first_run_disclaimer`).  Mentions
    the U.S. jamming statute (47 U.S.C. 333) and the FCC, the authorized /
    controlled-lab-only nature of the offensive features, and that the operator
    bears sole legal responsibility.
    """
    return (
        "AUTHORIZED USE ONLY — LEGAL DISCLAIMER\n"
        "\n"
        "Cyber Controller can drive hardware that transmits radio frequency "
        "(RF) energy and performs offensive security operations (Wi-Fi deauth, "
        "beacon/BLE spam, brute force, SubGHz/NFC replay, and similar).\n"
        "\n"
        "Operating radio jamming or interference equipment is ILLEGAL in most "
        "jurisdictions. In the United States it is prohibited by the "
        "Communications Act — 47 U.S.C. 333 — and the FCC; marketing, using, or "
        "operating a jammer can carry severe civil and criminal penalties.\n"
        "\n"
        "Deauthentication, jamming, brute-force, and spam features are provided "
        "for AUTHORIZED, CONTROLLED-LAB use only — for example on networks and "
        "devices you own or have explicit written permission to test.\n"
        "\n"
        "You, the operator, are SOLELY RESPONSIBLE for ensuring that every "
        "command you send is lawful in your jurisdiction and authorized for the "
        "target. The authors and contributors accept no liability for misuse.\n"
        "\n"
        "Click Accept only if you understand and agree to use this tool lawfully "
        "and only with proper authorization."
    )


def lab_only_warning_text(cmd: str, danger: str) -> str:
    """Return the per-command confirmation body for a dangerous command.

    Args:
        cmd: The command about to be sent (echoed back so the user can confirm
            exactly what will run).
        danger: The danger level from :func:`classify` — :data:`LAB_ONLY` or
            :data:`ILLEGAL_TX`.  Any other/empty value is treated as a generic
            dangerous command (the UI should not normally call this for safe
            commands, but the text stays sensible if it does).

    Returns:
        A multi-line confirmation body suitable for a QMessageBox.  Always
        non-empty and always names the command.
    """
    safe_cmd = cmd.strip() if cmd else "(empty command)"

    if danger == ILLEGAL_TX:
        headline = (
            "ILLEGAL TRANSMISSION WARNING\n"
            "\n"
            "This command transmits RF in a way that is ILLEGAL in most "
            "jurisdictions (e.g. broadband jamming, prohibited in the U.S. under "
            "47 U.S.C. 333 / FCC rules)."
        )
    elif danger == LAB_ONLY and re.fullmatch(
        r"join -s|pingscan|arpscan(?: -f)?|portscan (?:-s|-a -t)(?: [^;&| ]+)?",
        _normalized(safe_cmd),
    ):
        headline = (
            "CONTROLLED-LAB-ONLY WARNING\n\n"
            "This command sends network traffic. Use it only on a network you own "
            "or have explicit permission to test."
        )
    else:
        headline = (
            "CONTROLLED-LAB-ONLY WARNING\n"
            "\n"
            "This is an offensive RF / attack command (deauth, jamming, brute "
            "force, or spam). Run it ONLY in an authorized, controlled lab "
            "environment, against devices you own or are explicitly permitted "
            "to test."
        )

    return (
        f"{headline}\n"
        "\n"
        f"Command:  {safe_cmd}\n"
        "\n"
        "By continuing you confirm that this operation is lawful in your "
        "jurisdiction and that you have authorization for the target. You are "
        "solely responsible for its use.\n"
        "\n"
        "Send this command?"
    )
