"""Cheapest practical fuel plan for one fixed route.

Problem: stations sit at known mile markers along the route, each with a
price. The tank holds ``range_miles`` worth of fuel. Choose where to stop and
how much to buy so the trip costs the least.

Pure cost alone gives silly plans: stopping for 0.2 gallons to save half a
cent. So each stop also carries a small ``stop_penalty`` (in dollars) that
stands for the time a stop takes. It only steers the choice; it is never part
of the reported fuel cost. With ``stop_penalty=0`` the result is the plain
cheapest plan.

Method: dynamic programming over the stations in route order. The state is
the vehicle's *reach* (the mile marker the fuel in the tank lasts until). A
classic result for this problem (Khuller, Malekian and Mestre, "To Fill or
Not to Fill: The Gas Station Problem") says some optimal plan only ever does
one of two things at a stop: fill the tank, or buy just enough to reach a
later station (or the finish) on empty. So reach only takes a small set of
values: a station's mile marker, a station's mile marker plus the full range,
the starting reach, or the finish. That keeps the DP exact (no rounding of
fuel levels) and small: about n stations × 2n reach values, done with numpy
in a few milliseconds.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

EPS = 1e-7


@dataclass(frozen=True)
class Candidate:
    key: int  # caller's identifier (index into the station list)
    mile: float  # position along the route, in miles from the start
    price: float  # dollars per gallon


@dataclass
class Purchase:
    candidate: Candidate
    gallons: float
    tank_on_arrival_gallons: float
    tank_on_departure_gallons: float

    @property
    def cost(self) -> float:
        return self.gallons * self.candidate.price


@dataclass
class FuelPlan:
    purchases: list[Purchase]
    route_miles: float
    total_gallons: float

    @property
    def total_cost(self) -> float:
        return sum(p.cost for p in self.purchases)


class InfeasibleRoute(Exception):
    """No station is reachable for part of the route."""

    def __init__(self, message: str, from_mile: float, to_mile: float):
        super().__init__(message)
        self.from_mile = from_mile
        self.to_mile = to_mile


def plan_fuel(
    candidates: list[Candidate],
    route_miles: float,
    range_miles: float = 500.0,
    mpg: float = 10.0,
    start_fuel_gallons: float = 0.0,
    max_first_stop_miles: float = 50.0,
    stop_penalty: float = 0.0,
) -> FuelPlan:
    """Return the purchases that minimize fuel cost plus ``stop_penalty`` per stop.

    ``start_fuel_gallons`` is what is already in the tank. With less fuel than
    it takes to reach the first station, the first station within
    ``max_first_stop_miles`` of the start is treated as the pre-trip fill: the
    few miles driven to reach it are bought there too, so every mile of the
    trip is paid for.
    """
    if range_miles <= 0 or mpg <= 0:
        raise ValueError("range_miles and mpg must be positive")
    R = float(range_miles)
    D = max(float(route_miles), 0.0)
    s = min(max(start_fuel_gallons, 0.0) * mpg, R)
    if D <= s + EPS:
        return FuelPlan([], D, 0.0)

    cands = sorted((c for c in candidates if c.mile < D - EPS), key=lambda c: (c.mile, c.price))
    pos = [c.mile for c in cands]  # positions the optimizer uses; only the first stop may move

    if not cands or s + EPS < cands[0].mile:
        if not cands:
            raise InfeasibleRoute(
                "No fuel stations were found near this route. Try a wider corridor_miles, "
                "or pass start_fuel_gallons if the tank already holds enough for the trip.",
                0.0, D,
            )
        if cands[0].mile > max_first_stop_miles + EPS:
            raise InfeasibleRoute(
                f"No fuel station within {max_first_stop_miles:g} miles of the start "
                f"(the first one is at mile {cands[0].mile:.0f}). Pass start_fuel_gallons to start with fuel.",
                0.0, cands[0].mile,
            )
        first = cands[0].mile
        for i, c in enumerate(cands):
            if c.mile <= first + EPS:
                pos[i] = 0.0  # every station in that first town

    # Several stations at one spot (same town): only the cheapest can matter.
    best_at: dict[float, int] = {}
    for i, p in enumerate(pos):
        key = round(p, 6)
        if key not in best_at or cands[i].price < cands[best_at[key]].price:
            best_at[key] = i
    order = sorted(best_at.values(), key=lambda i: pos[i])
    cands = [cands[i] for i in order]
    pos = np.array([pos[i] for i in order])
    price = np.array([c.price for c in cands])
    n = len(cands)

    # Feasible exactly when no gap between neighbors (start reach, stations, finish) exceeds a tank.
    if pos[0] > s + EPS:
        raise InfeasibleRoute("The first station is out of reach of the starting fuel.", s, float(pos[0]))
    checkpoints = np.concatenate([pos, [D]])
    gaps = np.diff(checkpoints)
    if np.any(gaps > R + EPS):
        k = int(np.argmax(gaps > R + EPS))
        a, b = float(checkpoints[k]), float(checkpoints[k + 1])
        raise InfeasibleRoute(
            f"No fuel station between mile {a:.0f} and mile {b:.0f} of the route ({b - a:.0f} miles), "
            f"which is more than the {R:g}-mile range.",
            a, b,
        )

    # Every reach value an optimal plan can need, capped at the finish.
    V = np.unique(np.concatenate([[s, D], pos, pos + R]))
    V = V[V <= D + EPS]
    V[-1] = D
    m = len(V)
    idx_s = int(np.argmin(np.abs(V - s)))
    idx_D = m - 1

    INF = np.inf
    arr = np.full(m, INF)
    arr[idx_s] = 0.0
    choice = np.empty((n, m), dtype=np.int32)  # arrival reach index each departure reach came from
    ar = np.arange(m)
    for i in range(n):
        c = price[i] / mpg  # dollars per mile of reach
        g = arr - V * c
        # Exclusive prefix minimum (and where it came from) of g over smaller reaches.
        pm = np.full(m, INF)
        pm_idx = np.zeros(m, dtype=np.int64)
        if m > 1:
            run = np.minimum.accumulate(g[:-1])
            pm[1:] = run
            is_new_min = np.concatenate([[True], g[1:-1] < run[:-1]])
            pm_idx[1:] = np.maximum.accumulate(np.where(is_new_min, ar[:-1], 0))
        buy = V * c + stop_penalty + pm
        allowed = (V >= pos[i] - EPS) & (V <= pos[i] + R + EPS)
        take_buy = allowed & (buy < arr - 1e-12)
        dep = np.where(allowed, np.where(take_buy, buy, arr), INF)
        choice[i] = np.where(take_buy, pm_idx, ar)
        nxt = pos[i + 1] if i + 1 < n else D
        arr = np.where(V >= nxt - EPS, dep, INF)

    if not np.isfinite(arr[idx_D]):  # can't happen after the gap check; kept as a guard
        raise InfeasibleRoute("No fuel plan reaches the finish.", 0.0, D)

    # Walk back from the finish to recover the purchases.
    bought = np.zeros(n)
    k = idx_D
    for i in range(n - 1, -1, -1):
        prev = int(choice[i, k])
        if prev != k:
            bought[i] = V[k] - V[prev]
        k = prev

    purchases: list[Purchase] = []
    reach = s
    for i in range(n):
        if bought[i] <= EPS:
            continue
        arrival = reach - pos[i]
        reach += bought[i]
        departure = reach - pos[i]
        assert arrival >= -1e-6 and departure <= R + 1e-6, "fuel plan broke the tank limits"
        purchases.append(Purchase(cands[i], bought[i] / mpg, max(arrival, 0.0) / mpg, departure / mpg))
    assert reach >= D - 1e-6, "fuel plan runs dry before the end"
    return FuelPlan(purchases, D, float(sum(p.gallons for p in purchases)))
