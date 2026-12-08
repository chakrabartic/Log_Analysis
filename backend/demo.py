"""Deterministic demo adapters, backed by the active profile's demo fixture.

These implement the same ports as the production adapters
(:class:`~backend.agents.model_runner_agent.AsyncModelsApi` and
:class:`~backend.pipeline.CriterionJudge`), so in demo mode the workbench runs
the *real* pipeline code and only the edges are simulated.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from google.genai import types

from backend.pipeline import Scenario


@dataclasses.dataclass(frozen=True)
class DemoFixture:
    """A scenario plus pre-recorded model outputs and criterion scores."""

    scenario: Scenario
    model_outputs: Mapping[str, Mapping[str, Any]]
    criterion_scores: Mapping[str, Mapping[str, float]]


class FixtureModelsApi:
    """Returns canned model outputs. Unknown models fail like a real 404 would."""

    def __init__(self, outputs: Mapping[str, Mapping[str, Any]]) -> None:
        self._outputs = outputs

    async def generate_content(
        self, *, model: str, contents: str, config: types.GenerateContentConfig
    ) -> Any:
        """Returns a response-shaped object for ``model``."""
        del contents, config  # The fixture output is independent of the request.
        if model not in self._outputs:
            raise LookupError(f"Model {model!r} has no demo fixture output.")
        entry = self._outputs[model]
        return SimpleNamespace(
            text=entry["text"],
            usage_metadata=SimpleNamespace(total_token_count=entry.get("total_tokens")),
        )


class FixtureCriterionJudge:
    """Returns pre-recorded criterion scores for each model."""

    def __init__(self, scores: Mapping[str, Mapping[str, float]]) -> None:
        self._scores = scores

    def score(self, model_name: str, output: str) -> Mapping[str, float]:
        """Returns rubric-keyed scores, or raises LookupError if none are recorded."""
        del output  # Fixture scores are pre-recorded per model.
        if model_name not in self._scores:
            raise LookupError(f"No criterion scores recorded for {model_name!r}.")
        return self._scores[model_name]
