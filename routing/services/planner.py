"""Fuel stop planning along a route.

Two stages:

1. Corridor matching (vectorised with numpy): project every fuel station
   near the route onto its closest route point, giving each candidate a
   "mile marker" along the trip.

2. Optimal refuelling (the classic gas-station problem): walking the
   candidates in order, at each stop buy just enough fuel to reach the
   first cheaper station within range; if none is cheaper, fill the tank
   and drive to the cheapest reachable one. This greedy strategy is
   provably cost-optimal for a fixed route.

Fuel-cost model: the vehicle departs with an empty tank and makes a
departure fill-up at the cheapest station near the route start, so every
gallon consumed on the trip is purchased at a listed price and the total
always reflects (miles / mpg) priced at the chosen stops. If the route
starts in a station desert (nothing within ORIGIN_SEARCH_MILES), the
planner falls back to assuming a full tank at departure.
"""

from dataclasses import dataclass

import numpy as np
from django.conf import settings

from routing.models import FuelStation

EARTH_RADIUS_MILES = 3958.8
# Spacing of route points used for station matching. Coarser sampling is
# dramatically cheaper and costs at most ~half this distance in accuracy,
# which is irrelevant against a multi-mile corridor.
SAMPLE_SPACING_MILES = 2.0
# A station within this distance of the route start can serve as the
# departure fill-up.
ORIGIN_SEARCH_MILES = 50.0


class NoFeasiblePlanError(Exception):
    """No combination of stations keeps the vehicle within its range."""


@dataclass
class CandidateStop:
    station: FuelStation
    mile_marker: float          # distance along the route
    detour_miles: float         # straight-line distance off the route

    @property
    def price(self) -> float:
        return float(self.station.retail_price)


def cumulative_miles(points: np.ndarray) -> np.ndarray:
    """Cumulative haversine distance along a (n, 2) array of lat/lon points."""
    lat = np.radians(points[:, 0])
    lon = np.radians(points[:, 1])
    dlat = np.diff(lat)
    dlon = np.diff(lon)
    a = np.sin(dlat / 2) ** 2 + np.cos(lat[:-1]) * np.cos(lat[1:]) * np.sin(dlon / 2) ** 2
    steps = 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(a))
    return np.concatenate(([0.0], np.cumsum(steps)))


def find_candidates(points: list[tuple[float, float]],
                    corridor_miles: float) -> list[CandidateStop]:
    """All stations within `corridor_miles` of the route, with mile markers."""
    pts = np.asarray(points, dtype=np.float64)
    cum = cumulative_miles(pts)

    # Thin the polyline for distance tests; full geometry keeps the markers.
    keep = [0]
    for i in range(1, len(cum)):
        if cum[i] - cum[keep[-1]] >= SAMPLE_SPACING_MILES:
            keep.append(i)
    if keep[-1] != len(cum) - 1:
        keep.append(len(cum) - 1)
    sampled = pts[keep]
    sampled_cum = cum[keep]

    # Cheap bounding-box prefilter in SQL before any trigonometry.
    pad = corridor_miles / 69.0 * 1.5  # degrees, generous at all US latitudes
    stations = list(
        FuelStation.objects.filter(
            latitude__gte=pts[:, 0].min() - pad,
            latitude__lte=pts[:, 0].max() + pad,
            longitude__gte=pts[:, 1].min() - pad,
            longitude__lte=pts[:, 1].max() + pad,
        )
    )
    if not stations:
        return []

    s_lat = np.radians(np.array([s.latitude for s in stations]))
    s_lon = np.radians(np.array([s.longitude for s in stations]))
    p_lat = np.radians(sampled[:, 0])[:, None]
    p_lon = np.radians(sampled[:, 1])[:, None]

    # Equirectangular approximation: ample accuracy at corridor scale and
    # far cheaper than haversine on a points x stations matrix.
    dx = (s_lon[None, :] - p_lon) * np.cos((s_lat[None, :] + p_lat) / 2)
    dy = s_lat[None, :] - p_lat
    dist = EARTH_RADIUS_MILES * np.sqrt(dx ** 2 + dy ** 2)

    nearest_idx = dist.argmin(axis=0)
    nearest_dist = dist.min(axis=0)

    return [
        CandidateStop(
            station=stations[j],
            mile_marker=float(sampled_cum[nearest_idx[j]]),
            detour_miles=float(nearest_dist[j]),
        )
        for j in np.flatnonzero(nearest_dist <= corridor_miles)
    ]


def plan_fuel_stops(candidates: list[CandidateStop],
                    total_miles: float) -> list[dict]:
    """Choose cost-optimal refuelling stops for the trip.

    Returns a list of purchases:
    [{'stop': CandidateStop, 'gallons': float, 'cost': float}, ...]
    """
    range_miles = settings.VEHICLE_RANGE_MILES
    mpg = settings.VEHICLE_MPG

    # One candidate per location/price point, ordered along the route. Keep
    # the cheapest station at any given mile marker.
    ordered: dict[float, CandidateStop] = {}
    for cand in sorted(candidates, key=lambda c: (c.mile_marker, c.price)):
        ordered.setdefault(round(cand.mile_marker, 3), cand)
    along = [c for c in ordered.values() if c.mile_marker < total_miles]

    # Departure fill-up: fill an empty tank at the cheapest station near the
    # route start (treated as happening at mile 0), so the whole trip's fuel
    # is purchased at listed prices.
    origin = min(
        (c for c in along if c.mile_marker <= ORIGIN_SEARCH_MILES),
        key=lambda c: c.price,
        default=None,
    )
    current: CandidateStop | None
    if origin is not None:
        position, fuel_miles, current = 0.0, 0.0, origin
        stops = [c for c in along if c.mile_marker > origin.mile_marker]
    else:
        # Station desert at the start: assume a full tank at departure.
        if total_miles <= range_miles:
            return []
        position, fuel_miles, current = 0.0, range_miles, None
        stops = along

    purchases: list[dict] = []
    i = 0  # stops are sorted by mile marker; i = first stop ahead of us

    while True:
        if current is None:
            # No purchase possible at the start: drive to the cheapest
            # station reachable on the initial tank.
            if total_miles - position <= fuel_miles:
                return purchases
            ahead = [s for s in stops if s.mile_marker <= position + fuel_miles]
            if not ahead:
                raise NoFeasiblePlanError(
                    f'No fuel station within the first {range_miles:.0f} miles '
                    'of the route; the trip cannot be completed.'
                )
            target = min(ahead, key=lambda s: s.price)
            target_pos = target.mile_marker
        else:
            # Classic optimal rule from the current station: buy just enough
            # to reach the first cheaper station in range; if none, either
            # finish the trip or fill the tank and head for the cheapest
            # reachable station.
            ahead = []
            j = i
            while j < len(stops) and stops[j].mile_marker <= position + range_miles:
                ahead.append(stops[j])
                j += 1
            cheaper = next((s for s in ahead if s.price < current.price), None)
            if cheaper is not None:
                target, target_pos = cheaper, cheaper.mile_marker
                buy_miles = max(target_pos - position - fuel_miles, 0.0)
            elif total_miles <= position + range_miles:
                target, target_pos = None, total_miles
                buy_miles = max(total_miles - position - fuel_miles, 0.0)
            elif ahead:
                target = min(ahead, key=lambda s: s.price)
                target_pos = target.mile_marker
                buy_miles = range_miles - fuel_miles  # fill up
            else:
                raise NoFeasiblePlanError(
                    f'No fuel station within {range_miles:.0f} miles after '
                    f'mile {position:.0f}; the trip cannot be completed.'
                )
            buy_miles = min(buy_miles, range_miles - fuel_miles)
            if buy_miles > 1e-9:
                purchases.append({
                    'stop': current,
                    'gallons': buy_miles / mpg,
                    'cost': buy_miles / mpg * current.price,
                })
                fuel_miles += buy_miles

        # Drive to the chosen target.
        if target_pos >= total_miles:
            return purchases
        fuel_miles -= target_pos - position
        position = target_pos
        current = target
        while i < len(stops) and stops[i].mile_marker <= position:
            i += 1
