"""Symbolic evaluation layer: the sole authority on scores and pass/fail.

Contract (from the platform spec):
  * ZERO LLM calls. Every decision is a pure function of its inputs.
  * Versioned: each result records the rubric version that produced it, so an
    auditor can replay a decision with the exact same rules.
  * Deterministic: same inputs + same rubric version => identical result.

Changes from the original implementation, each guarded by a test:
  * NaN and out-of-range criterion scores are rejected at construction. NaN
    previously produced ``passed=True`` because every comparison with NaN is
    False, which made a broken upstream judge look like an autonomous PASS.
  * The aggregate uses ``math.fsum`` (correctly rounded), so the confidence
    value doesn't depend on the order the criteria are summed in.
  * Thresholds live in an immutable, validated ``GradingPolicy`` instead of
    magic numbers inside the method body.
  * ``is_hitl_required`` is derived from ``passed`` and can't contradict it.
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Mapping
from typing import Final

RUBRIC_VERSION: Final = "2026.11.0"

# External (llm_judge_presets.json) criterion name -> internal field name.
_PRESET_FIELD_BY_CRITERION: Final[Mapping[str, str]] = {
    "answerRelevance": "answer_relevance",
    "plannerPlanEffectiveness": "planner_plan_effectiveness",
    "plannerExecutionTrajectory": "planner_execution_trajectory",
    "partialResultCommunication": "partial_result_communication",
    "notAvailableHandling": "not_available_handling",
}
CRITERIA: Final[tuple[str, ...]] = tuple(_PRESET_FIELD_BY_CRITERION)


@dataclasses.dataclass(frozen=True)
class EvaluationPayload:
    """Per-criterion scores in [0.0, 1.0] for one model's output.

    Raises:
        ValueError: If any score is non-finite or outside [0.0, 1.0], or the
            model name is empty.
    """

    model_name: str
    answer_relevance: float
    planner_plan_effectiveness: float
    planner_execution_trajectory: float
    partial_result_communication: float
    not_available_handling: float

    def __post_init__(self) -> None:
        if not self.model_name.strip():
            raise ValueError("model_name must be a non-empty string.")
        for criterion, score in self.criterion_scores().items():
            # bool is a subclass of int; an accidental True must not become 1.0.
            if isinstance(score, bool) or not isinstance(score, (int, float)):
                raise ValueError(f"{criterion} must be a number, got {type(score).__name__}.")
            if not math.isfinite(score) or not 0.0 <= score <= 1.0:
                raise ValueError(f"{criterion} must be a finite number in [0, 1], got {score!r}.")

    def criterion_scores(self) -> dict[str, float]:
        """Returns scores keyed by their canonical llm_judge_presets name, in rubric order."""
        return {
            criterion: getattr(self, field)
            for criterion, field in _PRESET_FIELD_BY_CRITERION.items()
        }

    @classmethod
    def from_preset_scores(cls, model_name: str, scores: Mapping[str, float]) -> EvaluationPayload:
        """Builds a payload from a mapping keyed by llm_judge_presets criterion names.

        Raises:
            ValueError: If any criterion is missing or an unknown one is supplied.
        """
        missing = set(CRITERIA) - scores.keys()
        unknown = scores.keys() - set(CRITERIA)
        if missing or unknown:
            raise ValueError(
                f"Criterion mismatch for {model_name!r}: "
                f"missing={sorted(missing)}, unknown={sorted(unknown)}"
            )
        kwargs = {_PRESET_FIELD_BY_CRITERION[name]: value for name, value in scores.items()}
        return cls(model_name=model_name, **kwargs)


@dataclasses.dataclass(frozen=True)
class GradingPolicy:
    """Versioned decision thresholds.

    Attributes:
        confidence_threshold: Minimum mean score for an autonomous PASS.
        critical_floor: Any single criterion at or below this fails outright,
            regardless of the mean (one catastrophic dimension can't be
            averaged away by strong ones).
    """

    confidence_threshold: float = 0.60
    critical_floor: float = 0.20
    rubric_version: str = RUBRIC_VERSION

    def __post_init__(self) -> None:
        for name in ("confidence_threshold", "critical_floor"):
            value = getattr(self, name)
            if not math.isfinite(value) or not 0.0 <= value <= 1.0:
                raise ValueError(f"{name} must be in [0, 1], got {value!r}.")
        if self.critical_floor >= self.confidence_threshold:
            raise ValueError("critical_floor must be strictly below confidence_threshold.")


@dataclasses.dataclass(frozen=True)
class EvaluationResult:
    """The auditable outcome of grading one model.

    Carries the inputs (``criterion_scores``) and the rubric version alongside
    the decision so that each verdict can be explained factor by factor.
    """

    model_name: str
    passed: bool
    confidence_score: float
    failure_reasons: tuple[str, ...]
    criterion_scores: Mapping[str, float]
    rubric_version: str
    critical_criteria: tuple[str, ...] = ()

    @property
    def is_hitl_required(self) -> bool:
        """Every non-passing evaluation goes to the human-in-the-loop queue."""
        return not self.passed


class DeterministicGrader:
    """Applies a :class:`GradingPolicy` to criterion scores. Makes no LLM calls."""

    def __init__(self, policy: GradingPolicy | None = None) -> None:
        self._policy = policy or GradingPolicy()

    @property
    def policy(self) -> GradingPolicy:
        """The immutable policy this grader applies."""
        return self._policy

    def evaluate(self, payload: EvaluationPayload) -> EvaluationResult:
        """Grades one payload. Pure: no I/O, no randomness, no clock."""
        scores = payload.criterion_scores()
        confidence = math.fsum(scores.values()) / len(scores)

        critical = tuple(c for c, s in scores.items() if s <= self._policy.critical_floor)
        reasons = [f"Critical failure in {c} (score: {scores[c]})" for c in critical]
        if confidence < self._policy.confidence_threshold:
            reasons.append(
                f"Overall confidence score {confidence:.2f} is below threshold "
                f"{self._policy.confidence_threshold}"
            )

        return EvaluationResult(
            model_name=payload.model_name,
            passed=not reasons,
            confidence_score=confidence,
            failure_reasons=tuple(reasons),
            criterion_scores=scores,
            rubric_version=self._policy.rubric_version,
            critical_criteria=critical,
        )
