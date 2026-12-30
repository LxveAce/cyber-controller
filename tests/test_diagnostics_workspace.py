import json
from dataclasses import replace
from unittest.mock import patch

import pytest

from src.core.drive import report
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.field.source import SourceRef
from tests.test_drive_report import saved, sighting


def surveys(store):
    board = SourceRef("board", "private-board", via="C:/private", hops=None, air=False)
    radio = SourceRef("host_ble", "private-radio", via="", hops=None, air=False)
    a = saved(store, sighting(seconds=3, source=board), sighting(seconds=0, source=board),
              sighting(seconds=6, source=board), sighting(source=radio, kind="ble"))
    b = saved(store, sighting(seconds=4, source=board), sighting(seconds=5, source=board))
    store.save(replace(store.load(b), sources=(board, radio), name="private drive"))
    return [store.load(a), store.load(b)]


def test_saved_sources_align_without_exporting_identity(tmp_path):
    store = SessionStore(tmp_path)
    front = Front(store, None, "")
    pair = surveys(store)
    result = report.survey_diagnostics(front, pair, 128)
    assert result["saved"]["rows"] == [4, 2]
    board, ble = result["saved"]["sources"]
    assert board["family"] == "board"
    assert board["baseline"] == dict(rows=3, recorded=True, span_seconds=6, mean_interval_ms=3000)
    assert board["comparison"]["mean_interval_ms"] == 1000
    assert ble["baseline"]["rows"] == 1 and ble["baseline"]["mean_interval_ms"] is None
    assert ble["comparison"] == dict(rows=0, recorded=False, span_seconds=None, mean_interval_ms=None)
    for forbidden in ("private", "C:/", "02:00:", "Lab", pair[0].id, pair[1].id):
        assert forbidden not in json.dumps(result)


def test_parser_measures_only_the_repeated_synthetic_dataset(tmp_path):
    store = SessionStore(tmp_path)
    front = Front(store, None, "")
    pair = surveys(store)
    with patch.object(report.wardrive_import, "read_wigle_file",
                      wraps=report.wardrive_import.read_wigle_file) as parser:
        for size in (128, 128, 1024):
            trial = report.survey_diagnostics(front, pair, size)["synthetic"]
            data = parser.call_args.args[0]
            assert trial["samples"] == size == len(data.splitlines()) - 2
            assert trial["bytes"] == len(data.encode()) and "Lab" not in data
            assert trial["ns_per_sample"] == trial["elapsed_ns"] / size > 0
        assert parser.call_args_list[0] == parser.call_args_list[1]
        assert report.survey_diagnostics(front, pair, 0)["synthetic"] is None
        empty = [store.load(saved(store)), store.load(saved(store))]
        assert report.survey_diagnostics(front, empty, 128)["synthetic"] is None
        assert report.survey_diagnostics(front, [], 128)["synthetic"] is None
        assert parser.call_count == 3


def test_incomplete_comparison_never_runs_trial(tmp_path):
    store = SessionStore(tmp_path)
    front = Front(store, None, "")
    pair = surveys(store)
    store.append(pair[0].id, "observations", [{}])
    with pytest.raises(ValueError), patch.object(report, "_parser_trial", side_effect=AssertionError):
        report.survey_diagnostics(front, pair, 128)
