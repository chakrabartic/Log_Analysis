"""Telemetry span: the unit of evidence every downstream claim must cite.

A span is one normalized entry from a source log (JSON array element, JSON
Lines record or plain-text line). Its ``span_id`` is *content-addressed*:
derived from the session, the entry's position and its canonical JSON. That
way re-ingesting the same log reproduces the same IDs, and a diagnosis or
report citation resolves to the same evidence on every rerun.
"""

from __future__ import annotations

import dataclasses
import datetime
import hashlib
import json
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

_SPAN_DIGEST_CHARS = 12


def canonical_json(value: Any) -> str:
    """Serializes ``value`` deterministically (sorted keys, no whitespace drift)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def make_span_id(session_id: str, source_index: int, entry: Mapping[str, Any]) -> str:
    """Returns a stable, human-scannable span ID, e.g. ``span-00003-1f2e3d4c5b6a``.

    The zero-padded index points at the source entry at a glance; the digest
    makes the ID unique across sessions and detects content edits.
    """
    material = f"{session_id}\x1f{source_index}\x1f{canonical_json(entry)}".encode()
    digest = hashlib.sha256(material).hexdigest()[:_SPAN_DIGEST_CHARS]
    return f"span-{source_index:05d}-{digest}"


@dataclasses.dataclass(frozen=True)
class TelemetrySpan:  # pylint: disable=too-many-instance-attributes  # flat value object
    """One immutable, citable telemetry record.

    ``level`` and ``user_visible_text`` are extracted at ingestion time using
    the active profile's field mapping, so consumers never need to know the
    source log's field names.
    """

    session_id: str
    agent_name: str
    span_id: str
    source_index: int
    raw_context: str
    payload: Mapping[str, Any]
    ingested_at: datetime.datetime
    level: str | None = None
    user_visible_text: str | None = None

    def __post_init__(self) -> None:
        # Freeze the payload so a consumer can't mutate evidence another relies on.
        object.__setattr__(self, "payload", MappingProxyType(dict(self.payload)))

    def to_bigquery_row(self) -> dict[str, str]:
        """Projects the span onto the ``telemetry_spans`` table schema."""
        return {
            "session_id": self.session_id,
            "agent_name": self.agent_name,
            "span_id": self.span_id,
            "raw_context": self.raw_context,
            "normalized_json": canonical_json(dict(self.payload)),
            "timestamp": self.ingested_at.isoformat(),
        }
