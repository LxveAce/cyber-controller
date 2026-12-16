"""Rehearse image placement and readback coverage entirely in memory."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .image_ranges import ImageMap, ImageRange


@dataclass(frozen=True, slots=True)
class Span:
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class MemoryCheck:
    memory: bytes
    protected: tuple[Span, ...]
    written: tuple[Span, ...]
    not_written: tuple[Span, ...]
    verified: tuple[Span, ...]
    mismatched: tuple[Span, ...]
    uncertain: tuple[Span, ...]
    completion: Literal["complete", "short"]
    verdict: Literal[
        "simulated_match", "simulated_mismatch", "simulated_incomplete", "simulated_unverified"
    ]
    simulated: Literal[True] = True
    hardware_verified: Literal[False] = False


def _add(spans: list[Span], address: int) -> None:
    if spans and spans[-1].end == address:
        spans[-1] = Span(spans[-1].start, address + 1)
    else:
        spans.append(Span(address, address + 1))


def rehearse_image(
    image: ImageMap,
    memory: bytes,
    *,
    base: int = 0,
    protected: tuple[Span, ...] = (),
    write_limit: int | None = None,
    readback: bytes | None = None,
) -> MemoryCheck:
    """Apply mapped bytes to a RAM copy; compare only bytes this rehearsal wrote.

    A write limit simulates a short operation. Readback is supplied test data, never
    acquired from a device. Unwritten and unobserved bytes remain uncertain.
    """
    if type(image) is not ImageMap or type(memory) is not bytes:
        raise ValueError("Expected a validated image map and memory bytes")
    if type(base) is not int or base < 0:
        raise ValueError("Expected a nonnegative memory base")
    if write_limit is not None and (type(write_limit) is not int or write_limit < 0):
        raise ValueError("Expected a nonnegative write limit")
    if readback is not None and (type(readback) is not bytes or len(readback) != len(memory)):
        raise ValueError("Readback must match the memory window")
    if type(protected) is not tuple or any(type(span) is not Span for span in protected):
        raise ValueError("Expected protected address spans")

    end = base + len(memory)
    previous = base
    for span in protected:
        if (type(span.start) is not int or type(span.end) is not int
                or not base <= span.start < span.end <= end or span.start < previous):
            raise ValueError("Protected spans must be ordered, disjoint and within memory")
        previous = span.end

    if type(image.ranges) is not tuple or not image.ranges:
        raise ValueError("Expected nonempty image ranges")
    previous = base
    for part in image.ranges:
        if (type(part) is not ImageRange or type(part.start) is not int
                or type(part.data) is not bytes or not part.data
                or part.start < previous or part.end > end):
            raise ValueError("Image ranges must be ordered, disjoint and within memory")
        previous = part.end

    result = bytearray(memory)
    blocked: list[Span] = []
    written: list[Span] = []
    not_written: list[Span] = []
    verified: list[Span] = []
    mismatched: list[Span] = []
    uncertain: list[Span] = []
    remaining = write_limit
    guard = 0
    for part in image.ranges:
        for offset, expected in enumerate(part.data):
            address = part.start + offset
            while guard < len(protected) and protected[guard].end <= address:
                guard += 1
            if guard < len(protected) and protected[guard].start <= address:
                _add(blocked, address)
                continue
            if remaining == 0:
                _add(not_written, address)
                _add(uncertain, address)
                continue
            result[address - base] = expected
            _add(written, address)
            if remaining is not None:
                remaining -= 1
            if readback is None:
                _add(uncertain, address)
            elif readback[address - base] == expected:
                _add(verified, address)
            else:
                _add(mismatched, address)

    completion = "short" if not_written else "complete"
    if mismatched:
        verdict = "simulated_mismatch"
    elif not_written:
        verdict = "simulated_incomplete"
    elif readback is None or not written:
        verdict = "simulated_unverified"
    else:
        verdict = "simulated_match"
    return MemoryCheck(
        bytes(result), tuple(blocked), tuple(written), tuple(not_written),
        tuple(verified), tuple(mismatched), tuple(uncertain), completion, verdict,
    )
