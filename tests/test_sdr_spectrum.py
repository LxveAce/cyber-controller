from dataclasses import replace

import pytest

from src.core import tool_process
from src.core.field.sdr import Receiver, SpectrumBin
from src.core.sdr import bands, calibration, discovery, owner, programs, runner, spectrum


RTL = Receiver("rtlsdr:ABC", "rtlsdr", 0, "ABC", "RTL", "", "", None, None, None, None)
HACKRF = replace(RTL, id="hackrf:" + "a" * 32, kind="hackrf", serial="a" * 32)
POWER = b"date, 12:00:00, 88000000, 88400000, 100000.00, 32, -54.1, -42, -42, -99\n"
SWEEP = b"date, 12:00:01.125000, 88000000, 88500000, 250000.00, 80, -21.5, -70\n"


@pytest.fixture
def receivers(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_SDR_DIR", str(tmp_path))
    monkeypatch.setattr(discovery, "list_receivers", lambda: [RTL, HACKRF])
    monkeypatch.setattr(discovery, "_other_rtl_user", lambda: False)
    monkeypatch.setattr(programs, "find", lambda name: programs.ProgramInfo(name, name, "help"))
    prefs = {}
    monkeypatch.setattr(calibration, "load_settings", lambda: prefs)
    monkeypatch.setattr(calibration, "patch_settings", prefs.update)
    return owner.build(None)


def test_power_cells_stop_at_bad_text_and_rank_distinct_midpoints():
    cells = spectrum.parse_power_line(POWER.decode())
    assert cells[0] == SpectrumBin(88_050_000, 100_000, -54.1)
    assert spectrum.peaks([*cells, replace(cells[0], power_db=-31)], 3) == [
        replace(cells[0], power_db=-31), cells[1], cells[2],
    ]
    assert spectrum.parse_power_line("d,t,10,40,5,1,nan,-45,bad,-5") == [SpectrumBin(18, 5, -45)]
    assert not spectrum.parse_power_line("d,t,0,1e8,100,1,-45")
    assert not spectrum.parse_power_line("d,t,10,40,5,inf,-45")


@pytest.mark.parametrize("device, output, peak", [
    (RTL, POWER, 88_150_000), (HACKRF, SWEEP, 88_125_000),
])
def test_one_shot_sweep_round_trip(receivers, monkeypatch, device, output, peak):
    def run(argv, *, on_bytes, on_line, should_cancel):
        assert receivers.owner_of(device.id) and not should_cancel()
        assert "-1" in argv and argv[argv.index("-d") + 1] == device.serial
        if device == HACKRF:
            assert argv[0] == "hackrf_sweep" and argv[argv.index("-a") + 1] == "0"
        assert argv[argv.index("-p") + 1] == ("0" if device == HACKRF else "-7")
        on_line(POWER.decode())
        on_bytes(output[:20])
        on_bytes(output[20:])
        return runner.EndInfo(0, True, True, "", 0)

    monkeypatch.setattr(runner, "run_program", run)
    calibration.apply(RTL.id, -7)
    width = 250_000 if device == HACKRF else 100_000
    result = spectrum.run_sweep(receivers, device.id, 88_000_000, 108_000_000, width, 8)
    assert receivers.owner_of(device.id) is None
    assert result.state == "ended" and result.peaks[0].freq_hz == peak
    assert spectrum.load(result.id) == result
    assert spectrum.list_results()[0]["id"] == result.id
    assert spectrum.load("../outside") is None


def test_busy_ambiguous_and_empty_sweeps(receivers, monkeypatch):
    args = (receivers, RTL.id, 88_000_000, 108_000_000, 100_000, 8)
    claim = receivers.claim(RTL.id, "listen")
    with pytest.raises(owner.Busy):
        spectrum.run_sweep(*args)
    receivers.release(claim)
    monkeypatch.setattr(discovery, "list_receivers", lambda: [RTL, replace(RTL, id="rtlsdr:index1")])
    with pytest.raises(ValueError):
        spectrum.run_sweep(*args)
    monkeypatch.setattr(discovery, "list_receivers", lambda: [RTL])
    monkeypatch.setattr(runner, "run_program", lambda *a, **kw: runner.EndInfo(1, True, False, "", 0))
    result = spectrum.run_sweep(*args)
    assert not result.rows and "No samples" in result.empty_reason
    assert receivers.owner_of(RTL.id) is None


def test_overflow_keeps_only_complete_lines_in_the_final_window(receivers, monkeypatch):
    def run(argv, *, on_bytes, on_line, should_cancel):
        on_bytes(SWEEP)
        on_bytes(b"x" * 65536)
        on_bytes(b"\n" + POWER)
        return runner.EndInfo(0, True, True, "", 0)

    monkeypatch.setattr(runner, "run_program", run)
    result = spectrum.run_sweep(receivers, RTL.id, 88_000_000, 108_000_000, 100_000, 8)
    assert result.state == "failed" and result.peaks[0].power_db == -42


def test_clock_requires_stability_and_explicit_application(receivers, monkeypatch):
    values = [0, 1, 2, 15, 16, 12]

    def run(argv, *, on_bytes, on_line, should_cancel):
        assert argv == ["rtl_test", "-d", "0", "-p"]
        on_line("  0: Realtek, RTL, SN: ABC")
        on_bytes(b"lost at least 128 bytes\n")
        for value in values:
            on_bytes(f"real sample rate: 2048000 current PPM: -7 cumulative PPM: {value}\n".encode())
        return runner.EndInfo(tool_process.CANCELLED, True, False, "", 0)

    monkeypatch.setattr(runner, "run_program", run)
    report = calibration.measure(RTL.id)
    assert report["ppm_pending"] == 12 and calibration.applied_ppm(RTL.id) == 0
    calibration.apply(RTL.id, 12)
    values[5] = 13
    report = calibration.measure(RTL.id)
    assert report["ppm_pending"] is None and report["choices"] == [0, 12]
    with pytest.raises(ValueError):
        calibration.apply(RTL.id, 201)


def test_regional_channels_and_overlapping_labels():
    us = {p["key"]: p for p in bands.presets("us")}
    eu = {p["key"]: p for p in bands.presets("GB")}
    assert "pmr" in eu and "frs" not in eu
    assert bands.step(462_712_500, us["frs"], 1) == 467_562_500
    assert bands.step(118_000_000, eu["air"], 3) == 118_025_000
    assert bands.presets("JP")[0]["start_hz"] == 82_500_000
    assert bands.labels(121_500_000, "GB") == ["Air emergency", "Air voice"]
    assert bands.labels(121_500_000, "GB", eu["air"])[0] == "Air voice"
