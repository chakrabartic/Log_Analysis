"""Parallel model execution across the configured Gemini roster.

Design notes:
  * The ``genai.Client`` is injected. The original constructed it inside
    ``__init__``, so every test had to monkeypatch the module, and the class
    couldn't be reused with a different project or a fake client.
  * Concurrency is bounded by a semaphore, so growing the roster or batching
    many scenarios can't stampede the quota.
  * Each call has a hard deadline (``asyncio.timeout``), so one hung model
    can't stall the whole comparison. Transport-level retries with backoff
    are configured on the client (see :func:`create_genai_client`).
  * Latency and token usage are captured, as the spec requires.
  * One model failing never fails the batch: errors are captured per model.
    ``CancelledError`` is deliberately *not* caught, so shutdown still works.
"""

from __future__ import annotations

import asyncio
import dataclasses
import enum
import logging
import time
from collections.abc import Sequence
from typing import Any, Final, Protocol

from google import genai
from google.genai import types

from backend.config import Settings

logger = logging.getLogger(__name__)

DETERMINISTIC_CONFIG: Final = types.GenerateContentConfig(temperature=0.0)


class RunStatus(enum.Enum):
    """Outcome of a single model invocation."""

    SUCCESS = "SUCCESS"
    ERROR = "ERROR"


@dataclasses.dataclass(frozen=True)
class ModelRunResult:
    """Raw output and telemetry for one model invocation."""

    model_name: str
    status: RunStatus
    output: str | None
    error: str | None
    latency_s: float
    total_tokens: int | None = None


class AsyncModelsApi(Protocol):
    """The slice of ``genai.Client().aio.models`` this agent depends on."""

    async def generate_content(
        self, *, model: str, contents: str, config: types.GenerateContentConfig
    ) -> Any:
        """Generates content for ``contents`` with ``model``."""


def build_prompt(log_context: str, benchmark_prompt: str) -> str:
    """Composes the identical prompt sent to every model under comparison."""
    return f"Context:\n{log_context}\n\nTask:\n{benchmark_prompt}"


def create_genai_client(settings: Settings) -> genai.Client:
    """Builds the Gemini Enterprise client mandated by the platform guidelines.

    ``enterprise=True`` is the current SDK flag (``vertexai=True`` is its
    legacy alias). Retries with exponential backoff are handled by the SDK.
    """
    return genai.Client(
        enterprise=True,
        project=settings.project,
        location=settings.location,
        http_options=types.HttpOptions(
            retry_options=types.HttpRetryOptions(attempts=settings.model_retry_attempts),
        ),
    )


class ModelRunnerAgent:
    """Runs one prompt against many models concurrently, isolating failures."""

    def __init__(
        self,
        session_id: str,
        models_api: AsyncModelsApi,
        target_models: Sequence[str],
        *,
        timeout_s: float = 60.0,
        max_concurrency: int = 4,
    ) -> None:
        if not target_models:
            raise ValueError("target_models must not be empty.")
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1.")
        self.session_id = session_id
        self.target_models: tuple[str, ...] = tuple(target_models)
        self._models_api = models_api
        self._timeout_s = timeout_s
        self._max_concurrency = max_concurrency

    @classmethod
    def from_settings(
        cls, session_id: str, settings: Settings, client: genai.Client | None = None
    ) -> ModelRunnerAgent:
        """Composition helper wiring the agent from :class:`Settings`."""
        client = client or create_genai_client(settings)
        return cls(
            session_id,
            client.aio.models,
            settings.models,
            timeout_s=settings.model_timeout_s,
            max_concurrency=settings.model_max_concurrency,
        )

    async def execute_parallel_evaluation(
        self, log_context: str, benchmark_prompt: str
    ) -> list[ModelRunResult]:
        """Sends the same prompt to every target model; results keep roster order."""
        prompt = build_prompt(log_context, benchmark_prompt)
        semaphore = asyncio.Semaphore(self._max_concurrency)

        async def bounded(model_id: str) -> ModelRunResult:
            async with semaphore:
                return await self._invoke(model_id, prompt)

        return list(await asyncio.gather(*(bounded(m) for m in self.target_models)))

    async def _invoke(self, model_id: str, prompt: str) -> ModelRunResult:
        log_extra = {"session_id": self.session_id, "model": model_id}
        logger.info("Dispatching evaluation", extra=log_extra)
        started = time.perf_counter()
        try:
            async with asyncio.timeout(self._timeout_s):
                response = await self._models_api.generate_content(
                    model=model_id, contents=prompt, config=DETERMINISTIC_CONFIG
                )
        except TimeoutError:
            return self._failure(model_id, f"Timed out after {self._timeout_s:g}s", started)
        # Fault-isolation boundary: one model's failure must not fail the batch.
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning("Model invocation failed: %s", exc, extra=log_extra)
            return self._failure(model_id, f"{type(exc).__name__}: {exc}", started)

        return ModelRunResult(
            model_name=model_id,
            status=RunStatus.SUCCESS,
            output=response.text,
            error=None,
            latency_s=time.perf_counter() - started,
            total_tokens=_total_tokens(response),
        )

    @staticmethod
    def _failure(model_id: str, message: str, started: float) -> ModelRunResult:
        return ModelRunResult(
            model_name=model_id,
            status=RunStatus.ERROR,
            output=None,
            error=message,
            latency_s=time.perf_counter() - started,
        )


def _total_tokens(response: Any) -> int | None:
    usage = getattr(response, "usage_metadata", None)
    total = getattr(usage, "total_token_count", None)
    return total if isinstance(total, int) else None
