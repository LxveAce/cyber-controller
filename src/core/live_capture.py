"""Receive from a single local adapter. Only the reader thread owns the pcap handle."""

import ctypes as c
import hashlib
import json
import logging
import os
import re
import socket
import sys
from collections import deque
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from io import BytesIO
from ipaddress import ip_address, ip_network
from pathlib import Path
from secrets import token_hex
from threading import Event, Lock, Thread
from time import time

from . import install, safety, stop_gate
from .stop_order import Admission
from .toolkit.classic_file import ClassicFile, ClassicHeader, ClassicRecord

log = logging.getLogger(__name__)

FILE_SIZE = 2 * 1024 * 1024
FILE_COUNT = 4
FRAME_NAMES = tuple(f"frames-{i}.pcap" for i in range(1, FILE_COUNT + 1))
INDEX_LIMIT = 4096
RUN_LIMIT = 32
SNAPLEN = 65535
MISSING = "Install Npcap on Windows or libpcap on this computer to list capture interfaces."


class Unavailable(Exception):
    pass


class Busy(Exception):
    pass


@dataclass(frozen=True)
class Interface:
    name: bytes
    label: str

    @property
    def id(self):
        return hashlib.sha256(self.name + b"\0" + self.label.encode()).hexdigest()


def capture_filter(text):
    """Accept complete numeric pcap primitives without host or service lookups."""
    invalid = Unavailable("Use protocols, numeric hosts, networks or ports joined by and/or/not.")
    if not text.isascii() or len(text) > 1024:
        raise invalid
    tokens = re.findall(r"[()]|[^()\s]+", text.lower())
    if not tokens:
        return ""
    if len(tokens) > 128:
        raise invalid
    words = iter(tokens)
    token = next(words)

    def take():
        nonlocal token
        word = token
        token = next(words, "")
        return word

    def primitive():
        protocol = take() if token in ("ip", "ip6", "tcp", "udp", "arp", "icmp", "icmp6") else ""
        if protocol and token in ("", "and", "or", ")"):
            return
        if token in ("src", "dst"):
            take()
        kind, value = take(), take()
        if kind in ("host", "net"):
            if "%" in value:
                raise invalid
            try:
                if kind == "host":
                    ip_address(value)
                else:
                    if not re.fullmatch(r"[0-9a-f:.]+/(0|[1-9][0-9]{0,2})", value):
                        raise invalid
                    ip_network(value)
            except ValueError:
                raise invalid from None
        elif kind in ("port", "portrange") and protocol in ("", "tcp", "udp"):
            ports = value.split("-")
            if (len(ports) != (2 if kind == "portrange" else 1)
                    or any(not re.fullmatch(r"[1-9][0-9]{0,4}", p) for p in ports)
                    or not int(ports[0]) <= int(ports[-1]) <= 65535):
                raise invalid
        else:
            raise invalid

    def expression(depth):
        while True:
            while token == "not":
                take()
            if token == "(":
                if depth >= 16:
                    raise invalid
                take()
                expression(depth + 1)
                if take() != ")":
                    raise invalid
            else:
                primitive()
            if token not in ("and", "or"):
                return
            take()

    expression(0)
    if token:
        raise invalid
    return " ".join(tokens).replace("( ", "(").replace(" )", ")")


class _Device(c.Structure):
    pass


_Device._fields_ = [("next", c.POINTER(_Device)), ("name", c.c_char_p),
                    ("description", c.c_char_p), ("addresses", c.c_void_p), ("flags", c.c_uint)]


class _Header(c.Structure):
    _fields_ = [("sec", c.c_long), ("usec", c.c_long), ("size", c.c_uint), ("wire", c.c_uint)]


class _Program(c.Structure):
    _fields_ = [("length", c.c_uint), ("instructions", c.c_void_p)]


def _library():
    if sys.platform == "win32":
        name = Path(os.environ["SystemRoot"]) / "System32/Npcap/wpcap.dll"
    elif sys.platform == "darwin":
        name = "/usr/lib/libpcap.A.dylib"
    else:
        name = "libpcap.so.0.8"
    try:
        try:
            lib = c.CDLL(str(name))
        except OSError:
            if sys.platform != "linux":
                raise
            lib = c.CDLL("libpcap.so.1")
        ptr, integer, string = c.c_void_p, c.c_int, c.c_char_p
        for entry, result, args in (
            ("findalldevs", integer, [c.POINTER(c.POINTER(_Device)), string]),
            ("freealldevs", None, [c.POINTER(_Device)]),
            ("open_live", ptr, [string, integer, integer, integer, string]),
            ("close", None, [ptr]), ("datalink", integer, [ptr]),
            ("setnonblock", integer, [ptr, integer, string]),
            ("compile", integer, [ptr, c.POINTER(_Program), string, integer, c.c_uint]),
            ("setfilter", integer, [ptr, c.POINTER(_Program)]),
            ("freecode", None, [c.POINTER(_Program)]),
            ("next_ex", integer, [ptr, c.POINTER(c.POINTER(_Header)), c.POINTER(ptr)]),
            ("stats", integer, [ptr, ptr]),
        ):
            function = getattr(lib, "pcap_" + entry)
            function.argtypes, function.restype = args, result
        return lib
    except (OSError, AttributeError):
        raise Unavailable(MISSING) from None


class Pcap:
    def interfaces(self):
        lib = _library()
        if sys.platform != "win32":
            try:
                local = {os.fsencode(name) for _, name in socket.if_nameindex()}
            except OSError:
                raise Unavailable("Cannot list local network interfaces.") from None
        head, error = c.POINTER(_Device)(), c.create_string_buffer(256)
        if lib.pcap_findalldevs(c.byref(head), error):
            raise Unavailable("Cannot list interfaces. Check local capture permissions.")
        result = []
        try:
            item = head
            while item:
                device = item.contents
                item = device.next
                name = device.name
                if not name or b"://" in name:
                    continue
                if sys.platform == "win32":
                    if not name.startswith(b"\\Device\\NPF_"):
                        continue
                elif name not in local:
                    continue
                label = (device.description or name).decode(errors="replace")
                result.append(Interface(name, label))
        finally:
            if head:
                lib.pcap_freealldevs(head)
        return result

    @contextmanager
    def open(self, interface, expression):
        lib = _library()
        error = c.create_string_buffer(256)
        handle = lib.pcap_open_live(interface.name, SNAPLEN, 0, 50, error)
        if not handle:
            raise Unavailable("Cannot open this interface. Check capture permissions.")
        try:
            link = lib.pcap_datalink(handle)
            if link < 0 or lib.pcap_setnonblock(handle, 1, error):
                raise Unavailable("This interface cannot provide nonblocking capture.")
            if expression:
                program = _Program()
                if lib.pcap_compile(handle, c.byref(program), expression.encode(), 1, 0xffffffff):
                    raise Unavailable("The capture filter is invalid on this interface.")
                try:
                    if lib.pcap_setfilter(handle, c.byref(program)):
                        raise Unavailable("The interface refused the capture filter.")
                finally:
                    lib.pcap_freecode(c.byref(program))
            # DLT_RAW differs from the on-disk LINKTYPE_RAW on Linux and Windows.
            yield _Reader(lib, handle, 101 if link == 12 else link)
        finally:
            lib.pcap_close(handle)


@dataclass
class _Reader:
    lib: object
    handle: int
    link: int

    def read(self):
        header, payload = c.POINTER(_Header)(), c.c_void_p()
        records = []
        for _ in range(64):
            code = self.lib.pcap_next_ex(self.handle, c.byref(header), c.byref(payload))
            if code == 0:
                break
            if code != 1:
                if records:
                    break
                raise Unavailable("The interface stopped supplying frames.")
            h = header.contents
            if h.size > min(SNAPLEN, h.wire) or not payload.value:
                raise Unavailable("The capture driver returned an invalid frame.")
            records.append(ClassicRecord((h.sec * 1_000_000 + h.usec) * 1000,
                                         c.string_at(payload, h.size), h.wire, self.link))
        # pcap_stat has extra platform fields after ps_recv, ps_drop and ps_ifdrop.
        stats = (c.c_uint * 16)()
        dropped = None if self.lib.pcap_stats(self.handle, stats) else stats[1]
        return records, dropped


class _Ring:
    """Only reuse slots created exclusively for this run, through their original handles."""

    def __init__(self, recording, size, count, stack):
        self.recording = recording
        self.folder, self.size, self.count = recording.folder, size, count
        self.stack = stack
        self.files = {}
        self.frames = 0
        self.expired = 0
        self.current = None

    def rotate(self):
        if not self.files:
            self.folder.mkdir(mode=0o700)
            self.recording.write_index()
        if len(self.files) == self.count:
            name = next(iter(self.files))
            stream, frames, _ = self.files.pop(name)
            self.expired += frames
            stream.seek(0)
            stream.truncate()
        else:
            name = FRAME_NAMES[len(self.files)]
            stream = self.stack.enter_context((self.folder / name).open("xb"))
        self.current = stream
        self.frames = 0
        self.digest = hashlib.sha256()
        self.files[name] = (stream, 0, self.digest)

    def write(self, records):
        start = 0
        while start < len(records):
            if (not self.current or self.frames == 32768
                    or self.current.tell() + 16 + len(records[start].data) > self.size):
                self.rotate()
            size = self.current.tell() or 24
            end = start
            while end < len(records) and self.frames + end - start < 32768:
                size += 16 + len(records[end].data)
                if size > self.size:
                    break
                end += 1
            batch = BytesIO()
            header = ClassicHeader("little", "ns", SNAPLEN, records[start].link_type)
            ClassicFile.write(batch, header, records[start:end])
            data = batch.getbuffer()[24 if self.frames else 0:]
            self.current.write(data)
            self.current.flush()
            self.digest.update(data)
            self.frames += end - start
            self.files[Path(self.current.name).name] = (self.current, self.frames, self.digest)
            yield records[start:end]
            start = end


def _owner(user):
    return hashlib.sha256(user.encode()).hexdigest()


def _regular(path):
    return not path.is_symlink() and not path.is_junction() and path.is_file()


@dataclass(frozen=True)
class Recording:
    folder: Path
    owner: str | None
    created: int
    files: dict[str, str]
    recovered: bool = False
    remnants: dict[str, str] = field(default_factory=dict)

    def write_index(self):
        pending = self.folder / "recording.tmp"
        with pending.open("xb") as index_file:
            index_file.write(self.encode())
            index_file.flush()
            os.fsync(index_file.fileno())
        pending.replace(self.folder / "recording.json")

    def encode(self):
        data = dict(runId=self.folder.name, owner=self.owner, created=self.created, files=self.files)
        if not self.files:
            data["state"] = "recording"
        return json.dumps(data).encode()

    @classmethod
    def recover(cls, folder, size, owner=None, created=None):
        files = {}
        remnants = {}
        pending = folder / "recording.tmp"
        if _regular(pending) and pending.stat().st_nlink == 1:
            with pending.open("rb") as stream:
                raw = stream.read(INDEX_LIMIT + 1)
            if len(raw) <= INDEX_LIMIT:
                remnants[pending.name] = hashlib.sha256(raw).hexdigest()
        for name in FRAME_NAMES:
            path = folder / name
            if not _regular(path) or path.stat().st_nlink != 1:
                continue
            with path.open("rb") as stream:
                data = stream.read(size + 1)
            if not data:
                remnants[name] = hashlib.sha256(data).hexdigest()
                continue
            if len(data) > size or not ClassicFile.recognizes(data[:4]):
                continue
            files[path.name] = hashlib.sha256(data).hexdigest()
            if created is None:
                created = int(path.stat().st_mtime)
        if files or (owner and remnants):
            return cls(folder, owner, created, files, recovered=True, remnants=remnants)
        return None

    @classmethod
    def load(cls, folder, size=FILE_SIZE):
        index = folder / "recording.json"
        if (not re.fullmatch(r"[0-9a-f]{32}", folder.name) or folder.is_symlink()
                or folder.is_junction() or not folder.is_dir()):
            return None
        if not os.path.lexists(index):
            return cls.recover(folder, size)
        if not _regular(index) or index.stat().st_nlink != 1:
            return None
        with index.open("rb") as stream:
            raw = stream.read(INDEX_LIMIT + 1)
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("runId") != folder.name:
            return None
        owner, created, files = data.get("owner"), data.get("created"), data.get("files")
        if (not isinstance(owner, str) or not re.fullmatch(r"[0-9a-f]{64}", owner)
                or type(created) is not int or not 0 <= created < 253402300800
                or not isinstance(files, dict) or len(files) > FILE_COUNT):
            return None
        for name, digest in files.items():
            if (name not in FRAME_NAMES or not isinstance(digest, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", digest)):
                return None
        entry = cls(folder, owner, created, files)
        if raw != entry.encode():
            return None
        return entry if files else cls.recover(folder, size, owner, created)

    def read(self, name, size):
        if name not in self.files:
            raise Unavailable("Choose a saved capture file.")
        path = self.folder / name
        if not _regular(path) or path.stat().st_nlink != 1:
            raise Unavailable("The saved file is missing or linked.")
        with path.open("rb") as stream:
            data = stream.read(size + 1)
        if len(data) > size or hashlib.sha256(data).hexdigest() != self.files[name]:
            raise Unavailable("The saved capture changed. Open a local copy instead.")
        return data

    @property
    def subject(self):
        digest = hashlib.sha256(self.encode())
        if self.remnants:
            digest.update(json.dumps(self.remnants, sort_keys=True).encode())
        return f"capture:{self.folder.name}:{digest.hexdigest()}"


class Run:
    def __init__(self, owner, adapter, expression, service):
        self.id = token_hex(16)
        self.created = int(time())
        self.owner, self.adapter, self.expression = owner, adapter, expression
        self.service = service
        self.folder = service.root / self.id
        self.stop = Event()
        self.lock = Lock()
        self.thread = Thread(target=self.record, name="local-capture", daemon=True)
        self.state = "starting"
        self.message = ""
        self.preview = deque(maxlen=service.preview)
        self.packets = self.bytes = self.dropped = self.expired = 0
        self.kernel = None
        self.files = {}

    def status(self):
        with self.lock:
            active = self.state in ("starting", "running")
            return dict(runId=self.id, interface=self.adapter.label, filter=self.expression,
                        state="stopping" if active and self.stop.is_set() else self.state,
                        packets=self.packets, bytes=self.bytes, kernelDrops=self.kernel,
                        appDrops=self.dropped, expired=self.expired, message=self.message,
                        hidden=self.packets - len(self.preview), preview=list(self.preview),
                        files=list(self.files))

    def record(self):
        service = self.service
        pending = 0
        reason = ""
        ring = None
        try:
            with ExitStack() as stack:
                service.root.mkdir(mode=0o700, parents=True, exist_ok=True)
                if service.root.is_symlink() or service.root.is_junction():
                    raise Unavailable("Use an unlinked live capture folder.")
                recording = Recording(self.folder, _owner(self.owner), self.created, {})
                ring = _Ring(recording, service.size, service.count, stack)
                if self.stop.is_set():
                    return
                source = stack.enter_context(service.source.open(self.adapter, self.expression))
                with self.lock:
                    self.state = "running"
                while not self.stop.is_set():
                    records, kernel = source.read()
                    good = [r for r in records if 40 + len(r.data) <= service.size]
                    pending = len(good)
                    with self.lock:
                        self.kernel = kernel
                        self.dropped += len(records) - pending
                    for batch in ring.write(good):
                        with self.lock:
                            self.expired = ring.expired
                            for frame in batch:
                                self.packets += 1
                                self.bytes += len(frame.data)
                                self.preview.append((self.packets, frame))
                            pending -= len(batch)
                    if not records:
                        self.stop.wait(0.025)
        except Unavailable as error:
            reason = str(error)
        except OSError:
            reason = "Cannot save this capture. Check the capture folder and free space."
        except Exception:
            reason = "Capture interrupted. The last file may be incomplete."
        finally:
            saved = {}
            if ring and ring.files:
                saved = {name: digest.hexdigest() for name, (_, frames, digest)
                         in ring.files.items() if frames}
                if saved:
                    try:
                        service.remember(Recording(self.folder, _owner(self.owner),
                                                   self.created, saved))
                    except OSError:
                        reason = "Cannot index this recording. Check captures/live/" + self.id
            with self.lock:
                self.dropped += pending
                self.message = reason
                self.state = "failed" if reason else "stopped"
                if ring:
                    self.expired = ring.expired
                    self.files = saved


class Captures:
    def __init__(self, root, source, *, size=FILE_SIZE, count=FILE_COUNT, preview=128,
                 accounts=tuple):
        self.root, self.source = root, source
        self.accounts = accounts
        self.size, self.count, self.preview = size, count, preview
        self.lock = Lock()
        self.latest = None
        self.closed = False
        self.saved = {}
        self.removal = Lock()
        if root.is_dir() and not root.is_symlink() and not root.is_junction():
            for folder in root.iterdir():
                try:
                    recording = Recording.load(folder, self.size)
                except (ValueError, OSError, RecursionError):
                    log.exception("Cannot read recording index in %s", folder.name)
                    continue
                if recording:
                    self.saved[folder.name] = recording

    def _effective_owner(self, item):
        if item.owner is not None:
            return item.owner
        # Only the configured accounts can establish a sole owner, never the first caller.
        accounts = self.accounts()
        return _owner(accounts[0]) if len(accounts) == 1 and accounts[0] else None

    def start(self, owner, adapter, expression, *, stopped: Admission | None = None):
        identity = _owner(owner)
        with self.lock:
            if self.closed or self.latest and self.latest.thread.is_alive():
                raise Busy("Capture is busy or closing. Stop the current capture first.")
            if sum(self._effective_owner(item) == identity
                   for item in self.saved.values()) >= RUN_LIMIT:
                raise Busy(f"Recording limit reached. Remove a saved run first ({RUN_LIMIT} max).")
            run = Run(owner, adapter, capture_filter(expression), self)
            with stop_gate.beginning(stopped) as late:
                if late:
                    raise Busy(safety.STOPPED_FIRST.format("packet capture"))
                before, self.latest = self.latest, run
            try:
                run.thread.start()
            except RuntimeError:
                self.latest = before
                raise
            return run

    def status(self, owner):
        with self.lock:
            run = self.latest
        return run.status() if run and run.owner == owner else None

    def remember(self, recording):
        recording.write_index()
        with self.lock:
            self.saved[recording.folder.name] = recording

    def history(self, owner):
        identity = _owner(owner)
        with self.lock:
            items = [(item, self._effective_owner(item)) for item in self.saved.values()]
        return [dict(runId=item.folder.name, created=item.created, files=list(item.files),
                     recovered=item.recovered, ownerUnknown=account is None)
                for item, account in sorted(items, key=lambda pair: pair[0].created, reverse=True)
                if account in (None, identity)]

    def _recording(self, owner, run_id):
        with self.lock:
            item = self.saved.get(run_id)
            if item is None:
                raise Unavailable("Choose one of your saved recordings.")
            account = self._effective_owner(item)
            if account is None:
                raise Unavailable(f"Owner unknown. Check captures/live/{item.folder.name}.")
            if account != _owner(owner):
                raise Unavailable("Choose one of your saved recordings.")
        if (self.root.is_symlink() or self.root.is_junction()
                or Recording.load(item.folder, self.size) != item):
            raise Unavailable("The recording index changed.")
        return item

    def file(self, owner, run_id, name):
        return self._recording(owner, run_id).read(name, self.size)

    def subject(self, owner, run_id):
        return self._recording(owner, run_id).subject

    def remove(self, owner, run_id, subject):
        with self.removal:
            item = self._recording(owner, run_id)
            names = {path.name for path in item.folder.iterdir()}
            expected = {*item.files, *item.remnants}
            if item.owner is not None:
                expected.add("recording.json")
            if item.subject != subject or names != expected:
                raise Unavailable("The recording changed. Nothing was removed.")
            for name in item.files:
                item.read(name, self.size)
            for name in (*item.files, *item.remnants):
                (item.folder / name).unlink()
            if item.owner is not None:
                (item.folder / "recording.json").unlink()
            item.folder.rmdir()
            with self.lock:
                del self.saved[run_id]
                if self.latest and self.latest.id == run_id:
                    self.latest = None

    def stop(self, owner, run_id):
        with self.lock:
            run = self.latest
            if not run or run.owner != owner or run.id != run_id:
                raise Unavailable("Choose your current capture.")
            run.stop.set()
        return run.status()

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        run = self.latest
        return run is not None and (run.thread.ident is None or run.thread.is_alive())

    def cancel_all(self):
        with self.lock:
            if self.latest:
                self.latest.stop.set()

    def close(self):
        with self.lock:
            self.closed = True
            run = self.latest
        if run:
            run.stop.set()
            run.thread.join()


def build(ctx):
    return Captures(install.captures_dir() / "live", Pcap(), accounts=ctx.account_names)
