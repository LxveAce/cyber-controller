"""Receiver, decoder and spectrum data independent of device access."""

from dataclasses import dataclass

from .codec import (
    Record, boolean, checked, choice, epoch, filename, identifier, integer,
    json_value, mapping, nonnegative, note, number, optional, pattern, scalar,
    sequence, structure, text,
)

_receiver_id = pattern(r"(?:rtlsdr|hackrf|other):[A-Za-z0-9_.-]{1,57}|lora:[0-9]{1,3}-[0-9]{1,3}")
_check = structure(at=epoch, ok=boolean, detail=note, sample_loss=optional(nonnegative))
_job_state = choice("starting", "running", "stopping", "ended", "failed")


def _hz(value):
    return integer(value, 1)


@dataclass(frozen=True)
class Receiver(Record):
    id: str = checked(_receiver_id)
    kind: str = checked(choice("rtlsdr", "hackrf", "lora", "other"))
    index: int | None = checked(optional(integer))
    serial: str = checked(text)
    product: str = checked(text)
    tuner: str = checked(text)
    label: str = checked(text)
    owner: str | None = checked(optional(identifier))
    ppm_applied: float | None = checked(optional(number))
    ppm_pending: float | None = checked(optional(number))
    last_check: dict | None = checked(optional(_check))

    def __post_init__(self):
        if not self.id.startswith(self.kind + ":"):
            raise ValueError("receiver kind does not match its id")


@dataclass(frozen=True)
class DecoderJob(Record):
    id: str = checked(identifier)
    decoder: str = checked(choice(
        "rtl_433", "rtl_power", "hackrf_sweep", "rtl_fm", "readsb", "dump1090", "rtl_adsb",
    ))
    receiver_id: str = checked(_receiver_id)
    options: dict = checked(mapping(json_value))
    state: str = checked(_job_state)
    started_at: float = checked(epoch)
    ended_at: float | None = checked(optional(epoch))
    end_words: str = checked(note)
    records: int = checked(integer)
    dropped: int = checked(integer)
    program: str = checked(filename)


@dataclass(frozen=True)
class DecoderRecord(Record):
    seq: int = checked(integer)
    time_utc: float = checked(epoch)
    job_id: str = checked(identifier)
    frequency_hz: int | None = checked(optional(_hz))
    rssi_db: float | None = checked(optional(number))
    snr_db: float | None = checked(optional(number))
    model: str = checked(text)
    device_id: str = checked(text)
    fields: dict = checked(mapping(scalar, 64))


@dataclass(frozen=True)
class SpectrumBin(Record):
    freq_hz: int = checked(_hz)
    width_hz: int = checked(_hz)
    power_db: float = checked(number)


_bins = sequence(SpectrumBin.from_json)


def _row(value):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError("expected time and bins")
    return epoch(value[0]), _bins(value[1])


@dataclass(frozen=True)
class SpectrumResult(Record):
    id: str = checked(identifier)
    receiver_id: str = checked(_receiver_id)
    start_hz: int = checked(_hz)
    stop_hz: int = checked(_hz)
    bin_hz: int = checked(_hz)
    rows: tuple[tuple[float, tuple[SpectrumBin, ...]], ...] = checked(sequence(_row))
    peaks: tuple[SpectrumBin, ...] = checked(sequence(SpectrumBin.from_json, 8))
    state: str = checked(_job_state)
    empty_reason: str = checked(note)


@dataclass(frozen=True)
class Recording(Record):
    name: str = checked(filename)
    time_utc: float = checked(epoch)
    freq_hz: int = checked(_hz)
    mode: str = checked(identifier)
    seconds: float = checked(nonnegative)
    bytes: int = checked(integer)
    sample_rate: int = checked(lambda v: integer(v, 1))
    valid: bool = checked(boolean)
