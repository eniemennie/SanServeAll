import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa

# Same reasoning as production.py's SECRET_KEY check: fail loudly at
# startup rather than silently serving real traffic with the known
# placeholder key from base.py.
if SECRET_KEY == "dev-insecure-placeholder-key":  # noqa: F405
    raise ImproperlyConfigured(
        "SECRET_KEY environment variable is not set. Refusing to start "
        "staging with the insecure development placeholder key."
    )

DEBUG = False
ALLOWED_HOSTS = os.environ.get("STAGING_ALLOWED_HOSTS", "").split(",")

# SQLite, not MySQL -- same deployment-driven reasoning as production.py
# (see that file's module-level comment for the full explanation). A
# separate file from production's so staging and production never
# accidentally share one database file if they're ever run on the same
# machine.
_default_sqlite_path = Path.home() / "data" / "sanserveall_staging.sqlite3"
_sqlite_path = Path(os.environ.get("SQLITE_DB_PATH", str(_default_sqlite_path)))
_sqlite_path.parent.mkdir(parents=True, exist_ok=True)

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": str(_sqlite_path),
        "OPTIONS": {
            # journal_mode=WAL: see the comment above. cache_size: Dashboard
            # Home stress-test benchmark follow-up (2026-11-29) -- SQLite's
            # bare default cache_size (-2000, ~2MB) forced near-constant
            # disk re-reads against a 78MB+ stress-test database, confirmed
            # live on a real machine to be the actual remaining bottleneck
            # (not application code): raising this to ~195MB cut Dashboard
            # Home's stress-test wall-clock time from 23,912.1ms to
            # 712.8ms (a ~33x improvement) with no change to any query or
            # result.
            "init_command": "PRAGMA journal_mode=WAL; PRAGMA cache_size=-200000;",
            "timeout": 20,
        },
    }
}

MIDDLEWARE.insert(1, "whitenoise.middleware.WhiteNoiseMiddleware")  # noqa: F405

# Same HTTPS hardening as production.py (see that file's module-level
# comment for the full explanation of each). Staging is reached over a
# real public hostname just like production, so it deserves the same
# protection -- without this, PythonAnywhere's "Force HTTPS" toggle only
# redirects at the edge while session/CSRF cookies still travel without
# the Secure flag, and a proxy-terminated HTTPS request would otherwise
# loop forever trying to redirect itself.
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = 31536000
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Same reasoning as production.py's CSRF_TRUSTED_ORIGINS -- without this,
# every POST form submission gets a CSRF 403 once DEBUG=False and the
# site is reached over HTTPS, which it will be on any real host.
CSRF_TRUSTED_ORIGINS = [f"https://{host}" for host in ALLOWED_HOSTS if host]

# Same reasoning as production.py's APSCHEDULER_AUTOSTART override --
# see that file's comment for the full explanation.
APSCHEDULER_AUTOSTART = os.environ.get("APSCHEDULER_AUTOSTART", "true").lower() == "true"
