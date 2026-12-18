"""Generated metadata through the signed-in workspace and its offline browser transport."""

import json
import sys
from io import StringIO
from unittest.mock import patch

import pytest

from src.core.sigmf_metadata import summarize_sigmf_metadata
from src.core.toolkit import pulse_trace, tag_records, tunnel_file
from src.ui.web.offline_metadata_api import MAX_INSPECTION_BYTES
from src.ui.web.workspace.handlers import wire_metadata
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_frames import offline

PAGE = "/work/analyze/offline"
COMMAND = "offline.metadata"


def reports():
    payload = b"\x02enprivate-note"
    message = bytes([0xD1, 1, len(payload)]) + b"T" + payload
    common = dict(reader_variant="private-label", id="DEADBEEF")
    return [
        json.dumps(dict(common, technology="nfc", reader="pm0", ndef=message.hex())),
        json.dumps(dict(common, technology="lf", reader="proxmark3", lf_format="sample")),
    ]


def tunnel(dropped=0, *, torn=False):
    records = [
        dict(record="session", version=1, model="Wio L2 Pro", recorder_version="private-version"),
        dict(record="receive", payload="private-content"),
        dict(record="close", closed=True, received=1, dropped=dropped, write_faults=0),
    ]
    text = "".join(json.dumps(row) + "\n" for row in records)
    return text[:-5] if torn else text


def samples():
    return {
        "tag": reports(),
        "tunnel": [tunnel(3), tunnel(torn=True)],
        "memory": [json.dumps(dict(base=8, size=16, ranges=[dict(start=12, end=end)]))
                   for end in (16, 25)],
        "pulses": [json.dumps(dict(durations_us=[120, -gap], resolution_us=2, incomplete_tail=gap == 80))
                   for gap in (60, 80)],
        "sigmf": [json.dumps({"global": {"core:version": version, "core:datatype": "cf32_le",
                                         "core:description": "private-note"},
                              "captures": [], "annotations": []}) for version in ("1.2.6", "2.0.0")],
        "ble": ["4c000215" + bytes(range(16)).hex() + "00010002c5", "ff"],
        "subghz": [json.dumps([100, 3100] + [100, 300] * 24), "[true]"],
    }


@pytest.fixture
def submit():
    with offline() as (client, headers):
        _, boot, catalog = bootstrap(client, PAGE)
        page = next(module for module in catalog["modules"] if module["slug"] == "offline")
        assert page["extensions"].count("pages/analyze/offline/wire-metadata.js") == 1
        assert "fixture" not in boot["capabilities"]
        snapshot = client.get(COMMANDS).json
        commands = {item["id"]: item for item in snapshot["commands"]}
        assert "offline.analyze" not in commands and COMMAND not in snapshot["disabled"]
        assert commands[COMMAND]["dangerClass"] == ["READ"]
        assert commands[COMMAND]["confirmation"] == "none"

        def post(fmt, text, *, extra=None, **changes):
            event = dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                         registryRevision=snapshot["revision"], request=dict(format=fmt, input=text))
            reply = client.post(INVOKE, json=event | changes, headers=headers | (extra or {}))
            assert reply.cache_control.no_store
            assert b"private-" not in reply.data and b"DEADBEEF" not in reply.data
            return reply

        yield post


def test_tag_types_and_withholding(submit):
    for text in reports():
        source = json.loads(text)
        if "ndef" in source:
            source["ndef"] = bytes.fromhex(source["ndef"])
        expected = tag_records.normalize_report(source)
        result = submit("tag", text).json["result"]
        fields = result["summary"]
        assert result["status"] == "summarized"
        assert fields["Technology"] == expected.technology and fields["Reader"] == expected.reader
        assert fields["Compatibility verified"] is expected.compatibility_verified is False
        assert fields["NDEF status"] == expected.ndef_status
        assert fields["Records"] == len(expected.records)
        assert fields["Identifier"] == "[withheld]"
        if expected.records:
            assert fields["Record types"] == [r.kind for r in expected.records]
            assert fields["Record contents"] == "[withheld]"
            assert source["ndef"].hex() not in json.dumps(result)


def test_torn_or_lossy_session_keeps_unknown_distinct_from_zero(submit):
    for text in [tunnel(), tunnel(3), tunnel(torn=True), tunnel(2**54),
                 tunnel().splitlines(keepends=True)[0]]:
        report = tunnel_file.parse_tunnel_file(StringIO(text))
        result = submit("tunnel", text).json["result"]
        assert result["status"] == ("summarized" if report.clean else "partial")
        assert result["summary"] == {
            "Recorder": report.model, "Received": report.receive_total,
            "Dropped": str(2**54) if report.dropped == 2**54 else report.dropped,
            "Write faults": report.write_faults, "Close state": report.close_state, "Clean": report.clean,
        }


def test_address_checks_do_not_rehearse_a_write(submit):
    with patch.object(wire_metadata.memory_check, "rehearse_image", side_effect=AssertionError) as simulate:
        valid, invalid = samples()["memory"]
        assert submit("memory", valid).json["result"]["summary"]["Covered (bytes)"] == 4
        for text in [invalid, '{"base":0,"size":4,"ranges":[{"start":false,"end":2}]}',
                     '{"base":0,"size":4,"ranges":[{"start":1,"end":3},{"start":2,"end":4}]}']:
            assert submit("memory", text).json["result"]["status"] == "invalid"
        simulate.assert_not_called()


def test_pulse_uncertainty_and_core_descriptors(submit):
    for text in samples()["pulses"]:
        last = pulse_trace.ir_durations(**json.loads(text))[-1]
        result = submit("pulses", text).json["result"]
        assert result["status"] == ("summarized" if last.complete else "partial")
        assert result["summary"]["Tail complete"] is last.complete
        assert result["summary"]["Uncertainty (us)"] == last.uncertainty_us
        assert result["summary"]["Duration (us)"] == last.start_us + last.duration_us
    for text in samples()["sigmf"]:
        expected = summarize_sigmf_metadata(text)
        result = submit("sigmf", text).json["result"]
        assert result["status"] == expected["status"]
        if expected["summary"]:
            assert result["summary"]["Data type"] == expected["summary"]["datatype"]["raw"]
        else:
            assert result["diagnostics"] == ["unsupported_version"]


def test_sigmf_limits_and_withholding(submit):
    source = json.loads(samples()["sigmf"][0])
    source["global"]["core:dataset"] = "private-samples"
    source["captures"] = [{"core:sample_start": n} for n in range(300)]
    text = json.dumps(source)
    expected = summarize_sigmf_metadata(text)["summary"]
    fields = submit("sigmf", text).json["result"]["summary"]
    assert fields["Additional metadata"] == "[withheld]"
    assert fields["Captures"] == expected["captures"]["count"] == 300
    assert fields["Capture list truncated"] is expected["captures"]["truncated"] is True
    source["annotations"] = [{} for _ in range(20)]
    result = submit("sigmf", json.dumps(source)).json["result"]
    assert result["diagnostics_truncated"] is True
    assert result["status"] == "invalid"


def test_malformed_partial_and_unsupported(submit):
    tag = json.loads(reports()[0])
    for ndef, state in [("d101", "malformed"), ("00" * 4097, "oversize")]:
        result = submit("tag", json.dumps(dict(tag, ndef=ndef))).json["result"]
        assert result["status"] == "partial" and result["summary"]["NDEF status"] == state
    for fmt, text in [("tag", '{"reader":"pm0","reader":2}'), ("tag", json.dumps(dict(tag, ndef=7))),
                      ("tunnel", tunnel().replace('"closed": true', '"closed": 1')),
                      ("sigmf", '{"global":'), ("pulses", '{"durations_us":[0],"resolution_us":1}'),
                      ("memory", "[]"), ("ble", "zz"), ("subghz", "[false]")]:
        result = submit(fmt, text).json["result"]
        assert result["status"] == "invalid" and result["message"]
    for fmt, text in [("replay", "{}"), ("tag", json.dumps(dict(tag, technology="unknown"))),
                      ("tunnel", tunnel().replace('"version": 1', '"version": 2'))]:
        assert submit(fmt, text).json["result"]["status"] == "unsupported"


def test_refusals_do_not_parse(submit):
    text = reports()[0]
    with patch.object(tag_records, "normalize_report", wraps=tag_records.normalize_report) as reader:
        assert submit("tag", text, revision=-1).status_code == 409
        assert submit("tag", text, registryRevision="expired").status_code == 409
        assert submit("tag", text, extra={"X-CSRF-Token": "wrong"}).status_code == 403
        assert submit("tag", text, extra={"Forwarded": "for=192.0.2.1"}).status_code == 403
        assert submit("tag", text, request={"input": text, "format": 1}).status_code == 409
        assert submit("tag", text.ljust(MAX_INSPECTION_BYTES + 1)).status_code == 400
        reader.assert_not_called()


def serve():
    with (offline() as (client, _),
          patch.object(tag_records, "normalize_report", wraps=tag_records.normalize_report) as reader):
        print(json.dumps(samples()), flush=True)
        for line in sys.stdin:
            message = json.loads(line)
            path = message["path"]
            assert path in (PAGE, COMMANDS, INVOKE) or path.startswith("/work/assets/")
            with client.open(**message) as response:
                print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                      body=response.get_data(as_text=True), tags=reader.call_count)), flush=True)


if __name__ == "__main__":
    serve()
