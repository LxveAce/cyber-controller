"""Signed-in Listen with a second receiver and independent process and storage barriers."""

import json
import sys
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from src.core.field import files
from src.core.field.sdr import DecoderJob
from src.core.sdr import runner
from tests.workspace.panel_shell import respond
from tests.workspace.test_dispatch import INVOKE
from tests.workspace.test_parity_listening_preferences import SECOND
from tests.workspace.test_wire_listen_live import RTL, desktop, receivers


def serve(desk):
    desk.inventory.return_value = [RTL, SECOND]
    exits = {d.serial: Event() for d in (RTL, SECOND)}
    disk = Event()
    failed = Event()
    rival = None
    disk.set()
    for event in exits.values():
        event.set()
    promote = files.promote

    def save(part, final):
        assert disk.wait(30)
        if failed.is_set():
            raise OSError("Storage unavailable")
        promote(part, final)

    def play(argv, *, on_line, should_cancel, on_bytes=None):
        serial = argv[argv.index("-d") + 1]
        if not on_bytes:
            serial = next(d.serial for d in desk.inventory.return_value if d.index == int(serial))
            on_line(json.dumps({"model": "Weather", "temperature_C": 24}))
        tick = Event()
        while not should_cancel():
            if on_bytes:
                on_bytes(bytes(960))
            if desk.owner.owner_of("rtlsdr:" + serial) is None:
                break
            tick.wait(0.05)
        assert exits[serial].wait(30)
        return runner.EndInfo(0, True, True, "", 0)

    def tell(value):
        nonlocal rival
        if value == "claim":
            rival = desk.owner.claim(RTL.id, "another")
        elif value == "free":
            desk.owner.release(rival)
        elif value == "fail":
            failed.set()
        elif value == "missing":
            desk.inventory.return_value = [SECOND]
        elif value == "only first":
            desk.inventory.return_value = [RTL]
        elif value == "unavailable":
            desk.field._failed["sdr"] = (0, "offline")
        elif value == "recover":
            desk.field._failed.pop("sdr")
        elif value == "history":
            job = DecoderJob(id="a" * 32, receiver_id=SECOND.id, decoder="rtl_433",
                             options={"frequency_hz": 433920000}, state="ended",
                             started_at=100, ended_at=101, end_words="", records=1,
                             dropped=0, program="rtl_433")
            desk.decoder._jobs[job.id] = job
        elif value == "none":
            desk.inventory.return_value = []
        elif value == "hold disk":
            disk.clear()
        elif value == "save":
            disk.set()
        elif value == "status":
            return [dict(run=run, **desk.audio.status(run)) for run in list(desk.audio._sessions)]
        else:
            action, serial = value.split()
            if action == "hold":
                exits[serial].clear()
            elif action == "release":
                exits[serial].set()
            elif action == "stop":
                desk.audio.request_stop(desk.owner.owner_of("rtlsdr:" + serial))
            else:
                raise ValueError(action)
        return {}

    with patch.object(runner, "run_program", play), patch.object(files, "promote", save):
        try:
            for line in sys.stdin:
                request = json.loads(line)
                if "tell" in request:
                    answer = tell(request["tell"])
                elif "/pcm?cursor=" in request["path"]:
                    reply = desk.client.get(request["path"], headers=request["headers"])
                    answer = dict(status=reply.status_code, body=reply.get_data(as_text=True),
                                  headers={k: v for k, v in reply.headers if k.startswith("X-")})
                else:
                    if request["path"] == INVOKE:
                        assert json.loads(request["body"])["id"].startswith("listen.")
                    answer = respond(desk.client, request)
                print(json.dumps(answer), flush=True)
        finally:
            disk.set()
            for event in exits.values():
                event.set()


if __name__ == "__main__":
    with (TemporaryDirectory() as folder, redirect_stderr(StringIO()), desktop() as desk,
          receivers(desk, Path(folder))):
        serve(desk)
