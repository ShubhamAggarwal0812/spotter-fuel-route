"""Truck stops with prices, loaded once per process into numpy arrays."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from django.conf import settings


@dataclass
class StationIndex:
    records: list[dict]
    lats: np.ndarray
    lons: np.ndarray
    prices: np.ndarray
    version: str  # changes whenever the stations file changes; part of cache keys

    def __len__(self) -> int:
        return len(self.records)


@lru_cache(maxsize=1)
def station_index() -> StationIndex:
    path = Path(settings.FUEL_ROUTE["STATIONS_FILE"])
    raw = path.read_bytes()
    records = json.loads(raw)
    return StationIndex(
        records=records,
        lats=np.array([r["lat"] for r in records], dtype=float),
        lons=np.array([r["lon"] for r in records], dtype=float),
        prices=np.array([r["price"] for r in records], dtype=float),
        version=hashlib.sha1(raw).hexdigest()[:10],
    )
