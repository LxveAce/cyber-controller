"""Cache each firmware release URL's latest tag, files and response time on disk. GitHub limits
unauthenticated requests from one address to sixty per hour. Pickers reuse answers younger
than PICKER_SECONDS. Flashing asks first. If GitHub is unavailable, both can use a cached
answer of any age and report why.

Every look at a firmware's builds asks GitHub for its latest release, and without a token
GitHub allows sixty requests an hour from one address. So each answer is kept, one file a
release address: the tag, the files the release lists, and when GitHub gave them. A newer
answer replaces the older.

A picker takes a kept answer that is younger than ``PICKER_SECONDS`` and sends nothing
(``asking``). A flash asks first. GitHub's answer is read here and nowhere else, and one that
names no release is refused.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import tempfile
import time
from contextlib import contextmanager
from typing import Callable, Iterator, NamedTuple, Optional

from src.core import kept_files

log = logging.getLogger(__name__)

_STORE = kept_files.Kept("releases", ".json")
#: How long a picker takes a kept answer and asks GitHub nothing. Thirty-five firmwares have a
#: list to pick from, and a computer without a token gets sixty requests an hour.
PICKER_SECONDS = 10 * 60

#: Why GitHub gave no release: it answered with something that is not one.
REFUSED = "refused"


class Answer(NamedTuple):
    """GitHub's answer for the latest release at an address."""

    address: str
    tag: str
    #: The files of the release, as GitHub lists them.
    assets: list
    #: When GitHub gave it, in seconds since the epoch.
    given: float


class NotAsked(Exception):
    """GitHub gave no release. ``why`` names the reason."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why

    def reason(self, firmware: str) -> str:
        """Why, in words for the person, of the firmware called *firmware*."""
        return f"GitHub's answer for {firmware} names no release."


#: How old a kept answer may be and still be taken without asking GitHub (``asking``).
_KEPT_YOUNGER_THAN: contextvars.ContextVar[float] = contextvars.ContextVar(
    "kept_younger_than", default=0.0)


@contextmanager
def asking(kept_younger_than: float) -> Iterator[None]:
    """While this lasts, a look at a release takes a kept answer that is younger than
    *kept_younger_than* seconds, and sends nothing. It holds for the thread that is in it."""
    token = _KEPT_YOUNGER_THAN.set(kept_younger_than)
    try:
        yield
    finally:
        _KEPT_YOUNGER_THAN.reset(token)


def latest(address: str, ask: Callable[[], bytes]) -> Answer:
    """GitHub's answer for the latest release at *address*. *ask* sends the request and gives
    the body of the answer. What GitHub gives is kept, in the place of the answer kept before.

    Inside ``asking`` a kept answer that is young enough is given instead, and *ask* is not
    called. Raises ``NotAsked`` for an answer that names no release."""
    now = time.time()
    young = _KEPT_YOUNGER_THAN.get()
    if young:
        kept = _kept(address)
        if kept is not None and 0 <= now - kept.given < young:
            return kept
    answer = _read(address, ask(), now)
    _keep(answer)
    return answer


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


def _kept(address: str) -> Optional[Answer]:
    """The answer kept for *address*, or None when none is kept that can be read as one."""
    try:
        with open(_path_of(address), encoding="utf-8") as f:
            data = json.load(f)
        kept = Answer(data["address"], data["tag"], data["assets"], data["given"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if (kept.address != address or not isinstance(kept.tag, str) or not kept.tag.strip()
            or not isinstance(kept.assets, list) or type(kept.given) not in (int, float)):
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
