"""Capture store — a thread-safe shared collection of captured handshakes / PMKIDs.

A direct structural mirror of :class:`src.core.cross_comm.TargetPool`: records are keyed by
:attr:`CaptureRecord.key` (``capture_type:bssid``), and adding a duplicate key upserts the existing
record (bumping ``times_seen`` / refreshing ``last_seen``) instead of spawning a duplicate row. An
:class:`~src.core.cross_comm.EventBus` broadcasts ``capture.added`` / ``capture.updated`` /
``capture.removed`` / ``capture.cracked`` so the Captures list fills
in live — exactly the way the Targets tab rides ``target.*``.

The list keeps ``MOST`` captures and refuses a new one past that. Given a file, it is read when
the store is made and written after every change, kept to the person's account since it holds
every recovered key. What the store cannot read is kept as it was and never written over, and
what it cannot save is said: :meth:`CaptureStore.state` gives both. A saved row that holds
another recovered key of a capture is kept as it was too, and shown on that capture, and so is
the key a new crack of the capture replaces.
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path

from src.core import install, kept_files
from src.core.cross_comm import EventBus
from src.models.capture import CaptureRecord

log = logging.getLogger(__name__)

#: How many captures the list keeps. A new capture past it is not kept.
MOST = 5000
FULL = (f"The capture list is full: it keeps {MOST:,} captures. New captures are not kept "
        "until some are deleted.")
UNREADABLE = ("The saved capture list could not be read. It was kept as {}, and a new list was "
              "started.")
NOT_OPENED = ("The saved capture list could not be opened, so nothing is written to it this run. "
              "The system said: {}.")
SAVE_FAILED = ("The capture list could not be saved. The system said: {}. Captures since then are "
               "kept until the app closes.")
NOT_SET_ASIDE = ("The saved capture list could not be read, and it could not be set aside, so "
                 "nothing is written to it this run. The system said: {}.")


def _said(error: OSError) -> str:
    """What the system said of *error*, without a path: its own words, or for an error that
    has none, what it was raised with or else its kind."""
    return error.strerror or str(error) or type(error).__name__


def _usable(row) -> CaptureRecord | None:
    """The capture a saved row holds, or None for a row this version cannot use."""
    try:
        rec = CaptureRecord.from_dict(row)
        if not isinstance(rec.bssid, str) or not isinstance(rec.capture_type, str):
            return None
        # A field of the wrong kind, such as a time that is no text, fails here and not in
        # every save after it.
        rec.to_dict()
    except (TypeError, ValueError, AttributeError):
        return None
    # A count that is no whole number fails here and not in the merge of every later report
    # of its network. One written with a point, as 3.0, is that number.
    if type(rec.times_seen) is float and rec.times_seen.is_integer():
        rec.times_seen = int(rec.times_seen)
    if type(rec.times_seen) is not int or rec.times_seen < 0:
        return None
    return rec


class CaptureStore:
    """Thread-safe shared store of captured handshakes/PMKIDs (mirrors :class:`TargetPool`)."""

    def __init__(self, bus: EventBus | None = None, persist_path: str | None = None) -> None:
        self._captures: dict[str, CaptureRecord] = {}
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()
        # The keys of new captures not kept because the list was full, each once however often
        # it was reported, and whether that was said since the list last had room.
        self._refused: set[str] = set()
        self._full_said = False
        # Rows of the saved file that could not be read: never shown, written back as they were.
        self._unread: list = []
        # Rows that hold another recovered key of a capture the list holds, by its key, from the
        # saved file or of a key a later crack replaced: shown on that capture and written back
        # as they were.
        self._other_keys: dict[str, list[dict]] = {}
        self._saved = True
        # What is said of the file that was read, and of the last save when it failed. The
        # second goes first, and is cleared by the next save that works.
        self._problem = ""
        self._save_problem = ""
        self.bus = bus or EventBus()
        # Opt-in durability: given a path, the library survives across sessions — loaded on
        # construction and rewritten atomically after every mutation. Left None (the default, and
        # what every isolated in-memory test uses) it stays purely in RAM, no disk touched.
        self._persist_path = persist_path or ""
        self._writing_in = ""
        if self._persist_path:
            self._load()
        if self._persist_path:
            self._keep_where_written()

    # ── Accessors ────────────────────────────────────────────────────

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._captures)

    def all(self) -> list[CaptureRecord]:
        """Return a snapshot of all captures."""
        with self._lock:
            return list(self._captures.values())

    def get(self, key: str) -> CaptureRecord | None:
        with self._lock:
            return self._captures.get(key)

    def other_keys(self, key: str) -> list[dict]:
        """The recovered keys of the saved rows of *key* that hold another one than its
        capture, each as its row has it with the network name of its row: one access point can
        carry several networks."""
        with self._lock:
            return [{"ssid": row.get("ssid", ""), "password": row.get("password", ""),
                     "password_hex": row.get("password_hex", "")}
                    for row in self._other_keys.get(key, [])]

    def rows_held_apart(self) -> list:
        """A copy of every saved row the list keeps and does not list: those that hold another
        recovered key of a capture, then those it cannot read."""
        with self._lock:
            return copy.deepcopy(
                [row for rows in self._other_keys.values() for row in rows] + self._unread)

    def state(self) -> dict:
        """What the list is: the captures it keeps and its limit, the new captures it did not
        keep, the rows of its file it could not read, the rows that hold another recovered key
        of a capture, whether its last save worked, and what the person has to know about its
        file, in words ("" when nothing)."""
        with self._lock:
            kept = len(self._captures)
            return {"kept": kept, "limit": MOST, "refused": len(self._refused),
                    "full": kept >= MOST,
                    "unread": len(self._unread),
                    "other_key_rows": sum(len(rows) for rows in self._other_keys.values()),
                    "saved": self._saved,
                    "problem": self._save_problem or self._problem}

    # ── Mutation ─────────────────────────────────────────────────────

    def add(self, record: CaptureRecord) -> bool | None:
        """Add a new capture, or merge a capture of a key the list holds into its record.

        Returns:
            True for a new capture, False for one merged in, and None for a new capture that
            was not kept because the list holds ``MOST`` already.
        """
        updated_payload: dict | None = None
        added_payload: dict | None = None
        say_it = False
        with self._lock:
            existing = self._captures.get(record.key)
            if existing is not None:
                existing.update_from(record)
                updated_payload = existing.to_dict()
            elif len(self._captures) >= MOST:
                self._refused.add(record.key)
                say_it, self._full_said = not self._full_said, True
            else:
                self._captures[record.key] = record
                self._full_said = False
                # Snapshot the added payload INSIDE the lock too: a concurrent same-key add() could
                # otherwise mutate this record (update_from) mid-serialization, tearing the payload.
                added_payload = record.to_dict()
        # Publish OUTSIDE the lock: the non-reentrant lock must not be held across callbacks, or a
        # subscriber that reads the store would deadlock the ingest thread (mirrors TargetPool.add).
        if updated_payload is not None:
            self.bus.publish("capture.updated", updated_payload)
            self.save()
            return False
        if added_payload is None:
            if say_it:
                log.warning(FULL)
                self.bus.publish("capture.refused", {"limit": MOST})
            return None
        self.bus.publish("capture.added", added_payload)
        self.save()
        return True

    def attach_file(self, key: str, pcap_path: str = "", hc22000_path: str = "") -> bool:
        """Attach the path a board said it wrote a capture to, to an existing record, WITHOUT
        counting a re-observation. The board's path is kept as text.

        A ``pcap_saved`` line is bookkeeping for a capture already logged, not a fresh sighting, so
        it must not bump ``times_seen`` the way a full :meth:`add` upsert would. Returns True if the
        key existed. Publishes ``capture.updated`` so the Captures list repaints with the path.
        """
        with self._lock:
            rec = self._captures.get(key)
            if rec is None:
                return False
            if pcap_path:
                rec.pcap_path = pcap_path
            if hc22000_path:
                rec.hc22000_path = hc22000_path
            payload = rec.to_dict()
        self.bus.publish("capture.updated", payload)
        self.save()
        return True

    def take(self, key: str) -> tuple[CaptureRecord, int, list] | None:
        """Take one capture out of the list with the saved rows of its other recovered keys,
        and give it, how many such rows went and the network names they were of, each once, or
        None for a key the list does not hold. The list in memory changes and nothing is
        written: :meth:`save` writes it, so a caller that holds a lock of its own for the
        removal saves after it lets go."""
        with self._lock:
            rec = self._captures.pop(key, None)
            if rec is None:
                return None
            rows = self._other_keys.pop(key, [])
        networks: list = []
        for row in rows:
            if row.get("ssid", "") not in networks:
                networks.append(row.get("ssid", ""))
        self.bus.publish("capture.removed", rec.to_dict())
        return rec, len(rows), networks

    def mark_cracked(self, key: str, password: str, detail: str = "", wordlist: str = "", *,
                     password_hex: str = "", ssid: str = "") -> bool:
        """Flip a capture to ``cracked`` with its recovered PSK and publish ``capture.cracked``.

        *password_hex* carries a recovered key that is not text, as its bytes in hex, and
        *password* is then empty. *ssid* is the network name the crack recovered the key for;
        the capture's own name when it says none. Returns True if the key was present. The
        crack slice calls this from its ``_on_done`` so a solved capture updates its row in
        place (rather than appending a duplicate). A key the capture held before is kept beside
        the new one, as a second key of the saved file is, under the name of the network it
        was recovered for, and a key is shown once.
        """
        with self._lock:
            rec = self._captures.get(key)
            if rec is None:
                return False
            recovered = (password, password_hex)
            if rec.crack_status == "cracked" and (rec.password, rec.password_hex) != recovered:
                self._other_keys.setdefault(key, []).append(
                    {**rec.to_dict(), "ssid": rec.cracked_ssid or rec.ssid})
            others = [row for row in self._other_keys.pop(key, [])
                      if (row.get("password", ""), row.get("password_hex", "")) != recovered]
            if others:
                self._other_keys[key] = others
            rec.crack_status = "cracked"
            rec.password = password
            rec.password_hex = password_hex
            rec.cracked_ssid = ssid or rec.ssid
            rec.crack_detail = detail
            if wordlist:
                rec.wordlist = wordlist
            payload = rec.to_dict()
        self.bus.publish("capture.cracked", payload)
        self.save()
        return True

    # ── Persistence (opt-in) ─────────────────────────────────────────

    def _load(self) -> None:
        """Read the saved list on construction. A file that is missing starts an empty list. A
        file that is not a list of rows is set aside before anything is written, and the list
        starts empty: a broken file never stops the app from capturing anew. A file the system
        will not let be read is not written to this run."""
        try:
            with open(self._persist_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except OSError as refused:
            self._stop_saving(NOT_OPENED.format(_said(refused)))
            return
        except ValueError:
            data = None
        if not isinstance(data, list):
            self._set_aside()
            return
        with self._lock:
            for index, d in enumerate(data):
                rec = _usable(d)
                held = None if rec is None else self._captures.get(rec.key)
                # A capture keeps one recovered key, so a second one is not merged away.
                second = (held is not None and held.crack_status == rec.crack_status == "cracked"
                          and (held.password, held.password_hex)
                          != (rec.password, rec.password_hex))
                if rec is None or second:
                    log.warning("Holding apart capture row %d in %s, %s", index,
                                self._persist_path, "which holds a second recovered key"
                                if second else "which cannot be read")
                    if second:
                        self._other_keys.setdefault(rec.key, []).append(d)
                    else:
                        self._unread.append(d)
                    continue
                if held is not None:
                    # Rows of one key are one capture, merged as a capture is merged into one
                    # the list holds. The row with a recovered key takes the other in, so the
                    # key is not lost.
                    if rec.crack_status == "cracked" and held.crack_status != "cracked":
                        held, rec = rec, held
                    held.update_from(rec)
                    rec = held
                self._captures[rec.key] = rec

    def _set_aside(self) -> None:
        """Move the file that could not be read to a name of its own in the same folder, one no
        file has, and keep it to the person's account. A file that cannot be moved is not
        written to this run."""
        root, ending = os.path.splitext(self._persist_path)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        aside, count = f"{root}.unreadable-{stamp}{ending}", 1
        try:
            while os.path.lexists(aside):
                count += 1
                aside = f"{root}.unreadable-{stamp}-{count}{ending}"
            os.rename(self._persist_path, aside)
        except OSError as refused:
            self._stop_saving(NOT_SET_ASIDE.format(_said(refused)))
            return
        kept_files.secure_file(aside)
        self._problem = UNREADABLE.format(os.path.basename(aside))

    def _stop_saving(self, problem: str) -> None:
        """Keep the list in memory for this run and write nothing to its file."""
        self._persist_path = ""
        self._saved = False
        self._problem = problem

    def _keep_where_written(self) -> None:
        """Make the folder the list is written in before it takes its place, kept to the
        person's account, once a run. The list holds every recovered key, and a file made there
        is the person's from its first byte. In the app's own folder that is the folder itself.
        A folder the person named keeps the rights they gave it, so the list is written in a
        folder of its own inside it: a file that is moved keeps its rights."""
        folder = os.path.dirname(os.path.abspath(self._persist_path))
        if not Path(folder).resolve().is_relative_to(install.config_dir().resolve()):
            folder = os.path.splitext(os.path.abspath(self._persist_path))[0] + ".saving"
        self._writing_in = folder
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError:
            return  # the first save fails there and says what the system said
        kept_files.secure_dir(folder)

    def save(self) -> None:
        """Rewrite the whole library to disk atomically (temp file + os.replace). No-op when
        persistence is off. A write failure never breaks a live capture: the list in memory is
        kept for the run, and the failure is said once, when the list stops being saved. A
        save starts no program."""
        if not self._persist_path:
            return
        said = ""
        with self._save_lock:
            with self._lock:
                payload = ([r.to_dict() for r in self._captures.values()]
                           + [row for rows in self._other_keys.values() for row in rows]
                           + self._unread)
            tmp = ""
            try:
                fd, tmp = tempfile.mkstemp(
                    dir=self._writing_in, prefix=os.path.basename(self._persist_path) + ".",
                    suffix=".tmp")
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(payload, f, indent=2)
                os.replace(tmp, self._persist_path)
            except OSError as failed:
                if tmp:
                    with contextlib.suppress(OSError):
                        os.remove(tmp)
                problem = SAVE_FAILED.format(_said(failed))
                with self._lock:
                    first, self._saved, self._save_problem = self._saved, False, problem
                if first:
                    log.warning("The capture list could not be saved to %s: %s",
                                self._persist_path, _said(failed))
                    said = problem
            else:
                with self._lock:
                    self._saved, self._save_problem = True, ""
        # Published once the save lock is let go: a subscriber that changes the list saves it.
        if said:
            self.bus.publish("capture.save_failed", {"problem": said})
