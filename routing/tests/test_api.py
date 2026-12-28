import json
import tempfile
from pathlib import Path
from unittest import mock

import numpy as np
import requests
from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings

from routing.geo import cumulative_miles
from routing.stations import station_index
from routing.tests.test_geo import encode_polyline

CHICAGO = (41.837, -87.685)  # gazetteer point for "Chicago, IL"
ST_LOUIS = (38.636, -90.245)  # gazetteer point for "St. Louis, MO"


def fake_osrm_body(start, end, n=300):
    """A straight 'road' between two points, shaped like an OSRM response."""
    lats = np.linspace(start[0], end[0], n)
    lons = np.linspace(start[1], end[1], n)
    miles = float(cumulative_miles(lats, lons)[-1])
    return {
        "code": "Ok",
        "routes": [{
            "distance": miles * 1609.344,
            "duration": miles / 60 * 3600,
            "geometry": encode_polyline(lats, lons),  # OSRM's polyline6 format
        }],
    }


def ok_response(body):
    resp = mock.Mock(status_code=200)
    resp.json.return_value = body
    return resp


def stations_on_line(start, end, prices, first=0.0):
    """Synthetic truck stops spread evenly along the fake road, from the fraction ``first`` of the way on."""
    out = []
    for i, price in enumerate(prices):
        f = first + (1 - first) * i / len(prices)
        out.append({
            "id": 1000 + i, "name": f"TEST STOP {i}", "address": f"I-55 EXIT {i}", "city": "Testville",
            "state": "IL", "price": price, "lat": start[0] + f * (end[0] - start[0]),
            "lon": start[1] + f * (end[1] - start[1]), "geo": "place",
        })
    return out


class ApiTestBase(TestCase):
    prices = [3.40, 3.10, 3.60, 2.95, 3.30, 3.20]

    offset_miles = 0.0  # move every station this far to the side of the road
    first = 0.0  # where the first station sits, as a fraction of the road

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / "stations.json"
        stations = stations_on_line(CHICAGO, ST_LOUIS, self.prices, self.first)
        if self.offset_miles:
            # Unit vector at right angles to the road, in miles, converted back to degrees.
            kx = 69.0 * np.cos(np.radians((CHICAGO[0] + ST_LOUIS[0]) / 2))
            dx, dy = (ST_LOUIS[1] - CHICAGO[1]) * kx, (ST_LOUIS[0] - CHICAGO[0]) * 69.0
            norm = float(np.hypot(dx, dy))
            nx, ny = -dy / norm, dx / norm
            for st in stations:
                st["lat"] += ny * self.offset_miles / 69.0
                st["lon"] += nx * self.offset_miles / kx
        path.write_text(json.dumps(stations))
        cfg = {**settings.FUEL_ROUTE, "STATIONS_FILE": path, "GEOCODER_FALLBACK": False}
        self.override = override_settings(
            FUEL_ROUTE=cfg,
            CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                                "LOCATION": f"test-{id(self)}"}},
        )
        self.override.enable()
        station_index.cache_clear()
        cache.clear()
        patcher = mock.patch("routing.osrm._session.get",
                             return_value=ok_response(fake_osrm_body(CHICAGO, ST_LOUIS)))
        self.osrm_get = patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.override.disable()
        station_index.cache_clear()
        self.tmp.cleanup()

    def plan(self, **params):
        params = {"start": "Chicago, IL", "finish": "St. Louis, MO", **params}
        return self.client.get("/api/route/", params)


class RouteApiTests(ApiTestBase):
    def test_returns_plan_with_stops_totals_and_map(self):
        resp = self.plan(range_miles=150)
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(body["start"]["label"], "Chicago, IL")
        self.assertEqual(body["finish"]["label"], "St. Louis, MO")
        self.assertGreater(body["route"]["distance_miles"], 200)
        stops = body["fuel_stops"]
        self.assertGreaterEqual(len(stops), 2)
        self.assertAlmostEqual(body["summary"]["total_cost"], round(sum(s["cost"] for s in stops), 2), places=2)
        self.assertAlmostEqual(body["summary"]["total_gallons"], body["route"]["distance_miles"] / 10, delta=0.05)
        self.assertEqual(body["geojson"]["type"], "FeatureCollection")
        kinds = [f["properties"]["kind"] for f in body["geojson"]["features"]]
        self.assertEqual(kinds[:3], ["route", "start", "finish"])
        self.assertEqual(kinds.count("fuel_stop"), len(stops))
        self.assertIn("/api/route/map/?", body["map_url"])
        miles = [s["mile_marker"] for s in stops]
        self.assertEqual(miles, sorted(miles))

    def test_one_routing_call_then_none_from_cache(self):
        first = self.plan().json()
        self.assertEqual(self.osrm_get.call_count, 1)
        self.assertEqual(first["meta"]["routing_api_calls"], 1)
        second = self.plan().json()
        self.assertEqual(self.osrm_get.call_count, 1)  # no new call
        self.assertEqual(second["meta"]["routing_api_calls"], 0)
        self.assertEqual(second["summary"], first["summary"])
        self.assertEqual(second["meta"]["timings_ms"], {"routing": 0.0, "stations_and_optimizer": 0.0})
        # Different settings for the same trip reuse the cached route too.
        self.plan(range_miles=200)
        self.assertEqual(self.osrm_get.call_count, 1)

    def test_post_json(self):
        resp = self.client.post("/api/route/", {"start": "Chicago, IL", "finish": "St. Louis, MO"},
                                content_type="application/json")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(self.osrm_get.call_count, 1)

    def test_map_page_uses_cached_plan(self):
        url = self.plan().json()["map_url"]
        page = self.client.get(url.replace("http://testserver", ""))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "leaflet")
        self.assertContains(page, "Chicago, IL")
        self.assertEqual(self.osrm_get.call_count, 1)

    def test_map_page_sends_a_referrer_to_the_tile_server(self):
        # Without one, OpenStreetMap answers with "403 Access blocked" tiles.
        page = self.client.get("/api/route/map/", {"start": "Chicago, IL", "finish": "St. Louis, MO"})
        self.assertEqual(page.headers["Referrer-Policy"], "strict-origin-when-cross-origin")

    def test_framework_errors_use_the_same_shape(self):
        bad_json = self.client.post("/api/route/", "{bad", content_type="application/json")
        self.assertEqual((bad_json.status_code, bad_json.json()["error"]["code"]), (400, "parse_error"))
        bad_method = self.client.delete("/api/route/")
        self.assertEqual((bad_method.status_code, bad_method.json()["error"]["code"]), (405, "method_not_allowed"))

    def test_unknown_place_is_400_with_suggestions(self):
        resp = self.plan(start="Chicgo, IL")
        self.assertEqual(resp.status_code, 400)
        err = resp.json()["error"]
        self.assertEqual((err["code"], err["field"]), ("unknown_location", "start"))
        self.assertIn("Chicago, IL", err["suggestions"])
        self.assertEqual(self.osrm_get.call_count, 0)

    def test_place_outside_usa_is_400(self):
        resp = self.plan(finish="Toronto, ON")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"]["field"], "finish")

    def test_missing_and_invalid_params_are_400(self):
        resp = self.client.get("/api/route/", {"start": "Chicago, IL", "range_miles": "-5"})
        self.assertEqual(resp.status_code, 400)
        fields = resp.json()["error"]["fields"]
        self.assertIn("finish", fields)
        self.assertIn("range_miles", fields)

    def test_routing_outage_is_502(self):
        self.osrm_get.side_effect = requests.ConnectionError("down")
        resp = self.plan()
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["error"]["code"], "routing_unavailable")

    def test_no_route_is_422(self):
        self.osrm_get.return_value = ok_response({"code": "NoRoute", "message": "Impossible route"})
        resp = self.plan()
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["error"]["code"], "no_route")

    def test_health(self):
        body = self.client.get("/api/health/").json()
        self.assertEqual(body["stations"], len(self.prices))


class SparseStationTests(ApiTestBase):
    prices = [3.40, 3.10, 3.20]  # about 87 miles apart

    def test_range_shorter_than_gap_is_422(self):
        resp = self.plan(range_miles=60)
        self.assertEqual(resp.status_code, 422)
        err = resp.json()["error"]
        self.assertEqual(err["code"], "no_fuel_in_range")
        self.assertLess(err["from_mile"], err["to_mile"])

    def test_map_page_shows_the_error(self):
        page = self.client.get("/api/route/map/", {"start": "Chicago, IL", "finish": "St. Louis, MO",
                                                    "range_miles": 60})
        self.assertEqual(page.status_code, 422)
        self.assertContains(page, "no_fuel_in_range", status_code=422)


class FarFromRoadTests(ApiTestBase):
    offset_miles = 15.0  # outside the default 10-mile corridor

    def test_corridor_widens_when_nothing_is_close_enough(self):
        resp = self.plan()
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(body["summary"]["corridor_miles"], 25.0)
        self.assertTrue(body["meta"]["notes"])
        self.assertTrue(all(s["off_route_miles"] > 10 for s in body["fuel_stops"]))


class NoStationNearStartTests(ApiTestBase):
    prices = [3.40, 3.10, 3.20]
    first = 0.4  # about 100 miles from the start, like leaving Los Angeles

    def test_leaves_with_just_enough_to_reach_the_first_station(self):
        body = self.plan().json()
        dep, stops, summary = body["departure_fuel"], body["fuel_stops"], body["summary"]
        self.assertAlmostEqual(dep["gallons"], stops[0]["mile_marker"] / 10, delta=0.02)
        self.assertAlmostEqual(stops[0]["tank_on_arrival_gallons"], 0, delta=0.02)
        # Every mile is still paid for, and the total includes the fuel bought before leaving.
        self.assertAlmostEqual(summary["total_gallons"], body["route"]["distance_miles"] / 10, delta=0.05)
        self.assertAlmostEqual(summary["total_cost"], dep["cost"] + sum(s["cost"] for s in stops), places=2)
        self.assertTrue(body["meta"]["notes"])

    def test_first_station_beyond_a_full_tank_is_422(self):
        resp = self.plan(range_miles=60)
        self.assertEqual((resp.status_code, resp.json()["error"]["code"]), (422, "no_fuel_in_range"))

    def test_not_used_when_the_tank_already_reaches_a_station(self):
        body = self.plan(start_fuel_gallons=20).json()
        self.assertIsNone(body["departure_fuel"])

    def test_map_page_lists_the_departure_fuel(self):
        page = self.client.get("/api/route/map/", {"start": "Chicago, IL", "finish": "St. Louis, MO"})
        self.assertContains(page, "Before you leave")


class NoStationOnRouteTests(ApiTestBase):
    prices = [3.40]
    offset_miles = 80.0  # outside even the widest corridor, like Los Angeles to San Francisco

    def test_one_tank_covers_the_trip(self):
        body = self.plan().json()
        self.assertEqual(body["fuel_stops"], [])
        self.assertAlmostEqual(body["departure_fuel"]["gallons"], body["route"]["distance_miles"] / 10, delta=0.02)
        self.assertEqual(body["summary"]["total_cost"], body["departure_fuel"]["cost"])

    def test_trip_longer_than_a_tank_is_422(self):
        self.assertEqual(self.plan(range_miles=200).status_code, 422)
