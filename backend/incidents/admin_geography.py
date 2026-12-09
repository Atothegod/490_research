"""Resolve Thai administrative area names from bundled boundary polygons."""

import gzip
import json
from collections import defaultdict
from functools import lru_cache
from math import floor, isfinite
from pathlib import Path


BOUNDARIES = Path(__file__).parent / "data/admin_boundaries/thailand-v2026.12.7.json.gz"
AREA_FIELDS = ("tambon", "amphoe", "province")
CELLS_PER_DEGREE = 4


def _cell(coordinate):
    return floor(coordinate * CELLS_PER_DEGREE)


@lru_cache(maxsize=1)
def _boundary_index():
    cells = defaultdict(list)
    with gzip.open(BOUNDARIES, "rt", encoding="utf-8") as source:
        for tambon, amphoe, province, polygons in json.load(source):
            names = (tambon, amphoe, province)
            for rings in polygons:
                longitudes, latitudes = zip(*rings[0])
                west, east = min(longitudes), max(longitudes)
                south, north = min(latitudes), max(latitudes)
                shape = (west, south, east, north, rings, names)
                for column in range(_cell(west), _cell(east) + 1):
                    for row in range(_cell(south), _cell(north) + 1):
                        cells[column, row].append(shape)
    return cells


def _ring_relation(lon, lat, ring):
    """Return 0 outside, 1 inside, or 2 on the boundary."""
    inside = False
    x0, y0 = ring[-1]
    for x1, y1 in ring:
        if (x0, y0) != (x1, y1):
            if (min(x0, x1) <= lon <= max(x0, x1)
                    and min(y0, y1) <= lat <= max(y0, y1)
                    and abs((lon - x0) * (y1 - y0) - (lat - y0) * (x1 - x0)) < 1e-12):
                return 2
            if (y0 > lat) != (y1 > lat):
                crossing = x0 + (lat - y0) * (x1 - x0) / (y1 - y0)
                if lon < crossing:
                    inside = not inside
        x0, y0 = x1, y1
    return int(inside)


def incident_area(latitude, longitude, *, matches_pin=True):
    """Return Incident area fields, leaving unmatched or ambiguous levels blank."""
    lat, lon = float(latitude), float(longitude)
    matches = set()
    if matches_pin and isfinite(lat) and isfinite(lon):
        for west, south, east, north, rings, names in _boundary_index().get((_cell(lon), _cell(lat)), ()):
            if (west <= lon <= east and south <= lat <= north
                    and _ring_relation(lon, lat, rings[0])
                    and not any(_ring_relation(lon, lat, hole) == 1 for hole in rings[1:])):
                matches.add(names)
    area = {}
    for index, field in enumerate(AREA_FIELDS):
        names = {match[index] for match in matches}
        area[field] = names.pop() if len(names) == 1 else ""
    return area
