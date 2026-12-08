"""Unit tests for the symbolic grading layer (the sole authority on pass/fail)."""

from __future__ import annotations

import dataclasses
import math

import pytest

from backend.agents.deterministic_grader import (
    Criterion,
    DeterministicGrader,
    EvaluationPayload,
    Rubric,
)
from tests.conftest import TEST_CRITERIA, TEST_RUBRIC


def _payload(*scores: float, model: str = "gemini-3.8-flash") -> EvaluationPayload:
    return EvaluationPayload(model, dict(zip(TEST_CRITERIA, scores, strict=True)))


class TestDecisions:
    """Pass/fail rules."""

    def test_high_scores_pass_autonomously(self) -> None:
        result = DeterministicGrader(TEST_RUBRIC).evaluate(_payload(0.8, 0.7, 0.9, 0.6, 1.0))

        assert result.passed is True
        assert result.is_hitl_required is False
        assert result.confidence_score == pytest.approx(0.8)
        assert result.failure_reasons == ()

    def test_mean_below_threshold_routes_to_hitl(self) -> None:
        result = DeterministicGrader(TEST_RUBRIC).evaluate(_payload(0.5, 0.4, 0.5, 0.6, 0.5))

        assert result.passed is False
        assert result.is_hitl_required is True
        assert result.confidence_score < 0.60
        assert any("below threshold" in r for r in result.failure_reasons)

    def test_single_critical_criterion_fails_despite_high_mean(self) -> None:
        result = DeterministicGrader(TEST_RUBRIC).evaluate(_payload(0.0, 0.9, 0.9, 0.9, 0.9))

        assert result.confidence_score >= 0.60  # the mean alone would pass ...
        assert result.passed is False  # ... but the critical floor vetoes it.
        assert result.critical_criteria == ("relevance",)

    def test_threshold_is_inclusive(self) -> None:
        result = DeterministicGrader(TEST_RUBRIC).evaluate(_payload(0.6, 0.6, 0.6, 0.6, 0.6))

        assert result.confidence_score == pytest.approx(0.6)
        assert result.passed is True

    def test_critical_floor_is_inclusive(self) -> None:
        result = DeterministicGrader(TEST_RUBRIC).evaluate(_payload(0.2, 1.0, 1.0, 1.0, 1.0))

        assert result.critical_criteria == ("relevance",)
        assert result.passed is False

    def test_custom_thresholds_are_applied(self) -> None:
        strict = Rubric("strict", TEST_RUBRIC.criteria, confidence_threshold=0.9,
                        critical_floor=0.5)

        assert DeterministicGrader(strict).evaluate(_payload(0.8, 0.8, 0.8, 0.8, 0.8)).passed \
            is False


class TestRubricDriven:
    """Criteria come from the rubric, so any domain can define its own."""

    def test_any_number_of_criteria(self) -> None:
        rubric = Rubric("one", (Criterion("onlyCriterion"),))

        result = DeterministicGrader(rubric).evaluate(EvaluationPayload("m", {"onlyCriterion": 1}))

        assert result.passed and result.criterion_scores == {"onlyCriterion": 1}

    def test_scores_are_reported_in_rubric_order(self) -> None:
        shuffled = dict(reversed(list(zip(TEST_CRITERIA, (0.9,) * 5, strict=True))))

        result = DeterministicGrader(TEST_RUBRIC).evaluate(EvaluationPayload("m", shuffled))

        assert tuple(result.criterion_scores) == TEST_CRITERIA

    def test_missing_and_unknown_criteria_are_rejected(self) -> None:
        scores = dict.fromkeys(TEST_CRITERIA[:-1], 0.9) | {"madeUp": 0.9}

        with pytest.raises(ValueError, match=r"missing=\['uncertainty'\], unknown=\['madeUp'\]"):
            DeterministicGrader(TEST_RUBRIC).evaluate(EvaluationPayload("m", scores))


class TestAuditability:
    """Every result must be explainable and replayable."""

    def test_result_carries_inputs_and_rubric_version(self) -> None:
        result = DeterministicGrader(TEST_RUBRIC).evaluate(_payload(0.8, 0.7, 0.9, 0.6, 1.0))

        assert result.rubric_version == "test-1.0"
        assert result.criterion_scores["accuracy"] == 0.9

    def test_identical_inputs_yield_identical_results(self) -> None:
        grader = DeterministicGrader(TEST_RUBRIC)
        payload = _payload(0.31, 0.77, 0.45, 0.99, 0.12)

        assert grader.evaluate(payload) == grader.evaluate(payload)

    def test_results_and_payload_scores_are_immutable(self) -> None:
        payload = _payload(0.8, 0.7, 0.9, 0.6, 1.0)
        result = DeterministicGrader(TEST_RUBRIC).evaluate(payload)

        with pytest.raises(dataclasses.FrozenInstanceError):
            result.passed = False  # type: ignore[misc]
        with pytest.raises(TypeError):
            payload.scores["relevance"] = 0.0  # type: ignore[index]


class TestInputValidation:
    """Bad scores must never reach a verdict."""

    @pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
    def test_rejects_non_finite_scores(self, bad: float) -> None:
        # NaN would otherwise pass: every comparison with NaN is False.
        with pytest.raises(ValueError, match="finite number"):
            _payload(bad, 0.9, 0.9, 0.9, 0.9)

    @pytest.mark.parametrize("bad", [-0.01, 1.01, 5.0])
    def test_rejects_out_of_range_scores(self, bad: float) -> None:
        with pytest.raises(ValueError, match=r"in \[0, 1\]"):
            _payload(0.9, bad, 0.9, 0.9, 0.9)

    def test_rejects_boolean_masquerading_as_score(self) -> None:
        with pytest.raises(ValueError, match="must be a number"):
            _payload(True, 0.9, 0.9, 0.9, 0.9)

    @pytest.mark.parametrize("model", ["", "  "])
    def test_rejects_blank_model_name(self, model: str) -> None:
        with pytest.raises(ValueError, match="model_name"):
            _payload(0.9, 0.9, 0.9, 0.9, 0.9, model=model)

    def test_rejects_empty_scores(self) -> None:
        with pytest.raises(ValueError, match="must not be empty"):
            EvaluationPayload("m", {})


class TestRubricValidation:
    """Rubrics are configuration, so they're validated like configuration."""

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"version": " "}, "version"),
            ({"criteria": ()}, "at least one criterion"),
            ({"criteria": (Criterion("a"), Criterion("a"))}, "Duplicate"),
            ({"confidence_threshold": 1.5}, "confidence_threshold"),
            ({"critical_floor": math.nan}, "critical_floor"),
            ({"confidence_threshold": 0.3, "critical_floor": 0.4}, "strictly below"),
        ],
    )
    def test_rejects_invalid_rubrics(self, kwargs: dict[str, object], message: str) -> None:
        base: dict[str, object] = {"version": "v", "criteria": (Criterion("a"),)}
        with pytest.raises(ValueError, match=message):
            Rubric(**(base | kwargs))  # type: ignore[arg-type]

    @pytest.mark.parametrize("name", ["", "1starts_with_digit", "has space", "x" * 65, "dash-ed"])
    def test_rejects_invalid_criterion_names(self, name: str) -> None:
        with pytest.raises(ValueError, match="Invalid criterion name"):
            Criterion(name)
