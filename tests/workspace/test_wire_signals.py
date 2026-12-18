"""Exercise the signed-in Decoders page with generated timing and multiplex data."""

import base64
import json
import sys
from dataclasses import asdict
from unittest.mock import patch

import pytest

from src.core.toolkit import broadcast_text, pulse_trace, sensor_readings
from tests.test_toolkit_broadcast_text import corrupt, multiplex, name, text
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_frames import offline

PAGE = "/work/capture/decoders"
COMMAND = "decoders.decodeBlocks"


def burst(sensor, tenths, humidity):
    word = sensor << 28 | (tenths & 4095) << 12 | 0xF00 | humidity
    frame = [500, -4000]
    for bit in f"{word:036b}":
        frame.extend((500, -2000 if bit == "1" else -1000))
    return {"decoder": "Nexus-TH", "pulses": frame * 2}


def fm(bits):
    rate = 128250
    data = bytes(round(value * 200) & 255 for value in multiplex(bits, rate))
    return dict(decoder="RDS", rate_hz=rate, pcm8=base64.b64encode(data).decode())


def lines(*blocks):
    return "\n".join(json.dumps(block, separators=(",", ":")) for block in blocks)


def recordings():
    first = burst(17, 215, 58)
    second = burst(31, -72, 80)
    short = dict(first, pulses=first["pulses"][:-1])
    return [
        lines(first),
        lines(second, {"lost": 2}, short, {"withheld": 1}, {"decoder": "Unknown"}),
        lines(fm(text(0, b"Sky\r") + corrupt(name(0, b"FM"), 80)), fm(name(0, b"FM")[:85])),
    ]


@pytest.fixture
def submit():
    with offline() as (client, headers):
        _, boot, _ = bootstrap(client, PAGE)
        snapshot = client.get(COMMANDS).json
        command, = [c for c in snapshot["commands"] if c["id"] == COMMAND]
        assert command["dangerClass"] == ["READ"] and command["confirmation"] == "none"
        assert COMMAND not in snapshot["disabled"] and "fixture" not in boot["capabilities"]
        assert all(c["id"] != "decoders.records" for c in snapshot["commands"])

        def post(blocks, *, extra=None, **changes):
            event = dict(id=COMMAND, registryRevision=snapshot["revision"],
                         documentId=boot["documentId"], revision=boot["revision"],
                         request={"blocks": blocks})
            return client.post(INVOKE, headers=headers | (extra or {}), json=event | changes)

        yield post


def test_order_repeats_rejections_and_gaps(submit):
    first, second, _ = recordings()
    for source, temperature in ((first, 21.5), (second, -7.2)):
        records = submit(source).json["result"]["records"]
        rows = records["blocks"]
        assert rows[0]["reading"]["temperature_c"] == temperature
        for row, line in zip(rows, source.splitlines(), strict=True):
            block = json.loads(line)
            if "pulses" in block:
                actual = sensor_readings.decode_pulses(pulse_trace.ir_durations(block["pulses"]))
                assert row == dict(json.loads(json.dumps(asdict(actual))),
                                   line=row["line"], decoder="Nexus-TH")
        assert records["decoded"] == 1
    assert records["rejected"] == 2
    assert [r["line"] for r in rows] == [1, 2, 3, 4, 5]
    assert rows[1] == {"line": 2, "lost": 2} and rows[3] == {"line": 4, "withheld": 1}
    assert "complete" in rows[2]["reason"] and "No decoder" in rows[4]["reason"]


def test_broadcast_group_history_and_incomplete_text(submit):
    source = recordings()[2]
    records = submit(source).json["result"]["records"]
    good, partial = records["blocks"]
    for row, line in zip((good, partial), source.splitlines(), strict=True):
        block = json.loads(line)
        samples = memoryview(base64.b64decode(block["pcm8"])).cast("b")
        actual = broadcast_text.decode_multiplex(samples, block["rate_hz"])
        for key, value in json.loads(json.dumps(asdict(actual))).items():
            assert row[key] == value
        assert row["rejected_groups"] == actual.error_count
    assert (records["decoded"], records["rejected"]) == (1, 1)
    assert good["radio_text"] == "Sky" and good["rejected_groups"] == 1
    assert good["groups"][1]["errors"] == ["D"]
    assert not partial["groups"] and partial["status"] == "unavailable"
    assert partial["station_id"] is None and partial["radio_text"] is None
    label = "".join(name(i, pair) for i, pair in enumerate([b"TE", b"ST", b" F", b"M "]))
    row, = submit(lines(fm(label))).json["result"]["records"]["blocks"]
    assert row["station_name"] == "TEST FM" and len(row["groups"]) == 4


def test_bad_data_and_absent_decoders_do_not_invent_readings(submit):
    data = lines(dict(burst(5, 100, 50), incomplete_tail=True), {"decoder": "rtl_433"},
                 {"decoder": "Nexus-TH", "pulses": [True]}, {"lost": -1},
                 {"decoder": "RDS", "rate_hz": 228000, "pcm8": "??"})
    records = submit(data + '\n{"decoder":"RDS","decoder":"Nexus-TH"}').json["result"]["records"]
    assert records["decoded"] == 0 and records["rejected"] == 6
    assert records["blocks"][0]["pulses"][-1]["complete"] is False
    assert "unavailable" in records["blocks"][1]["reason"]
    assert all("reason" in row and "reading" not in row for row in records["blocks"])


def test_stale_denied_and_over_limit_never_decode(submit):
    data = recordings()[2] + "\n" + lines(burst(5, 100, 50))
    with (patch.object(sensor_readings, "decode_pulses", wraps=sensor_readings.decode_pulses) as pulses,
          patch.object(broadcast_text, "decode_multiplex", wraps=broadcast_text.decode_multiplex) as rds):
        assert submit(data, revision=-1).status_code == 409
        assert submit(data, registryRevision="expired").status_code == 409
        assert submit(data, extra={"X-CSRF-Token": "invalid"}).status_code == 403
        assert submit(data, extra={"X-Forwarded-For": "192.0.2.1"}).status_code == 403
        assert submit(data, request={"blocks": data, "op": "start"}).status_code == 409
        assert submit(lines(*[burst(1, 200, 25)] * 129)).status_code == 400
        assert submit("{}\n" * 129).status_code == 400
        pulses.assert_not_called()
        rds.assert_not_called()


def serve():
    with (offline() as (client, _),
          patch.object(sensor_readings, "decode_pulses", wraps=sensor_readings.decode_pulses) as pulses,
          patch.object(broadcast_text, "decode_multiplex", wraps=broadcast_text.decode_multiplex) as rds):
        print(json.dumps(recordings()), flush=True)
        for line in sys.stdin:
            msg = json.loads(line)
            path = msg["path"]
            assert path in (PAGE, COMMANDS, INVOKE) or path.startswith("/work/assets/")
            response = client.open(path, method=msg["method"], headers=msg["headers"], data=msg["body"])
            with response:
                print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                      body=response.get_data(as_text=True),
                                      calls=[pulses.call_count, rds.call_count])), flush=True)


if __name__ == "__main__":
    serve()
