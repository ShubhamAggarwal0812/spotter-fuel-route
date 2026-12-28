import math
import random

from django.test import SimpleTestCase

from routing.optimizer import Candidate, InfeasibleRoute, plan_fuel


def c(key, mile, price):
    return Candidate(key, float(mile), float(price))


def bought(plan):
    return {p.candidate.key: round(p.gallons, 6) for p in plan.purchases}


def per_mile_lower_bound(stations, route_miles, range_miles, mpg):
    """Brute force: pay each mile at the cheapest station at most one range behind it."""
    total = 0.0
    for k in range(int(route_miles)):
        prices = [p for m, p in stations if m <= k and m + range_miles >= k + 1]
        total += min(prices) / mpg
    return total


def cheapest_with_penalty(stations, route_miles, range_miles, mpg, penalty):
    """Brute force: a table over every whole mile of fuel left in the tank."""
    fuel = [0.0] + [math.inf] * range_miles  # fuel[x] = lowest cost to be here with x miles left
    here = 0
    for mile, price in stations:
        arrive = fuel[mile - here:] + [math.inf] * (mile - here)
        fuel = [
            min([arrive[y]] + [arrive[x] + (y - x) * price / mpg + penalty for x in range(y)])
            for y in range(range_miles + 1)
        ]
        here = mile
    return min(fuel[route_miles - here:], default=math.inf)


class OptimizerTests(SimpleTestCase):
    def test_cheaper_station_ahead_buy_just_enough_to_reach_it(self):
        plan = plan_fuel([c(1, 0, 4.0), c(2, 100, 3.0)], 400, range_miles=500, mpg=10)
        self.assertEqual(bought(plan), {1: 10.0, 2: 30.0})
        self.assertAlmostEqual(plan.total_cost, 10 * 4.0 + 30 * 3.0)

    def test_fill_up_when_the_next_stations_cost_more(self):
        plan = plan_fuel([c(1, 0, 3.0), c(2, 400, 4.0)], 800, range_miles=500, mpg=10)
        self.assertEqual(bought(plan), {1: 50.0, 2: 30.0})  # full tank at the cheap one
        self.assertAlmostEqual(plan.total_cost, 50 * 3.0 + 30 * 4.0)

    def test_skips_expensive_station_between_cheap_ones(self):
        stations = [c(1, 0, 3.0), c(2, 250, 5.0), c(3, 450, 2.9)]
        plan = plan_fuel(stations, 900, range_miles=500, mpg=10)
        self.assertNotIn(2, bought(plan))

    def test_gap_longer_than_range_is_reported(self):
        with self.assertRaises(InfeasibleRoute) as ctx:
            plan_fuel([c(1, 0, 3.0), c(2, 600, 3.0)], 900, range_miles=500, mpg=10)
        self.assertEqual((ctx.exception.from_mile, ctx.exception.to_mile), (0.0, 600.0))

    def test_gap_before_the_finish_is_reported(self):
        with self.assertRaises(InfeasibleRoute):
            plan_fuel([c(1, 0, 3.0)], 501, range_miles=500, mpg=10)

    def test_start_fuel_is_used_first(self):
        plan = plan_fuel([c(1, 150, 3.0)], 300, range_miles=500, mpg=10, start_fuel_gallons=20)
        self.assertEqual(bought(plan), {1: 10.0})  # 200 miles in the tank, 100 more needed

    def test_no_purchase_when_tank_covers_trip(self):
        plan = plan_fuel([c(1, 10, 3.0)], 300, range_miles=500, mpg=10, start_fuel_gallons=40)
        self.assertEqual(plan.purchases, [])
        self.assertEqual(plan.total_gallons, 0.0)

    def test_empty_tank_first_stop_pays_for_the_whole_trip(self):
        plan = plan_fuel([c(1, 3, 3.5), c(2, 300, 3.0)], 700, range_miles=500, mpg=10)
        self.assertAlmostEqual(plan.total_gallons, 70.0)  # every mile is paid for
        self.assertEqual(plan.purchases[0].candidate.key, 1)

    def test_no_station_near_the_start(self):
        with self.assertRaises(InfeasibleRoute):
            plan_fuel([c(1, 80, 3.0)], 400, range_miles=500, mpg=10, max_first_stop_miles=50)

    def test_no_stations_at_all(self):
        with self.assertRaises(InfeasibleRoute):
            plan_fuel([], 400, range_miles=500, mpg=10)

    def test_stop_penalty_removes_tiny_top_ups(self):
        # Station 2 is a hair cheaper than 1, so the plain optimum stops there for a sliver.
        stations = [c(1, 0, 3.00), c(2, 5, 2.99), c(3, 480, 3.50)]
        cheapest = plan_fuel(stations, 900, range_miles=500, mpg=10, stop_penalty=0)
        practical = plan_fuel(stations, 900, range_miles=500, mpg=10, stop_penalty=5)
        self.assertGreater(len(cheapest.purchases), len(practical.purchases))
        self.assertGreaterEqual(practical.total_cost, cheapest.total_cost - 1e-9)

    def test_matches_brute_force_lower_bound_on_random_routes(self):
        rng = random.Random(7)
        for _ in range(200):
            route = rng.randint(50, 3000)
            positions = sorted({0, *rng.sample(range(1, route), k=min(route - 1, rng.randint(3, 60)))})
            stations = [(m, round(rng.uniform(2.5, 4.5), 3)) for m in positions]
            cands = [c(i, m, p) for i, (m, p) in enumerate(stations)]
            try:
                plan = plan_fuel(cands, route, range_miles=500, mpg=10, stop_penalty=0)
            except InfeasibleRoute:
                gaps = [b - a for a, b in zip(positions, positions[1:] + [route])]
                self.assertGreater(max(gaps), 500)
                continue
            expected = per_mile_lower_bound(stations, route, 500, 10)
            self.assertAlmostEqual(plan.total_cost, expected, places=6)
            self.assertAlmostEqual(plan.total_gallons, route / 10, places=6)
            for p in plan.purchases:  # tank limits hold at every stop
                self.assertGreaterEqual(p.tank_on_arrival_gallons, -1e-9)
                self.assertLessEqual(p.tank_on_departure_gallons, 50 + 1e-9)

    def test_stop_penalty_plan_matches_brute_force(self):
        rng = random.Random(11)
        for _ in range(60):
            route = rng.randint(30, 300)
            positions = sorted({0, *rng.sample(range(1, route), k=rng.randint(5, 15))})
            stations = [(m, round(rng.uniform(2.5, 4.5), 3)) for m in positions]
            penalty = rng.choice([1, 5, 20])
            expected = cheapest_with_penalty(stations, route, 60, 10, penalty)
            cands = [c(i, m, p) for i, (m, p) in enumerate(stations)]
            try:
                plan = plan_fuel(cands, route, range_miles=60, mpg=10, stop_penalty=penalty)
            except InfeasibleRoute:
                self.assertEqual(expected, math.inf)
                continue
            self.assertAlmostEqual(plan.total_cost + penalty * len(plan.purchases), expected, places=6)
