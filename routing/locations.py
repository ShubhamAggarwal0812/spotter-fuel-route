"""Turn the user's start/finish text into coordinates inside the USA.

Accepted forms: "Chicago, IL", "Chicago, Illinois", "Chicago IL" and
"41.8781,-87.6298". Places are looked up in the bundled Census/USGS
gazetteer, so a normal request makes no geocoding call. Only a name that is
not in the gazetteer falls back to one OpenStreetMap Nominatim lookup.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import requests
from django.conf import settings
from django.core.cache import cache

from .gazetteer import STATE_BY_NAME, STATES, place_index
from .geo import haversine_np
from .outline import us_outline

COORD_RE = re.compile(r"^\s*(-?\d{1,3}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
COUNTRY_SUFFIX_RE = re.compile(r"[,\s]+(usa|u\.s\.a\.|us|u\.s\.|united states( of america)?)\s*$", re.I)
ZIP_RE = re.compile(r"\s+\d{5}(-\d{4})?$")


class LocationError(ValueError):
    def __init__(self, message: str, suggestions: list[str] | None = None):
        super().__init__(message)
        self.suggestions = suggestions or []


@dataclass
class Location:
    query: str
    label: str
    lat: float
    lon: float
    source: str  # "gazetteer", "coordinates" or "nominatim"

    @property
    def point(self) -> tuple[float, float]:
        return (self.lat, self.lon)

    def as_dict(self) -> dict:
        return {"query": self.query, "label": self.label, "lat": round(self.lat, 6),
                "lon": round(self.lon, 6), "source": self.source}


def resolve(query: str) -> Location:
    q = (query or "").strip()
    if not q:
        raise LocationError("A location is required, for example 'Chicago, IL'.")
    if len(q) > 120:
        raise LocationError("That location is too long.")

    m = COORD_RE.match(q)
    if m:
        return _from_coordinates(q, float(m.group(1)), float(m.group(2)))

    city, state = _split_city_state(q)
    place = place_index().get(city, state)
    if place is None and city.lower().endswith(" city"):
        place = place_index().get(city[: -len(" city")], state)  # "New York City" is listed as "New York"
    if place is not None:
        return Location(q, place.label, place.lat, place.lon, "gazetteer")

    if settings.FUEL_ROUTE["GEOCODER_FALLBACK"]:
        found = _nominatim(city, state)
        if found is not None:
            lat, lon, label = found
            return Location(q, label, lat, lon, "nominatim")

    suggestions = place_index().suggestions(city, state)
    hint = f" Did you mean {', '.join(suggestions)}?" if suggestions else ""
    raise LocationError(f"Couldn't find '{city}' in {STATES[state]}.{hint}", suggestions)


def _split_city_state(q: str) -> tuple[str, str]:
    text = COUNTRY_SUFFIX_RE.sub("", q).strip().rstrip(",").strip()
    if "," in text:
        city, _, state_part = text.rpartition(",")
    else:
        # "Chicago IL" or "Salt Lake City Utah": try the last one or two words as the state.
        words = text.split()
        for n in (2, 1):
            if len(words) > n and _state_code(" ".join(words[-n:])):
                city, state_part = " ".join(words[:-n]), " ".join(words[-n:])
                break
        else:
            raise LocationError(
                f"'{q}' needs a state, for example 'Chicago, IL', or coordinates like '41.88,-87.63'."
            )
    state_part = ZIP_RE.sub("", state_part.strip())
    code = _state_code(state_part)
    if not code:
        raise LocationError(
            f"'{state_part.strip()}' is not a US state. Use a US place like 'Chicago, IL'; "
            "both ends of the trip must be in the USA."
        )
    city = city.strip()
    if not city:
        raise LocationError("A city name is required before the state, for example 'Chicago, IL'.")
    return city, code


def _state_code(text: str) -> str | None:
    t = text.strip().rstrip(".")
    if t.upper() in STATES:
        return t.upper()
    return STATE_BY_NAME.get(t.lower())


def _from_coordinates(q: str, lat: float, lon: float) -> Location:
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise LocationError("Coordinates must be 'latitude,longitude', for example '41.88,-87.63'.")
    if not us_outline().covers(lat, lon):
        raise LocationError("Those coordinates are not in the USA. Both ends of the trip must be in the USA.")
    lats, lons, labels = _place_arrays()
    i = int(np.argmin(haversine_np(lat, lon, lats, lons)))
    return Location(q, f"{lat:.5f},{lon:.5f} (near {labels[i]})", lat, lon, "coordinates")


@lru_cache(maxsize=1)
def _place_arrays():
    places = [p for p in place_index().all_places() if p.kind in ("place", "cdp", "cousub")]
    return (
        np.array([p.lat for p in places]),
        np.array([p.lon for p in places]),
        [p.label for p in places],
    )


def _nominatim(city: str, state: str) -> tuple[float, float, str] | None:
    """One lookup on OpenStreetMap's Nominatim, cached for 30 days. Only the place name is sent."""
    key = f"nominatim:v1:{state}:{city.lower()}"
    cached = cache.get(key)
    if cached is not None:
        return cached or None
    cfg = settings.FUEL_ROUTE
    try:
        resp = requests.get(
            cfg["NOMINATIM_URL"],
            params={"city": city, "state": STATES[state], "country": "USA", "format": "jsonv2",
                    "limit": 1, "addressdetails": 1},
            headers={"User-Agent": cfg["USER_AGENT"]},
            timeout=10,
        )
        rows = resp.json() if resp.status_code == 200 else []
    except (requests.RequestException, ValueError):
        return None  # not cached: a network blip shouldn't stick
    result: tuple[float, float, str] | bool = False
    if rows:
        row = rows[0]
        if (row.get("address") or {}).get("country_code") == "us":
            result = (float(row["lat"]), float(row["lon"]), f"{city.title()}, {state}")
    cache.set(key, result, 30 * 24 * 3600)
    return result or None
