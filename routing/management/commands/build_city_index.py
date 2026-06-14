"""Build a compact US city -> lat/lon lookup from the GeoNames dump.

Input:  data/geonames/US.txt  (https://download.geonames.org/export/dump/US.zip,
        CC BY 4.0 - https://www.geonames.org/)
Output: data/us_cities.csv    (city,state,lat,lon - committed to the repo so
        reviewers never need the 300 MB GeoNames file)

When several places share a name within a state, the most populous wins:
fuel stops sit on highways near the "main" town of that name.
"""

import csv
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

GEONAMES_FILE = Path(settings.BASE_DIR) / 'data' / 'geonames' / 'US.txt'
OUTPUT_FILE = Path(settings.BASE_DIR) / 'data' / 'us_cities.csv'


class Command(BaseCommand):
    help = 'Build data/us_cities.csv (city/state -> coordinates) from the GeoNames US dump.'

    def handle(self, *args, **options):
        if not GEONAMES_FILE.exists():
            raise CommandError(
                f'{GEONAMES_FILE} not found. Download and extract '
                'https://download.geonames.org/export/dump/US.zip first.'
            )

        # (CITY, STATE) -> (population, lat, lon)
        best: dict[tuple[str, str], tuple[int, float, float]] = {}

        with GEONAMES_FILE.open(encoding='utf-8') as fh:
            for line in fh:
                cols = line.rstrip('\n').split('\t')
                if len(cols) < 15 or cols[6] != 'P':  # populated places only
                    continue
                state = cols[10].strip().upper()
                if len(state) != 2:
                    continue
                lat, lon = float(cols[4]), float(cols[5])
                population = int(cols[14] or 0)
                # Index both the official and the ASCII name.
                for name in {cols[1].strip().upper(), cols[2].strip().upper()}:
                    if not name:
                        continue
                    key = (name, state)
                    if key not in best or population > best[key][0]:
                        best[key] = (population, lat, lon)

        with OUTPUT_FILE.open('w', newline='', encoding='utf-8') as fh:
            writer = csv.writer(fh)
            writer.writerow(['city', 'state', 'lat', 'lon'])
            for (city, state), (_, lat, lon) in sorted(best.items()):
                writer.writerow([city, state, f'{lat:.5f}', f'{lon:.5f}'])

        self.stdout.write(self.style.SUCCESS(
            f'Wrote {len(best)} city entries to {OUTPUT_FILE}'
        ))
