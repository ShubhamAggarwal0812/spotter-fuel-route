import numpy as np
from django.test import SimpleTestCase

from routing.geo import cumulative_miles, haversine_miles, simplify, stations_along_route
from routing.osrm import decode_polyline


def encode_polyline(lats, lons, precision=6):
    out, prev = [], (0, 0)
    for lat, lon in zip(lats, lons):
        cur = (round(lat * 10**precision), round(lon * 10**precision))
        for d in (cur[0] - prev[0], cur[1] - prev[1]):
            v = ~(d << 1) if d < 0 else d << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        prev = cur
    return "".join(out)


class GeoTests(SimpleTestCase):
    def test_haversine_known_distance(self):
        # Chicago to Los Angeles, straight line: about 1,745 miles.
        self.assertAlmostEqual(haversine_miles(41.8781, -87.6298, 34.0522, -118.2437), 1745, delta=5)

    def test_cumulative_miles_along_a_meridian(self):
        lats = np.array([40.0, 40.5, 41.0])
        lons = np.array([-100.0, -100.0, -100.0])
        cum = cumulative_miles(lats, lons)
        self.assertEqual(cum[0], 0)
        self.assertAlmostEqual(cum[-1], 69.09, delta=0.1)

    def _route(self):
        # A straight east-west line along 40°N, about 265 miles long, with many points.
        lons = np.linspace(-100.0, -95.0, 501)
        lats = np.full_like(lons, 40.0)
        return lats, lons, cumulative_miles(lats, lons)

    def test_station_near_route_gets_mile_marker_and_offset(self):
        lats, lons, cum = self._route()
        mid_lon = -97.5
        st_lats = np.array([40.0 + 5 / 69.0, 40.0 + 20 / 69.0])  # 5 and 20 miles north
        st_lons = np.array([mid_lon, mid_lon])
        match = stations_along_route(lats, lons, cum, st_lats, st_lons, corridor_miles=10)
        self.assertEqual(match.indices.tolist(), [0])
        self.assertAlmostEqual(match.off_route_miles[0], 5.0, delta=0.05)
        self.assertAlmostEqual(match.mile_markers[0], cum[-1] / 2, delta=0.5)

    def test_station_beyond_the_ends_is_measured_to_the_end_point(self):
        lats, lons, cum = self._route()
        match = stations_along_route(lats, lons, cum, np.array([40.0]), np.array([-94.95]), corridor_miles=10)
        self.assertEqual(len(match.indices), 1)
        self.assertAlmostEqual(match.mile_markers[0], cum[-1], delta=0.01)

    def test_long_segments_are_projected_not_snapped_to_vertices(self):
        lats = np.array([40.0, 40.0])
        lons = np.array([-100.0, -95.0])  # one 265-mile segment
        cum = cumulative_miles(lats, lons)
        match = stations_along_route(lats, lons, cum, np.array([40.02]), np.array([-97.5]), corridor_miles=5)
        self.assertEqual(len(match.indices), 1)
        self.assertAlmostEqual(match.mile_markers[0], cum[-1] / 2, delta=1.0)

    def test_simplify_keeps_ends_and_drops_straight_points(self):
        lats, lons, _ = self._route()
        keep = simplify(lats, lons, tolerance_miles=0.05)
        self.assertEqual(keep[0], 0)
        self.assertEqual(keep[-1], len(lats) - 1)
        self.assertLess(len(keep), 10)

    def test_polyline_round_trip(self):
        lats = [38.5, 40.7, 43.252, -12.345678]
        lons = [-120.2, -120.95, -126.453, 179.999999]
        dec_lats, dec_lons = decode_polyline(encode_polyline(lats, lons))
        np.testing.assert_allclose(dec_lats, lats, atol=1e-6)
        np.testing.assert_allclose(dec_lons, lons, atol=1e-6)

    def test_polyline_known_value(self):
        # Example from Google's polyline documentation (precision 5).
        lats, lons = decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@", precision=5)
        np.testing.assert_allclose(lats, [38.5, 40.7, 43.252])
        np.testing.assert_allclose(lons, [-120.2, -120.95, -126.453])
