"""Review MakerPhone 2 classic PCAP metadata in memory."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO

from .classic_file import ClassicFile
from .phone_survey import PhoneSurvey

_BYTE_LIMIT = 16 * 1024 * 1024
_RECORD_LIMIT = 100_000
_SURVEY_WRAP_US = (1 << 32) * 1000


@dataclass(frozen=True)
class PhoneCaptureReview:
    """Duration spans the first and last recorded frames when uptime never decreases."""

    records: int
    captured_bytes: int
    original_bytes: int
    truncated_records: int
    uptime_decreases: int
    duration_us: int | None
    survey_rows: int | None
    survey_precision_ms: int | None
    pairing_uncertainty: str
    clock_basis: str = "Device uptime at reception"
    precision_us: int = 1


def _pairing_problem(
    survey: PhoneSurvey | None,
    recording_ref: str | None,
    shared_uptime_confirmed: bool,
    last_us: int | None,
    decreases: int,
) -> str | None:
    if survey is None:
        return "No survey supplied."
    if not recording_ref or recording_ref != survey.recording_ref:
        return "A shared session has not been established."
    if shared_uptime_confirmed is not True:
        return "A common device uptime clock has not been confirmed."
    if last_us is None:
        return "The recording contains no frames."
    if decreases or survey.uptime_decreases:
        return "Uptime decreased. A reset, counter wrap or reordering is possible."
    if survey.precision_ms is None or survey.missing_uptime_rows:
        return "The survey lacks a reliable save time for every row."
    if last_us >= _SURVEY_WRAP_US:
        return "The survey counter can wrap before this recording ends."
    return None


def review_phone_capture(
    data: bytes,
    *,
    recording_ref: str | None = None,
    survey: PhoneSurvey | None = None,
    shared_uptime_confirmed: bool = False,
) -> PhoneCaptureReview:
    """Compare counts only with a read_phone_survey result from the same session.

    Supply an independent session reference for the capture. Confirm shared uptime
    only with evidence of the same device boot and clock origin. Neither file
    establishes this, and matching filenames or similar times are insufficient.
    """
    if not isinstance(data, bytes):
        raise ValueError("Provide the recording as PCAP bytes.")
    if len(data) > _BYTE_LIMIT:
        raise ValueError("Recording exceeds the file size limit.")
    if recording_ref is not None and (
        not isinstance(recording_ref, str)
        or len(recording_ref) > 256
        or not recording_ref.strip()
        or not recording_ref.isprintable()
    ):
        raise ValueError("Provide a printable recording reference of 1 to 256 characters.")

    capture = ClassicFile(BytesIO(data))
    header = capture.header
    if header.link_type != 105:
        raise ValueError("Expected the raw 802.11 link type (105).")
    if header.byte_order != "little" or header.precision != "us":
        raise ValueError("Expected little-endian PCAP with microsecond timestamps.")
    if header.snaplen != 1024:
        raise ValueError("Expected a snapshot length of 1024 bytes.")
    if any(data[8:16]):
        raise ValueError("Expected zeroes in the reserved PCAP fields.")

    records = captured = original = truncated = decreases = 0
    first_us = last_us = None
    for records, record in enumerate(capture, 1):
        if records > _RECORD_LIMIT:
            raise ValueError("Recording exceeds the record limit.")
        size = len(record.data)
        if not size:
            raise ValueError("Unexpected empty frame in recording.")
        captured += size
        original += record.original_length
        truncated += size < record.original_length
        uptime_us = record.timestamp_ns // 1000
        if first_us is None:
            first_us = uptime_us
        if last_us is not None and uptime_us < last_us:
            decreases += 1
        last_us = uptime_us

    duration = None
    if first_us is not None and last_us is not None and not decreases:
        duration = last_us - first_us
    problem = _pairing_problem(survey, recording_ref, shared_uptime_confirmed, last_us, decreases)
    paired = survey if problem is None else None
    return PhoneCaptureReview(
        records=records,
        captured_bytes=captured,
        original_bytes=original,
        truncated_records=truncated,
        uptime_decreases=decreases,
        duration_us=duration,
        survey_rows=paired.rows if paired else None,
        survey_precision_ms=paired.precision_ms if paired else None,
        pairing_uncertainty=problem or (
            "Survey times mark saves. The summaries cannot establish overlap or match frames."
        ),
    )
