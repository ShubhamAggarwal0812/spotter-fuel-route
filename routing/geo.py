"""Geometry helpers: distances, and placing truck stops along a route.

Coordinates are (lat, lon) in degrees unless a name says otherwise. GeoJSON
uses (lon, lat), and OSRM returns GeoJSON, so route arrays are kept as
separate ``lats`` and ``lons`` to avoid mix-ups.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

EARTH_RADIUS_MILES = 3958.7613
MILES_PER_DEG_LAT = 69.0


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(a)))


def haversine_np(lat1, lon1, lat2, lon2) -> np.ndarray:
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp, dl = p2 - p1, np.radians(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.minimum(1.0, np.sqrt(a)))


def cumulative_miles(lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    """Distance from the first point to each point, following the line."""
    if len(lats) < 2:
        return np.zeros(len(lats))
    seg = haversine_np(lats[:-1], lons[:-1], lats[1:], lons[1:])
    return np.concatenate([[0.0], np.cumsum(seg)])


@dataclass
class RouteMatch:
    """Stations near the route: which ones, where along it, and how far off it."""

    indices: np.ndarray  # positions in the station arrays
    mile_markers: np.ndarray  # miles from the start, measured along the route
    off_route_miles: np.ndarray  # straight-line distance from the route line


def stations_along_route(
    route_lats: np.ndarray,
    route_lons: np.ndarray,
    cum_miles: np.ndarray,
    st_lats: np.ndarray,
    st_lons: np.ndarray,
    corridor_miles: float,
    block_size: int = 64,
) -> RouteMatch:
    """Find stations within ``corridor_miles`` of the route line.

    Each station is projected onto the nearest route segment, which gives both
    its distance from the road and its mile marker. To stay fast on routes with
    tens of thousands of points, segments are handled in blocks: a block only
    looks at stations inside its own bounding box (grown by the corridor).
    """
    n_seg = len(route_lats) - 1
    empty = RouteMatch(np.array([], dtype=int), np.array([]), np.array([]))
    if n_seg < 1 or len(st_lats) == 0:
        return empty

    dlat = corridor_miles / MILES_PER_DEG_LAT
    max_abs_lat = float(np.max(np.abs(route_lats))) + dlat
    dlon = corridor_miles / (MILES_PER_DEG_LAT * max(math.cos(math.radians(min(max_abs_lat, 89.0))), 0.01))

    # Coarse filter: stations inside the whole route's bounding box.
    in_box = (
        (st_lats >= route_lats.min() - dlat) & (st_lats <= route_lats.max() + dlat)
        & (st_lons >= route_lons.min() - dlon) & (st_lons <= route_lons.max() + dlon)
    )
    cand = np.nonzero(in_box)[0]
    if len(cand) == 0:
        return empty
    c_lat, c_lon = st_lats[cand], st_lons[cand]

    best_d = np.full(len(cand), np.inf)
    best_mile = np.zeros(len(cand))

    for start in range(0, n_seg, block_size):
        end = min(start + block_size, n_seg)
        a_lat, a_lon = route_lats[start:end], route_lons[start:end]
        b_lat, b_lon = route_lats[start + 1:end + 1], route_lons[start + 1:end + 1]
        lat_lo = min(a_lat.min(), b_lat.min()) - dlat
        lat_hi = max(a_lat.max(), b_lat.max()) + dlat
        lon_lo = min(a_lon.min(), b_lon.min()) - dlon
        lon_hi = max(a_lon.max(), b_lon.max()) + dlon
        sel = np.nonzero((c_lat >= lat_lo) & (c_lat <= lat_hi) & (c_lon >= lon_lo) & (c_lon <= lon_hi))[0]
        if len(sel) == 0:
            continue

        # Flat projection around this block (accurate to well under 1% at these distances).
        kx = MILES_PER_DEG_LAT * math.cos(math.radians(float(np.mean(a_lat))))
        ax, ay = a_lon * kx, a_lat * MILES_PER_DEG_LAT
        bx, by = b_lon * kx, b_lat * MILES_PER_DEG_LAT
        px = (c_lon[sel] * kx)[:, None]
        py = (c_lat[sel] * MILES_PER_DEG_LAT)[:, None]
        vx, vy = bx - ax, by - ay
        seg_len2 = vx * vx + vy * vy
        with np.errstate(invalid="ignore", divide="ignore"):
            t = ((px - ax) * vx + (py - ay) * vy) / seg_len2
        t = np.clip(np.nan_to_num(t, nan=0.0), 0.0, 1.0)
        dx = px - (ax + t * vx)
        dy = py - (ay + t * vy)
        d = np.sqrt(dx * dx + dy * dy)  # shape (stations, segments)

        j = np.argmin(d, axis=1)
        rows = np.arange(len(sel))
        d_min = d[rows, j]
        seg_idx = start + j
        miles = cum_miles[seg_idx] + t[rows, j] * (cum_miles[seg_idx + 1] - cum_miles[seg_idx])

        better = d_min < best_d[sel]
        best_d[sel[better]] = d_min[better]
        best_mile[sel[better]] = miles[better]

    keep = best_d <= corridor_miles
    order = np.argsort(best_mile[keep], kind="stable")
    return RouteMatch(cand[keep][order], best_mile[keep][order], best_d[keep][order])


def simplify(lats: np.ndarray, lons: np.ndarray, tolerance_miles: float = 0.05) -> np.ndarray:
    """Ramer-Douglas-Peucker: drop points the line can do without.

    Returns the indices to keep. Used only to shrink the geometry sent back to
    the client; station matching always uses the full route.
    """
    n = len(lats)
    if n <= 2:
        return np.arange(n)
    kx = MILES_PER_DEG_LAT * np.cos(np.radians(lats))
    x, y = lons * kx, lats * MILES_PER_DEG_LAT
    keep = np.zeros(n, dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        i, k = stack.pop()
        if k <= i + 1:
            continue
        vx, vy = x[k] - x[i], y[k] - y[i]
        norm = math.hypot(vx, vy)
        seg_x, seg_y = x[i + 1:k] - x[i], y[i + 1:k] - y[i]
        if norm == 0:
            d = np.hypot(seg_x, seg_y)
        else:
            d = np.abs(seg_x * vy - seg_y * vx) / norm
        m = int(np.argmax(d))
        if d[m] > tolerance_miles:
            j = i + 1 + m
            keep[j] = True
            stack.append((i, j))
            stack.append((j, k))
    return np.nonzero(keep)[0]
