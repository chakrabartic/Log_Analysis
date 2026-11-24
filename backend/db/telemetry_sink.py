"""Telemetry sink port and its adapters.

The ingestion agent depends on the ``TelemetrySink`` protocol, not on
BigQuery. That gives us:
  * hermetic tests (``InMemoryTelemetrySink``) with no network and no patching;
  * a single place where BigQuery failure semantics are defined.

Failure policy change: the original code logged and *swallowed* BigQuery
insert errors, so callers were told ingestion succeeded while rows were lost.
That silently orphaned evaluation runs, which the spec explicitly forbids.
Write failures now raise ``TelemetryWriteError``, and the pipeline turns them
into a visible, structured error event.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

logger = logging.getLogger(__name__)


class TelemetryWriteError(RuntimeError):
    """Raised when telemetry rows could not be durably written."""


class TelemetrySink(Protocol):
    """Destination for normalized telemetry rows."""

    def write(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Persists all rows or raises :class:`TelemetryWriteError`."""


class InMemoryTelemetrySink:
    """Keeps rows in process memory. Used in demo mode and in tests."""

    def __init__(self) -> None:
        self.rows: list[Mapping[str, Any]] = []

    def write(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Appends rows; never fails."""
        self.rows.extend(rows)


class BigQueryTelemetrySink:
    """Streams rows into a BigQuery table via ``insert_rows_json``.

    Args:
        client: A ``google.cloud.bigquery.Client`` (or a test double exposing
            ``insert_rows_json``). Injected, so this class never builds
            credentials itself.
        table_id: Fully-qualified ``project.dataset.table``.
    """

    def __init__(self, client: Any, table_id: str) -> None:
        self._client = client
        self._table_id = table_id

    def write(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Streams rows to BigQuery; raises TelemetryWriteError on any rejection."""
        if not rows:
            return
        try:
            errors = self._client.insert_rows_json(self._table_id, list(rows))
        # Adapter boundary: translate any client/transport failure into our error type.
        except Exception as exc:  # pylint: disable=broad-exception-caught
            raise TelemetryWriteError(f"BigQuery insert into {self._table_id} failed") from exc
        if errors:
            # Per-row errors mean a partial write; surface it, never drop it.
            raise TelemetryWriteError(
                f"BigQuery rejected {len(errors)} of {len(rows)} rows for {self._table_id}: "
                f"{errors[:3]}"
            )
        logger.info("Wrote %d telemetry rows to %s", len(rows), self._table_id)


def create_bigquery_sink(project: str, table_id: str) -> BigQueryTelemetrySink:
    """Builds a BigQuery-backed sink using Application Default Credentials.

    The import is deferred so demo mode and unit tests don't require the
    BigQuery client library or credentials.
    """
    from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

    return BigQueryTelemetrySink(bigquery.Client(project=project), table_id)
