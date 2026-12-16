"""Synthetic recorder sessions from three independent source models."""

from io import StringIO
import json

import pytest

from src.core.toolkit.tunnel_file import TunnelFileError, parse_tunnel_file


def session(model, *, received=2, dropped=0, write_faults=0, closed=True):
    records = [
        {"record": "session", "version": 1, "model": model,
         "recorder_version": "1.4.0", "private_note": "never publish"},
        {"record": "receive", "message": "secret one"},
        {"record": "receive", "message": "secret two"},
        {"record": "close", "received": received, "dropped": dropped,
         "write_faults": write_faults, "closed": closed},
    ]
    return "".join(json.dumps(record) + "\n" for record in records)


@pytest.mark.parametrize("model", ["Wio L2 Pro", "Heltec V4-R8", "Cardputer ADV"])
def test_quiet_lossy_and_torn_are_distinct_for_each_model(model):
    quiet = parse_tunnel_file(StringIO(session(model)))
    assert (quiet.model, quiet.recorder_version, quiet.receive_total) == (model, "1.4.0", 2)
    assert (quiet.dropped, quiet.write_faults, quiet.close_state, quiet.clean) == (0, 0, "closed", True)
    assert "secret" not in repr(quiet) and "private_note" not in repr(quiet)

    lossy = parse_tunnel_file(StringIO(session(model, dropped=3, write_faults=1)))
    assert (lossy.dropped, lossy.write_faults, lossy.close_state, lossy.clean) == (3, 1, "closed", False)

    torn = parse_tunnel_file(StringIO(session(model)[:-8]))
    assert (torn.receive_total, torn.dropped, torn.close_state, torn.clean) == (2, None, "torn", False)


def test_missing_footer_open_close_and_count_disagreement_are_not_clean():
    source = session("Wio L2 Pro")
    missing = parse_tunnel_file(StringIO(source.rsplit("\n", 2)[0] + "\n"))
    assert missing.close_state == "missing_footer" and not missing.clean
    opened = parse_tunnel_file(StringIO(session("Wio L2 Pro", closed=False)))
    assert opened.close_state == "open" and not opened.clean
    disagreement = parse_tunnel_file(StringIO(session("Wio L2 Pro", received=3)))
    assert disagreement.close_state == "torn" and not disagreement.clean


@pytest.mark.parametrize("replacement", [
    '"version": 2', '"version": true', '"model": "other"',
    '"model": []', '"recorder_version": ""',
])
def test_unsupported_or_missing_header_fields_are_rejected(replacement):
    source = session("Heltec V4-R8")
    marker = ('"version": 1' if "version" in replacement and "recorder" not in replacement
              else '"model": "Heltec V4-R8"' if "model" in replacement
              else '"recorder_version": "1.4.0"')
    with pytest.raises(TunnelFileError):
        parse_tunnel_file(StringIO(source.replace(marker, replacement, 1)))


@pytest.mark.parametrize("field,value", [
    ("received", '"2"'), ("dropped", -1), ("write_faults", True),
    ("closed", 1),
])
def test_footer_requires_typed_fields(field, value):
    source = session("Cardputer ADV")
    old = '"closed": true' if field == "closed" else f'"{field}": {2 if field == "received" else 0}'
    with pytest.raises(TunnelFileError):
        parse_tunnel_file(StringIO(source.replace(old, f'"{field}": {json.dumps(value) if isinstance(value, bool) else value}', 1)))


def test_duplicate_field_and_trailing_record_are_rejected():
    source = session("Wio L2 Pro")
    with pytest.raises(TunnelFileError, match="invalid JSONL"):
        parse_tunnel_file(StringIO(source.replace('"version": 1', '"version": 1, "version": 1', 1)))
    with pytest.raises(TunnelFileError, match="after close"):
        parse_tunnel_file(StringIO(source + '{"record":"receive"}\n'))


@pytest.mark.parametrize("model", ["Wio L2 Pro", "Heltec V4-R8", "Cardputer ADV"])
def test_required_fields_cannot_be_omitted_for_any_model(model):
    records = [json.loads(line) for line in session(model).splitlines()]
    for field in ("version", "model", "recorder_version"):
        changed = [record.copy() for record in records]
        changed[0].pop(field)
        with pytest.raises(TunnelFileError):
            parse_tunnel_file(StringIO("".join(json.dumps(record) + "\n" for record in changed)))
    for field in ("received", "dropped", "write_faults", "closed"):
        changed = [record.copy() for record in records]
        changed[-1].pop(field)
        with pytest.raises(TunnelFileError):
            parse_tunnel_file(StringIO("".join(json.dumps(record) + "\n" for record in changed)))
