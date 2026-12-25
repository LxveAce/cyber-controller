"""The antenna calculator page's command. Pure arithmetic: no board, no file, no network."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from src.core import antenna_calc

from ..kit.commands import Limit, Named, Panel, Refused

antenna = Panel("calculator", "antenna", "Antenna", drawn="page")


@dataclass(frozen=True)
class Lengths:
    freq: Annotated[float, Limit(above=0)]
    unit: Literal["hz", "khz", "mhz", "ghz"]
    vf: Annotated[float, Limit(above=0, high=1)]


@dataclass(frozen=True)
class Measure:
    m: float
    cm: float
    mm: float
    inches: Annotated[float, Named("in")]
    ft: float


@dataclass(frozen=True)
class Element:
    label: str
    m: float
    cm: float
    mm: float
    inches: Annotated[float, Named("in")]
    ft: float


@dataclass(frozen=True)
class Elements:
    full: Element
    five_eighths: Annotated[Element, Named("five_eighths")]
    half: Element
    quarter: Element
    eighth: Element


@dataclass(frozen=True)
class Report:
    freq_hz: Annotated[float, Named("freq_hz")]
    freq_label: Annotated[str, Named("freq_label")]
    band: str
    velocity_factor: Annotated[float, Named("velocity_factor")]
    wavelength: Measure
    elements: Elements
    notes: list[str]


def _measure(kind, values):
    return kind(**{("inches" if key == "in" else key): value for key, value in values.items()})


# The page's document context is "document", as it was for the browser-only command this
# replaces; the page's own slug is not a context any calculator document carries.
@antenna.query("calculator.calculate", label="Calculate", menu=("Tools", "Operate", "Calculator"),
               context=("document",), output="antenna-lengths")
def calculate(call, request: Lengths) -> Report:
    try:
        data = antenna_calc.compute(request.freq, request.unit, request.vf)
    except ValueError as error:
        raise Refused("invalid", str(error), field="freq") from error
    return Report(
        freq_hz=data["freq_hz"], freq_label=data["freq_label"], band=data["band"],
        velocity_factor=data["velocity_factor"],
        wavelength=_measure(Measure, data["wavelength"]),
        elements=Elements(**{key: _measure(Element, row) for key, row in data["elements"].items()}),
        notes=list(data["notes"]),
    )
