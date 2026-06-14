"""Clients for the free external services (Nominatim geocoding, OSRM routing).

Both are cached, so a repeated query makes zero outbound calls. A "City, ST"
input is resolved offline (see local_geocode), so the common request makes a
single OSRM call; addresses/ZIPs fall back to Nominatim (one call each).
Passing coordinates ("lat,lon") skips geocoding entirely.
"""

import hashlib
import re

import requests
from django.conf import settings
from django.core.cache import cache

from . import local_geocode

COORD_RE = re.compile(r'^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$')

# One pooled session: reusing connections avoids a TLS handshake per call.
_session = requests.Session()

# Continental US + Alaska/Hawaii sanity bounds.
US_LAT = (17.5, 71.5)
US_LON = (-180.0, -64.0)


class ExternalServiceError(Exception):
    """A free upstream service failed or returned nothing usable."""


class LocationNotFoundError(Exception):
    """The user-supplied location could not be geocoded inside the USA."""


def _get_json(url: str, params: dict) -> dict | list:
    cache_key = 'ext:' + hashlib.sha256(
        f'{url}?{sorted(params.items())}'.encode()
    ).hexdigest()
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        response = _session.get(
            url,
            params=params,
            timeout=settings.EXTERNAL_API_TIMEOUT_SECONDS,
            headers={'User-Agent': settings.EXTERNAL_API_USER_AGENT},
        )
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        raise ExternalServiceError(f'Upstream service unavailable: {exc}') from exc
    cache.set(cache_key, payload)
    return payload


def _validate_us(lat: float, lon: float, query: str) -> None:
    if not (US_LAT[0] <= lat <= US_LAT[1] and US_LON[0] <= lon <= US_LON[1]):
        raise LocationNotFoundError(f'"{query}" is not within the USA.')


def geocode(query: str) -> dict:
    """Resolve a place name (or raw "lat,lon") to coordinates in the USA."""
    match = COORD_RE.match(query)
    if match:
        lat, lon = float(match.group(1)), float(match.group(2))
        _validate_us(lat, lon, query)
        return {'query': query, 'name': f'{lat:.5f}, {lon:.5f}', 'lat': lat, 'lon': lon}

    # A US city/state resolves offline - no external call.
    local = local_geocode.lookup(query)
    if local is not None:
        return local

    results = _get_json(
        f'{settings.NOMINATIM_BASE_URL}/search',
        {'q': query, 'format': 'jsonv2', 'limit': 1, 'countrycodes': 'us'},
    )
    if not results:
        raise LocationNotFoundError(f'Could not find "{query}" in the USA.')
    top = results[0]

    # A query with no letters is only a real place if it's a ZIP code.
    # Otherwise Nominatim fuzzy-matches a bare number to an arbitrary house
    # number or road (e.g. "12312" -> a house in Phoenix), which is almost
    # certainly not the location the caller meant.
    if not any(ch.isalpha() for ch in query) and top.get('addresstype') != 'postcode':
        raise LocationNotFoundError(
            f'"{query}" is not a recognisable US location. Use a city and state, '
            'a full street address, a ZIP code, or "lat,lon" coordinates '
            '(both values, e.g. "39.7392,-104.9903").'
        )

    lat, lon = float(top['lat']), float(top['lon'])
    _validate_us(lat, lon, query)
    return {'query': query, 'name': top.get('display_name', query), 'lat': lat, 'lon': lon}


def decode_polyline(encoded: str, precision: int = 5) -> list[tuple[float, float]]:
    """Decode a Google encoded polyline into (lat, lon) pairs.

    Implemented locally (~6x smaller payloads than GeoJSON from OSRM)
    to avoid an extra dependency.
    """
    factor = 10 ** precision
    points: list[tuple[float, float]] = []
    index = lat = lon = 0
    while index < len(encoded):
        deltas = []
        for _ in range(2):
            result = shift = 0
            while True:
                byte = ord(encoded[index]) - 63
                index += 1
                result |= (byte & 0x1F) << shift
                shift += 5
                if byte < 0x20:
                    break
            deltas.append(~(result >> 1) if result & 1 else result >> 1)
        lat += deltas[0]
        lon += deltas[1]
        points.append((lat / factor, lon / factor))
    return points


def fetch_route(start: dict, finish: dict) -> dict:
    """Fetch the driving route from OSRM in a single call.

    Returns {'distance_miles', 'duration_hours', 'points': [(lat, lon), ...]}.
    """
    coords = f"{start['lon']},{start['lat']};{finish['lon']},{finish['lat']}"
    payload = _get_json(
        f'{settings.OSRM_BASE_URL}/route/v1/driving/{coords}',
        {'overview': 'full', 'geometries': 'polyline'},
    )
    code = payload.get('code')
    if code in ('NoRoute', 'NoSegment'):
        # User input problem, not an upstream failure.
        raise LocationNotFoundError(
            'No drivable route found between the given locations.'
        )
    if code != 'Ok' or not payload.get('routes'):
        raise ExternalServiceError(
            f"Routing failed: {code or 'no response'} - "
            f"{payload.get('message', 'no drivable route found')}"
        )
    route = payload['routes'][0]
    return {
        'distance_miles': route['distance'] / 1609.344,
        'duration_hours': route['duration'] / 3600.0,
        'points': decode_polyline(route['geometry']),
    }
