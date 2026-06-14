"""Offline geocoding of "City, ST" inputs using the GeoNames-derived index.

The common case - a US city and state as the start or finish - resolves with
zero external calls, so the request makes only the single OSRM routing call.
Anything this can't resolve (full street addresses, ZIP codes, full state
names) falls back to Nominatim in external.geocode().

The index (~178k US places, the same data/us_cities.csv used to geocode fuel
stations) is loaded once on first use and held in memory.
"""

import csv
import re
import threading
from pathlib import Path

from django.conf import settings

# Matches "<place>, <2-letter state>" e.g. "Denver, CO". Only inputs in this
# shape are looked up locally; everything else defers to Nominatim.
_CITY_STATE_RE = re.compile(r'^\s*(.+?)\s*,\s*([A-Za-z]{2})\s*$')

# Common differences between how people type a city and how GeoNames spells it.
_ABBREVIATIONS = [
    (re.compile(r'^ST\.? '), 'SAINT '),
    (re.compile(r'^MT\.? '), 'MOUNT '),
    (re.compile(r'^FT\.? '), 'FORT '),
]

_INDEX: dict[tuple[str, str], tuple[float, float]] | None = None
_INDEX_LOCK = threading.Lock()


def _candidates(city: str):
    """Spelling variants of an upper-cased city name, tried in order."""
    yield city
    yield f'{city} CITY'  # e.g. "New York" -> GeoNames "New York City"
    for pattern, replacement in _ABBREVIATIONS:
        expanded = pattern.sub(replacement, city)
        if expanded != city:
            yield expanded


def _load_index() -> dict[tuple[str, str], tuple[float, float]]:
    # Double-checked locking: the parallel start/finish geocodes can both hit
    # this on the very first request, and we want to build the index only once.
    global _INDEX
    if _INDEX is None:
        with _INDEX_LOCK:
            if _INDEX is None:
                path = Path(settings.BASE_DIR) / 'data' / 'us_cities.csv'
                index: dict[tuple[str, str], tuple[float, float]] = {}
                with path.open(encoding='utf-8') as fh:
                    reader = csv.reader(fh)
                    next(reader, None)  # header: city,state,lat,lon
                    for row in reader:
                        index[(row[0], row[1])] = (float(row[2]), float(row[3]))
                _INDEX = index
    return _INDEX


def lookup(query: str) -> dict | None:
    """Resolve "City, ST" to coordinates offline, or None if not found here."""
    match = _CITY_STATE_RE.match(query)
    if not match:
        return None
    city = re.sub(r'\s+', ' ', match.group(1).strip()).upper()
    state = match.group(2).upper()
    index = _load_index()
    coords = next((index[(name, state)] for name in _candidates(city)
                   if (name, state) in index), None)
    if coords is None:
        return None
    return {
        'query': query,
        'name': f'{match.group(1).strip().title()}, {state}',
        'lat': coords[0],
        'lon': coords[1],
    }
