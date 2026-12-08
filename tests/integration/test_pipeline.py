"""Integration tests for pipeline phase gates and failure handling."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

import pytest

from backend.agents.deterministic_grader import DeterministicGrader
from backend.agents.diagnostic_agent import DiagnosticAgent
from backend.agents.log_ingestion_agent import LogIngestionAgent
from backend.agents.model_runner_agent import ModelRunnerAgent
from backend.agents.reporting_agent import ReportingAgent
from backend.db.telemetry_sink import InMemoryTelemetrySink, TelemetryWriteError
from backend.demo import FixtureCriterionJudge, FixtureModelsApi
from backend.pipeline import ForensicPipeline, PipelineAgents, ScenarioInput
from backend.profile import load_profile
from backend.streaming.protocol import Frame, PipelineError, RunComplete, iterate_async

pytestmark = pytest.mark.integration

PROFILE = load_profile("generic")
DEMO = PROFILE.demo
SCENARIO = DEMO.scenario
MODELS = tuple(DEMO.model_outputs)


class BrokenSink:
    def write(self, rows: Sequence[Mapping[str, Any]]) -> None:
        raise TelemetryWriteError("BigQuery quota exceeded for project internal-123")


class ExplodingGrader(DeterministicGrader):
    def __init__(self) -> None:
        super().__init__(PROFILE.rubric)

    def evaluate(self, payload: Any) -> Any:
        raise RuntimeError("secret internal detail: db password=hunter2")


def make_agents(**overrides: Any) -> PipelineAgents:
    agents = PipelineAgents(
        ingestion=LogIngestionAgent("s", InMemoryTelemetrySink(), log_format=PROFILE.log_format),
        runner=ModelRunnerAgent("s", FixtureModelsApi(DEMO.model_outputs), MODELS),
        diagnostic=DiagnosticAgent("s", PROFILE.signatures),
        grader=DeterministicGrader(PROFILE.rubric),
        judge=FixtureCriterionJudge(DEMO.criterion_scores),
        reporter=ReportingAgent("s", PROFILE.rubric.criterion_names),
    )
    return dataclasses.replace(agents, **overrides)


def run(agents: PipelineAgents, raw_log: str = SCENARIO.raw_log) -> list[Frame]:
    scenario = ScenarioInput("s", "intent", raw_log, SCENARIO.benchmark_prompt)
    return list(iterate_async(ForensicPipeline(agents).run(scenario)))


def assert_failed(frames: list[Frame], phase: str) -> PipelineError:
    assert frames[-1] == RunComplete("s", "FAILED")
    error = frames[-2]
    assert isinstance(error, PipelineError)
    assert error.phase == phase
    return error


class TestPhaseGates:
    """A failing phase stops the run with a structured, terminal error."""

    def test_invalid_log_halts_at_ingestion_with_actionable_message(self) -> None:
        frames = run(make_agents(), raw_log='[{"truncated": ')

        error = assert_failed(frames, "ingestion")
        assert "Invalid JSON payload" in error.message
        assert not any(getattr(f, "target", None) == "Model_Runner_Agent" for f in frames)

    def test_sink_failure_halts_without_leaking_backend_details(self) -> None:
        frames = run(make_agents(ingestion=LogIngestionAgent(
            "s", BrokenSink(), log_format=PROFILE.log_format)))

        error = assert_failed(frames, "ingestion")
        assert error.message == "Telemetry could not be persisted."
        assert "internal-123" not in error.message

    def test_unexpected_exception_is_contained_and_sanitized(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        frames = run(make_agents(grader=ExplodingGrader()))

        error = assert_failed(frames, "internal")
        assert "hunter2" not in error.message
        assert "reference session s" in error.message
        assert "hunter2" in caplog.text  # full detail is kept server-side for triage


class TestDegradedRuns:
    """Partial failures route to HITL instead of failing or fabricating scores."""

    def test_failed_model_run_is_marked_not_graded(self) -> None:
        outputs = {m: v for m, v in DEMO.model_outputs.items() if m != "gemini-3.6-flash"}
        runner = ModelRunnerAgent("s", FixtureModelsApi(outputs), MODELS)

        frames = run(make_agents(runner=runner))

        assert frames[-1] == RunComplete("s", "COMPLETED")
        messages = [getattr(f, "message", "") for f in frames]
        assert any(m.startswith("gemini-3.6-flash: NOT GRADED (run failed") for m in messages)

    def test_missing_or_invalid_judge_scores_are_never_graded(self) -> None:
        scores = dict(DEMO.criterion_scores)
        del scores["gemini-3.7-flash"]
        scores["gemini-3.8-flash"] = {**scores["gemini-3.8-flash"], "answerRelevance": 7.0}

        frames = run(make_agents(judge=FixtureCriterionJudge(scores)))

        messages = [getattr(f, "message", "") for f in frames]
        assert any("gemini-3.7-flash: NOT GRADED (no valid criterion scores" in m
                   for m in messages)
        assert any("gemini-3.8-flash: NOT GRADED (no valid criterion scores" in m
                   for m in messages)


class TestAsyncBridge:
    """iterate_async must release resources when the client disconnects."""

    def test_early_close_finalizes_the_async_generator(self) -> None:
        finalized = asyncio.Event()

        async def source() -> AsyncIterator[int]:
            try:
                for i in range(10):
                    yield i
            finally:
                finalized.set()

        iterator = iterate_async(source())
        assert next(iterator) == 0
        iterator.close()  # what WSGI does on client disconnect

        assert finalized.is_set()
