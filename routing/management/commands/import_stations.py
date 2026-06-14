"""Load the OPIS fuel price CSV into the database, geocoded offline.

The price list has no coordinates, so each station is resolved to city-level
coordinates via data/us_cities.csv (built from GeoNames, see
build_city_index). City-level precision is adequate here: stations are
matched to a route corridor miles wide, and prices - not exact pump
positions - drive the optimisation.

Doing this once at import time keeps the request path free of any
per-station geocoding calls.
"""

import csv
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from routing.models import FuelStation

CITY_INDEX_FILE = Path(settings.BASE_DIR) / 'data' / 'us_cities.csv'
DEFAULT_PRICES_FILE = Path(settings.BASE_DIR) / 'data' / 'fuel-prices.csv'

# Common spelling differences between the OPIS list and GeoNames.
ABBREVIATIONS = [
    (re.compile(r'^ST\.? '), 'SAINT '),
    (re.compile(r'^MT\.? '), 'MOUNT '),
    (re.compile(r'^FT\.? '), 'FORT '),
    (re.compile(r'^N\.? '), 'NORTH '),
    (re.compile(r'^S\.? '), 'SOUTH '),
    (re.compile(r'^E\.? '), 'EAST '),
    (re.compile(r'^W\.? '), 'WEST '),
]


def candidate_names(city: str) -> list[str]:
    """Spelling variants to try against the city index, in order."""
    base = re.sub(r'\s+', ' ', city.strip().upper())
    variants = [base]
    for pattern, replacement in ABBREVIATIONS:
        expanded = pattern.sub(replacement, base)
        if expanded != base:
            variants.append(expanded)
    no_punct = base.replace('.', '').replace("'", '')
    if no_punct != base:
        variants.append(no_punct)
    return variants


class Command(BaseCommand):
    help = 'Import fuel stations from the OPIS price CSV with offline geocoding.'

    def add_arguments(self, parser):
        parser.add_argument('--csv', default=str(DEFAULT_PRICES_FILE),
                            help='Path to the fuel prices CSV.')

    def handle(self, *args, **options):
        prices_file = Path(options['csv'])
        if not prices_file.exists():
            raise CommandError(f'Prices CSV not found: {prices_file}')
        if not CITY_INDEX_FILE.exists():
            raise CommandError(
                f'{CITY_INDEX_FILE} not found - run "manage.py build_city_index" first.'
            )

        cities: dict[tuple[str, str], tuple[float, float]] = {}
        with CITY_INDEX_FILE.open(encoding='utf-8') as fh:
            for row in csv.DictReader(fh):
                cities[(row['city'], row['state'])] = (float(row['lat']), float(row['lon']))

        stations = []
        seen = set()
        skipped_geo, skipped_dup, skipped_bad = 0, 0, 0
        missed_cities = set()

        with prices_file.open(encoding='utf-8-sig') as fh:
            for row in csv.DictReader(fh):
                state = row['State'].strip().upper()
                city = row['City'].strip()
                try:
                    opis_id = int(row['OPIS Truckstop ID'])
                    price = Decimal(row['Retail Price'].strip())
                except (ValueError, InvalidOperation, KeyError):
                    skipped_bad += 1
                    continue

                coords = next(
                    (cities[(name, state)] for name in candidate_names(city)
                     if (name, state) in cities),
                    None,
                )
                if coords is None:
                    skipped_geo += 1
                    missed_cities.add(f'{city}, {state}')
                    continue

                key = (opis_id, row['Truckstop Name'].strip(), city.upper(), state)
                if key in seen:  # CSV contains repeated listings
                    skipped_dup += 1
                    continue
                seen.add(key)

                stations.append(FuelStation(
                    opis_id=opis_id,
                    name=row['Truckstop Name'].strip(),
                    address=row['Address'].strip(),
                    city=city,
                    state=state,
                    retail_price=price,
                    latitude=coords[0],
                    longitude=coords[1],
                ))

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations, batch_size=1000)

        self.stdout.write(self.style.SUCCESS(
            f'Imported {len(stations)} stations '
            f'(skipped: {skipped_geo} unmatched location, {skipped_dup} duplicates, '
            f'{skipped_bad} malformed rows).'
        ))
        if missed_cities:
            sample = ', '.join(sorted(missed_cities)[:10])
            self.stdout.write(f'Unmatched locations ({len(missed_cities)}), e.g.: {sample}')
