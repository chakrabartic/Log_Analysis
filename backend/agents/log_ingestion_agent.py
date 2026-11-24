"""Ingestion: parses a raw ``Test_full_log.json`` payload into citable spans.

Responsibilities are now split cleanly:
  * parsing/validation and normalization are pure and deterministic;
  * persistence goes through an injected :class:`TelemetrySink`;
  * the clock is injected so tests can pin ``ingested_at``.
"""

from __future__ import annotations

import datetime
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any, Final

from backend.db.telemetry_sink import TelemetrySink
from backend.telemetry import TelemetrySpan, make_span_id

logger = logging.getLogger(__name__)

AGENT_NAME: Final = "Log_Ingestion_Agent"
# Guardrail against memory exhaustion from a single oversized upload.
DEFAULT_MAX_ENTRIES: Final = 100_000

Clock = Callable[[], datetime.datetime]


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


class LogValidationError(ValueError):
    """Raised when a raw log payload is malformed. Message is safe to show users."""


class LogIngestionAgent:
    """Normalizes NetSuite test logs into :class:`TelemetrySpan` records."""

    def __init__(
        self,
        session_id: str,
        sink: TelemetrySink,
        *,
        clock: Clock = _utc_now,
        max_entries: int = DEFAULT_MAX_ENTRIES,
    ) -> None:
        self.session_id = session_id
        self._sink = sink
        self._clock = clock
        self._max_entries = max_entries

    def parse(self, raw_log_data: str | bytes) -> list[TelemetrySpan]:
        """Validates and normalizes a raw payload without any side effects.

        Raises:
            LogValidationError: If the payload is not a JSON array of objects,
                or exceeds the configured entry limit.
        """
        try:
            parsed = json.loads(raw_log_data)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise LogValidationError("Invalid JSON payload provided to LogIngestionAgent.") from exc

        if not isinstance(parsed, list):
            raise LogValidationError(
                f"Expected a JSON array of log entries, got {type(parsed).__name__}."
            )
        if len(parsed) > self._max_entries:
            raise LogValidationError(
                f"Log has {len(parsed)} entries; the limit is {self._max_entries}."
            )

        ingested_at = self._clock()
        return [self._to_span(index, entry, ingested_at) for index, entry in enumerate(parsed)]

    def process_test_log(self, raw_log_data: str | bytes) -> list[TelemetrySpan]:
        """Parses the payload, persists the spans, and returns them.

        Raises:
            LogValidationError: On malformed input (nothing is written).
            TelemetryWriteError: If the sink fails to persist the spans.
        """
        spans = self.parse(raw_log_data)
        self._sink.write([span.to_bigquery_row() for span in spans])
        logger.info("Ingested %d spans", len(spans), extra={"session_id": self.session_id})
        return spans

    def _to_span(
        self, index: int, entry: object, ingested_at: datetime.datetime
    ) -> TelemetrySpan:
        if not isinstance(entry, Mapping):
            raise LogValidationError(
                f"Log entry {index} must be a JSON object, got {type(entry).__name__}."
            )
        payload: dict[str, Any] = dict(entry)
        message = payload.get("message", "")
        return TelemetrySpan(
            session_id=self.session_id,
            agent_name=AGENT_NAME,
            span_id=make_span_id(self.session_id, index, payload),
            source_index=index,
            raw_context=message if isinstance(message, str) else json.dumps(message),
            payload=payload,
            ingested_at=ingested_at,
        )
