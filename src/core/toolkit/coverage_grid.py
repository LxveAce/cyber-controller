"""Offline coverage cells from placed survey and spectrum measurements.

Only recorded samples create cells. A quiet sample records a receiver dwell with
no signal estimate; absence of a sample remains unknown. Coordinates are never
included in the shared layer, which contains coarse cell polygons only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import fmean


def _finite(value: float, label: str) -> None:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"Invalid {label}")


@dataclass(frozen=True, slots=True)
class CoverageSample:
    """One placed receiver dwell or signal observation from a saved visit.

    ``signal`` is None for an observed quiet dwell. Unplaced samples must be
    omitted by the caller; a missing coordinate is rejected here.
    """

    visit: str
    source: str
    time_s: float
    lat: float
    lon: float
    channel: int
    scale: str
    signal: float | None
    uncertainty: float | None = None

    def __post_init__(self) -> None:
        if type(self.visit) is not str or not self.visit or type(self.source) is not str or self.source not in {"survey", "spectrum"}:
            raise ValueError("Visit and source are required")
        for value, label in ((self.time_s, "time"), (self.lat, "latitude"), (self.lon, "longitude")):
            _finite(value, label)
        if not -90 <= self.lat <= 90 or not -180 <= self.lon <= 180:
            raise ValueError("Coordinates out of range")
        if type(self.channel) is not int or self.channel < 1 or type(self.scale) is not str or self.scale not in {"dBm", "dBFS"}:
            raise ValueError("Invalid channel or scale")
        if self.signal is not None:
            _finite(self.signal, "signal")
        if self.uncertainty is not None:
            _finite(self.uncertainty, "uncertainty")
            if self.uncertainty < 0:
                raise ValueError("Negative uncertainty")


@dataclass(frozen=True, slots=True)
class VisitCoverage:
    visit: str
    buckets: tuple[int, ...]
    samples: int
    quiet_samples: int
    mean_signal: float | None
    max_uncertainty: float | None


@dataclass(frozen=True, slots=True)
class GridCell:
    lat_index: int
    lon_index: int
    channel: int
    scale: str
    visits: int
    samples: int
    quiet_samples: int
    first_bucket: int
    last_bucket: int
    covered_buckets: int
    mean_signal: float | None
    max_uncertainty: float | None
    sources: tuple[str, ...]
    visit_coverage: tuple[VisitCoverage, ...]


@dataclass(frozen=True, slots=True)
class CoverageGrid:
    resolution_deg: float
    bucket_s: int
    cells: tuple[GridCell, ...]

    def geojson(self, *, min_visits: int = 2, min_samples: int = 2) -> dict:
        """Share only coarse polygons backed by independent visits.

        Rebin samples for sharing with ``build_grid`` at a coarse resolution;
        this method rejects a fine grid rather than exporting its exact cells.
        """
        if self.resolution_deg < 0.1:
            raise ValueError("Shared grid resolution must be at least 0.1 degree")
        if type(min_visits) is not int or min_visits < 2 or type(min_samples) is not int or min_samples < 2:
            raise ValueError("Shared thresholds must be at least two")
        features = []
        for cell in self.cells:
            if cell.visits < min_visits or cell.samples < min_samples:
                continue
            south = -90 + cell.lat_index * self.resolution_deg
            west = -180 + cell.lon_index * self.resolution_deg
            north = min(90, south + self.resolution_deg)
            east = min(180, west + self.resolution_deg)
            features.append({
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": [[[west, south], [east, south],
                    [east, north], [west, north], [west, south]]]},
                "properties": {"channel": cell.channel, "scale": cell.scale,
                    "visits": cell.visits, "samples": cell.samples,
                    "quiet_samples": cell.quiet_samples,
                    "first_bucket": cell.first_bucket, "last_bucket": cell.last_bucket,
                    "covered_buckets": cell.covered_buckets,
                    "mean_signal": cell.mean_signal, "max_uncertainty": cell.max_uncertainty,
                    "sources": list(cell.sources)},
            })
        return {"type": "FeatureCollection", "features": features,
                "metadata": {"resolution_deg": self.resolution_deg, "bucket_s": self.bucket_s,
                             "sparse_cells_suppressed": True}}


def build_grid(samples: tuple[CoverageSample, ...], *, resolution_deg: float = 0.1,
               bucket_s: int = 3600) -> CoverageGrid:
    """Group placed samples by cell, channel and scale without filling gaps."""
    if type(samples) is not tuple or any(not isinstance(row, CoverageSample) for row in samples):
        raise ValueError("Expected a tuple of coverage samples")
    _finite(resolution_deg, "resolution")
    if resolution_deg <= 0 or 360 / resolution_deg != round(360 / resolution_deg):
        raise ValueError("Resolution must divide 360 degrees")
    if type(bucket_s) is not int or bucket_s < 1:
        raise ValueError("Invalid time bucket")
    groups: dict[tuple[int, int, int, str], list[CoverageSample]] = {}
    for row in samples:
        lat_index = min(round(180 / resolution_deg) - 1, math.floor((row.lat + 90) / resolution_deg))
        wrapped_lon = -180 if row.lon == 180 else row.lon
        lon_index = math.floor((wrapped_lon + 180) / resolution_deg)
        groups.setdefault((lat_index, lon_index, row.channel, row.scale), []).append(row)
    cells = []
    for (lat_index, lon_index, channel, scale), rows in sorted(groups.items()):
        buckets = {math.floor(row.time_s / bucket_s) for row in rows}
        values = [row.signal for row in rows if row.signal is not None]
        uncertainties = [row.uncertainty for row in rows if row.uncertainty is not None]
        by_visit: dict[str, list[CoverageSample]] = {}
        for row in rows:
            by_visit.setdefault(row.visit, []).append(row)
        visit_coverage = []
        for visit, visit_rows in sorted(by_visit.items()):
            visit_values = [row.signal for row in visit_rows if row.signal is not None]
            visit_uncertainties = [row.uncertainty for row in visit_rows if row.uncertainty is not None]
            visit_coverage.append(VisitCoverage(
                visit, tuple(sorted({math.floor(row.time_s / bucket_s) for row in visit_rows})),
                len(visit_rows), len(visit_rows) - len(visit_values),
                fmean(visit_values) if visit_values else None,
                max(visit_uncertainties) if visit_uncertainties else None))
        cells.append(GridCell(lat_index, lon_index, channel, scale,
                              len(by_visit), len(rows),
                              len(rows) - len(values), min(buckets), max(buckets), len(buckets),
                              fmean(values) if values else None,
                              max(uncertainties) if uncertainties else None,
                              tuple(sorted({row.source for row in rows})),
                              tuple(visit_coverage)))
    return CoverageGrid(resolution_deg, bucket_s, tuple(cells))
