"""Process-wide logging configuration.

Logging is configured exactly once, by an entry point (``wsgi.py``, the dev
server, or a CLI). Library modules only ever call ``logging.getLogger(__name__)``;
previously ``backend/app.py`` called ``logging.basicConfig`` at import time,
which reconfigured the root logger for every importer, including the tests.

Records are emitted as single-line JSON with a ``severity`` field, which Cloud
Run and GKE forward to Cloud Logging as structured entries (filterable by
``session_id`` and severity) instead of opaque text.
"""

from __future__ import annotations

import datetime
import json
import logging
import sys
from typing import Any, Final

# Extra attributes callers may attach via ``logger.info(..., extra={...})``.
_STRUCTURED_FIELDS: Final = ("session_id", "model", "phase", "span_id")


class JsonFormatter(logging.Formatter):
    """Formats log records as Cloud Logging-compatible JSON lines."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": datetime.datetime.fromtimestamp(record.created, datetime.UTC).isoformat(),
            "severity": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in _STRUCTURED_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                entry[field] = value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def configure_logging(level: int = logging.INFO) -> None:
    """Installs the JSON handler on the root logger. Idempotent."""
    root = logging.getLogger()
    if any(isinstance(h.formatter, JsonFormatter) for h in root.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level)
