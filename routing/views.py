from urllib.parse import urlencode

from django.shortcuts import render
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from . import osrm
from .optimizer import InfeasibleRoute
from .serializers import TripQuerySerializer
from .services import LocationNotFound, TripRequest, plan_trip
from .stations import station_index

MAP_PARAMS = ("start", "finish", "corridor_miles", "range_miles", "mpg", "start_fuel_gallons", "stop_penalty")


def _error(code: str, message: str, http_status: int, **extra) -> Response:
    return Response({"error": {"code": code, "message": message, **extra}}, status=http_status)


def _run(data):
    """Validate input and plan the trip. Returns (plan, None) or (None, (code, message, status, extra))."""
    ser = TripQuerySerializer(data=data)
    if not ser.is_valid():
        return None, ("invalid_input", "Some parameters are missing or invalid.", 400, {"fields": ser.errors})
    try:
        return plan_trip(TripRequest(**ser.validated_data)), None
    except LocationNotFound as exc:
        return None, ("unknown_location", str(exc), 400, {"field": exc.field, "suggestions": exc.suggestions})
    except InfeasibleRoute as exc:
        return None, ("no_fuel_in_range", str(exc), 422,
                      {"from_mile": round(exc.from_mile, 1), "to_mile": round(exc.to_mile, 1)})
    except osrm.NoRouteFound as exc:
        return None, ("no_route", str(exc), 422, {})
    except osrm.RoutingError as exc:
        return None, ("routing_unavailable", str(exc), 502, {})


class RoutePlanView(APIView):
    """Plan the cheapest fuel stops for a drive between two US places.

    GET /api/route/?start=Chicago, IL&finish=Los Angeles, CA
    POST /api/route/ with {"start": "...", "finish": "..."}

    Optional: corridor_miles (10), range_miles (500), mpg (10), start_fuel_gallons (0),
    stop_penalty (5).
    """

    def get(self, request):
        return self._handle(request, request.query_params)

    def post(self, request):
        return self._handle(request, request.data)

    def _handle(self, request, data):
        plan, err = _run(data)
        if err:
            code, message, http_status, extra = err
            return _error(code, message, http_status, **extra)
        params = {k: data[k] for k in MAP_PARAMS if k in data and data[k] not in (None, "")}
        plan = {**plan, "map_url": request.build_absolute_uri("/api/route/map/") + "?" + urlencode(params)}
        # Keep the big pieces at the end so the JSON reads top-down in Postman.
        order = ["start", "finish", "route", "vehicle", "summary", "departure_fuel", "fuel_stops", "map_url", "meta", "geojson"]
        return Response({k: plan[k] for k in order}, status=status.HTTP_200_OK)


def route_map(request):
    """HTML map of the plan. Uses the cached plan, so it makes no new routing call."""
    plan, err = _run(request.GET)
    if err:
        code, message, http_status, _ = err
        return render(request, "routing/map_error.html", {"message": message, "code": code}, status=http_status)
    return render(request, "routing/map.html", {"plan": plan})


class HealthView(APIView):
    def get(self, request):
        idx = station_index()
        return Response({"status": "ok", "stations": len(idx), "data_version": idx.version,
                         "routing_api_calls_since_start": osrm.calls_made()})
