"""Shared fixtures. Every test is hermetic: no network, no clock, no randomness."""

from __future__ import annotations

import datetime
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from backend.agents.deterministic_grader import Criterion, Rubric
from backend.db.telemetry_sink import InMemoryTelemetrySink
from backend.telemetry import TelemetrySpan, make_span_id

FIXED_NOW = datetime.datetime(2026, 11, 24, 9, 0, tzinfo=datetime.UTC)

# A small, domain-neutral rubric used by unit tests (profiles are tested separately).
TEST_CRITERIA = ("relevance", "grounding", "accuracy", "completeness", "uncertainty")
TEST_RUBRIC = Rubric(version="test-1.0", criteria=tuple(Criterion(c) for c in TEST_CRITERIA))

SpanFactory = Callable[..., TelemetrySpan]


@pytest.fixture
def fixed_clock() -> Callable[[], datetime.datetime]:
    """A clock that always returns the same instant."""
    return lambda: FIXED_NOW


@pytest.fixture
def memory_sink() -> InMemoryTelemetrySink:
    """A fresh in-memory telemetry sink."""
    return InMemoryTelemetrySink()


@pytest.fixture
def rubric() -> Rubric:
    """The shared five-criterion test rubric."""
    return TEST_RUBRIC


@pytest.fixture
def make_span() -> SpanFactory:
    """Builds TelemetrySpan objects with sensible defaults for diagnostics tests."""

    def factory(
        raw_context: str,
        *,
        index: int = 0,
        session_id: str = "test-session",
        level: str | None = None,
        user_saw: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> TelemetrySpan:
        payload: dict[str, Any] = {"message": raw_context, **(extra or {})}
        return TelemetrySpan(
            session_id=session_id,
            agent_name="Log_Ingestion_Agent",
            span_id=make_span_id(session_id, index, payload),
            source_index=index,
            raw_context=raw_context,
            payload=payload,
            ingested_at=FIXED_NOW,
            level=level,
            user_visible_text=user_saw,
        )

    return factory
