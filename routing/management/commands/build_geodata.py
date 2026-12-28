"""One-time job: put every truck stop in the CSV on the map.

Reads the fuel price CSV and the Census gazetteer files, then writes three small
files that the API loads at startup:

* data/stations.json   one entry per truck stop, with lat/lon
* data/us_places.csv.gz  US places used to resolve "City, ST" input
* data/us_outline.csv.gz  the US outline, used to check "lat,lon" input

All three are committed, so this only needs to run again when the CSV changes.
"""
import csv
import io
import json
import zipfile
from collections import Counter
from pathlib import Path
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from routing.gazetteer import STATES, PlaceIndex, move_onto_land, read_gazetteer, read_gnis, write_places_file
from routing.outline import Outline, read_kml_rings, write_outline_file

# Public-domain sources from the US Census Bureau and the USGS.
GAZETTEER_BASE = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2025_Gazetteer"
GAZETTEER_FILES = {"place": "2025_Gaz_place_national", "cousub": "2025_Gaz_cousubs_national"}
GNIS_URL = "https://prd-tnm.s3.amazonaws.com/StagedProducts/GeographicNames/Topical/PopulatedPlaces_National_Text.zip"
GNIS_FILE = "PopulatedPlaces_National.txt"
OUTLINE_FILE = "cb_2025_us_nation_5m.kml"
OUTLINE_URL = "https://www2.census.gov/geo/tiger/GENZ2025/kml/cb_2025_us_nation_5m.zip"


class Command(BaseCommand):
    help = "Geocode the fuel price CSV against the Census gazetteer and write data/stations.json."

    def add_arguments(self, parser):
        parser.add_argument("--csv", default=str(settings.DATA_DIR / "fuel-prices-for-be-assessment.csv"))
        parser.add_argument("--raw-dir", default=str(settings.DATA_DIR / "raw"))

    def handle(self, *args, **opts):
        raw_dir = Path(opts["raw_dir"])
        raw_dir.mkdir(parents=True, exist_ok=True)
        rings = read_kml_rings(self._fetch(raw_dir, OUTLINE_FILE, OUTLINE_URL))
        write_outline_file(rings, Path(settings.FUEL_ROUTE["OUTLINE_FILE"]))

        places = []
        for kind, stem in GAZETTEER_FILES.items():
            places += read_gazetteer(self._fetch(raw_dir, f"{stem}.txt", f"{GAZETTEER_BASE}/{stem}.zip"), kind)
        gnis = read_gnis(self._fetch(raw_dir, GNIS_FILE, GNIS_URL))
        places, moved = move_onto_land(places, gnis, Outline(rings))
        self.stdout.write(f"Census points in open water, moved to the USGS town point: {', '.join(moved)}")
        places += gnis
        index = PlaceIndex(places)
        write_places_file(index.all_places(), Path(settings.FUEL_ROUTE["PLACES_FILE"]))
        self.stdout.write(f"Places index: {len(index)} US names")

        rows = self._read_csv(Path(opts["csv"]))
        stations, stats, unmatched = self._geocode(rows, index)
        out = Path(settings.FUEL_ROUTE["STATIONS_FILE"])
        out.write_text(json.dumps(stations, separators=(",", ":")))

        total_us = stats["us_unique"]
        located = sum(stats[k] for k in ("place", "cdp", "cousub", "alias", "gnis", "fuzzy"))
        self.stdout.write(
            f"CSV rows: {stats['rows']}; unique truck stops: {stats['unique']}; "
            f"outside the US (skipped): {stats['non_us']}"
        )
        self.stdout.write(
            f"US truck stops located: {located}/{total_us} ({located / total_us:.1%}) "
            f"[city/town {stats['place']}, CDP {stats['cdp']}, county subdivision {stats['cousub']}, "
            f"alias {stats['alias']}, GNIS {stats['gnis']}, fuzzy {stats['fuzzy']}]; "
            f"not found (skipped): {stats['unmatched']}"
        )
        if stats["fuzzy_pairs"]:
            self.stdout.write("Fuzzy matches: " + "; ".join(stats["fuzzy_pairs"]))
        if unmatched:
            sample = ", ".join(f"{c}, {s}" for (c, s), _ in Counter(unmatched).most_common(15))
            self.stdout.write(f"Most common unmatched cities: {sample}")
        self.stdout.write(self.style.SUCCESS(f"Wrote {len(stations)} stations to {out}"))

    def _fetch(self, raw_dir: Path, filename: str, url: str) -> Path:
        """Return a raw source file, downloading and unzipping it the first time."""
        txt = raw_dir / filename
        if txt.exists():
            return txt
        self.stdout.write(f"Downloading {url}")
        req = Request(url, headers={"User-Agent": settings.FUEL_ROUTE["USER_AGENT"]})
        with urlopen(req, timeout=300) as resp:
            data = resp.read()
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            member = next((n for n in zf.namelist() if n.endswith(filename)), None)
            if member is None:
                raise CommandError(f"{filename} not found inside {url}")
            txt.write_bytes(zf.read(member))
        return txt

    @staticmethod
    def _read_csv(path: Path) -> list[dict]:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            return list(csv.DictReader(fh))

    @staticmethod
    def _geocode(rows, index):
        stats = Counter(rows=len(rows))
        # The same OPIS ID can appear several times (name variants, two prices).
        # Keep the cheapest row per ID: a driver pays the lowest posted price.
        best: dict[str, dict] = {}
        for r in rows:
            sid = r["OPIS Truckstop ID"].strip()
            price = float(r["Retail Price"])
            if sid not in best or price < float(best[sid]["Retail Price"]):
                best[sid] = r
        stats["unique"] = len(best)

        stations, unmatched, stats_fuzzy_pairs = [], [], []
        for sid, r in best.items():
            city, state = " ".join(r["City"].split()), r["State"].strip().upper()
            if state not in STATES:
                stats["non_us"] += 1
                continue
            stats["us_unique"] += 1
            place, source = index.get(city, state), None
            if place is not None:
                source = place.kind
            else:
                place = index.fuzzy(city, state)
                source = "fuzzy" if place else None
                if place is not None:
                    stats_fuzzy_pairs.append(f"{city}, {state} -> {place.label}")
            if place is None:
                stats["unmatched"] += 1
                unmatched.append((city, state))
                continue
            stats[source] += 1
            stations.append(
                {
                    "id": int(sid),
                    "name": " ".join(r["Truckstop Name"].split()),
                    "address": " ".join(r["Address"].split()),
                    "city": city,
                    "state": state,
                    "price": round(float(r["Retail Price"]), 6),
                    "lat": round(place.lat, 6),
                    "lon": round(place.lon, 6),
                    "geo": source,
                }
            )
        stations.sort(key=lambda s: s["id"])
        stats["fuzzy_pairs"] = sorted(set(stats_fuzzy_pairs))
        return stations, stats, unmatched
