"""Read saved sweep bins and measure a reference in the last continuous stretch of IQ."""

import re
from dataclasses import asdict
from math import sqrt

from flask import abort, current_app, request, session

from src.core import kept_files
from src.core.sdr import spectrum
from src.core.toolkit import rf_measure
from src.core.toolkit.spectrum_bins import SpectrumBins

from .wire_audio import _sources

FFT_SIZE = 1024
MAX_FRAMES = 128


def _current(call):
    event = request.get_json()
    key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if key != call.document_id or event["revision"] != call.document.revision:
        abort(409, description="The selection changed. Reopen Spectrum.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if snapshot.get("revision") != event["registryRevision"]:
        abort(409, description="The command list changed. Reopen Spectrum.")


def _classify(call):
    data = call.request
    if "id" in data:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", data["id"]) or kept_files.is_device_name(data["id"]):
            abort(400, description="Open a saved sweep first.")
    elif not re.fullmatch(r"[0-9a-f]{24}", data["record"]) or data["referenceHz"] <= 0:
        abort(400, description="Choose a recording and a positive reference frequency in Hz.")
    return {"READ"}, set()


def _rank(call):
    _current(call)
    saved = spectrum.load(call.request["id"])
    if saved is None:
        abort(404, description="Saved sweep unavailable. Refresh saved sweeps.")
    cells = [cell for _, row in saved.rows for cell in row]
    bins = [cell for cell in cells if saved.start_hz <= cell.freq_hz <= saved.stop_hz]
    peaks = spectrum.peaks(bins)
    # Merge bin footprints. Overlapping passes must not fill a hole elsewhere.
    edge = saved.start_hz
    missing = 0
    for left, right in sorted((b.freq_hz - b.width_hz / 2, b.freq_hz + b.width_hz / 2)
                              for b in bins):
        missing += max(0, left - edge)
        edge = max(edge, right)
    missing += max(0, saved.stop_hz - edge)
    incomplete = (saved.state != "ended" or saved.empty_reason or missing or len(bins) != len(cells)
                  or any(not row for _, row in saved.rows))
    return dict(kind="rankedSweep", id=saved.id, state=saved.state,
                quality="missing" if not bins else "incomplete" if incomplete else "complete",
                bins=len(bins), distinct=len({b.freq_hz for b in bins}),
                withheld=len(cells) - len(bins), uncoveredHz=missing,
                peaks=[dict(**b.to_json(), uncertaintyHz=b.width_hz / sqrt(12)) for b in peaks])


def _recordings(call):
    _current(call)
    rows = []
    withheld = 0
    for source in _sources():
        if source is None:
            withheld += 1
        elif source.iq:
            if len(rows) >= 100 or source.samples > MAX_FRAMES * FFT_SIZE:
                withheld += 1
            else:
                rows.append(source.summary())
    return dict(kind="spectrumRecordings", recordings=rows, withheld=withheld,
                maxSamples=MAX_FRAMES * FFT_SIZE)


def _analyze(source, reference):
    average = SpectrumBins(fft_size=FFT_SIZE, max_rows=1)
    independent = SpectrumBins(fft_size=FFT_SIZE, max_rows=MAX_FRAMES, alpha=1)
    missing = segment_samples = 0
    center = None
    for block in source.iq:
        if block.gap_before or block.frequency != center:
            segment_samples = 0
        center = block.frequency
        segment_samples += len(block.samples)
        missing += block.gap_before
        average.feed(block)
        independent.feed(block)

    # The last retained row may predate a gap followed by only a partial frame.
    frames = segment_samples // FFT_SIZE
    rows = independent.rows
    latest = average.rows[0] if frames else None
    window = source.rate / 2
    if frames:
        measurement = rf_measure.measure_reference(
            rows[-frames:], source="SigMF", reference=reference, window_hz=window)
    else:
        measurement = rf_measure.NoEstimate("incomplete_frame")
    if isinstance(measurement, rf_measure.NoEstimate):
        result = asdict(measurement)
    else:
        result = dict(**asdict(measurement), error_hz=measurement.error_hz,
                      error_ppm=measurement.error_ppm, uncertainty_ppm=measurement.uncertainty_ppm)
    return dict(kind="referenceSpectrum", record=source.record, referenceHz=reference,
                windowHz=window, frames=frames, priorFrames=len(rows) - frames,
                missingSamples=missing, partialSamples=source.samples - len(rows) * FFT_SIZE,
                dropped=average.dropped, withheldSamples=source.samples,
                average=asdict(latest) if latest else None, measurement=result)


def _reference(call):
    _current(call)
    record = call.request["record"]
    source = next((s for s in _sources(record) if s and s.iq), None)
    if not source or source.samples > FFT_SIZE * MAX_FRAMES:
        abort(409, description="Recording changed or unavailable. List IQ recordings again.")
    try:
        return _analyze(source, call.request["referenceHz"])
    except (OSError, ValueError, OverflowError):
        abort(400, description="Cannot read the samples. Check the recording and reference.")


def bind(services):
    _rank.classify = _reference.classify = _classify
    return {"spectrum.rank": _rank, "spectrum.recordings": _recordings,
            "spectrum.reference": _reference}
