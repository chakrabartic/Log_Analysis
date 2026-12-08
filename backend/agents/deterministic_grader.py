"""Symbolic evaluation layer: the sole authority on scores and pass/fail.

Contract:
  * ZERO LLM calls. Every decision is a pure function of its inputs.
  * Rubric-driven: the criteria, thresholds and version come from a
    :class:`Rubric` (loaded from the active profile's ``rubric.json``), so any
    domain can define its own criteria without code changes.
  * Versioned and deterministic: every result records the rubric version that
    produced it; same inputs + same rubric => identical result.

Safety properties, each guarded by a test:
  * NaN, infinite, boolean and out-of-range scores are rejected. NaN would
    otherwise pass, because every comparison with NaN is False.
  * Scores must cover exactly the rubric's criteria: a missing criterion can't
    be silently treated as a pass, and an unknown one can't sneak in.
  * The mean uses ``math.fsum`` (correctly rounded), so criterion order can't
    change the confidence value.
  * ``is_hitl_required`` is derived from ``passed`` and can't contradict it.
"""

from __future__ import annotations

import dataclasses
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Final

_CRITERION_NAME: Final = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
DEFAULT_CONFIDENCE_THRESHOLD: Final = 0.60
DEFAULT_CRITICAL_FLOOR: Final = 0.20


def _check_unit_interval(name: str, value: object) -> None:
    # bool is a subclass of int; an accidental True must not become 1.0.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number, got {type(value).__name__}.")
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError(f"{name} must be a finite number in [0, 1], got {value!r}.")


@dataclasses.dataclass(frozen=True)
class Criterion:
    """One rubric dimension, e.g. ``answerRelevance``."""

    name: str
    description: str = ""

    def __post_init__(self) -> None:
        if not _CRITERION_NAME.fullmatch(self.name):
            raise ValueError(
                f"Invalid criterion name {self.name!r}: use letters, digits and underscores, "
                "starting with a letter (max 64 characters)."
            )


@dataclasses.dataclass(frozen=True)
class Rubric:
    """Versioned grading rules: criteria plus decision thresholds.

    Attributes:
        version: Recorded on every result; bump it whenever any rule changes.
        criteria: Ordered criteria; report columns follow this order.
        confidence_threshold: Minimum mean score for an autonomous PASS.
        critical_floor: Any single criterion at or below this fails outright,
            regardless of the mean, so one catastrophic dimension can't be
            averaged away by strong ones.
    """

    version: str
    criteria: tuple[Criterion, ...]
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD
    critical_floor: float = DEFAULT_CRITICAL_FLOOR

    def __post_init__(self) -> None:
        if not self.version.strip():
            raise ValueError("Rubric version must be a non-empty string.")
        if not self.criteria:
            raise ValueError("A rubric needs at least one criterion.")
        names = [c.name for c in self.criteria]
        duplicates = sorted({n for n in names if names.count(n) > 1})
        if duplicates:
            raise ValueError(f"Duplicate criterion names: {duplicates}")
        _check_unit_interval("confidence_threshold", self.confidence_threshold)
        _check_unit_interval("critical_floor", self.critical_floor)
        if self.critical_floor >= self.confidence_threshold:
            raise ValueError("critical_floor must be strictly below confidence_threshold.")

    @property
    def criterion_names(self) -> tuple[str, ...]:
        """Criterion names in rubric order."""
        return tuple(c.name for c in self.criteria)


@dataclasses.dataclass(frozen=True)
class EvaluationPayload:
    """Per-criterion scores in [0.0, 1.0] for one model's output.

    Raises:
        ValueError: If the model name is blank or any score is not a finite
            number in [0, 1]. Whether the criteria match a rubric is checked
            by :meth:`DeterministicGrader.evaluate`.
    """

    model_name: str
    scores: Mapping[str, float]

    def __post_init__(self) -> None:
        if not self.model_name.strip():
            raise ValueError("model_name must be a non-empty string.")
        if not self.scores:
            raise ValueError("scores must not be empty.")
        for criterion, score in self.scores.items():
            _check_unit_interval(criterion, score)
        object.__setattr__(self, "scores", MappingProxyType(dict(self.scores)))


@dataclasses.dataclass(frozen=True)
class EvaluationResult:
    """The auditable outcome of grading one model.

    Carries the inputs (``criterion_scores``) and the rubric version alongside
    the decision, so each verdict can be explained factor by factor.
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
    """Applies a :class:`Rubric` to criterion scores. Makes no LLM calls."""

    def __init__(self, rubric: Rubric) -> None:
        self._rubric = rubric

    @property
    def rubric(self) -> Rubric:
        """The immutable rubric this grader applies."""
        return self._rubric

    def evaluate(self, payload: EvaluationPayload) -> EvaluationResult:
        """Grades one payload. Pure: no I/O, no randomness, no clock.

        Raises:
            ValueError: If the payload's criteria don't exactly match the rubric.
        """
        expected = self._rubric.criterion_names
        _require_exact_criteria(payload.model_name, expected, payload.scores.keys())
        scores = {name: payload.scores[name] for name in expected}  # rubric order
        confidence = math.fsum(scores.values()) / len(scores)

        critical = tuple(c for c, s in scores.items() if s <= self._rubric.critical_floor)
        reasons = [f"Critical failure in {c} (score: {scores[c]})" for c in critical]
        if confidence < self._rubric.confidence_threshold:
            reasons.append(
                f"Overall confidence score {confidence:.2f} is below threshold "
                f"{self._rubric.confidence_threshold}"
            )

        return EvaluationResult(
            model_name=payload.model_name,
            passed=not reasons,
            confidence_score=confidence,
            failure_reasons=tuple(reasons),
            criterion_scores=MappingProxyType(scores),
            rubric_version=self._rubric.version,
            critical_criteria=critical,
        )


def _require_exact_criteria(
    model_name: str, expected: Sequence[str], supplied: Iterable[str]
) -> None:
    supplied_names = set(supplied)
    missing = sorted(set(expected) - supplied_names)
    unknown = sorted(supplied_names - set(expected))
    if missing or unknown:
        raise ValueError(
            f"Criterion mismatch for {model_name!r}: missing={missing}, unknown={unknown}"
        )
