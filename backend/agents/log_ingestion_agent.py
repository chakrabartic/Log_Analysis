"""Ingestion: parses a raw log payload into citable telemetry spans.

Supported formats (see :class:`LogFormat`):
  * ``json_array``: a JSON array of objects (one object per entry).
  * ``json_lines``: one JSON object per line (NDJSON). Blank lines are skipped.
  * ``text``: one entry per line, split into fields by a regex with named
    groups (by default an optional ISO timestamp, an optional level, and the
    message).
  * ``auto``: detects the format. Content that *looks* like JSON must parse as
    JSON. A truncated JSON file is rejected rather than silently read as text.

Field names are configurable (:class:`LogFormatSpec`), so the same agent
handles any application's logs. For line-based formats the span index is the
0-based physical line number, so citations point at the exact line.

Responsibilities are split cleanly: parsing and normalization are pure and
deterministic, persistence goes through an injected :class:`TelemetrySink`,
and the clock is injected so tests can pin ``ingested_at``.
"""

from __future__ import annotations

import dataclasses
import datetime
import enum
import json
import logging
import re
from collections.abc import Callable, Mapping
from typing import Any, Final

from backend.db.telemetry_sink import TelemetrySink
from backend.telemetry import TelemetrySpan, make_span_id

logger = logging.getLogger(__name__)

AGENT_NAME: Final = "Log_Ingestion_Agent"
# Guardrail against memory exhaustion from a single oversized upload.
DEFAULT_MAX_ENTRIES: Final = 100_000
# Optional ISO-8601 timestamp, optional (bracketed) level, then the message.
DEFAULT_TEXT_PATTERN: Final = re.compile(
    r"^(?:(?P<timestamp>\d{4}-\d{2}-\d{2}[T ][0-9:.,]+(?:Z|[+-]\d{2}:?\d{2})?)\s+)?"
    r"(?:\[?(?P<level>TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|SEVERE|FATAL|CRITICAL)\]?\s+)?"
    r"(?P<message>.*)$"
)

Clock = Callable[[], datetime.datetime]


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


class LogFormat(enum.Enum):
    """How a raw payload is split into entries."""

    AUTO = "auto"
    JSON_ARRAY = "json_array"
    JSON_LINES = "json_lines"
    TEXT = "text"


@dataclasses.dataclass(frozen=True)
class LogFormatSpec:
    """Format and field mapping for one kind of log.

    Attributes:
        format: Entry framing; ``AUTO`` detects it from the content.
        message_field: Field holding the human-readable log text.
        level_field: Field holding the severity (case-insensitive).
        user_visible_field: Optional field holding what the end user was shown.
        text_pattern: For ``text`` logs, a regex whose named groups become
            fields; the field mapping above then applies to them.
    """

    format: LogFormat = LogFormat.AUTO
    message_field: str = "message"
    level_field: str = "level"
    user_visible_field: str | None = None
    text_pattern: re.Pattern[str] = DEFAULT_TEXT_PATTERN

    def __post_init__(self) -> None:
        for name in ("message_field", "level_field"):
            if not getattr(self, name).strip():
                raise ValueError(f"{name} must be a non-empty field name.")
        if self.user_visible_field is not None and not self.user_visible_field.strip():
            raise ValueError("user_visible_field must be a non-empty field name or None.")


class LogValidationError(ValueError):
    """Raised when a raw log payload is malformed. Message is safe to show users."""


# (source index, normalized entry) pairs.
_Entries = list[tuple[int, dict[str, Any]]]


class LogIngestionAgent:
    """Normalizes logs into :class:`TelemetrySpan` records."""

    def __init__(
        self,
        session_id: str,
        sink: TelemetrySink,
        *,
        log_format: LogFormatSpec | None = None,
        clock: Clock = _utc_now,
        max_entries: int = DEFAULT_MAX_ENTRIES,
    ) -> None:
        self.session_id = session_id
        self._sink = sink
        self._spec = log_format or LogFormatSpec()
        self._clock = clock
        self._max_entries = max_entries

    def parse(self, raw_log_data: str | bytes) -> list[TelemetrySpan]:
        """Validates and normalizes a raw payload without any side effects.

        Raises:
            LogValidationError: If the payload doesn't match the configured (or
                detected) format, or exceeds the entry limit.
        """
        entries = self._split_entries(_decode(raw_log_data))
        if len(entries) > self._max_entries:
            raise LogValidationError(
                f"Log has {len(entries)} entries; the limit is {self._max_entries}."
            )
        missing_message = sum(self._spec.message_field not in e for _, e in entries)
        if missing_message:
            logger.warning(
                "%d of %d entries lack the %r field; check the profile's log_format",
                missing_message, len(entries), self._spec.message_field,
                extra={"session_id": self.session_id},
            )
        ingested_at = self._clock()
        return [self._to_span(index, entry, ingested_at) for index, entry in entries]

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

    def _split_entries(self, text: str) -> _Entries:
        log_format = self._spec.format
        if log_format is LogFormat.AUTO:
            log_format = _detect_format(text)
        if log_format is LogFormat.JSON_ARRAY:
            return _parse_json_array(text)
        if log_format is LogFormat.JSON_LINES:
            return _parse_json_lines(text)
        return self._parse_text(text)

    def _parse_text(self, text: str) -> _Entries:
        entries: _Entries = []
        for index, line in enumerate(_physical_lines(text)):
            if not line.strip():
                continue
            match = self._spec.text_pattern.match(line)
            fields = {k: v for k, v in match.groupdict().items() if v is not None} if match else {}
            fields.setdefault(self._spec.message_field, line)
            entries.append((index, fields))
        return entries

    def _to_span(
        self, index: int, entry: dict[str, Any], ingested_at: datetime.datetime
    ) -> TelemetrySpan:
        message = entry.get(self._spec.message_field, "")
        level = entry.get(self._spec.level_field)
        user_visible = (
            entry.get(self._spec.user_visible_field) if self._spec.user_visible_field else None
        )
        return TelemetrySpan(
            session_id=self.session_id,
            agent_name=AGENT_NAME,
            span_id=make_span_id(self.session_id, index, entry),
            source_index=index,
            raw_context=message if isinstance(message, str) else json.dumps(message),
            payload=entry,
            ingested_at=ingested_at,
            level=level.strip().upper() if isinstance(level, str) and level.strip() else None,
            user_visible_text=(
                user_visible if isinstance(user_visible, str) and user_visible.strip() else None
            ),
        )


def _decode(raw: str | bytes) -> str:
    if isinstance(raw, bytes):
        try:
            return raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise LogValidationError("Log is not valid UTF-8 text.") from exc
    return raw.removeprefix("\ufeff")


def _physical_lines(text: str) -> list[str]:
    """Splits on ``\n`` only (tolerating ``\r\n``), so line numbers match what editors show.

    ``str.splitlines`` would also split on U+2028, ``\x0b`` and similar
    characters. Those may legally appear inside a JSON string, so splitting on
    them would tear a valid JSON Lines record apart.
    """
    return [line.removesuffix("\r") for line in text.split("\n")]


def _detect_format(text: str) -> LogFormat:
    stripped = text.lstrip()
    if stripped.startswith("["):
        return LogFormat.JSON_ARRAY
    lines = [line for line in _physical_lines(text) if line.strip()]
    if lines and all(line.lstrip().startswith("{") for line in lines):
        return LogFormat.JSON_LINES
    return LogFormat.TEXT


def _require_object(entry: object, where: str) -> dict[str, Any]:
    if not isinstance(entry, Mapping):
        raise LogValidationError(f"{where} must be a JSON object, got {type(entry).__name__}.")
    return dict(entry)


def _parse_json_array(text: str) -> _Entries:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LogValidationError("Invalid JSON payload provided to LogIngestionAgent.") from exc
    if not isinstance(parsed, list):
        raise LogValidationError(
            f"Expected a JSON array of log entries, got {type(parsed).__name__}."
        )
    return [(i, _require_object(e, f"Log entry {i}")) for i, e in enumerate(parsed)]


def _parse_json_lines(text: str) -> _Entries:
    entries: _Entries = []
    for index, line in enumerate(_physical_lines(text)):
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError as exc:
            raise LogValidationError(f"Line {index + 1}: invalid JSON ({exc.msg}).") from exc
        entries.append((index, _require_object(parsed, f"Line {index + 1}")))
    return entries
