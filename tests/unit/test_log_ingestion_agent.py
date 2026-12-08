"""Unit tests for log ingestion: formats, field mapping, validation, determinism, sinks."""

from __future__ import annotations

import datetime
import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pytest

from backend.agents.log_ingestion_agent import (
    AGENT_NAME,
    LogFormat,
    LogFormatSpec,
    LogIngestionAgent,
    LogValidationError,
)
from backend.db.telemetry_sink import InMemoryTelemetrySink, TelemetryWriteError
from tests.conftest import FIXED_NOW

Clock = Callable[[], datetime.datetime]

ENTRIES = [
    {"message": "Router IllegalStateException detected", "level": "error",
     "answer": "Something went wrong"},
    {"message": "Retrying execution", "level": "INFO"},
]
JSON_ARRAY = json.dumps(ENTRIES)
JSON_LINES = "\n".join(json.dumps(e) for e in ENTRIES) + "\n"
TEXT_LOG = (
    "2026-12-01T10:00:03Z ERROR java.lang.IllegalStateException: lock held\n"
    "\n"
    "[WARN] Recovered from TimeoutException after retry\n"
    "a line with no timestamp or level\n"
)


class FailingSink:
    """A sink whose backend is down."""

    def write(self, rows: Sequence[Mapping[str, Any]]) -> None:
        raise TelemetryWriteError("backend unavailable")


def _agent(sink: Any = None, clock: Clock = lambda: FIXED_NOW, **kwargs: Any) -> LogIngestionAgent:
    return LogIngestionAgent("test-session-456", sink or InMemoryTelemetrySink(), clock=clock,
                             **kwargs)


def _spec(log_format: LogFormat, **kwargs: Any) -> LogFormatSpec:
    return LogFormatSpec(format=log_format, **kwargs)


class TestFormats:
    """JSON array, JSON Lines and plain text, explicit or auto-detected."""

    @pytest.mark.parametrize("log_format", [LogFormat.JSON_ARRAY, LogFormat.AUTO])
    def test_json_array(self, log_format: LogFormat) -> None:
        spans = _agent(log_format=_spec(log_format)).parse(JSON_ARRAY)

        assert [s.raw_context for s in spans] == [e["message"] for e in ENTRIES]
        assert [s.source_index for s in spans] == [0, 1]

    @pytest.mark.parametrize("log_format", [LogFormat.JSON_LINES, LogFormat.AUTO])
    def test_json_lines(self, log_format: LogFormat) -> None:
        spans = _agent(log_format=_spec(log_format)).parse(JSON_LINES)

        assert [s.raw_context for s in spans] == [e["message"] for e in ENTRIES]

    @pytest.mark.parametrize("log_format", [LogFormat.TEXT, LogFormat.AUTO])
    def test_plain_text_uses_physical_line_numbers(self, log_format: LogFormat) -> None:
        spans = _agent(log_format=_spec(log_format)).parse(TEXT_LOG)

        assert [s.source_index for s in spans] == [0, 2, 3]  # the blank line is skipped
        first, second, third = spans
        assert first.level == "ERROR"
        assert first.raw_context == "java.lang.IllegalStateException: lock held"
        assert first.payload["timestamp"] == "2026-12-01T10:00:03Z"
        assert second.level == "WARN"
        assert third.level is None
        assert third.raw_context == "a line with no timestamp or level"

    def test_custom_text_pattern(self) -> None:
        spec = _spec(LogFormat.TEXT, text_pattern=re.compile(r"^(?P<level>\w+)\|(?P<message>.*)$"))

        span = _agent(log_format=spec).parse("FATAL|disk full\n")[0]

        assert (span.level, span.raw_context) == ("FATAL", "disk full")

    def test_unmatched_text_line_keeps_whole_line(self) -> None:
        spec = _spec(LogFormat.TEXT, text_pattern=re.compile(r"^NEVER (?P<message>.*)$"))

        assert _agent(log_format=spec).parse("free text\n")[0].raw_context == "free text"

    @pytest.mark.parametrize("raw", ["", "   \n\n"])
    def test_empty_line_based_log_has_no_entries(self, raw: str) -> None:
        assert not _agent().parse(raw)

    def test_only_newline_separates_records(self) -> None:
        # U+2028 is legal inside a JSON string; it must not split the record.
        raw = '{"message": "before\u2028after"}\r\n{"message": "next"}\n'

        spans = _agent(log_format=_spec(LogFormat.JSON_LINES)).parse(raw)

        assert [s.raw_context for s in spans] == ["before\u2028after", "next"]
        assert [s.source_index for s in spans] == [0, 1]

    def test_bom_is_ignored(self) -> None:
        assert len(_agent().parse(("\ufeff" + JSON_LINES).encode("utf-8"))) == 2


class TestFieldMapping:
    """Field names are configurable, so any application's logs work."""

    def test_default_mapping(self) -> None:
        span = _agent().parse(JSON_ARRAY)[0]

        assert span.level == "ERROR"  # normalized to upper case
        assert span.user_visible_text is None  # no user-visible field mapped by default

    def test_custom_mapping(self) -> None:
        raw = json.dumps([{"msg": "boom", "severity": "fatal", "shown": "Oops, try again"}])
        spec = LogFormatSpec(message_field="msg", level_field="severity",
                             user_visible_field="shown")

        span = _agent(log_format=spec).parse(raw)[0]

        assert (span.raw_context, span.level, span.user_visible_text) == (
            "boom", "FATAL", "Oops, try again")

    def test_blank_user_visible_text_is_treated_as_absent(self) -> None:
        raw = json.dumps([{"message": "x", "answer": "   "}])

        span = _agent(log_format=LogFormatSpec(user_visible_field="answer")).parse(raw)[0]

        assert span.user_visible_text is None

    def test_missing_message_field_is_logged(self, caplog: pytest.LogCaptureFixture) -> None:
        _agent().parse(json.dumps([{"msg": "x"}]))

        assert "1 of 1 entries lack the 'message' field" in caplog.text

    def test_non_string_message_is_serialized(self) -> None:
        span = _agent().parse(json.dumps([{"message": {"code": 7}}]))[0]

        assert span.raw_context == '{"code": 7}'

    @pytest.mark.parametrize(
        "kwargs", [{"message_field": ""}, {"level_field": " "}, {"user_visible_field": ""}]
    )
    def test_rejects_blank_field_names(self, kwargs: dict[str, str]) -> None:
        with pytest.raises(ValueError, match="field name"):
            LogFormatSpec(**kwargs)  # type: ignore[arg-type]


class TestPersistence:
    """Spans are written to the sink in the telemetry schema."""

    def test_persists_rows_matching_bigquery_schema(
        self, memory_sink: InMemoryTelemetrySink
    ) -> None:
        spans = _agent(memory_sink).process_test_log(JSON_ARRAY)

        assert len(memory_sink.rows) == len(spans) == 2
        row = memory_sink.rows[0]
        assert set(row) == {
            "session_id", "agent_name", "span_id", "raw_context", "normalized_json", "timestamp"
        }
        assert row["agent_name"] == AGENT_NAME
        assert json.loads(row["normalized_json"])["level"] == "error"  # evidence kept verbatim
        assert row["timestamp"] == FIXED_NOW.isoformat()

    def test_sink_error_propagates(self) -> None:
        with pytest.raises(TelemetryWriteError, match="backend unavailable"):
            _agent(FailingSink()).process_test_log(JSON_ARRAY)


class TestDeterminism:
    """Span IDs are content-addressed, so reruns reproduce citations."""

    @pytest.mark.parametrize("raw", [JSON_ARRAY, JSON_LINES, TEXT_LOG])
    def test_reingesting_same_log_reproduces_span_ids(self, raw: str) -> None:
        agent = _agent()

        assert agent.parse(raw) == agent.parse(raw)

    def test_span_ids_differ_across_sessions(self) -> None:
        a = LogIngestionAgent("session-a", InMemoryTelemetrySink(), clock=lambda: FIXED_NOW)
        b = LogIngestionAgent("session-b", InMemoryTelemetrySink(), clock=lambda: FIXED_NOW)

        assert a.parse(JSON_ARRAY)[0].span_id != b.parse(JSON_ARRAY)[0].span_id

    def test_span_payload_is_read_only(self) -> None:
        span = _agent().parse(JSON_ARRAY)[0]

        with pytest.raises(TypeError):
            span.payload["level"] = "INFO"  # type: ignore[index]


class TestValidation:
    """Malformed input fails fast with a typed, user-safe error and writes nothing."""

    @pytest.mark.parametrize(
        ("raw", "log_format", "message"),
        [
            ("{ invalid_json: true", LogFormat.JSON_ARRAY, "Invalid JSON payload provided"),
            ('{"message": "hello"}', LogFormat.JSON_ARRAY, "Expected a JSON array"),
            ('[{"message": "ok"}, 42]', LogFormat.JSON_ARRAY, "entry 1 must be a JSON object"),
            ('[{"message": "truncated"', LogFormat.AUTO, "Invalid JSON payload provided"),
            ('{"ok": 1}\n{"broken": \n', LogFormat.AUTO, r"Line 2: invalid JSON"),
            ('{"ok": 1}\n[1, 2]\n', LogFormat.JSON_LINES, "Line 2 must be a JSON object"),
            (b"\xff\xfe\x00", LogFormat.AUTO, "not valid UTF-8"),
        ],
    )
    def test_rejects_malformed_payloads(
        self,
        raw: str | bytes,
        log_format: LogFormat,
        message: str,
        memory_sink: InMemoryTelemetrySink,
    ) -> None:
        agent = _agent(memory_sink, log_format=_spec(log_format))

        with pytest.raises(LogValidationError, match=message):
            agent.process_test_log(raw)
        assert not memory_sink.rows

    def test_validation_error_is_a_value_error(self) -> None:
        assert issubclass(LogValidationError, ValueError)

    @pytest.mark.parametrize("raw", [JSON_ARRAY, JSON_LINES, TEXT_LOG])
    def test_enforces_entry_limit_for_every_format(self, raw: str) -> None:
        with pytest.raises(LogValidationError, match="limit is 1"):
            _agent(max_entries=1).parse(raw)
