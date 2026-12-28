"""Settings for the fuel route planner.

Everything that differs between machines comes from environment variables,
so nothing secret lives in the repo.
"""
import os
from pathlib import Path

from django.core.management.utils import get_random_secret_key

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or get_random_secret_key()
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = [h for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.staticfiles",
    "rest_framework",
    "routing",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
]

# Django's default ("same-origin") hides the referrer from other sites, and
# OpenStreetMap's tile server then answers with "403 Access blocked" tiles.
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
    }
]

WSGI_APPLICATION = "config.wsgi.application"

# No models are used; SQLite only keeps Django's test runner happy.
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}

# Routes and plans are cached on disk so a restart keeps the demo warm.
CACHES = {
    "default": {
        "BACKEND": os.environ.get("CACHE_BACKEND", "django.core.cache.backends.filebased.FileBasedCache"),
        "LOCATION": os.environ.get("CACHE_LOCATION", str(BASE_DIR / ".cache")),
        "TIMEOUT": int(os.environ.get("CACHE_TIMEOUT", 7 * 24 * 3600)),
        "OPTIONS": {"MAX_ENTRIES": 2000},
    }
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "UNAUTHENTICATED_USER": None,
    "EXCEPTION_HANDLER": "routing.errors.api_exception_handler",
}

# --- Fuel route planner -------------------------------------------------------
FUEL_ROUTE = {
    "OSRM_URL": os.environ.get("OSRM_URL", "https://router.project-osrm.org"),
    "OSRM_TIMEOUT_SECONDS": float(os.environ.get("OSRM_TIMEOUT_SECONDS", 20)),
    "USER_AGENT": "spotter-fuel-route/1.0 (Django assessment demo)",
    # Connect to outside services over IPv4. On networks with broken IPv6 routes,
    # each OSRM call otherwise waits ~4 s before falling back. Set PREFER_IPV4=0 to turn off.
    "PREFER_IPV4": os.environ.get("PREFER_IPV4", "1") == "1",
    # Nominatim is only used when a place is not in the Census gazetteer.
    "GEOCODER_FALLBACK": os.environ.get("GEOCODER_FALLBACK", "1") == "1",
    "NOMINATIM_URL": os.environ.get("NOMINATIM_URL", "https://nominatim.openstreetmap.org/search"),
    "STATIONS_FILE": DATA_DIR / "stations.json",
    "PLACES_FILE": DATA_DIR / "us_places.csv.gz",
    "OUTLINE_FILE": DATA_DIR / "us_outline.csv.gz",
    "DEFAULT_RANGE_MILES": 500.0,
    "DEFAULT_MPG": 10.0,
    "DEFAULT_CORRIDOR_MILES": 10.0,
    "DEFAULT_START_FUEL_GALLONS": 0.0,
    # Dollars charged (only inside the optimizer) for each stop, so it skips stops
    # that save pennies. 0 gives the plain cheapest plan.
    "DEFAULT_STOP_PENALTY": 5.0,
    # With an empty tank, the first stop must be within this many route miles of the start.
    # Farther than that, the plan leaves with just enough fuel to reach it ("departure_fuel").
    "MAX_FIRST_STOP_MILES": 50.0,
}
