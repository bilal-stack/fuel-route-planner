from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APITestCase

from .models import FuelStation
from .services.external import LocationNotFoundError, decode_polyline, geocode
from .services.planner import CandidateStop, NoFeasiblePlanError, plan_fuel_stops


def stop(mile: float, price: float, name: str = 'station') -> CandidateStop:
    station = FuelStation(
        opis_id=1, name=name, city='Testville', state='TX',
        retail_price=Decimal(str(price)), latitude=0.0, longitude=0.0,
    )
    return CandidateStop(station=station, mile_marker=mile, detour_miles=1.0)


class PlanFuelStopsTests(TestCase):
    """The optimiser assumes a 500-mile range and 10 mpg (settings defaults)."""

    def total_cost(self, purchases):
        return sum(p['cost'] for p in purchases)

    def test_departure_fill_covers_short_trip(self):
        # A station near the start fills the empty tank for the whole trip:
        # 400 miles -> 40 gallons at $3.00.
        purchases = plan_fuel_stops([stop(10, 3.0)], total_miles=400)
        self.assertEqual(len(purchases), 1)
        self.assertAlmostEqual(purchases[0]['gallons'], 40.0)
        self.assertAlmostEqual(purchases[0]['cost'], 120.0)

    def test_departure_fill_bridges_to_cheaper_station(self):
        # Buy just enough at the start to reach the cheaper mid-route
        # station, then buy the rest there. All 45 gallons are purchased.
        candidates = [stop(10, 3.0, 'start'), stop(300, 2.5, 'mid')]
        purchases = plan_fuel_stops(candidates, total_miles=450)
        self.assertEqual([p['stop'].station.name for p in purchases],
                         ['start', 'mid'])
        self.assertAlmostEqual(purchases[0]['gallons'], 30.0)  # reach mile 300
        self.assertAlmostEqual(purchases[1]['gallons'], 15.0)  # final 150 miles
        self.assertAlmostEqual(sum(p['gallons'] for p in purchases), 45.0)
        self.assertAlmostEqual(self.total_cost(purchases), 127.5)

    def test_station_desert_start_falls_back_to_full_tank(self):
        # Nothing within 50 miles of the start: assume a full tank, and a
        # 400-mile trip then needs no purchases.
        purchases = plan_fuel_stops([stop(100, 3.0)], total_miles=400)
        self.assertEqual(purchases, [])

    def test_single_stop_buys_exactly_what_remains(self):
        # 800-mile trip, one station at mile 400: buy fuel for the last
        # 300 miles (tank had 100 miles left on arrival).
        purchases = plan_fuel_stops([stop(400, 3.0)], total_miles=800)
        self.assertEqual(len(purchases), 1)
        self.assertAlmostEqual(purchases[0]['gallons'], 30.0)
        self.assertAlmostEqual(purchases[0]['cost'], 90.0)

    def test_prefers_cheaper_station_for_bulk_purchase(self):
        # Optimal: skip the pricey station, fill at the cheap one at 450.
        candidates = [stop(200, 4.0, 'pricey'), stop(450, 2.0, 'cheap')]
        purchases = plan_fuel_stops(candidates, total_miles=900)
        names = [p['stop'].station.name for p in purchases]
        self.assertEqual(names, ['cheap'])
        self.assertAlmostEqual(purchases[0]['gallons'], 40.0)  # 400 remaining miles
        self.assertAlmostEqual(self.total_cost(purchases), 80.0)

    def test_bridges_expensive_station_with_minimal_purchase(self):
        # Cheap station lies beyond initial range: buy the minimum at the
        # expensive one to reach it, then fill up cheap.
        candidates = [stop(480, 4.0, 'pricey'), stop(700, 2.0, 'cheap')]
        purchases = plan_fuel_stops(candidates, total_miles=1100)
        self.assertEqual([p['stop'].station.name for p in purchases],
                         ['pricey', 'cheap'])
        # At mile 480 the tank has 20 miles left; needs 220 to reach 'cheap'.
        self.assertAlmostEqual(purchases[0]['gallons'], 20.0)
        self.assertAlmostEqual(purchases[1]['gallons'], 40.0)
        self.assertAlmostEqual(self.total_cost(purchases), 160.0)

    def test_tank_capacity_is_respected(self):
        # Long trip with one cheap station early: cannot buy more than a
        # full tank, so a later purchase is forced.
        candidates = [stop(450, 2.0, 'cheap'), stop(900, 5.0, 'late')]
        purchases = plan_fuel_stops(candidates, total_miles=1400)
        self.assertEqual([p['stop'].station.name for p in purchases],
                         ['cheap', 'late'])
        self.assertAlmostEqual(purchases[0]['gallons'], 45.0)  # fill to cap

    def test_unreachable_gap_raises(self):
        candidates = [stop(100, 3.0), stop(700, 3.0)]
        with self.assertRaises(NoFeasiblePlanError):
            plan_fuel_stops(candidates, total_miles=1300)

    def test_no_stations_at_all_raises(self):
        with self.assertRaises(NoFeasiblePlanError):
            plan_fuel_stops([], total_miles=900)


class GeocodeTests(TestCase):
    def test_raw_coordinates_skip_the_network(self):
        result = geocode('39.7392, -104.9903')
        self.assertAlmostEqual(result['lat'], 39.7392)
        self.assertAlmostEqual(result['lon'], -104.9903)

    def test_coordinates_outside_usa_rejected(self):
        with self.assertRaises(LocationNotFoundError):
            geocode('48.8566, 2.3522')  # Paris

    @patch('routing.services.external._get_json')
    def test_city_state_resolves_offline_without_api_call(self, mock_get):
        # "City, ST" must resolve from the local index, never hitting the network.
        result = geocode('Denver, CO')
        mock_get.assert_not_called()
        self.assertAlmostEqual(result['lat'], 39.74, places=1)
        self.assertAlmostEqual(result['lon'], -104.98, places=1)

    @patch('routing.services.external._get_json')
    def test_bare_number_matching_a_house_is_rejected(self, mock_get):
        # Nominatim fuzzy-matches "12312" to a house number; reject it.
        mock_get.return_value = [{
            'lat': '33.68', 'lon': '-112.13',
            'addresstype': 'house', 'display_name': '12312 N 35th Ave, Phoenix',
        }]
        with self.assertRaises(LocationNotFoundError):
            geocode('12312')

    @patch('routing.services.external._get_json')
    def test_real_zip_code_is_accepted(self, mock_get):
        # A genuine ZIP comes back tagged as a postcode and is allowed.
        mock_get.return_value = [{
            'lat': '33.68', 'lon': '-112.13',
            'addresstype': 'postcode', 'display_name': '85027, Phoenix, AZ',
        }]
        result = geocode('85027')
        self.assertAlmostEqual(result['lat'], 33.68)


class DecodePolylineTests(TestCase):
    def test_google_reference_vector(self):
        points = decode_polyline('_p~iF~ps|U_ulLnnqC_mqNvxq`@')
        expected = [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)]
        self.assertEqual(len(points), 3)
        for got, want in zip(points, expected):
            self.assertAlmostEqual(got[0], want[0], places=5)
            self.assertAlmostEqual(got[1], want[1], places=5)


class RoutePlanViewTests(APITestCase):
    def test_missing_params_is_bad_request(self):
        response = self.client.get('/api/route/', {'start': 'Denver, CO'})
        self.assertEqual(response.status_code, 400)

    @patch('routing.views.trip.plan_trip', return_value={'ok': True})
    def test_get_delegates_to_planner(self, mock_plan):
        response = self.client.get(
            '/api/route/', {'start': 'Denver, CO', 'finish': 'Chicago, IL'}
        )
        self.assertEqual(response.status_code, 200)
        mock_plan.assert_called_once_with('Denver, CO', 'Chicago, IL')

    @patch('routing.views.trip.plan_trip',
           side_effect=LocationNotFoundError('Could not find "Nowhere" in the USA.'))
    def test_unknown_location_is_bad_request(self, mock_plan):
        response = self.client.post(
            '/api/route/', {'start': 'Nowhere', 'finish': 'Chicago, IL'}, format='json'
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.json())
