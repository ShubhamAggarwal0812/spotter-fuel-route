"""Is a point in the USA? Checked against the Census Bureau's US outline.

"Near a US town" isn't enough: Windsor, Tijuana and Vancouver are all close to
one. The outline is a list of closed rings (mainland, Alaska, islands), stored
as line segments so one numpy pass answers the question.
"""
from __future__ import annotations

import csv
import gzip
import math
import re
from functools import lru_cache
from pathlib import Path

import numpy as np
from django.conf import settings

from .geo import MILES_PER_DEG_LAT

# The outline is simplified (1:5,000,000), so piers and small islands can fall
# just outside it. Points this close to the edge still count as inside.
EDGE_TOLERANCE_MILES = 0.5


class Outline:
    def __init__(self, rings: list[np.ndarray]):
        """Each ring is an array of (lat, lon) rows, first point repeated at the end."""
        seg = np.concatenate([np.hstack([r[:-1], r[1:]]) for r in rings])
        self._lat1, self._lon1, self._lat2, self._lon2 = seg.T

    def contains(self, lat: float, lon: float) -> bool:
        """Even-odd rule: a line going east from an inside point crosses the edge an odd number of times."""
        crosses = (self._lat1 > lat) != (self._lat2 > lat)
        lat1, lon1 = self._lat1[crosses], self._lon1[crosses]
        lat2, lon2 = self._lat2[crosses], self._lon2[crosses]
        at_lon = lon1 + (lat - lat1) * (lon2 - lon1) / (lat2 - lat1)
        return int(np.count_nonzero(at_lon > lon)) % 2 == 1

    def miles_to_edge(self, lat: float, lon: float) -> float:
        kx = MILES_PER_DEG_LAT * math.cos(math.radians(lat))
        ax, ay = (self._lon1 - lon) * kx, (self._lat1 - lat) * MILES_PER_DEG_LAT
        vx, vy = (self._lon2 - self._lon1) * kx, (self._lat2 - self._lat1) * MILES_PER_DEG_LAT
        t = np.clip(-(ax * vx + ay * vy) / np.maximum(vx * vx + vy * vy, 1e-18), 0.0, 1.0)
        return float(np.sqrt(np.min((ax + t * vx) ** 2 + (ay + t * vy) ** 2)))

    def covers(self, lat: float, lon: float, tolerance_miles: float = EDGE_TOLERANCE_MILES) -> bool:
        return self.contains(lat, lon) or self.miles_to_edge(lat, lon) <= tolerance_miles


def read_kml_rings(path: Path) -> list[np.ndarray]:
    """Rings from the Census KML file, where each point is "lon,lat,height"."""
    rings = []
    for block in re.findall(r"<coordinates>(.*?)</coordinates>", path.read_text(encoding="utf-8"), re.S):
        points = [p.split(",") for p in block.split()]
        rings.append(np.array([[float(p[1]), float(p[0])] for p in points]))
    return rings


def write_outline_file(rings: list[np.ndarray], path: Path) -> None:
    with gzip.open(path, "wt", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["ring", "lat", "lon"])
        for i, ring in enumerate(rings):
            w.writerows([i, f"{lat:.5f}", f"{lon:.5f}"] for lat, lon in ring)


@lru_cache(maxsize=1)
def us_outline() -> Outline:
    with gzip.open(Path(settings.FUEL_ROUTE["OUTLINE_FILE"]), "rt", encoding="utf-8") as fh:
        rows = np.loadtxt(fh, delimiter=",", skiprows=1)
    starts = np.nonzero(np.diff(rows[:, 0]))[0] + 1
    return Outline(np.split(rows[:, 1:], starts))
