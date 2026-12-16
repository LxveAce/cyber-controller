"""Read local captures through temporary, document-scoped indexes."""

from base64 import b64decode
from collections import OrderedDict
from dataclasses import dataclass
from io import BytesIO
from itertools import islice
from pathlib import Path
from re import fullmatch
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic

from flask import abort, request

from src.core.toolkit.block_file import BlockFileError
from src.core.toolkit.capture_flow import block_frames, classic_frames
from src.core.toolkit.classic_file import ClassicFileError
from src.core.toolkit.field_registry import FieldRegistry
from src.core.toolkit.frame_model import FramePacket
from src.core.toolkit.packet_index import PacketIndex
from src.core.toolkit.packet_session import PacketSession

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 32768
CHUNK = 45 * 1024
PAGE = 20
WINDOW = 4096
CACHE_SIZE = 4
UPLOAD_IDLE_SECONDS = 120
VIEW_IDLE_SECONDS = 30 * 60


@dataclass
class Capture:
    folder: TemporaryDirectory
    format: str
    frames: tuple[FramePacket, ...]
    registry: FieldRegistry
    drops: int | None
    row: int = 1
    byte_offset: int = 0
    last_used: float = 0

    @classmethod
    def build(cls, data):
        stream = BytesIO(data)
        drops = []
        block = data.startswith(b"\x0a\x0d\x0d\x0a")
        records = block_frames(stream, on_loss=drops.append) if block else classic_frames(stream)
        frames = tuple(islice(records, MAX_ROWS + 1))
        if len(frames) > MAX_ROWS:
            raise ValueError("Too many frames")
        folder = TemporaryDirectory()
        root = Path(folder.name)
        source = root / "capture"
        source.write_bytes(data)
        with PacketSession.from_frames(source, root / "index", frames) as capture:
            return cls(folder, "PCAPNG" if block else "PCAP", frames, capture.registry,
                       sum(drops) if drops else None)

    def select(self, ref, row, byte_offset):
        if not 1 <= row <= max(1, len(self.frames)):
            abort(409)
        length = self.frames[row - 1].captured_length if self.frames else 0
        if not 0 <= byte_offset < max(length, 1):
            abort(409)
        root = Path(self.folder.name)
        index = PacketIndex.open(root / "index", root / "capture")
        start = (row - 1) // PAGE * PAGE
        with PacketSession(index, self.frames, self.registry, {}) as capture:
            rows = capture.page(start, limit=PAGE)
            detail = capture.jump(row)
            data = detail.captured[byte_offset:byte_offset + WINDOW] if detail else b""
            self.row, self.byte_offset = row, byte_offset
            self.last_used = monotonic()
            return dict(
                kind="capture", readOnly=True, fileRef=ref, format=self.format,
                total=capture.count(),
                reportedDrops=None if self.drops is None else str(self.drops),
                selected=row if detail else None, byteOffset=byte_offset,
                capturedHex=data.hex(), remaining=length - byte_offset - len(data),
                frames=[
                    dict(id=r.row_id, offset=r.source_offset, section=r.section,
                         interface=r.interface, link=r.link_type, captured=r.captured_length,
                         original=r.original_length,
                         time=None if r.timestamp is None else str(r.timestamp))
                    for r in rows
                ],
            )


def classify(call):
    if call.command["id"] == "packets.view":
        return {"READ"}, set()
    # Neither the opaque lookup key nor the encoded bytes select an operation.
    ref = call.request["fileRef"]
    if ref and not fullmatch(r"[A-Za-z0-9_-]{24}", ref):
        return set(), set()
    if not fullmatch(r"[A-Za-z0-9+/]*={0,2}", call.request["data"]):
        abort(400)
    return {"READ"}, set()


def bind(services):
    lock = Lock()
    captures = OrderedDict()
    pending = {}

    def open_capture(owner, req, now):
        ref = req["fileRef"]
        if not req["data"]:
            if not ref:
                return {"error": "Choose a local capture first."}
            key = (owner, ref)
            if key not in captures:
                abort(403)
            if req["offset"] or not req["final"]:
                abort(409)
            result = captures[key].select(ref, req["row"], req["byteOffset"])
            captures.move_to_end(key)
            return result

        if req["row"] != 1 or req["byteOffset"]:
            abort(409)
        try:
            chunk = b64decode(req["data"], validate=True)
        except ValueError:
            abort(400)
        ref = ref or token_urlsafe(18)
        transfer = (owner, ref, req["selectionId"])
        if req["fileRef"]:
            if transfer not in pending:
                abort(403)
            _, data = pending[transfer]
        else:
            data = bytearray()
        if req["offset"] != len(data):
            abort(409)
        if len(chunk) > CHUNK or len(data) + len(chunk) > MAX_BYTES:
            abort(413)
        # Each document needs a slot for its latest selection, even during an upload.
        current = {identity: file_ref for identity, file_ref in captures}
        owners = set(current) | {identity for identity, _, _ in pending}
        if len(owners | {owner}) > CACHE_SIZE:
            return {"error": "The capture viewer is full. Try again when an unfinished upload "
                             "expires or a view has been idle for 30 minutes."}
        if not req["final"]:
            if len(chunk) != CHUNK:
                abort(400)
            if not req["fileRef"] and len(pending) >= CACHE_SIZE:
                return {"error": "The upload queue is full. Try again when a file finishes "
                                 "or after two minutes of inactivity."}
            data.extend(chunk)
            pending[transfer] = (now + UPLOAD_IDLE_SECONDS, data)
            return dict(fileRef=ref, received=len(data))
        pending.pop(transfer, None)
        data.extend(chunk)
        try:
            capture = Capture.build(data)
        except (ClassicFileError, BlockFileError) as error:
            return {"error": f"Cannot open this capture. {error}."}
        except ValueError:
            return {"error": "Check the capture format and the 32,768-frame limit."}
        result = capture.select(ref, 1, 0)
        if len(captures) >= CACHE_SIZE:
            current.pop(owner, None)
            previous = next(key for key in captures if key not in current.items())
            del captures[previous]
        captures[owner, ref] = capture
        return result

    def read(call):
        if call.access.role != "operator" or not call.access.capabilities["local"]:
            abort(403)
        # The live READ dispatcher supplies the current revision, even for an older selection.
        if request.get_json()["revision"] != call.document.revision:
            abort(409, description="The capture document changed. Reopen the page.")
        owner = (call.user, call.document_id, call.document.revision)
        with lock:
            now = monotonic()
            for key, (expires, _) in list(pending.items()):
                if expires <= now:
                    del pending[key]
            for key, capture in list(captures.items()):
                if now - capture.last_used >= VIEW_IDLE_SECONDS:
                    del captures[key]
            if call.command["id"] == "packets.open":
                result = open_capture(owner, call.request, now)
                return dict(result, kind="capture", selectionId=call.request["selectionId"])
            for (identity, ref), capture in reversed(captures.items()):
                if identity == owner:
                    return capture.select(ref, capture.row, capture.byte_offset)
            return {"error": "Choose a local capture and open it first."}

    read.classify = classify
    return {"packets.open": read, "packets.view": read}
