from django.conf import settings
from rest_framework import serializers

_cfg = settings.FUEL_ROUTE


class TripQuerySerializer(serializers.Serializer):
    start = serializers.CharField(max_length=120, help_text="'City, ST' or 'lat,lon', inside the USA")
    finish = serializers.CharField(max_length=120, help_text="'City, ST' or 'lat,lon', inside the USA")
    corridor_miles = serializers.FloatField(
        required=False, default=_cfg["DEFAULT_CORRIDOR_MILES"], min_value=1, max_value=50,
        help_text="How far from the route a station may be",
    )
    range_miles = serializers.FloatField(
        required=False, default=_cfg["DEFAULT_RANGE_MILES"], min_value=50, max_value=2000,
        help_text="Distance on a full tank",
    )
    mpg = serializers.FloatField(required=False, default=_cfg["DEFAULT_MPG"], min_value=1, max_value=100)
    start_fuel_gallons = serializers.FloatField(
        required=False, default=_cfg["DEFAULT_START_FUEL_GALLONS"], min_value=0,
        help_text="Fuel already in the tank at the start (default: empty)",
    )

    stop_penalty = serializers.FloatField(
        required=False, default=_cfg["DEFAULT_STOP_PENALTY"], min_value=0, max_value=500,
        help_text="Dollars per stop used to avoid tiny top-ups (0 = cheapest possible)",
    )

    def validate(self, attrs):
        tank = attrs["range_miles"] / attrs["mpg"]
        if attrs["start_fuel_gallons"] > tank + 1e-9:
            raise serializers.ValidationError(
                {"start_fuel_gallons": f"Can't be more than a full tank ({tank:g} gallons)."}
            )
        return attrs
