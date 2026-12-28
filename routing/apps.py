import os
import sys
import threading

from django.apps import AppConfig


class RoutingConfig(AppConfig):
    name = "routing"
    verbose_name = "Fuel route planner"

    def ready(self):
        from django.conf import settings

        if settings.FUEL_ROUTE.get("PREFER_IPV4"):
            import socket

            import urllib3.util.connection

            urllib3.util.connection.allowed_gai_family = lambda: socket.AF_INET
        # Load the station and place files in the background when serving, so the
        # first request doesn't pay for it. Skipped for tests and other commands.
        serving = "runserver" in sys.argv or "gunicorn" in os.path.basename(sys.argv[0])
        if serving and os.environ.get("WARM_DATA", "1") == "1":
            threading.Thread(target=_warm, daemon=True).start()


def _warm():
    from .gazetteer import place_index
    from .locations import _place_arrays
    from .outline import us_outline
    from .stations import station_index

    station_index()
    place_index()
    _place_arrays()
    us_outline()
