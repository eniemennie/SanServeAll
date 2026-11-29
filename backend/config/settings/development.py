from .base import *  # noqa: F403

DEBUG = True
ALLOWED_HOSTS = ["*"]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",  # noqa: F405
        "OPTIONS": {
            # Dashboard Home stress-test benchmark follow-up (2026-11-29):
            # with no OPTIONS at all, this connection ran on SQLite's bare
            # default cache_size (-2000, ~2MB) -- against a 78MB+ stress-
            # test database, that forced near-constant disk re-reads for
            # Dashboard Home's 54 queries, confirmed live on a real local
            # machine: raising this to ~195MB cut Dashboard Home's
            # stress-test wall-clock time from 23,912.1ms to 712.8ms (a
            # ~33x improvement) with no change to any query or result.
            # Harmless on a small real dev database -- just more of it
            # stays cached in memory.
            "init_command": "PRAGMA cache_size=-200000;",
        },
    }
}

INSTALLED_APPS += ["debug_toolbar"]  # noqa: F405
MIDDLEWARE += ["debug_toolbar.middleware.DebugToolbarMiddleware"]  # noqa: F405
INTERNAL_IPS = ["127.0.0.1"]
