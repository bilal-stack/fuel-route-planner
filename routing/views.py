from django.shortcuts import render
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import TripRequestSerializer
from .services import trip
from .services.external import ExternalServiceError, LocationNotFoundError
from .services.planner import NoFeasiblePlanError


class RoutePlanView(APIView):
    """Plan a route between two US locations with cost-optimal fuel stops.

    GET  /api/route/?start=...&finish=...
    POST /api/route/  {"start": "...", "finish": "..."}
    """

    def get(self, request):
        return self._plan(request.query_params)

    def post(self, request):
        return self._plan(request.data)

    def _plan(self, data):
        serializer = TripRequestSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        params = serializer.validated_data
        try:
            result = trip.plan_trip(params['start'], params['finish'])
        except LocationNotFoundError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except NoFeasiblePlanError as exc:
            return Response({'error': str(exc)},
                            status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        except ExternalServiceError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(result)


def map_view(request):
    """Interactive Leaflet map that renders the planned route and stops."""
    return render(request, 'routing/map.html', {
        'start': request.GET.get('start', ''),
        'finish': request.GET.get('finish', ''),
    })
