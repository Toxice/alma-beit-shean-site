import os

from django.core.exceptions import ImproperlyConfigured
from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

# Checked here, not in settings.py: the airbnb-import cron service loads the same settings but has none of these.
# Without them the web service would start with dev fallbacks: no origin check, wrong CORS origin, uploads lost on deploy.
if "RAILWAY_ENVIRONMENT_NAME" in os.environ:
    missing = [name for name in ("ORIGIN_AUTH_SECRET", "SITE_ORIGIN", "MEDIA_ROOT") if not os.environ.get(name)]
    if missing:
        raise ImproperlyConfigured(f"Missing production variables: {', '.join(missing)}")

application = get_wsgi_application()
