"""Bounded copies of open packet files and read-only inspection of selected IQ samples."""

from base64 import b64decode
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from re import fullmatch
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4

from flask import abort, request

from src.core import install, safety
from src.core.toolkit.capture_flow import CaptureFlow, CaptureFlowError, CaptureSource, CaptureStore
from src.core.toolkit.sample_blocks import SampleBlocks

MAX_FRAMES = 4096
MAX_BYTES = 1024 * 1024
PAIR_BYTES = 45 * 1024
_store_lock = Lock()


def _sample_class(call):
    if not all(fullmatch(r"[a-zA-Z0-9+/]+={0,2}", v) for v in call.request.values()):
        return set(), set()
    return {"READ"}, set()


def _inspect(call):
    if request.get_json()["revision"] != call.document.revision:
        abort(409, description="The document changed. Select the pair again.")
    try:
        metadata = b64decode(call.request["metadata"], validate=True)
        samples = b64decode(call.request["samples"], validate=True)
        if len(metadata) + len(samples) > PAIR_BYTES:
            abort(400, description="Select a pair of at most 45 KiB in total.")
        with TemporaryDirectory() as temp:
            meta = Path(temp) / "input.sigmf-meta"
            meta.write_bytes(metadata)
            meta.with_suffix(".sigmf-data").write_bytes(samples)
            reader = SampleBlocks(meta)
            blocks = gaps = 0
            for block in reader:
                blocks += 1
                gaps += block.gap_before
            return dict(kind="savedSamples", readOnly=True, datatype=reader.datatype,
                        sampleRate=reader.sample_rate, sampleCount=reader.sample_count,
                        blocks=blocks, gaps=gaps, withheldBytes=len(samples),
                        sha256=sha256(samples).hexdigest())
    except (ValueError, OverflowError, RecursionError):
        abort(400, description="Cannot read this SigMF pair. Check its format and sample length.")


_inspect.classify = _sample_class


def _destination():
    base = install.config_dir()
    folder = base / "offline-recordings"
    for path in (base, folder):
        if path.is_symlink() or path.is_junction() or (path.exists() and not path.is_dir()):
            abort(409, description="Choose an unlinked application folder for offline recordings.")
    return folder


def _save_class(call):
    data = call.request
    if (not fullmatch(r"[A-Za-z0-9_-]{24}", data["file"])
            or data["file"] == data["second"]
            or data["second"] and not fullmatch(r"[A-Za-z0-9_-]{24}", data["second"])):
        return set(), set()
    return {"WRITES"}, set()


def _record(data, inputs):
    started = datetime.now(UTC).isoformat()
    flow = CaptureFlow(data["maxBytes"], data["maxFrames"])
    for ref, capture in inputs:
        flow.add_source(CaptureSource(ref, capture.frames, capture.drops or 0))
    try:
        frames = flow.run()
        encoded = flow.encode_block() if frames else None
    except (ValueError, OverflowError):
        abort(400, description="The frame times or link data cannot be saved in order as PCAPNG.")
    sources = []
    for ref, capture in inputs:
        reported, limited = flow.loss_counts[ref]
        sources.append(dict(file=ref, format=capture.format, inputFrames=len(capture.frames),
                            reportedDrops=None if capture.drops is None else str(reported),
                            limitLoss=limited))
    receipt = dict(kind="offlineRecording", runId=uuid4().hex, started=started,
                   stopped=datetime.now(UTC).isoformat(), stopReason=flow.stop_reason,
                   request=data, sources=sources, frames=len(frames), payloadBytes=flow.captured_bytes,
                   withheldBytes=flow.captured_bytes,
                   omittedFrames=sum(len(c.frames) for _, c in inputs) - len(frames))
    if not encoded:
        return dict(receipt, state="empty", fileName=None)
    name = receipt["runId"] + ".pcapng"
    try:
        with _store_lock:
            folder = _destination()
            folder.mkdir(exist_ok=True)
            store = CaptureStore(folder, max_files=16, max_bytes=16 * 1024 * 1024)
            store.save(name, encoded)
    except CaptureFlowError:
        abort(409, description="Offline recording storage is full. No files were replaced.")
    except OSError:
        return dict(receipt, state="unknown", fileName=name,
                    error="Save interrupted. Check the offline-recordings folder.")
    return dict(receipt, state="saved", fileName=name, fileBytes=len(encoded),
                sha256=sha256(encoded).hexdigest())


def bind(services):
    def selected(call):
        data = call.request
        if not (1 <= data["maxFrames"] <= MAX_FRAMES and 1 <= data["maxBytes"] <= MAX_BYTES):
            abort(400, description="Choose up to 4,096 frames and 1,048,576 payload bytes.")
        if safety.needs_first_run_disclaimer(services.field.load_settings()):
            abort(403, description="Accept the authorized-use notice first.")
        allowed = services.open_files()
        inputs = []
        for ref in (data["file"], data["second"]):
            if not ref:
                continue
            found = ref in allowed and services.captures and services.captures.find(call.user, ref)
            if not found:
                abort(409, description="Reopen the saved input in Analyze / Packets.")
            inputs.append((ref, found[1]))
        return inputs

    def identities(inputs):
        folder = sha256(str(_destination()).encode()).hexdigest()
        return (folder, *(f"{ref}:{capture.digest}" for ref, capture in inputs))

    def review(call):
        files = "\n".join(f"{c.format} · {len(c.frames)} frames · SHA-256 {c.digest}"
                          for _, c in selected(call))
        return ("Save a new PCAPNG in the app’s offline-recordings folder. "
                "It can contain private traffic. Drop counts stay in the receipt.\n" + files)

    def save(call):
        inputs = selected(call)
        if identities(inputs) != call.subjects:
            abort(409, description="The saved inputs changed. Review them again.")
        return _record(call.request, inputs)

    save.classify = _save_class
    save.subjects = lambda call: identities(selected(call))
    save.review = review
    return {"capture-packets.saveOffline": save, "capture-packets.readSamples": _inspect}
