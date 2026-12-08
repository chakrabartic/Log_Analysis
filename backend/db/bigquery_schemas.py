"""Centralized BigQuery table schemas, and the source of truth for provisioning.

``deploy.sh`` previously only echoed "Creating table ..." without creating
anything. It now calls this module to emit the schema JSON and passes it to
``bq mk --table``, so the deployed tables can't drift from the code.

Usage:
    python -m backend.db.bigquery_schemas telemetry_spans > schema.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Final

SchemaField = dict[str, str]

TELEMETRY_SPAN_SCHEMA: Final[tuple[SchemaField, ...]] = (
    {"name": "session_id", "type": "STRING", "mode": "REQUIRED",
     "description": "Unique evaluation session trace ID."},
    {"name": "agent_name", "type": "STRING", "mode": "REQUIRED",
     "description": "The executing agent node (e.g., Log_Ingestion_Agent)."},
    {"name": "span_id", "type": "STRING", "mode": "REQUIRED",
     "description": "Content-addressed span ID; encodes the source log entry (or line) index."},
    {"name": "raw_context", "type": "STRING", "mode": "NULLABLE",
     "description": "Raw unstructured text of the log entry."},
    {"name": "normalized_json", "type": "JSON", "mode": "NULLABLE",
     "description": "Canonical JSON of the full log entry for exact matching."},
    {"name": "timestamp", "type": "TIMESTAMP", "mode": "REQUIRED",
     "description": "Ingestion time (UTC)."},
)

EVALUATION_RESULTS_SCHEMA: Final[tuple[SchemaField, ...]] = (
    {"name": "session_id", "type": "STRING", "mode": "REQUIRED"},
    {"name": "model_name", "type": "STRING", "mode": "REQUIRED"},
    {"name": "passed", "type": "BOOLEAN", "mode": "REQUIRED"},
    {"name": "confidence_score", "type": "FLOAT", "mode": "REQUIRED"},
    {"name": "is_hitl_required", "type": "BOOLEAN", "mode": "REQUIRED"},
    {"name": "failure_reasons", "type": "STRING", "mode": "REPEATED"},
    {"name": "rubric_version", "type": "STRING", "mode": "NULLABLE",
     "description": "Version of the deterministic rubric that produced this verdict."},
)

SCHEMAS_BY_TABLE: Final = {
    "telemetry_spans": TELEMETRY_SPAN_SCHEMA,
    "evaluation_results": EVALUATION_RESULTS_SCHEMA,
}


class BigQuerySchemaRegistry:
    """Backwards-compatible accessor API over the schema constants."""

    @staticmethod
    def get_telemetry_span_schema() -> list[SchemaField]:
        """Returns a fresh copy of the telemetry span schema."""
        return [dict(field) for field in TELEMETRY_SPAN_SCHEMA]

    @staticmethod
    def get_evaluation_results_schema() -> list[SchemaField]:
        """Returns a fresh copy of the evaluation results schema."""
        return [dict(field) for field in EVALUATION_RESULTS_SCHEMA]


def main(argv: Sequence[str] | None = None) -> int:
    """Prints the named table's schema as ``bq``-compatible JSON."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("table", choices=sorted(SCHEMAS_BY_TABLE))
    args = parser.parse_args(argv)
    json.dump(list(SCHEMAS_BY_TABLE[args.table]), sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
