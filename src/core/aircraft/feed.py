"""Read a local decoder or supervise one receiver until the last reader leaves."""

import http.client
import json
import time
from pathlib import Path
from uuid import uuid4

from src.core import install
from src.core.field import codec
from src.core.field.files import BoundedTable
from src.core.sdr import discovery, programs, runner
from src.core.sdr.owner import Busy

from . import modes


_LIMIT = 16 * 1024 * 1024
_FOLDERS = ("/run/readsb", "/run/adsb", "/run/dump1090-fa", "/run/dump1090-mutability")
_HTTP = ((8080, "/data/aircraft.json"), (80, "/tar1090/data/aircraft.json"),
         (80, "/dump1090-fa/data/aircraft.json"), (80, "/dump1090/data/aircraft.json"))
_PROGRAMS = ("readsb", "dump1090", "dump1090-fa", "rtl_adsb")
SOURCES = ("auto", "external", "file", "http", "readsb", "dump1090", "rtl_adsb")


def _document(data):
    try:
        doc = json.loads(data.decode("utf-8", "replace"))
        if not isinstance(doc, dict) or not isinstance(doc.get("aircraft"), list):
            return None
        if time.time() - codec.epoch(doc.get("now")) <= 30:
            return doc
    except (ValueError, RecursionError):
        pass
    return None


def read_json(folder):
    path = Path(folder) / "aircraft.json"
    try:
        if path.is_file() and path.stat().st_size <= _LIMIT:
            with path.open("rb") as stream:
                return _document(stream.read(_LIMIT))
    except (OSError, ValueError):
        pass
    return None


def _loopback(port, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        conn.request("GET", path)
        with conn.getresponse() as response:
            if response.status == 200 and (response.length or 0) <= _LIMIT:
                data = response.read(_LIMIT)
                if len(data) < _LIMIT or response.length == 0:
                    return _document(data)
    except (OSError, http.client.HTTPException, ValueError):
        pass
    finally:
        conn.close()
    return None


def _external(source, folder):
    if source in ("auto", "external", "file"):
        if isinstance(folder, (str, Path)) and folder and not Path(folder).as_posix().startswith("//"):
            yield read_json, (folder,)
        for path in _FOLDERS:
            yield read_json, (path,)
    if source in ("auto", "external", "http"):
        for endpoint in _HTTP:
            yield _loopback, endpoint


def _command(program, index, folder, fix, settings):
    if program.name == "rtl_adsb":
        return [program.path, "-d", str(index), "-S"]
    if program.name == "readsb":
        argv = [program.path, "--device-type", "rtlsdr", "--device", str(index),
                "--gain", "auto", "--quiet"]
    else:
        argv = [program.path, "--device-index", str(index), "--quiet"]
    maximum = settings.get("max_range_km", 300)
    if type(maximum) is not int or not 1 <= maximum <= 600:
        maximum = 300
    argv.extend(["--write-json", str(folder), "--write-json-every", "2",
                 "--max-range", str(maximum)])
    if fix:
        argv.extend(["--lat", f"{fix.lat:.4f}", "--lon", f"{fix.lon:.4f}"])
    return argv


_ERRORS = (
    ("driver", ("kernel driver is active", "active kernel driver", "dvb_usb")),
    ("busy", ("claim interface", "claim_interface", "resource busy", "error -6")),
    ("denied", ("access denied", "insufficient permissions", "permission denied", "error -3")),
    ("no_dongle", ("no supported devices", "no devices found", "no device found")),
)


class _Raw:
    def __init__(self):
        self.decoder = modes.Decoder()
        self.deltas = BoundedTable(4000, lambda row: (row["time"],))

    def read(self, chunk, now, fix):
        frames = self.decoder.feed(chunk, now, fix)
        if not frames:
            return [], []
        # Decoder reports omit the height difference carried by velocity messages.
        for frame in frames:
            if len(frame) == 28 and int(frame[8:10], 16) >> 3 == 19:
                msg = modes.decode(frame, now)
                if msg and msg.geom_delta is not None:
                    self.deltas.put(msg.icao, dict(time=now, delta=msg.geom_delta))
        reports = self.decoder.reports(now)
        for report in reports:
            height = self.deltas.get(report["hex"].upper())
            if height and now - height["time"] <= 300:
                report["geom_delta"] = height["delta"]
        return reports, frames


class Feed:
    def __init__(self, owner, position, settings, stop, on_batch, on_state):
        self.owner = owner
        self.position = position
        self.settings = settings
        self.stop = stop
        self.on_batch = on_batch
        self.on_state = on_state
        self._last = None

    def _accept(self, source, doc):
        stamp = doc["now"]
        if self._last != stamp:
            self._last = stamp
            self.on_batch(source, min(time.time(), stamp), doc["aircraft"], [])

    def _borrow(self, source):
        for read, args in _external(source, self.settings.get("json_dir")):
            if self.stop.is_set():
                break
            doc = read(*args)
            if doc is None:
                continue
            self.on_state("system", "external")
            while doc is not None and not self.stop.is_set():
                self._accept("external", doc)
                if self.stop.wait(2):
                    break
                doc = read(*args)
            return True
        return False

    def _child(self, program, receiver, claim):
        source = program.name.removesuffix("-fa")
        folder = None
        decoder = None
        if source == "rtl_adsb":
            decoder = _Raw()
        else:
            folder = install.sdr_dir() / f"aircraft-{uuid4().hex}"
            folder.mkdir(mode=0o700)
        fix = self.position.current()
        argv = _command(program, receiver.index, folder, fix, self.settings)
        next_poll = time.monotonic() + 0.5
        failures = set()
        restart = False
        self._last = None

        def diagnostic(line):
            words = line.lower()
            for reason, phrases in _ERRORS:
                if any(p in words for p in phrases):
                    failures.add(reason)

        def raw(chunk):
            now = time.time()
            reports, frames = decoder.read(chunk, now, self.position.current())
            if frames:
                self.on_batch(source, now, reports, frames)

        def poll_json_and_check_cancel():
            nonlocal next_poll, restart
            if self.stop.is_set() or claim.cancel.is_set():
                return True
            if folder and time.monotonic() >= next_poll:
                next_poll = time.monotonic() + 2
                if doc := read_json(folder):
                    self._accept(source, doc)
                restart = fix is None and self.position.current() is not None
            return restart

        self.on_state("running", source, receiver.id)
        end = runner.run_program(argv, on_line=diagnostic, on_bytes=raw if decoder else None,
                                 should_cancel=poll_json_and_check_cancel)
        if not end.seen_gone:
            self.stop.set()
            return "unconfirmed"
        if folder and (doc := read_json(folder)):
            self._accept(source, doc)
        if restart:
            return "restart"
        return next((key for key, _ in _ERRORS if key in failures), "failed")

    def _receive(self, source, receiver_id):
        receivers = [r for r in discovery.list_receivers() if r.kind == "rtlsdr"
                     and (not receiver_id or r.id == receiver_id)]
        if not receivers:
            return "no_dongle"
        receiver = next((r for r in receivers if not self.owner.owner_of(r.id)), None)
        if receiver is None:
            return "busy"
        failure = "no_tools"
        for name in _PROGRAMS:
            if source not in ("auto", name.removesuffix("-fa")):
                continue
            if self.stop.is_set():
                break
            program = programs.find(name)
            if not program or self.stop.is_set():
                continue
            try:
                claim = self.owner.claim(receiver.id, "aircraft")
            except Busy:
                return "busy"
            try:
                failure = self._child(program, receiver, claim)
            finally:
                if failure != "unconfirmed":
                    self.owner.release(claim)
            if claim.cancel.is_set():
                self.stop.set()
            if failure != "failed" or self._last is not None:
                break
        return failure

    def run(self, source, receiver_id, driving):
        while not self.stop.is_set():
            if self._borrow(source):
                continue
            if self.stop.is_set():
                return
            if source in ("external", "file", "http"):
                reason = "unavailable"
            else:
                reason = self._receive(source, receiver_id)
            if reason == "restart":
                continue
            if reason == "unconfirmed" or not self.stop.is_set():
                self.on_state(reason, source)
            delay = 4 if reason in ("no_dongle", "unavailable") else 30 if driving() else 10
            self.stop.wait(delay)
