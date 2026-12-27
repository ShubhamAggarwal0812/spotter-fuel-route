"""Driving route from the public OSRM server: one HTTP call per new trip.

OSRM (Open Source Routing Machine) runs on OpenStreetMap data and its demo
server needs no API key. Every route is cached by its rounded endpoints, so
asking for the same trip again makes no call at all.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np
import requests
from django.conf import settings
from django.core.cache import cache

METERS_PER_MILE = 1609.344
CACHE_VERSION = 1

_calls_lock = threading.Lock()
_calls_made = 0
_session = requests.Session()  # keeps the TLS connection open between calls


class RoutingError(Exception):
    """The routing service failed or could not be reached."""


class NoRouteFound(Exception):
    """The routing service answered, but there is no drivable route."""


@dataclass
class Route:
    lats: np.ndarray
    lons: np.ndarray
    distance_miles: float
    duration_seconds: float


def calls_made() -> int:
    """Total routing API calls since the process started (used in tests and logs)."""
    return _calls_made


def _cache_key(start: tuple[float, float], end: tuple[float, float]) -> str:
    # ~11 m precision: the same city always hits the same cache entry.
    return f"osrm:v{CACHE_VERSION}:{start[0]:.4f},{start[1]:.4f};{end[0]:.4f},{end[1]:.4f}"


def get_route(start: tuple[float, float], end: tuple[float, float]) -> tuple[Route, bool]:
    """Return (route, came_from_cache). ``start`` and ``end`` are (lat, lon)."""
    key = _cache_key(start, end)
    cached = cache.get(key)
    if cached is not None:
        return Route(**cached), True
    route = _request_route(start, end)
    cache.set(
        key,
        {
            "lats": route.lats,
            "lons": route.lons,
            "distance_miles": route.distance_miles,
            "duration_seconds": route.duration_seconds,
        },
    )
    return route, False


def _request_route(start: tuple[float, float], end: tuple[float, float]) -> Route:
    global _calls_made
    cfg = settings.FUEL_ROUTE
    coords = f"{start[1]:.6f},{start[0]:.6f};{end[1]:.6f},{end[0]:.6f}"
    url = f"{cfg['OSRM_URL'].rstrip('/')}/route/v1/driving/{coords}"
    # polyline6 is about 5x smaller than GeoJSON for the same full-detail line, so it downloads faster.
    params = {"overview": "full", "geometries": "polyline6", "alternatives": "false", "steps": "false"}
    with _calls_lock:
        _calls_made += 1
    try:
        resp = _session.get(
            url, params=params, headers={"User-Agent": cfg["USER_AGENT"]}, timeout=cfg["OSRM_TIMEOUT_SECONDS"]
        )
    except requests.RequestException as exc:
        raise RoutingError(f"Could not reach the routing service: {exc.__class__.__name__}") from exc

    try:
        body = resp.json()
    except ValueError:
        body = {}
    code = body.get("code")
    if code in ("NoRoute", "NoSegment"):
        raise NoRouteFound("No drivable route connects these two places.")
    if resp.status_code != 200 or code != "Ok" or not body.get("routes"):
        message = body.get("message") or f"HTTP {resp.status_code}"
        raise RoutingError(f"The routing service returned an error: {message}")

    best = body["routes"][0]
    geometry = best["geometry"]
    if isinstance(geometry, str):
        lats, lons = decode_polyline(geometry, precision=6)
    else:  # GeoJSON LineString, [[lon, lat], ...]
        coords = np.asarray(geometry["coordinates"], dtype=float)
        lats, lons = coords[:, 1].copy(), coords[:, 0].copy()
    if len(lats) < 2:
        raise NoRouteFound("The routing service returned an empty route.")
    return Route(
        lats=lats,
        lons=lons,
        distance_miles=float(best["distance"]) / METERS_PER_MILE,
        duration_seconds=float(best["duration"]),
    )


def decode_polyline(encoded: str, precision: int = 6) -> tuple[np.ndarray, np.ndarray]:
    """Decode Google's encoded polyline format (as returned by OSRM) to lat/lon arrays."""
    values = []
    shift = result = 0
    for ch in encoded.encode("ascii"):
        b = ch - 63
        result |= (b & 0x1F) << shift
        shift += 5
        if b < 0x20:
            values.append(~(result >> 1) if result & 1 else result >> 1)
            shift = result = 0
    deltas = np.array(values, dtype=np.int64).reshape(-1, 2)
    coords = np.cumsum(deltas, axis=0) / 10**precision
    return coords[:, 0].copy(), coords[:, 1].copy()
