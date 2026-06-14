"""Orchestrates a trip request: geocode -> route -> fuel plan -> response."""

from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import numpy as np
from django.conf import settings

from . import external, planner

# If the default corridor leaves a >range gap between stations (sparse rural
# stretches), retry with wider corridors before giving up.
CORRIDOR_LADDER_MILES = (1.0, 2.5, 5.0)
# Cap the geometry returned to clients; plenty for drawing the route.
MAX_RESPONSE_POINTS = 1500


def plan_trip(start_query: str, finish_query: str) -> dict:
    # The two geocode lookups are independent - overlap their network latency.
    with ThreadPoolExecutor(max_workers=2) as pool:
        start_future = pool.submit(external.geocode, start_query)
        finish_future = pool.submit(external.geocode, finish_query)
        start, finish = start_future.result(), finish_future.result()
    route = external.fetch_route(start, finish)
    total_miles = route['distance_miles']

    corridors = [c * settings.ROUTE_CORRIDOR_MILES for c in CORRIDOR_LADDER_MILES]
    purchases, used_corridor, last_error = [], corridors[0], None
    for corridor in corridors:
        candidates = planner.find_candidates(route['points'], corridor)
        try:
            purchases = planner.plan_fuel_stops(candidates, total_miles)
            used_corridor = corridor
            break
        except planner.NoFeasiblePlanError as exc:
            last_error = exc
    else:
        raise last_error

    total_gallons = total_miles / settings.VEHICLE_MPG
    total_purchased = sum(p['gallons'] for p in purchases)
    total_cost = sum(p['cost'] for p in purchases)
    # Purchases normally cover the whole trip (departure fill-up at the
    # cheapest station near the start). They only differ when no station
    # sits near the route start and a full tank at departure is assumed.
    if abs(total_purchased - total_gallons) < 0.01:
        note = (
            'Vehicle fills an empty tank at the cheapest station near the '
            'route start, so the total covers every gallon consumed on the trip.'
        )
    else:
        note = (
            'No fuel station near the route start; the vehicle is assumed to '
            'depart with a full tank, so the total covers fuel purchased en route.'
        )

    stops = [
        {
            'name': p['stop'].station.name,
            'address': p['stop'].station.address,
            'city': p['stop'].station.city,
            'state': p['stop'].station.state,
            'lat': p['stop'].station.latitude,
            'lon': p['stop'].station.longitude,
            'mile_marker': round(p['stop'].mile_marker, 1),
            'price_per_gallon': round(p['stop'].price, 3),
            'gallons_purchased': round(p['gallons'], 2),
            'cost': round(p['cost'], 2),
        }
        for p in purchases
    ]

    return {
        'start': start,
        'finish': finish,
        'route': {
            'distance_miles': round(total_miles, 1),
            'duration_hours': round(route['duration_hours'], 2),
            'geometry': _thin(route['points']),
        },
        'fuel_plan': {
            'vehicle_range_miles': settings.VEHICLE_RANGE_MILES,
            'vehicle_mpg': settings.VEHICLE_MPG,
            'station_corridor_miles': used_corridor,
            'stops': stops,
            'total_fuel_consumed_gallons': round(total_gallons, 2),
            'total_fuel_purchased_gallons': round(total_purchased, 2),
            'total_fuel_cost_usd': round(total_cost, 2),
            'note': note,
        },
        'map_url': '/?' + urlencode({'start': start_query, 'finish': finish_query}),
    }


def _thin(points: list[tuple[float, float]]) -> list[list[float]]:
    """Downsample the polyline for the response payload."""
    if len(points) <= MAX_RESPONSE_POINTS:
        idx = range(len(points))
    else:
        idx = np.linspace(0, len(points) - 1, MAX_RESPONSE_POINTS).astype(int)
    return [[round(points[i][0], 5), round(points[i][1], 5)] for i in idx]
