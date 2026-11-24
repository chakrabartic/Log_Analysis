"""WSGI entry point for production servers (gunicorn ``backend.wsgi:app``).

Keeping this separate from ``backend/app.py`` means importing the
application module never configures logging or builds an app as a side effect.
"""

from backend.app import create_app
from backend.logging_config import configure_logging

configure_logging()
app = create_app()
