"""What GitHub said the latest release of a firmware is, kept on disk.

Every look at a firmware's builds asks GitHub for its latest release, and without a token
GitHub allows sixty requests an hour from one address. So each answer is kept, one file a
release address: the tag, the files the release lists, and when GitHub gave them. A newer
answer replaces the older.

A picker takes a kept answer that is younger than ``PICKER_SECONDS`` and sends nothing
(``asking``). A flash asks first. Where GitHub cannot be asked, both go on from the kept
answer, whatever its age, and are told why GitHub was not asked. GitHub's answer is read here
and nowhere else, and one that names no release is refused.

Why GitHub gave no release has a name (``NotAsked``). A limit is told from a network that does
not answer by the status and the headers GitHub's docs give, and while the time it names lasts
this run of the app sends GitHub's API nothing: GitHub may ban a caller that goes on asking.
"""

from __future__ import annotations

import contextvars
import datetime
import email.utils
import http.client
import json
import logging
import os
import tempfile
import time
import urllib.error
from contextlib import contextmanager
from typing import Callable, Iterator, NamedTuple, Optional

from src.core import downloads, kept_files

log = logging.getLogger(__name__)

_STORE = kept_files.Kept("releases", ".json")
#: How long a picker takes a kept answer and asks GitHub nothing. Thirty-five firmwares have a
#: list to pick from, and a computer without a token gets sixty requests an hour.
PICKER_SECONDS = 10 * 60

#: Why GitHub was not asked, or gave no release. The first three are that GitHub cannot be
#: asked: it allows no more requests, it cannot be reached, or it cannot answer.
LIMIT, NO_NETWORK, SERVER = "limit", "no network", "server"
#: GitHub has no release there, refused the request, or answered with what names none.
NO_RELEASE, REFUSED = "no release", "refused"
#: The profile does not find its builds in what GitHub gave, or says no address to ask.
PROFILE = "profile"
CANNOT_BE_ASKED = frozenset((LIMIT, NO_NETWORK, SERVER))
#: The least a limit holds: GitHub asks for a minute where it names no time, and a time it
#: names can have gone by already.
_LEAST_WAIT_SECONDS = 60
#: The longest a limit holds. GitHub counts its requests in an hour, so a time that is further
#: away is none GitHub meant.
_LONGEST_WAIT_SECONDS = 3600
#: Until when this run sends GitHub's API nothing, in seconds since the epoch, and the end of
#: the limit as GitHub named it, or None where that is not known.
_held_until = 0.0
_held_named: Optional[float] = None
#: The first time an answer can have been kept, in seconds since the epoch: none was kept before
#: the store of answers was made, and an earlier time is none the app noted.
_FIRST_KEPT = 1_767_225_600


class Answer(NamedTuple):
    """GitHub's answer for the latest release at an address."""

    address: str
    tag: str
    #: The files of the release, as GitHub lists them.
    assets: list
    #: When GitHub gave it, in seconds since the epoch.
    given: float


def _at(when: float) -> str:
    """*when* as a clock of this computer shows it."""
    return datetime.datetime.fromtimestamp(when).strftime("%H:%M")


def given_at(given: float) -> str:
    """When an answer was *given*, for a sentence: "at 13:20" today, and with its day before."""
    day = datetime.datetime.fromtimestamp(given).date()
    if day == datetime.datetime.fromtimestamp(time.time()).date():
        return f"at {_at(given)}"
    return f"on {day:%Y-%m-%d} at {_at(given)}"


def iso(when: float) -> str:
    """*when*, in seconds since the epoch, in ISO 8601 and UTC."""
    return datetime.datetime.fromtimestamp(when, datetime.timezone.utc).isoformat(
        timespec="seconds")


#: What a person can do, after what is said of GitHub.
_ADVICE = {NO_NETWORK: " Check the connection and flash again.", SERVER: " Try again later."}


class NotAsked(Exception):
    """GitHub was not asked for a release, or gave none. ``why`` names the reason, one of the
    names above. *said* is the system's reason for a network that did not answer, the words of
    a download that was refused, or what a profile does not find. *status* is GitHub's, and
    *until* is the end of a limit, or None where it is not known."""

    def __init__(self, why: str, said: str = "", status: Optional[int] = None,
                 until: Optional[float] = None) -> None:
        super().__init__(why, said, status)
        self.why, self.said, self.status, self.until = why, said, status, until

    @property
    def wait_until(self) -> str:
        """The end of a limit in ISO 8601 and UTC, and else nothing."""
        return "" if self.until is None else iso(self.until)

    def fact(self) -> str:
        """What is so of GitHub, where it cannot be asked."""
        if self.why == LIMIT:
            until = ("for now. The app asks again in a minute" if self.until is None
                     else f"until {_at(self.until)}")
            return (f"GitHub takes no more requests from this computer {until}. Without a GitHub "
                    "token it allows 60 an hour.")
        if self.why == NO_NETWORK:
            return f"GitHub could not be reached. The system said: {self.said}."
        return f"GitHub could not answer just now (HTTP {self.status})."

    def reason(self, firmware: str) -> str:
        """Why, in words for the person, of the firmware called *firmware*."""
        if self.why in CANNOT_BE_ASKED:
            return self.fact() + _ADVICE.get(self.why, "")
        if self.why == NO_RELEASE:
            return (f"GitHub has no release of {firmware} at its address. The repository may be "
                    "private, or the release gone.")
        if self.why == PROFILE:
            return (f"The profile of {firmware} cannot find its builds: {self.said}. That is a "
                    "fault of the app, not of the board.")
        if self.said:
            return self.said
        if self.status is not None:
            return f"GitHub refused to give the latest release of {firmware} (HTTP {self.status})."
        return f"GitHub's answer for {firmware} names no release."


def why_no_release(exc: Exception) -> NotAsked:
    """Why a look at a firmware's latest release gave none: GitHub's, by its name, or the
    profile's, which is anything else."""
    if isinstance(exc, NotAsked):
        return exc
    return NotAsked(PROFILE, said=str(exc))


def _seconds(text) -> Optional[int]:
    """A header's whole number of seconds, or None when it holds none."""
    text = text or ""
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 10 else None


def _sent_at(headers) -> Optional[float]:
    """When the answer with *headers* was sent, by the clock of the server that sent it, in
    seconds since the epoch: its ``Date``, which HTTP gives in GMT. None where it gives none
    that can be read."""
    try:
        sent = email.utils.parsedate_to_datetime(headers.get("Date"))
    except ValueError:
        return None
    return sent.replace(tzinfo=sent.tzinfo or datetime.timezone.utc).timestamp()


def _until(headers, now: float) -> Optional[float]:
    """Until when GitHub asks not to be asked, by the headers of its refusal as its docs give
    them, on this computer's clock at *now*: ``Retry-After`` seconds, and where none remain the
    wait to ``X-RateLimit-Reset`` from the time GitHub sent its answer, both by GitHub's own
    clock. Where it names both, the later. It is a minute where it names neither, and it is a
    minute at least and an hour at most.

    None where the end is not known: a reset with no time it was sent that can be read, and no
    wait in seconds. This computer's clock can be wrong by hours, so a reset is never held
    against it."""
    waits = [_LEAST_WAIT_SECONDS]
    retry = _seconds(headers.get("Retry-After"))
    if retry is not None:
        waits.append(retry)
    reset = _seconds(headers.get("X-RateLimit-Reset"))
    if headers.get("X-RateLimit-Remaining") == "0" and reset is not None:
        sent = _sent_at(headers)
        if sent is not None:
            waits.append(reset - sent)
        elif retry is None:
            return None
    return now + min(max(waits), _LONGEST_WAIT_SECONDS)


def _refusal(status: int, headers, now: float) -> NotAsked:
    """GitHub's refusal with *status* and *headers*, by its name. GitHub limits with 429, or with
    403 and no requests remaining or a time to wait (``update_checker`` holds the same rule)."""
    if status == 429 or status == 403 and (
            headers.get("X-RateLimit-Remaining") == "0" or headers.get("Retry-After")):
        return NotAsked(LIMIT, until=_until(headers, now))
    if status == 404:
        return NotAsked(NO_RELEASE)
    if 500 <= status <= 599:
        return NotAsked(SERVER, status=status)
    return NotAsked(REFUSED, status=status)


def _system_said(reason) -> str:
    return reason.strerror if isinstance(reason, OSError) and reason.strerror else str(reason)


def not_asked_for(exc: BaseException) -> Optional[NotAsked]:
    """Why a request to GitHub that raised *exc* gave nothing, by its name. None for what is no
    answer of GitHub and no failure of the way to it."""
    if isinstance(exc, urllib.error.HTTPError):
        return _refusal(exc.code, exc.headers, time.time())
    if isinstance(exc, downloads.Refused):
        return NotAsked(REFUSED, said=str(exc).removeprefix("Nothing was written. "))
    if isinstance(exc, urllib.error.URLError):
        return NotAsked(NO_NETWORK, said=_system_said(exc.reason))
    if isinstance(exc, (OSError, http.client.HTTPException)):
        return NotAsked(NO_NETWORK, said=_system_said(exc))
    return None


class Asked:
    """What a look at a release came to, inside ``asking``."""

    def __init__(self, kept_younger_than: float) -> None:
        #: How old a kept answer may be and still be taken without asking GitHub.
        self.kept_younger_than = kept_younger_than
        #: The answer the builds came from: GitHub's now, or a kept one.
        self.answer: Optional[Answer] = None
        #: Why GitHub was not asked, where it was not. The answer is then a kept one.
        self.not_asked: Optional[NotAsked] = None


_ASKING: contextvars.ContextVar[Optional[Asked]] = contextvars.ContextVar("asking", default=None)


@contextmanager
def asking(kept_younger_than: float = 0.0) -> Iterator[Asked]:
    """While this lasts, a look at a release takes a kept answer that is younger than
    *kept_younger_than* seconds, and sends nothing. Where GitHub cannot be asked it takes the
    kept answer, whatever its age, and the ``Asked`` it yields says why GitHub was not asked.
    It holds for the thread that is in it."""
    asked = Asked(kept_younger_than)
    token = _ASKING.set(asked)
    try:
        yield asked
    finally:
        _ASKING.reset(token)


def latest(address: str, ask: Callable[[], bytes]) -> Answer:
    """GitHub's answer for the latest release at *address*. *ask* sends the request and gives
    the body of the answer. What GitHub gives is kept, in the place of the answer kept before.

    Inside ``asking`` a kept answer that is young enough is given instead, and *ask* is not
    called. There the kept answer is given too where GitHub cannot be asked. Raises
    ``NotAsked`` for an answer that names no release, and for a request that GitHub or the way
    to it did not answer, where no answer stands in."""
    now = time.time()
    asked = _ASKING.get()
    kept = None if asked is None else _kept(address, now)
    if kept is not None and now - kept.given < asked.kept_younger_than:
        asked.answer = kept
        return kept
    try:
        answer = _read(address, _asked(ask, now), now)
    except NotAsked as not_asked:
        if asked is None:
            raise
        asked.not_asked = not_asked
        if kept is None or not_asked.why not in CANNOT_BE_ASKED:
            raise
        asked.answer = kept
        return kept
    _keep(answer)
    if asked is not None:
        asked.answer = answer
    return answer


def _asked(ask: Callable[[], bytes], now: float) -> bytes:
    """What *ask* gives at *now*. While a limit holds nothing is sent. A refusal that is a
    limit holds until the time it names, and for a minute where that is not known."""
    global _held_until, _held_named
    if now < _held_until:
        raise NotAsked(LIMIT, until=_held_named)
    try:
        return ask()
    except Exception as exc:
        not_asked = not_asked_for(exc)
        if not_asked is None:
            raise
        if not_asked.why == LIMIT:
            _held_named = not_asked.until
            _held_until = now + _LEAST_WAIT_SECONDS if _held_named is None else _held_named
        raise not_asked from exc


def _read(address: str, body: bytes, now: float) -> Answer:
    """GitHub's *body* for the release at *address*, read as an answer given at *now*."""
    try:
        data = json.loads(body)
    except ValueError:
        raise NotAsked(REFUSED) from None
    if not isinstance(data, dict):
        # /releases (plural) gives a list. The profile's address is the fault, not GitHub.
        raise ValueError(
            f"expected a single release object but {address} returned a "
            f"{type(data).__name__}; the api_url likely points at /releases (a list) "
            "instead of /releases/latest or /releases/tags/<tag>")
    tag, assets = data.get("tag_name"), data.get("assets", [])
    if not isinstance(tag, str) or not tag.strip() or not isinstance(assets, list):
        raise NotAsked(REFUSED)
    return Answer(address, tag, assets, now)


def _path_of(address: str) -> str:
    """Where the answer for *address* is kept: a name made of the address."""
    return os.path.join(_STORE.folder(),
                        kept_files.safe_name(address.split("://", 1)[-1]) + _STORE.ending)


def _kept(address: str, now: float) -> Optional[Answer]:
    """The answer kept for *address*, or None when none is kept that can be read as one. One
    whose time is no time the app can have kept it at, by *now*, is none: not a number, later
    than now, or before the first answer was kept."""
    try:
        with open(_path_of(address), encoding="utf-8") as f:
            data = json.load(f)
        kept = Answer(data["address"], data["tag"], data["assets"], data["given"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if (kept.address != address or not isinstance(kept.tag, str) or not kept.tag.strip()
            or not isinstance(kept.assets, list) or type(kept.given) not in (int, float)
            or not _FIRST_KEPT <= kept.given <= now):
        return None
    return kept


def _keep(answer: Answer) -> None:
    """Keep *answer* in the place of the one kept for its address. It is written whole under
    another name first, so that nobody reads half of it. An answer that cannot be kept is
    still the answer: the next look asks again."""
    part = ""
    try:
        path = _path_of(answer.address)
        handle, part = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".part")
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            json.dump(answer._asdict(), f)
        os.replace(part, path)
    except OSError as exc:
        if part:
            try:
                os.remove(part)
            except OSError:
                pass
        log.warning("GitHub's answer for a release could not be kept: %s", exc.strerror)
