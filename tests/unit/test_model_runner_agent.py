"""Unit tests for parallel model execution: isolation, ordering, deadlines, telemetry."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from google.genai import types

from backend.agents.model_runner_agent import (
    DETERMINISTIC_CONFIG,
    ModelRunnerAgent,
    RunStatus,
    build_prompt,
    create_genai_client,
)
from backend.config import DEFAULT_MODELS, Settings


class FakeModelsApi:
    """Records calls; per-model behaviour is configurable."""

    def __init__(
        self,
        *,
        failures: dict[str, Exception] | None = None,
        delays: dict[str, float] | None = None,
        tokens: int | None = 42,
    ) -> None:
        self.failures = failures or {}
        self.delays = delays or {}
        self.tokens = tokens
        self.calls: list[dict[str, Any]] = []
        self.in_flight = 0
        self.peak_in_flight = 0

    async def generate_content(
        self, *, model: str, contents: str, config: types.GenerateContentConfig
    ) -> Any:
        self.calls.append({"model": model, "contents": contents, "config": config})
        self.in_flight += 1
        self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.delays.get(model, 0))
            if model in self.failures:
                raise self.failures[model]
            usage = SimpleNamespace(total_token_count=self.tokens)
            return SimpleNamespace(text=f"output from {model}", usage_metadata=usage)
        finally:
            self.in_flight -= 1


def _agent(api: FakeModelsApi, **kwargs: Any) -> ModelRunnerAgent:
    return ModelRunnerAgent("test-session-789", api, DEFAULT_MODELS, **kwargs)


class TestParallelEvaluation:
    """Contract preserved from the original agent, now on typed results."""

    async def test_all_models_succeed(self) -> None:
        api = FakeModelsApi()

        results = await _agent(api).execute_parallel_evaluation("Log data", "Evaluate this")

        assert [r.model_name for r in results] == list(DEFAULT_MODELS)
        for result in results:
            assert result.status is RunStatus.SUCCESS
            assert result.output == f"output from {result.model_name}"
            assert result.error is None
            assert result.total_tokens == 42
            assert result.latency_s >= 0

    async def test_every_model_receives_identical_deterministic_request(self) -> None:
        api = FakeModelsApi()

        await _agent(api).execute_parallel_evaluation("Log data", "Evaluate this")

        assert {c["contents"] for c in api.calls} == {build_prompt("Log data", "Evaluate this")}
        assert all(c["config"] is DETERMINISTIC_CONFIG for c in api.calls)
        assert DETERMINISTIC_CONFIG.temperature == 0.0

    async def test_partial_failure_is_isolated(self) -> None:
        api = FakeModelsApi(failures={"gemini-3.8-flash": ValueError("API Quota Exceeded")})

        results = await _agent(api).execute_parallel_evaluation("Log data", "Evaluate this")

        errors = [r for r in results if r.status is RunStatus.ERROR]
        assert len(errors) == 1
        assert errors[0].model_name == "gemini-3.8-flash"
        assert errors[0].error == "ValueError: API Quota Exceeded"
        assert errors[0].output is None
        assert sum(r.status is RunStatus.SUCCESS for r in results) == 3

    async def test_missing_usage_metadata_yields_none_tokens(self) -> None:
        results = await _agent(FakeModelsApi(tokens=None)).execute_parallel_evaluation("c", "p")

        assert all(r.total_tokens is None for r in results)


@pytest.mark.performance
class TestResilience:
    """Deadlines and concurrency bounds protect quota and tail latency."""

    async def test_hung_model_times_out_without_stalling_others(self) -> None:
        api = FakeModelsApi(delays={"gemini-3.6-flash": 5.0})

        results = await _agent(api, timeout_s=0.05).execute_parallel_evaluation("c", "p")

        by_model = {r.model_name: r for r in results}
        assert by_model["gemini-3.6-flash"].status is RunStatus.ERROR
        assert "Timed out after 0.05s" in (by_model["gemini-3.6-flash"].error or "")
        assert by_model["gemini-3.6-flash"].latency_s < 1.0
        assert by_model["gemini-3.5-flash"].status is RunStatus.SUCCESS

    async def test_concurrency_is_bounded(self) -> None:
        api = FakeModelsApi(delays=dict.fromkeys(DEFAULT_MODELS, 0.02))

        await _agent(api, max_concurrency=2).execute_parallel_evaluation("c", "p")

        assert api.peak_in_flight == 2

    async def test_cancellation_propagates(self) -> None:
        api = FakeModelsApi(delays=dict.fromkeys(DEFAULT_MODELS, 5.0))
        task = asyncio.create_task(_agent(api).execute_parallel_evaluation("c", "p"))
        await asyncio.sleep(0.01)

        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task


class TestConstruction:
    """Invalid wiring fails at construction, not mid-run."""

    @pytest.mark.parametrize(
        ("models", "concurrency", "message"),
        [((), 4, "target_models"), (("m",), 0, "max_concurrency")],
    )
    def test_rejects_invalid_arguments(
        self, models: tuple[str, ...], concurrency: int, message: str
    ) -> None:
        with pytest.raises(ValueError, match=message):
            ModelRunnerAgent("s", FakeModelsApi(), models, max_concurrency=concurrency)

    def test_client_uses_enterprise_flag_and_retry_policy(self) -> None:
        settings = Settings(project="p", location="l", model_retry_attempts=5)

        with patch("backend.agents.model_runner_agent.genai.Client") as client_cls:
            create_genai_client(settings)

        kwargs = client_cls.call_args.kwargs
        assert kwargs["enterprise"] is True
        assert "vertexai" not in kwargs
        assert (kwargs["project"], kwargs["location"]) == ("p", "l")
        assert kwargs["http_options"].retry_options.attempts == 5

    def test_from_settings_wires_roster_and_limits(self) -> None:
        settings = Settings(models=("a", "b"), model_timeout_s=3, model_max_concurrency=1)
        client = MagicMock()

        agent = ModelRunnerAgent.from_settings("s", settings, client=client)

        assert agent.target_models == ("a", "b")
