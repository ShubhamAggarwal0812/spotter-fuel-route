from django.conf import settings
from django.test import SimpleTestCase, override_settings

from routing.locations import LocationError, resolve

NO_FALLBACK = {**settings.FUEL_ROUTE, "GEOCODER_FALLBACK": False}


@override_settings(FUEL_ROUTE=NO_FALLBACK)
class LocationTests(SimpleTestCase):
    def test_city_and_state_forms(self):
        for q in ["Chicago, IL", "chicago, illinois", "Chicago IL", "Chicago, IL, USA", "Chicago, IL 60601"]:
            loc = resolve(q)
            self.assertEqual(loc.label, "Chicago, IL")
            self.assertEqual(loc.source, "gazetteer")
            self.assertAlmostEqual(loc.lat, 41.84, delta=0.1)

    def test_abbreviations_match(self):
        self.assertEqual(resolve("Saint Louis, MO").label, "St. Louis, MO")
        self.assertEqual(resolve("Ft Worth, TX").label, "Fort Worth, TX")

    def test_coordinates(self):
        loc = resolve("41.8781,-87.6298")
        self.assertEqual(loc.source, "coordinates")
        self.assertIn("Chicago", loc.label)

    def test_rejects_places_outside_the_usa(self):
        for q in ["Toronto, ON", "43.6532,-79.3832", "48.8566,2.3522"]:
            with self.assertRaises(LocationError):
                resolve(q)

    def test_coordinates_just_across_the_border_are_rejected(self):
        for q in ["42.3149,-83.0364", "49.2827,-123.1207", "32.5149,-117.0382"]:  # Windsor, Vancouver, Tijuana
            with self.assertRaises(LocationError):
                resolve(q)

    def test_coordinates_on_the_us_side_of_the_border_and_coast_work(self):
        for q in ["42.3314,-83.0458", "31.7587,-106.4869", "24.5551,-81.78", "41.8917,-87.6043"]:
            self.assertEqual(resolve(q).source, "coordinates")  # Detroit, El Paso, Key West, Navy Pier

    def test_san_francisco_is_on_land(self):
        # The Census point is in the Pacific, because the city limits include the Farallon Islands.
        self.assertAlmostEqual(resolve("San Francisco, CA").lon, -122.42, delta=0.05)

    def test_new_york_city_needs_no_geocoder(self):
        self.assertEqual(resolve("New York City, NY").label, "New York, NY")

    def test_unknown_city_suggests_close_names(self):
        with self.assertRaises(LocationError) as ctx:
            resolve("Chicgo, IL")
        self.assertIn("Chicago, IL", ctx.exception.suggestions)

    def test_missing_state(self):
        with self.assertRaises(LocationError):
            resolve("Springfield")
