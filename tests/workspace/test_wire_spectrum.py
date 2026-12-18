"""Generate offline inputs for the signed-in Spectrum page and check its raw replies."""

import cmath
import json
import math
import struct
import sys
from contextlib import contextmanager, redirect_stderr
from dataclasses import asdict
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.core import install
from src.core.field.sdr import SpectrumBin, SpectrumResult
from src.core.sdr import discovery, runner, spectrum
from src.core.sdr.owner import ReceiverOwner
from src.core.toolkit import rf_measure
from src.core.toolkit.sample_blocks import SampleBlocks
from src.core.toolkit.spectrum_bins import SpectrumBins
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in
from tests.workspace.test_wire_input_state import blocked

HOME = "/work/scan/spectrum"
RANK, LIST, MEASURE = "spectrum.rank", "spectrum.recordings", "spectrum.reference"
CENTER = 100_000_000
SIZE = 1024


def tone(folder, name, offsets, *, gap=0, tail=0, center=CENTER):
    captures = [{"core:sample_start": 0}]
    if gap:
        captures.append({"core:sample_start": SIZE, "core:global_index": SIZE + gap})
    if center is not None:
        for row in captures:
            row["core:frequency"] = center
    metadata = {"global": {"core:version": "1.2.6", "core:datatype": "cf32_le",
                           "core:sample_rate": SIZE * 10, "core:description": "private label"},
                "captures": captures, "annotations": []}
    samples = bytearray()
    for offset in offsets:
        for i in range(SIZE):
            value = cmath.exp(1j * math.tau * i * offset / SIZE)
            samples.extend(struct.pack("<ff", value.real, value.imag))
    (folder / (name + ".sigmf-meta")).write_text(json.dumps(metadata), encoding="utf-8")
    (folder / (name + ".sigmf-data")).write_bytes(samples + bytes(8 * tail))


def sweeps():
    cells = tuple(SpectrumBin(105 + i * 10, 10, -60 + i) for i in range(10))
    repeat = (SpectrumBin(105, 10, -11), SpectrumBin(125, 10, -11))
    for name, rows, state in [
        ("full", ((1700000000, cells), (1700000001, repeat)), "ended"),
        ("other", ((1700000002, cells),), "ended"),
        ("hole", ((1700000003, cells[:3] + cells[5:] + (SpectrumBin(225, 10, -1),)),), "ended"),
        ("partial", ((1700000004, cells),), "failed"),
        ("empty", (), "ended"),
    ]:
        strongest = spectrum.peaks((cell for _, row in rows for cell in row), 1) if name != "hole" else []
        spectrum.save(SpectrumResult(name, "rtlsdr:private", 100, 200, 10, rows,
                                     tuple(strongest), state, ""))


@contextmanager
def desktop(home):
    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch("subprocess.Popen", blocked),
        patch("serial.Serial.open", blocked),
        patch("serial.tools.list_ports.comports", blocked),
        patch.object(discovery, "list_receivers", blocked),
        patch.object(runner, "run_program", blocked),
        patch.object(spectrum, "run_sweep", blocked),
        patch.object(install, "sdr_dir", return_value=home),
        factory() as app,
    ):
        app.config["WORKSPACE_ENABLED"] = True
        app.extensions["cc_field"]._services["receiver_owner"] = ReceiverOwner()
        sweeps()
        folder = home / "recordings"
        folder.mkdir(exist_ok=True)
        tone(folder, "a", (3, 3))
        tone(folder, "b", (3, 9))
        tone(folder, "c", (3, 9), gap=37)
        (folder / "unpaired.sigmf-meta").write_bytes(b"{}")
        yield sign_in(app)


@pytest.fixture
def send(tmp_path):
    with desktop(tmp_path) as (client, headers):
        _, boot, _ = bootstrap(client, HOME)
        assert "fixture" not in boot["capabilities"]
        registry = client.get(COMMANDS).json
        assert {RANK, LIST, MEASURE} <= {c["id"] for c in registry["commands"]
                                        if c["dangerClass"] == ["READ"]}

        def post(command, data=None, extra=None, **changes):
            event = dict(id=command, request=data or {}, documentId=boot["documentId"],
                         revision=boot["revision"], registryRevision=registry["revision"])
            return client.post(INVOKE, headers=headers | (extra or {}), json=event | changes)

        yield post


def check_sweep(result):
    saved = spectrum.load(result["id"])
    bins = [b for _, row in saved.rows for b in row if saved.start_hz <= b.freq_hz <= saved.stop_hz]
    assert result["bins"] == len(bins)
    assert result["withheld"] == sum(len(row) for _, row in saved.rows) - len(bins)
    assert result["peaks"] == [dict(**b.to_json(), uncertaintyHz=b.width_hz / math.sqrt(12))
                               for b in spectrum.peaks(bins)]
    assert "private" not in json.dumps(result)


def check_iq(path, result):
    reader = SampleBlocks(path)
    average = SpectrumBins(max_rows=1)
    independent = SpectrumBins(alpha=1)
    missing = 0
    for block in reader:
        missing += block.gap_before
        average.feed(block)
        independent.feed(block)
    assert result["missingSamples"] == missing
    assert result["withheldSamples"] == reader.sample_count
    assert result["dropped"] == average.dropped
    assert result["average"] == json.loads(json.dumps(asdict(average.rows[-1])))
    rows = [r for r in independent.rows if r.segment == average.rows[-1].segment]
    assert result["frames"] == len(rows)
    assert result["priorFrames"] == len(independent.rows) - len(rows)
    expected = rf_measure.measure_reference(rows, source="SigMF", reference=result["referenceHz"],
                                            window_hz=reader.sample_rate / 2)
    data = asdict(expected)
    if isinstance(expected, rf_measure.FrequencyMeasurement):
        data.update(error_hz=expected.error_hz, error_ppm=expected.error_ppm,
                    uncertainty_ppm=expected.uncertainty_ppm)
    assert result["measurement"] == json.loads(json.dumps(data))
    assert "private" not in json.dumps(result)


def test_reopen_rank_and_coverage(send):
    for name, quality, missing in [("full", "complete", 0), ("hole", "incomplete", 20),
                                   ("partial", "incomplete", 0), ("empty", "missing", 100)]:
        assert send("spectrum.snapshot", {"id": name}).json["result"]["id"] == name
        result = send(RANK, {"id": name}).json["result"]
        check_sweep(result)
        assert (result["quality"], result["uncoveredHz"]) == (quality, missing)
        if name == "full":
            assert [b["freq_hz"] for b in result["peaks"]] == [105, 125, 195, 185, 175, 165, 155, 145]
        if name == "empty":
            assert result["peaks"] == []


def test_tone_change_and_gap_reset(send, tmp_path):
    library = send(LIST).json["result"]
    assert library["withheld"] == 1
    results = []
    for name, row in zip("abc", library["recordings"], strict=True):
        result = send(MEASURE, dict(record=row["record"], referenceHz=CENTER)).json["result"]
        check_iq(tmp_path / "recordings" / (name + ".sigmf-meta"), result)
        results.append(result)
    first, mixed, reset = results
    assert first["average"]["power_db"] != mixed["average"]["power_db"]
    assert mixed["measurement"]["measured_hz"] == CENTER + 60
    assert reset["measurement"]["measured_hz"] == CENTER + 90
    assert reset["measurement"]["uncertainty_hz"] == pytest.approx(10 / math.sqrt(12))
    assert reset["average"]["power_db"][515] < -100 < mixed["average"]["power_db"][515]
    assert reset["average"]["power_db"][521] == pytest.approx(0, abs=1e-5)


def test_missing_center_and_partial_segment_withhold_estimates(send, tmp_path):
    folder = tmp_path / "recordings"
    tone(folder, "d", (3,), center=None)
    tone(folder, "e", (3,), gap=37, tail=55)
    records = send(LIST).json["result"]["recordings"]
    for row, reason in zip(records[3:], ("missing_center", "incomplete_frame"), strict=True):
        result = send(MEASURE, dict(record=row["record"], referenceHz=CENTER)).json["result"]
        assert result["measurement"]["reason"] == reason
        assert "measured_hz" not in result["measurement"]
    assert result["average"] is None and result["partialSamples"] == 55


def test_stale_denied_and_invalid_never_enter_engines(send):
    record = send(LIST).json["result"]["recordings"][0]["record"]
    data = dict(record=record, referenceHz=CENTER)
    with (
        patch.object(spectrum, "load", side_effect=blocked) as load,
        patch.object(SpectrumBins, "feed", side_effect=blocked) as feed,
        patch.object(rf_measure, "measure_reference", side_effect=blocked) as measure,
        patch.object(SampleBlocks, "__init__", side_effect=blocked) as read,
    ):
        for command, params in [(RANK, {"id": "full"}), (LIST, {}), (MEASURE, data)]:
            assert send(command, params, revision=-1).status_code == 409
            assert send(command, params, registryRevision="old").status_code == 409
            assert send(command, params, extra={"X-CSRF-Token": "invalid"}).status_code == 403
        assert send(MEASURE, data, extra={"X-Forwarded-For": "192.0.2.1"}).status_code == 403
        assert send(MEASURE, data | {"referenceHz": 0}).status_code == 400
        for name in ("../invalid", "NUL"):
            assert send(RANK, {"id": name}).status_code == 400
        for guard in (load, feed, measure, read):
            guard.assert_not_called()


def serve():
    with TemporaryDirectory() as directory, redirect_stderr(StringIO()), desktop(Path(directory)) as pair:
        client, _ = pair
        folder = Path(directory) / "recordings"
        paths = {}
        for line in sys.stdin:
            message = json.loads(line)
            path = message["path"]
            assert path in (HOME, COMMANDS, INVOKE) or path.startswith("/work/assets/")
            if path == INVOKE:
                command = message["json"]["id"]
                assert command in (RANK, LIST, MEASURE, "spectrum.live", "spectrum.library",
                                   "spectrum.snapshot")
            response = client.open(**message)
            if path == INVOKE and response.status_code == 200:
                result = response.json["result"]
                if command == RANK:
                    check_sweep(result)
                if command == LIST:
                    names = "abcd" if paths else "abc"
                    paths = {row["record"]: folder / (name + ".sigmf-meta")
                             for name, row in zip(names, result["recordings"], strict=True)}
                    if names == "abc":
                        tone(folder, "d", (3,), gap=37, tail=55)
                if command == MEASURE and result["average"]:
                    check_iq(paths[result["record"]], result)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    serve()
