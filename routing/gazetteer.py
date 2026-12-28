"""US place lookup built on the Census Bureau gazetteer.

The same normalization is used twice: once, offline, to put each truck stop
on the map (see the ``build_geodata`` command), and on every request to turn
"City, ST" into coordinates without calling a geocoding service.
"""
from __future__ import annotations

import csv
import difflib
import gzip
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from django.conf import settings

STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
STATE_BY_NAME = {name.lower(): code for code, name in STATES.items()}

# Descriptors the Census appends to place names ("Tomah city", "Abanda CDP").
# Longest first; only one is stripped, so "Kansas City city" becomes "Kansas City".
_DESCRIPTORS = sorted(
    [
        "city and borough", "consolidated government (balance)", "metropolitan government (balance)",
        "metro government (balance)", "unified government (balance)", "consolidated government",
        "metropolitan government", "metro government", "unified government", "urban county",
        "city (balance)", "town (balance)", "zona urbana", "comunidad", "municipality", "borough",
        "village", "town", "city", "cdp", "charter township", "township", "plantation", "ccd",
        "gore", "grant", "location", "purchase", "precinct", "district", "unorganized territory",
        "corporation", "(balance)",
    ],
    key=len,
    reverse=True,
)

_WORD_SUBS = {
    "saint": "st", "sainte": "ste", "fort": "ft", "mount": "mt", "mountain": "mtn",
    "north": "n", "south": "s", "east": "e", "west": "w", "junction": "jct", "jctn": "jct",
    "heights": "hts", "cty": "city", "township": "twp",
}


def strip_descriptor(name: str) -> str:
    low = name.strip().lower()
    for d in _DESCRIPTORS:
        if low.endswith(" " + d):
            return name.strip()[: -len(d) - 1].strip()
    return name.strip()


def normalize(name: str) -> str:
    """Lowercase, drop accents and punctuation, and use one spelling for common abbreviations."""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    s = s.lower().replace("&", " and ")
    s = re.sub(r"[.'’`]", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    words = [_WORD_SUBS.get(w, w) for w in s.split()]
    return " ".join(words)


@dataclass(frozen=True)
class Place:
    name: str
    state: str
    lat: float
    lon: float
    kind: str  # see KIND_RANK

    @property
    def label(self) -> str:
        return f"{self.name}, {self.state}"


# Lower is better when two entries share a normalized name in one state:
# incorporated place, census-designated place, county subdivision, alias of a
# consolidated city ("Macon" for "Macon-Bibb County"), then USGS GNIS.
KIND_RANK = {"place": 0, "cdp": 1, "cousub": 2, "alias": 3, "gnis": 4}


class PlaceIndex:
    def __init__(self, places: list[Place]):
        self._by_key: dict[tuple[str, str], Place] = {}
        self._by_compact: dict[tuple[str, str], Place] = {}
        self._names_by_state: dict[str, list[str]] = {}
        for p in places:
            key = (p.state, normalize(p.name))
            current = self._by_key.get(key)
            if current is None or KIND_RANK[p.kind] < KIND_RANK[current.kind]:
                self._by_key[key] = p
        for (state, norm), p in self._by_key.items():
            self._names_by_state.setdefault(state, []).append(norm)
            # "Mc Calla" vs "McCalla", "La Place" vs "Laplace": compare without spaces too.
            ckey = (state, norm.replace(" ", ""))
            current = self._by_compact.get(ckey)
            if current is None or KIND_RANK[p.kind] < KIND_RANK[current.kind]:
                self._by_compact[ckey] = p

    def __len__(self) -> int:
        return len(self._by_key)

    def get(self, city: str, state: str) -> Place | None:
        norm = normalize(city)
        return self._by_key.get((state, norm)) or self._by_compact.get((state, norm.replace(" ", "")))

    def fuzzy(self, city: str, state: str, cutoff: float = 0.9) -> Place | None:
        """Close spelling match in the same state, starting with the same letter."""
        norm = normalize(city)
        if not norm:
            return None
        names = [n for n in self._names_by_state.get(state, []) if n[:1] == norm[:1]]
        hit = difflib.get_close_matches(norm, names, n=1, cutoff=cutoff)
        return self._by_key[(state, hit[0])] if hit else None

    def suggestions(self, city: str, state: str, n: int = 3) -> list[str]:
        names = self._names_by_state.get(state, [])
        hits = difflib.get_close_matches(normalize(city), names, n=n, cutoff=0.6)
        return [self._by_key[(state, h)].label for h in hits]

    def all_places(self) -> list[Place]:
        return list(self._by_key.values())


def read_gazetteer(path: Path, kind: str) -> list[Place]:
    """Read a raw Census gazetteer file (pipe separated) into places plus aliases."""
    out: list[Place] = []
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh, delimiter="|")
        header = [h.strip() for h in next(reader)]
        col = {h: i for i, h in enumerate(header)}
        for row in reader:
            state = row[col["USPS"]].strip()
            if state not in STATES:
                continue  # Puerto Rico and other areas are out of scope
            raw_name = row[col["NAME"]].strip()
            name = strip_descriptor(raw_name)
            if not name or name.lower().startswith("county subdivisions not defined"):
                continue
            lat, lon = float(row[col["INTPTLAT"]]), float(row[col["INTPTLONG"]].strip())
            this_kind = "cdp" if kind == "place" and raw_name.endswith(" CDP") else kind
            out.append(Place(name, state, lat, lon, this_kind))
            if kind != "place":
                continue
            low = raw_name.lower()
            # "Macon-Bibb County", "Lexington-Fayette urban county" and
            # "Louisville/Jefferson County metro government" are also known by their first part.
            if re.search(r"[-/]", name) and ("county" in low or "(balance)" in low or "government" in low):
                out.append(Place(re.split(r"[-/]", name)[0].strip(), state, lat, lon, "alias"))
            # "Boise City city" is usually written "Boise".
            if name.endswith(" City") and this_kind == "place":
                out.append(Place(name[: -len(" City")], state, lat, lon, "alias"))
    return _drop_ambiguous(out, kinds={"cousub"})


def read_gnis(path: Path) -> list[Place]:
    """Read USGS GNIS populated places: small unincorporated towns the Census lists miss."""
    out: list[Place] = []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh, delimiter="|"):
            state = STATE_BY_NAME.get(r["state_name"].strip().lower())
            if not state:
                continue
            try:
                lat, lon = float(r["prim_lat_dec"]), float(r["prim_long_dec"])
            except ValueError:
                continue
            if lat == 0 or lon == 0:
                continue
            out.append(Place(r["feature_name"].strip(), state, lat, lon, "gnis"))
    return _drop_ambiguous(out, kinds={"gnis"})


def move_onto_land(places: list[Place], gnis: list[Place], outline, max_offshore_miles: float = 1.0):
    """Swap Census points that sit in open water for the USGS point of the same town.

    The Census gives the middle of a city's legal area. San Francisco's includes
    islands 30 miles offshore, which puts its "middle" in the Pacific.
    Returns the corrected places and the labels of those that moved.
    """
    town_points = {(p.state, normalize(p.name)): p for p in gnis}
    fixed, moved = [], []
    for p in places:
        town = town_points.get((p.state, normalize(p.name)))
        if town and not outline.covers(p.lat, p.lon, tolerance_miles=max_offshore_miles):
            p = Place(p.name, p.state, town.lat, town.lon, p.kind)
            moved.append(p.label)
        fixed.append(p)
    return fixed, moved


def _drop_ambiguous(places: list[Place], kinds: set[str], max_spread_miles: float = 25.0) -> list[Place]:
    """Keep one entry per name and state; drop names that point to places far apart.

    Pennsylvania has many "Franklin" townships, for example. Guessing one of them
    could put a truck stop 200 miles off, so such names are left out instead.
    """
    from .geo import haversine_miles

    groups: dict[tuple[str, str, str], list[Place]] = {}
    keep: list[Place] = []
    for p in places:
        if p.kind in kinds:
            groups.setdefault((p.kind, p.state, normalize(p.name)), []).append(p)
        else:
            keep.append(p)
    for group in groups.values():
        first = group[0]
        if all(haversine_miles(first.lat, first.lon, p.lat, p.lon) <= max_spread_miles for p in group[1:]):
            keep.append(first)
    return keep


def write_places_file(places: list[Place], path: Path) -> None:
    with gzip.open(path, "wt", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["name", "state", "lat", "lon", "kind"])
        for p in sorted(places, key=lambda p: (p.state, p.name, KIND_RANK[p.kind])):
            w.writerow([p.name, p.state, f"{p.lat:.6f}", f"{p.lon:.6f}", p.kind])


def read_places_file(path: Path) -> list[Place]:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
        return [
            Place(r["name"], r["state"], float(r["lat"]), float(r["lon"]), r["kind"])
            for r in csv.DictReader(fh)
        ]


@lru_cache(maxsize=1)
def place_index() -> PlaceIndex:
    return PlaceIndex(read_places_file(Path(settings.FUEL_ROUTE["PLACES_FILE"])))
