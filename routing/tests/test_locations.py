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

    def test_unknown_city_suggests_close_names(self):
        with self.assertRaises(LocationError) as ctx:
            resolve("Chicgo, IL")
        self.assertIn("Chicago, IL", ctx.exception.suggestions)

    def test_missing_state(self):
        with self.assertRaises(LocationError):
            resolve("Springfield")
