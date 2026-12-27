"""The trip planner: resolve places, get the route, find stations, optimize."""
from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np
from django.conf import settings
from django.core.cache import cache

from . import osrm
from .geo import cumulative_miles, simplify, stations_along_route
from .locations import Location, resolve
from .optimizer import Candidate, InfeasibleRoute, plan_fuel
from .stations import station_index

PLAN_CACHE_VERSION = 2
WIDER_CORRIDORS = (25.0, 50.0)


@dataclass(frozen=True)
class TripRequest:
    start: str
    finish: str
    corridor_miles: float
    range_miles: float
    mpg: float
    start_fuel_gallons: float
    stop_penalty: float = 5.0


class LocationNotFound(Exception):
    def __init__(self, field: str, error):
        super().__init__(str(error))
        self.field = field
        self.suggestions = getattr(error, "suggestions", [])


def plan_trip(req: TripRequest) -> dict:
    """Return the full plan as a JSON-ready dict (see the README for the shape)."""
    t0 = time.perf_counter()
    start = _resolve("start", req.start)
    finish = _resolve("finish", req.finish)
    stations = station_index()

    key = ":".join(
        [
            f"plan:v{PLAN_CACHE_VERSION}:{stations.version}",
            f"{start.lat:.4f},{start.lon:.4f}",
            f"{finish.lat:.4f},{finish.lon:.4f}",
            f"{req.corridor_miles:g}:{req.range_miles:g}:{req.mpg:g}:{req.start_fuel_gallons:g}:{req.stop_penalty:g}",
        ]
    )
    cached = cache.get(key)
    if cached is not None:
        plan = dict(cached)
        plan["start"], plan["finish"] = start.as_dict(), finish.as_dict()
        plan["meta"] = {**plan["meta"], "routing_api_calls": 0, "route_cache": "hit", "plan_cache": "hit",
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1)}
        return plan

    route, route_cached = osrm.get_route(start.point, finish.point)
    t_route = time.perf_counter()

    cum = cumulative_miles(route.lats, route.lons)
    # Scale the geometry's length to OSRM's road distance so mile markers add up exactly.
    if cum[-1] > 0:
        cum *= route.distance_miles / cum[-1]

    common = dict(
        range_miles=req.range_miles,
        mpg=req.mpg,
        start_fuel_gallons=req.start_fuel_gallons,
        max_first_stop_miles=settings.FUEL_ROUTE["MAX_FIRST_STOP_MILES"],
    )
    notes: list[str] = []
    # If no plan fits inside the requested corridor, look a little farther from the road.
    corridors = [req.corridor_miles] + [w for w in WIDER_CORRIDORS if w > req.corridor_miles]
    first_error = None
    for corridor in corridors:
        match = stations_along_route(route.lats, route.lons, cum, stations.lats, stations.lons, corridor)
        candidates = [
            Candidate(int(i), float(m), float(stations.prices[i]))
            for i, m in zip(match.indices, match.mile_markers)
        ]
        try:
            fuel = plan_fuel(candidates, route.distance_miles, stop_penalty=req.stop_penalty, **common)
            break
        except InfeasibleRoute as exc:
            first_error = first_error or exc
    else:
        raise first_error
    if corridor != req.corridor_miles:
        notes.append(
            f"No plan worked with stations within {req.corridor_miles:g} miles of the route, "
            f"so stations up to {corridor:g} miles away were used."
        )
    off_route = {int(i): float(d) for i, d in zip(match.indices, match.off_route_miles)}
    # Same route with no stop penalty: the lowest possible bill, for comparison.
    cheapest = fuel if req.stop_penalty == 0 else plan_fuel(candidates, route.distance_miles, **common)
    t_opt = time.perf_counter()

    stops = []
    for n, p in enumerate(fuel.purchases, start=1):
        rec = stations.records[p.candidate.key]
        stops.append(
            {
                "stop": n,
                "station_id": rec["id"],
                "name": rec["name"],
                "address": rec["address"],
                "city": rec["city"],
                "state": rec["state"],
                "lat": rec["lat"],
                "lon": rec["lon"],
                "mile_marker": round(p.candidate.mile, 1),
                "off_route_miles": round(off_route[p.candidate.key], 1),
                "price_per_gallon": round(p.candidate.price, 3),
                "gallons": round(p.gallons, 2),
                "cost": round(p.cost, 2),
                "tank_on_arrival_gallons": round(p.tank_on_arrival_gallons, 2),
                "tank_on_departure_gallons": round(p.tank_on_departure_gallons, 2),
            }
        )

    total_cost = round(sum(s["cost"] for s in stops), 2)
    corridor_avg = float(np.mean([c.price for c in candidates])) if candidates else None
    keep = simplify(route.lats, route.lons, tolerance_miles=0.05)
    line = [[round(float(route.lons[i]), 5), round(float(route.lats[i]), 5)] for i in keep]

    plan = {
        "start": start.as_dict(),
        "finish": finish.as_dict(),
        "route": {
            "distance_miles": round(route.distance_miles, 1),
            "duration_hours": round(route.duration_seconds / 3600, 2),
            "source": "OSRM (OpenStreetMap data)",
        },
        "vehicle": {
            "range_miles": req.range_miles,
            "mpg": req.mpg,
            "tank_gallons": round(req.range_miles / req.mpg, 2),
            "start_fuel_gallons": req.start_fuel_gallons,
        },
        "fuel_stops": stops,
        "summary": {
            "stops": len(stops),
            "total_gallons": round(fuel.total_gallons, 2),
            "total_cost": total_cost,
            "average_price_paid": round(total_cost / fuel.total_gallons, 3) if fuel.total_gallons else None,
            "cheapest_possible_cost": round(cheapest.total_cost, 2),
            "cheapest_possible_stops": len(cheapest.purchases),
            "stop_penalty": req.stop_penalty,
            "stations_considered": len(candidates),
            "corridor_miles": corridor,
            "average_price_near_route": round(corridor_avg, 3) if corridor_avg is not None else None,
            "savings_vs_average_price": (
                round(corridor_avg * fuel.total_gallons - total_cost, 2) if corridor_avg is not None else None
            ),
        },
        "geojson": _geojson(line, start, finish, stops, route.distance_miles),
        "meta": {
            "routing_api_calls": 0 if route_cached else 1,
            "route_cache": "hit" if route_cached else "miss",
            "plan_cache": "miss",
            "timings_ms": {
                "routing": round((t_route - t0) * 1000, 1),
                "stations_and_optimizer": round((t_opt - t_route) * 1000, 1),
            },
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            "notes": notes,
        },
    }
    cache.set(key, plan)
    return plan


def _resolve(field: str, text: str) -> Location:
    try:
        return resolve(text)
    except ValueError as exc:
        raise LocationNotFound(field, exc) from exc


def _geojson(line, start: Location, finish: Location, stops: list[dict], miles: float) -> dict:
    def point(lon, lat, props):
        return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": props}

    features = [
        {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": line},
            "properties": {"kind": "route", "distance_miles": round(miles, 1)},
        },
        point(round(start.lon, 5), round(start.lat, 5), {"kind": "start", "label": start.label}),
        point(round(finish.lon, 5), round(finish.lat, 5), {"kind": "finish", "label": finish.label}),
    ]
    for s in stops:
        features.append(
            point(
                s["lon"], s["lat"],
                {"kind": "fuel_stop", "stop": s["stop"], "name": s["name"], "address": s["address"],
                 "city": s["city"], "state": s["state"], "mile_marker": s["mile_marker"],
                 "price_per_gallon": s["price_per_gallon"], "gallons": s["gallons"], "cost": s["cost"]},
            )
        )
    return {"type": "FeatureCollection", "features": features}
