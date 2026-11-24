"""Unit tests for log ingestion: validation, determinism and sink semantics."""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pytest

from backend.agents.log_ingestion_agent import AGENT_NAME, LogIngestionAgent, LogValidationError
from backend.db.telemetry_sink import InMemoryTelemetrySink, TelemetryWriteError
from tests.conftest import FIXED_NOW

Clock = Callable[[], datetime.datetime]

SAMPLE_LOG = json.dumps(
    [
        {"message": "NetSuite router IllegalStateException detected", "level": "ERROR"},
        {"message": "Retrying execution", "level": "INFO"},
    ]
)


class FailingSink:
    """A sink whose backend is down."""

    def write(self, rows: Sequence[Mapping[str, Any]]) -> None:
        raise TelemetryWriteError("backend unavailable")


def _agent(sink: Any, clock: Clock, **kwargs: Any) -> LogIngestionAgent:
    return LogIngestionAgent("test-session-456", sink, clock=clock, **kwargs)


class TestHappyPath:
    """Valid logs become citable spans and are persisted."""

    def test_normalizes_entries_into_spans(
        self, memory_sink: InMemoryTelemetrySink, fixed_clock: Clock
    ) -> None:
        spans = _agent(memory_sink, fixed_clock).process_test_log(SAMPLE_LOG)

        assert len(spans) == 2
        first = spans[0]
        assert first.session_id == "test-session-456"
        assert first.agent_name == AGENT_NAME
        assert first.span_id.startswith("span-00000-")
        assert first.source_index == 0
        assert "IllegalStateException" in first.raw_context
        assert first.level == "ERROR"
        assert first.ingested_at == FIXED_NOW

    def test_persists_rows_matching_bigquery_schema(
        self, memory_sink: InMemoryTelemetrySink, fixed_clock: Clock
    ) -> None:
        _agent(memory_sink, fixed_clock).process_test_log(SAMPLE_LOG)

        assert len(memory_sink.rows) == 2
        row = memory_sink.rows[0]
        assert set(row) == {
            "session_id", "agent_name", "span_id", "raw_context", "normalized_json", "timestamp"
        }
        assert json.loads(row["normalized_json"])["level"] == "ERROR"
        assert row["timestamp"] == FIXED_NOW.isoformat()

    def test_accepts_bytes_payload(
        self, memory_sink: InMemoryTelemetrySink, fixed_clock: Clock
    ) -> None:
        assert len(_agent(memory_sink, fixed_clock).parse(SAMPLE_LOG.encode())) == 2

    def test_non_string_message_is_serialized(
        self, memory_sink: InMemoryTelemetrySink, fixed_clock: Clock
    ) -> None:
        spans = _agent(memory_sink, fixed_clock).parse(json.dumps([{"message": {"code": 7}}]))

        assert spans[0].raw_context == '{"code": 7}'

    def test_empty_array_is_valid(
        self, memory_sink: InMemoryTelemetrySink, fixed_clock: Clock
    ) -> None:
        assert not _agent(memory_sink, fixed_clock).process_test_log("[]")


class TestDeterminism:
    """Regression for D4: span IDs used to be random (uuid4) on every run."""

    def test_reingesting_same_log_reproduces_span_ids(
        self, memory_sink: InMemoryTelemetrySink, fixed_clock: Clock
    ) -> None:
        agent = _agent(memory_sink, fixed_clock)

        assert agent.parse(SAMPLE_LOG) == agent.parse(SAMPLE_LOG)

    def test_span_ids_differ_across_sessions(self, fixed_clock: Clock) -> None:
        a = LogIngestionAgent("session-a", InMemoryTelemetrySink(), clock=fixed_clock)
        b = LogIngestionAgent("session-b", InMemoryTelemetrySink(), clock=fixed_clock)

        assert a.parse(SAMPLE_LOG)[0].span_id != b.parse(SAMPLE_LOG)[0].span_id

    def test_span_payload_is_read_only(
        self, memory_sink: InMemoryTelemetrySink, fixed_clock: Clock
    ) -> None:
        span = _agent(memory_sink, fixed_clock).parse(SAMPLE_LOG)[0]

        with pytest.raises(TypeError):
            span.payload["level"] = "INFO"  # type: ignore[index]


class TestValidation:
    """Malformed input fails fast with a typed, user-safe error and writes nothing."""

    @pytest.mark.parametrize(
        ("raw", "message"),
        [
            ("{ invalid_json: true", "Invalid JSON payload provided"),
            # D3: a JSON object used to crash with AttributeError mid-loop.
            ('{"message": "hello"}', "Expected a JSON array"),
            ('"just a string"', "Expected a JSON array"),
            ('[{"message": "ok"}, 42]', "entry 1 must be a JSON object"),
            (b"\xff\xfe\x00", "Invalid JSON payload provided"),
        ],
    )
    def test_rejects_malformed_payloads(
        self,
        raw: str | bytes,
        message: str,
        memory_sink: InMemoryTelemetrySink,
        fixed_clock: Clock,
    ) -> None:
        with pytest.raises(LogValidationError, match=message):
            _agent(memory_sink, fixed_clock).process_test_log(raw)
        assert not memory_sink.rows

    def test_validation_error_is_a_value_error(self) -> None:
        # Preserves the original public contract (callers catching ValueError).
        assert issubclass(LogValidationError, ValueError)

    def test_enforces_entry_limit(
        self, memory_sink: InMemoryTelemetrySink, fixed_clock: Clock
    ) -> None:
        agent = _agent(memory_sink, fixed_clock, max_entries=1)

        with pytest.raises(LogValidationError, match="limit is 1"):
            agent.process_test_log(SAMPLE_LOG)


class TestSinkFailure:
    """Persistence failures must surface; they used to be logged and swallowed."""

    def test_sink_error_propagates(self, fixed_clock: Clock) -> None:
        with pytest.raises(TelemetryWriteError, match="backend unavailable"):
            _agent(FailingSink(), fixed_clock).process_test_log(SAMPLE_LOG)
