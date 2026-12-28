# Fuel Route Planner (Django API)

Give it a start and a finish anywhere in the USA. It returns:

1. the driving route, drawn on a map;
2. the fuel stops to make on the way, picked to keep the fuel bill low, for a
   vehicle with a 500-mile range;
3. the total spent on fuel at 10 miles per gallon.

Each new trip makes **one** call to a free routing service (OSRM). Asking for
the same trip again makes **zero**.

```
GET /api/route/?start=Chicago, IL&finish=Los Angeles, CA
```

| Stop | Mile | Station | Town | $/gal | Gallons | Cost |
|---:|---:|---|---|---:|---:|---:|
| 1 | 0.0 | Gas N Wash | Chicago, IL | 3.399 | 1.46 | 4.96 |
| 2 | 14.6 | Gulf | Bensenville, IL | 3.059 | 18.78 | 57.46 |
| 3 | 202.4 | KUM & GO #0267 | Tipton, IA | 2.982 | 35.66 | 106.34 |
| 4 | 559.0 | AKAL TRAVEL CENTER | Waco, NE | 2.799 | 50.00 | 139.95 |
| 5 | 966.5 | 7-ELEVEN 42279 | Keenesburg, CO | 3.149 | 40.76 | 128.34 |
| 6 | 1343.8 | MAVERIK COUNTRY STORE #693 | Green River, UT | 3.282 | 27.34 | 89.75 |
| 7 | 1739.9 | Maverik #674 | North Las Vegas, NV | 3.282 | 28.90 | 94.86 |

2,028.9 miles, 202.89 gallons, **$621.66**. Paying the average price of the
stations near this route would cost about $72 more.

## Run it

You need [uv](https://docs.astral.sh/uv/), which installs Python 3.13 and the
dependencies for you.

```bash
uv sync
uv run python manage.py runserver
```

Then open:

- API: <http://127.0.0.1:8000/api/route/?start=Chicago,%20IL&finish=Los%20Angeles,%20CA>
- Map: <http://127.0.0.1:8000/api/route/map/?start=Chicago,%20IL&finish=Los%20Angeles,%20CA>
- Health: <http://127.0.0.1:8000/api/health/>

There's a Postman collection in `postman/` with ready-made requests, including
the error cases.

Run the tests:

```bash
uv run python manage.py test
```

There are 52 tests. They never touch the network; the routing service is mocked.

Without uv (Python 3.12 or newer): `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`,
then use `.venv/bin/python` in place of `uv run python`.

### One-time data step (already done)

`data/stations.json`, `data/us_places.csv.gz` and `data/us_outline.csv.gz` are
committed, so you can skip this. To rebuild them after the price file changes:

```bash
uv run python manage.py build_geodata
```

It downloads the public-domain place lists and US outline from the Census Bureau
and the USGS into `data/raw/` (about 40 MB, not committed) and prints the match rate.

## The API

`GET /api/route/` with query parameters, or `POST /api/route/` with the same
fields as JSON.

| Parameter | Default | Meaning |
|---|---|---|
| `start`, `finish` | required | `"City, ST"`, `"City, State"`, `"City ST"` or `"lat,lon"`. Both must be in the USA. |
| `range_miles` | 500 | Distance on a full tank. |
| `mpg` | 10 | Miles per gallon. The tank holds `range_miles / mpg` gallons (50). |
| `start_fuel_gallons` | 0 | Fuel already in the tank. The default is an empty tank. |
| `corridor_miles` | 10 | How far from the route a station may be. |
| `stop_penalty` | 5 | Dollars per stop, used only to avoid tiny top-ups. Use 0 for the cheapest possible plan. |

The response, in order:

- `start` and `finish`: the places matched, with their coordinates.
- `route`: miles and driving hours.
- `vehicle`: the settings used.
- `summary`:
  - `total_cost`, `total_gallons`, and number of `stops`;
  - `cheapest_possible_cost`: the same trip with no stop penalty;
  - `savings_vs_average_price`.
- `departure_fuel`: normally `null`. Set when the price list has no station near the start (see Assumptions).
- `fuel_stops`: one entry per stop, with:
  - the station's name, address, town, mile marker and distance from the road;
  - price per gallon, gallons bought and cost;
  - fuel in the tank on arrival and departure.
- `map_url`: a link to the HTML map of this trip.
- `meta`: whether the routing service was called (`routing_api_calls`: 1 or 0), cache hits, timings, and notes.
- `geojson`: a FeatureCollection with the route line, start, finish and one point per stop. It works in any GeoJSON viewer.

Errors are JSON with a `code` and a plain `message`:

| HTTP | `code` | When |
|---|---|---|
| 400 | `invalid_input` | A parameter is missing or out of range (details per field). |
| 400 | `unknown_location` | A place isn't in the USA or can't be found. Close matches are suggested ("Chicgo, IL" → "Chicago, IL"). |
| 400 | `parse_error` | The JSON body is malformed. |
| 422 | `no_fuel_in_range` | A stretch of the route has no station within the vehicle's range. The message gives the miles. |
| 422 | `no_route` | There's no drivable route between the two places. |
| 502 | `routing_unavailable` | The routing service is down or timed out. |

## How it works

```
"Chicago, IL" ──► gazetteer lookup (in memory, no API call)
                      │
                      ▼
            one OSRM route call ──► cached by rounded endpoints
                      │
                      ▼
   stations within the corridor, each with a mile marker (numpy, ~20 ms)
                      │
                      ▼
       optimizer: cheapest stops for a 500-mile tank (~3 ms)
                      │
                      ▼
          JSON + GeoJSON + map link (whole plan cached)
```

### Places: no geocoding calls

The price list has addresses like "I-44, EXIT 283 & US-69" but no
coordinates. Geocoding 6,600 truck stops on every request would be slow and
would break the "few API calls" rule, so it's done once, offline:

- Every truck stop is matched by **town and state** against the Census
  Bureau's place list. Unincorporated towns fall back to Census county
  subdivisions, then to USGS GNIS populated places.
- 6,598 of 6,626 US truck stops (99.6%) are matched. The 28 that aren't are
  skipped, and the build prints them.
- 112 truck stops in Canada are skipped, because routes stay in the USA.
- Names that point to several far-apart places in one state (Pennsylvania has
  many "Franklin" townships) are left out rather than guessed.

- A few Census points sit in open water: San Francisco's is in the Pacific,
  because the city limits include islands 30 miles offshore. The build moves
  those to the USGS point for the town.

The same place list turns the user's "City, ST" into coordinates, in memory.
A "lat,lon" input is checked against the Census Bureau's US outline, so Windsor
or Tijuana is rejected even though a US city is next door.
Only a name the list doesn't know falls back to one OpenStreetMap Nominatim
lookup. That lookup is cached and sends only the place name. Turn it off with
`GEOCODER_FALLBACK=0`.

### Route: one call

The route comes from the public [OSRM](https://project-osrm.org/) server. It
uses OpenStreetMap data and needs no API key. One request returns the full
road geometry (`overview=full`, as `polyline6`, about 5× smaller than GeoJSON).
Routes are cached by their endpoints rounded to about 11 m, and the finished
plan is cached too. Repeat requests, the map page, and changes to range, mpg
or penalty make no new call.

### Stations near the route

Stations are loaded once into numpy arrays. The route is handled in blocks of
segments. Each block only looks at stations inside its own bounding box, grown
by the corridor. Each station is projected onto its nearest segment, which
gives both its mile marker and its distance from the road. A coast-to-coast
route (40,000 points, 6,600 stations) takes 20–30 ms, optimizer included.

If no workable plan fits inside the corridor, the corridor widens to 25 miles,
then to 50. The response says so in `meta.notes`.

### Optimizer: provably cheapest, with a small cost per stop

The plan is found by dynamic programming over the stations in route order,
using one result from the literature on this "gas station problem" (Khuller,
Malekian and Mestre, *To Fill or Not to Fill*): some optimal plan only ever
does one of two things at a stop.

- **Fill the tank.**
- **Buy just enough to reach a later station, or the finish, with an empty tank.**

So the only fuel levels worth tracking are a small, exact set. The DP is
exact, with no rounding, and runs in a few milliseconds.

A pure "cheapest" plan makes silly stops, like 0.2 gallons to save half a
cent. Chicago to Los Angeles comes out at 17 stops. So each stop costs a
`stop_penalty` ($5 by default) inside the optimizer only. That brings it to
7 stops for $5.96 more (1%). The response shows both numbers. With
`stop_penalty=0` you get the cheapest possible plan. Tests check
both versions against brute-force solutions on 260 random routes.

## Assumptions

- **The tank starts empty.** The first stop is the closest station to the start
  (within 50 route miles), and the few miles to reach it are bought there. So
  total gallons always equals trip miles ÷ mpg. Pass `start_fuel_gallons` to
  start with fuel.
- **No listed station near the start?** Then the plan leaves with just enough
  fuel to reach the first listed one (or the finish), as long as that fits in
  one tank. That fuel is in `departure_fuel` and in the totals, priced at the
  listed station nearest to the start, so treat that part as an estimate. This
  matters for California, where the CSV has only 8 stations.
- **The tank may be empty at the finish.** Nothing is bought beyond what the
  trip needs.
- **Station locations are town centers.** The price list has no coordinates,
  so a pin can sit a few miles from the actual exit. That's why the corridor
  defaults to 10 miles. The detour to a station isn't added to the fuel used.
- **One price per station.** Some station IDs appear more than once in the CSV
  (name variants, two prices). The lowest price is kept.
- **Prices are as given.** No taxes, discounts or price changes during the trip.

## Limitations and next steps

- **California has only 8 stations in the CSV**, all in the far south. A trip
  like Los Angeles to San Francisco has no listed station on the way, so its
  whole cost is the `departure_fuel` estimate. Better data would fix this.
- **Exact station coordinates** would come from parsing the "I-xx, EXIT nn"
  addresses against highway exit data (OpenStreetMap `motorway_junction`
  nodes). That would allow a tighter corridor and real detour costs.
- **For production:**
  - self-host OSRM, or use a paid router with an SLA;
  - use Redis instead of the file cache;
  - add rate limiting;
  - add request logging with the routing call count;
  - keep the station data in PostGIS if it changes daily.
- The public OSRM server asks for at most one request per second, and its
  speed varies (about 1–2 s for a cross-country route).

## Speed

Measured on a laptop against the public OSRM server:

| Request | Time | Routing calls |
|---|---|---|
| Chicago → Los Angeles, first time | ~1.3–1.6 s (OSRM ~1.2–1.5 s, our work ~25 ms) | 1 |
| Same trip again, or its map page | ~2 ms | 0 |
| New York → Miami, first time | ~0.3 s | 1 |
| Seattle → Boston, first time | ~1.0 s | 1 |

`PREFER_IPV4=1` is the default. On networks with a broken IPv6 route, each
outside call otherwise stalls for about 4 seconds before falling back.

## Settings (environment variables)

| Variable | Default |
|---|---|
| `DJANGO_SECRET_KEY` | random at each start (fine for local use) |
| `DJANGO_DEBUG` | `1` |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` |
| `OSRM_URL` | `https://router.project-osrm.org` |
| `GEOCODER_FALLBACK` | `1` |
| `PREFER_IPV4` | `1` |
| `CACHE_BACKEND`, `CACHE_LOCATION` | file cache in `.cache/` |

## Project layout

```
config/            Django settings and URLs
routing/
  gazetteer.py     place names → coordinates (Census + USGS)
  locations.py     parse and resolve start/finish
  outline.py       is a point inside the USA?
  osrm.py          the one routing call, cached
  geo.py           distances, stations along the route, line simplification
  optimizer.py     the fuel plan (DP)
  services.py      puts it together and caches the plan
  views.py         API, map page, health
  errors.py        one JSON shape for all errors
  templates/       Leaflet map
  management/commands/build_geodata.py   one-time station geocoding
  tests/           optimizer, geometry, locations, API
data/
  fuel-prices-for-be-assessment.csv      the price list provided
  stations.json                           geocoded truck stops (built)
  us_places.csv.gz                        US place list (built)
  us_outline.csv.gz                       US outline (built)
postman/           Postman collection
```

Data sources: US Census Bureau 2025 Gazetteer and boundary files, and USGS GNIS
(public domain); OpenStreetMap contributors (routing data and map tiles, ODbL).
