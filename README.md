# Fuel Route Planner

A Django API that plans a driving route between two US locations and picks the
**cost-optimal fuel stops** along the way, given a vehicle with a **500-mile
range** and **10 mpg**, using the supplied OPIS retail fuel price list.

Built with **Django 6.0 (latest stable)** + Django REST Framework.

## Requirements -> how they are met

| Requirement | Implementation |
|-------------|----------------|
| API takes start/finish within the USA | `GET/POST /api/route/` accepts free-text US places or `lat,lon`; non-US inputs are rejected with HTTP 400 |
| Return a map of the route | `route.geometry` in the JSON + `map_url` to an interactive Leaflet/OpenStreetMap page |
| Optimal (cost-effective) fuel stops | Classic gas-station algorithm over the supplied OPIS prices - provably cost-optimal for the route |
| 500-mile max range, multiple fuel-ups | Range enforced; long trips return as many stops as needed (NY->LA: 19) |
| Total money spent at 10 mpg | `total_fuel_cost_usd`; every gallon of `miles / 10` is purchased at a listed price |
| Latest stable Django | Django 6.0.6 |
| Fast responses | ~0.5-5 s cold, ~50 ms cached (see Performance) |
| Few calls to the routing/map API | Exactly **1** OSRM call per new route; geocoding cached and skippable |

## Quick start

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows  (Linux/macOS: source .venv/bin/activate)
pip install -r requirements.txt
python manage.py migrate
python manage.py import_stations   # loads data/fuel-prices.csv (geocoded offline)
python manage.py runserver
```

Then open the interactive map:

```
http://127.0.0.1:8000/?start=New York, NY&finish=Los Angeles, CA
```

or call the API directly:

```
GET http://127.0.0.1:8000/api/route/?start=Denver, CO&finish=Chicago, IL
POST http://127.0.0.1:8000/api/route/   {"start": "Denver, CO", "finish": "Chicago, IL"}
```

`start` / `finish` accept a US city/state, a full street address, a ZIP code,
or raw `"lat,lon"` coordinates (coordinates skip geocoding entirely, leaving
a single external call). Inputs that don't resolve to a real US location are
rejected with HTTP 400 - in particular a bare number is only accepted if it
is a genuine ZIP code, so junk like `12312` is refused rather than silently
fuzzy-matched to an arbitrary house number.

### Example response (trimmed)

```json
{
  "start":  {"query": "Denver, CO", "name": "Denver, Colorado, United States", "lat": 39.74, "lon": -104.98},
  "finish": {"query": "Chicago, IL", "name": "Chicago, Cook County, Illinois, United States", "lat": 41.88, "lon": -87.62},
  "route": {
    "distance_miles": 1005.4,
    "duration_hours": 14.83,
    "geometry": [[39.74, -104.98], "... [lat, lon] polyline for the map ..."]
  },
  "fuel_plan": {
    "vehicle_range_miles": 500.0,
    "vehicle_mpg": 10.0,
    "stops": [
      {"name": "7-ELEVEN 42279", "city": "Keenesburg", "state": "CO",
       "mile_marker": 40.4, "price_per_gallon": 3.149,
       "gallons_purchased": 19.23, "cost": 60.55, "lat": 40.11, "lon": -104.52},
      {"name": "FATDOGS OGALLALA", "city": "Ogallala", "state": "NE",
       "mile_marker": 211.1, "price_per_gallon": 3.014,
       "gallons_purchased": 10.82, "cost": 32.61, "lat": 41.13, "lon": -101.72},
      "... 5 more stops ..."
    ],
    "total_fuel_consumed_gallons": 100.54,
    "total_fuel_purchased_gallons": 100.54,
    "total_fuel_cost_usd": 293.11,
    "note": "Vehicle fills an empty tank at the cheapest station near the route start, so the total covers every gallon consumed on the trip."
  },
  "map_url": "/?start=Denver%2C+CO&finish=Chicago%2C+IL"
}
```

The map page (`/`) renders the route and stops with Leaflet + OpenStreetMap
tiles; each green marker shows the station, price, and gallons to buy.

## How it works

```
request ─> geocode start/finish (offline for "City, ST"; Nominatim only for
           addresses/ZIPs, in parallel; skipped for "lat,lon")
        ─> ONE routing call (OSRM /route/v1/driving, compact encoded polyline)
        ─> corridor match: numpy-vectorised search of ~6,800 pre-geocoded
           stations against the route polyline (bounding-box SQL prefilter,
           equirectangular distance matrix) -> each candidate gets a
           "mile marker" along the route
        ─> optimal refuelling (classic gas-station problem):
           walk the route; at each stop buy JUST enough fuel to reach the
           first cheaper station within range, otherwise fill the tank and
           drive to the cheapest reachable one - provably cost-optimal
        ─> JSON: route geometry + stops + total fuel cost + map URL
```

### Fuel-cost model

The vehicle departs with an empty tank and makes a departure fill-up at the
cheapest station near the route start, so **every gallon consumed is
purchased at a listed price**: `total_fuel_purchased_gallons` always equals
`total_fuel_consumed_gallons` (= miles / 10), and `total_fuel_cost_usd` is
straightforward to sanity-check. Example: NY -> LA, 2,798 miles, 279.8 gal,
$848.52 (~$3.03/gal across the optimised stops). In the rare case where no
station exists within 50 miles of the route start, the planner assumes a
full tank at departure instead and says so in the `note` field.

### Keeping external calls minimal (requirement: 1-3 calls)

| Call | Service | When |
|------|---------|------|
| Routing | OSRM (free demo server) | **exactly 1** per new route |
| Geocoding | Nominatim (free) | **0** for a US city/state or `lat,lon`; 1 per end only for a street address or ZIP |

* A **"City, ST"** start/finish is geocoded **offline** from the bundled
  GeoNames index (see below), so the typical request makes **just the single
  OSRM call**. Only full addresses / ZIP codes fall back to Nominatim.
* All upstream responses are cached (6 h TTL) - repeating a query makes
  **zero** external calls and returns in ~50 ms.
* The 8,000-row fuel price list is geocoded **offline at import time**
  (see below), so the request path never geocodes stations.

### Offline station geocoding

The OPIS price list has no coordinates. Rather than hammer a geocoding API
with 8,000 requests, `manage.py import_stations` resolves each station to
city-level coordinates using `data/us_cities.csv` - a compact lookup derived
from the free [GeoNames](https://www.geonames.org/) US dump (CC BY 4.0) and
committed to the repo. City-level precision is appropriate because stations
are matched to a corridor miles wide around the route, and prices - not exact
pump positions - drive the optimisation. ~97% of US rows match; the remainder
are mostly Canadian truck stops, out of scope for a USA-only API.

The same `data/us_cities.csv` index is reused at request time to geocode a
`City, ST` start/finish offline (see `routing/services/local_geocode.py`),
with `St./Mt./Ft.` and "City" spelling variants handled so e.g.
`New York, NY` and `St. Louis, MO` resolve without any API call.

To regenerate the lookup from scratch:
download/extract [US.zip](https://download.geonames.org/export/dump/US.zip)
into `data/geonames/`, then run `manage.py build_city_index`.

### Performance

Measured locally with `City, ST` inputs (free public upstream servers, so
cold latency varies). With offline geocoding the cold time is essentially
just the one OSRM call - our own compute is ~45 ms:

| Trip | Cold | External calls |
|------|------|----------------|
| New York -> Los Angeles (2,798 mi) | ~0.9 s | **1** (OSRM only) |
| Denver -> Chicago (1,005 mi) | ~1.3 s | **1** (OSRM only) |
| Seattle -> Miami (3,324 mi) | ~1.3 s | **1** (OSRM only) |
| Any repeated query | ~50 ms | **0** (served from cache) |

* A cold request spends ~96% of its time in the single OSRM call; geocoding
  is offline and the fuel optimisation is ~45 ms.
* OSRM geometry is requested as an encoded polyline (~6x smaller than
  GeoJSON, decoded locally) and the HTTP session is pooled.
* Corridor matching is fully vectorised (numpy); a coast-to-coast route
  scans every candidate station in well under 100 ms.
* The city index (~178k places) loads once into memory on first use; a
  small lock keeps the parallel start/finish lookups from loading it twice.
* If the default 10-mile corridor leaves a gap larger than the vehicle range
  (sparse rural stretches), the planner automatically retries with a wider
  corridor (25, then 50 miles) before reporting the trip infeasible (HTTP 422).

## Tests

```bash
python manage.py test
```

18 tests cover the optimiser (departure fill-up, bridging to cheaper
stations, tank-capacity caps, infeasible gaps), the polyline decoder,
geocoding (offline city/state, ZIP vs junk rejection, US bounds), and the
API contract. External services are mocked - the suite runs offline.

## Project layout

```
config/                 Django project settings/urls
routing/
  models.py             FuelStation (price + offline-geocoded coordinates)
  views.py              DRF API view + Leaflet map view
  services/
    external.py         Nominatim + OSRM clients (cached, 1 routing call)
    local_geocode.py    offline "City, ST" -> coordinates (no API call)
    planner.py          corridor matching + optimal refuelling algorithm
    trip.py             orchestration
  management/commands/  import_stations, build_city_index
  tests.py
data/
  fuel-prices.csv       supplied OPIS price list
  us_cities.csv         GeoNames-derived city -> lat/lon lookup (CC BY 4.0)
```

## Attribution

* Routing: [OSRM](http://project-osrm.org/) demo server
* Geocoding: [Nominatim](https://nominatim.org/) (OpenStreetMap)
* Map tiles: [OpenStreetMap](https://www.openstreetmap.org/copyright)
* City coordinates: [GeoNames](https://www.geonames.org/) (CC BY 4.0)
