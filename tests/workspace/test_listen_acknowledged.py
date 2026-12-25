"""Every listening door judges the notice against the frequency and mode it acts on."""

import pytest
from werkzeug.exceptions import Forbidden

from src.ui.web.workspace.handlers.wire_listen_live import NOTICE, require_acknowledged
from tests.workspace.test_parity_audio_recording import PCM, desktop
from tests.workspace.test_wire_listen_live import acknowledged, start

HZ = 99_500_000
NEXT = 99_600_000
RECORDINGS = ("listen.beginAudio", "listen.logAudio")
WRONG = [{"notice": "Check local restrictions."}, {"notice": NOTICE.lower()},
         {"acknowledgedHz": HZ + 1}, {"acknowledgedMode": "nfm"}]


def sentence(hz, mode="wide FM"):
    return f"Acknowledge the listening and recording notice for {hz} Hz {mode} first."


def bare(request):
    return {key: value for key, value in request.items()
            if key not in ("notice", "acknowledgedHz", "acknowledgedMode")}


def refused(desk, command, request, status=403):
    reply = desk.send(command, request)
    assert reply.status_code == status, (command, request, reply.json)
    assert reply.json["refused"]
    return reply.json["error"]


def approve(desk, command, request):
    review = desk.send(command, request)
    assert review.status_code == 428, review.json
    reply = desk.send(command, request, review.json["decision"])
    assert reply.status_code == 200, reply.json
    return reply.json["result"]


def unshaped(desk, command, request):
    """A request without the three fields, or with the old boolean, never reaches the receiver."""
    for other in (bare(request), bare(request) | {"acknowledged": True}):
        refused(desk, command, other, 409)


@pytest.mark.parametrize("missing", [
    {}, {"acknowledged": True}, {"notice": NOTICE, "acknowledgedMode": "wfm"},
    {"notice": NOTICE, "acknowledgedHz": True, "acknowledgedMode": "wfm"},
    {"notice": NOTICE, "acknowledgedHz": float(HZ), "acknowledgedMode": "wfm"},
    {"notice": NOTICE, "acknowledgedHz": str(HZ), "acknowledgedMode": "wfm"},
    {"notice": [NOTICE], "acknowledgedHz": HZ, "acknowledgedMode": "wfm"},
])
def test_a_missing_or_misshapen_acknowledgement_is_refused_with_the_pair(missing):
    with pytest.raises(Forbidden) as refusal:
        require_acknowledged(missing, freq_hz=HZ, mode="wfm")
    assert refusal.value.description == sentence(HZ)
    require_acknowledged(acknowledged(HZ, "wfm"), freq_hz=HZ, mode="wfm")


@pytest.mark.parametrize("command,options", [
    ("listen.start", {}), ("listen.receive", {"gain": "auto", "squelch": 0}),
])
def test_a_start_is_judged_against_the_pair_it_opens(tmp_path, command, options):
    with desktop(tmp_path) as desk:
        receiver, = desk.send("listen.discover").json["result"]["receivers"]
        data = dict(receiver=receiver["key"], mode="wfm", freq_hz=HZ, **options)
        data |= acknowledged(HZ, "wfm")
        unshaped(desk, command, data)
        for wrong in WRONG:
            assert refused(desk, command, data | wrong) == sentence(HZ)
        assert not desk.audio.running()
        run = approve(desk, command, data)["runId"]
        assert desk.audio.status(run)["freq_hz"] == HZ


def test_a_decoder_start_carries_the_acknowledgement_too(tmp_path):
    with desktop(tmp_path) as desk:
        receiver, = desk.send("listen.discover").json["result"]["receivers"]
        data = dict(receiver=receiver["key"], mode="rtl_433", freq_hz=433_920_000)
        data |= acknowledged(433_920_000, "wfm")
        assert refused(desk, "listen.start", data) == sentence(433_920_000, "sensor decoder")


def test_a_retune_is_judged_against_the_new_frequency_and_the_running_mode(tmp_path):
    with desktop(tmp_path) as desk:
        run = start(desk)
        data = dict(runId=run, freq_hz=NEXT) | acknowledged(NEXT, "wfm")
        unshaped(desk, "listen.retune", data)
        for wrong in WRONG + [{"acknowledgedHz": HZ}]:
            assert refused(desk, "listen.retune", data | wrong) == sentence(NEXT)
        assert desk.audio.status(run)["freq_hz"] == HZ
        approve(desk, "listen.retune", data)
        assert desk.audio.status(run)["freq_hz"] == NEXT


@pytest.mark.parametrize("command", RECORDINGS)
def test_a_recording_is_judged_against_the_receiver(tmp_path, command):
    with desktop(tmp_path) as desk:
        run = start(desk)
        data = dict(runId=run, freq_hz=HZ) | acknowledged(HZ, "wfm")
        unshaped(desk, command, data)
        for wrong in WRONG:
            assert refused(desk, command, data | wrong) == sentence(HZ)
        assert not desk.audio.status(run)["recording"]
        assert not (tmp_path / "recordings").exists()
        desk.stream.feed(PCM)
        approve(desk, command, data)
        assert desk.audio.status(run)["recording"]


@pytest.mark.parametrize("command", RECORDINGS)
def test_a_recording_after_another_document_retuned_is_refused(tmp_path, command):
    with desktop(tmp_path) as desk:
        run = start(desk)
        desk.audio.tune(run, NEXT)
        desk.stream.feed(PCM)
        stale = dict(runId=run, freq_hz=HZ) | acknowledged(HZ, "wfm")
        assert refused(desk, command, stale) == sentence(NEXT)
        assert not desk.audio.status(run)["recording"]
        assert not (tmp_path / "recordings").exists()
