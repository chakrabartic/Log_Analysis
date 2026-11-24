"""Unit tests for the symbolic grading layer (the sole authority on pass/fail)."""

from __future__ import annotations

import dataclasses
import math

import pytest

from backend.agents.deterministic_grader import (
    CRITERIA,
    RUBRIC_VERSION,
    DeterministicGrader,
    EvaluationPayload,
    GradingPolicy,
)


def _payload(*scores: float, model: str = "gemini-3.8-flash") -> EvaluationPayload:
    return EvaluationPayload(model, *scores)


class TestDecisions:
    """Behaviour preserved from the original grader."""

    def test_high_scores_pass_autonomously(self) -> None:
        result = DeterministicGrader().evaluate(_payload(0.8, 0.7, 0.9, 0.6, 1.0))

        assert result.passed is True
        assert result.is_hitl_required is False
        assert result.confidence_score == pytest.approx(0.8)
        assert result.failure_reasons == ()

    def test_mean_below_threshold_routes_to_hitl(self) -> None:
        result = DeterministicGrader().evaluate(_payload(0.5, 0.4, 0.5, 0.6, 0.5))

        assert result.passed is False
        assert result.is_hitl_required is True
        assert result.confidence_score < 0.60
        assert any("below threshold" in r for r in result.failure_reasons)

    def test_single_critical_criterion_fails_despite_high_mean(self) -> None:
        result = DeterministicGrader().evaluate(_payload(0.0, 0.9, 0.9, 0.9, 0.9))

        assert result.confidence_score >= 0.60  # the mean alone would pass ...
        assert result.passed is False  # ... but the critical floor vetoes it.
        assert result.critical_criteria == ("answerRelevance",)

    def test_threshold_is_inclusive(self) -> None:
        result = DeterministicGrader().evaluate(_payload(0.6, 0.6, 0.6, 0.6, 0.6))

        assert result.confidence_score == pytest.approx(0.6)
        assert result.passed is True

    def test_critical_floor_is_inclusive(self) -> None:
        result = DeterministicGrader().evaluate(_payload(0.2, 1.0, 1.0, 1.0, 1.0))

        assert result.critical_criteria == ("answerRelevance",)
        assert result.passed is False


class TestAuditability:
    """Every result must be explainable and replayable."""

    def test_result_carries_inputs_and_rubric_version(self) -> None:
        result = DeterministicGrader().evaluate(_payload(0.8, 0.7, 0.9, 0.6, 1.0))

        assert result.rubric_version == RUBRIC_VERSION
        assert tuple(result.criterion_scores) == CRITERIA
        assert result.criterion_scores["plannerExecutionTrajectory"] == 0.9

    def test_identical_inputs_yield_identical_results(self) -> None:
        grader = DeterministicGrader()
        payload = _payload(0.31, 0.77, 0.45, 0.99, 0.12)

        assert grader.evaluate(payload) == grader.evaluate(payload)

    def test_results_are_immutable(self) -> None:
        result = DeterministicGrader().evaluate(_payload(0.8, 0.7, 0.9, 0.6, 1.0))

        with pytest.raises(dataclasses.FrozenInstanceError):
            result.passed = False  # type: ignore[misc]


class TestInputValidation:
    """Regression tests for defects D1/D2: bad scores used to pass silently."""

    @pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
    def test_rejects_non_finite_scores(self, bad: float) -> None:
        # D1: NaN previously produced passed=True because NaN comparisons are False.
        with pytest.raises(ValueError, match="finite number"):
            _payload(bad, 0.9, 0.9, 0.9, 0.9)

    @pytest.mark.parametrize("bad", [-0.01, 1.01, 5.0])
    def test_rejects_out_of_range_scores(self, bad: float) -> None:
        # D2: a 5.0 previously inflated the mean enough to mask critical failures.
        with pytest.raises(ValueError, match=r"in \[0, 1\]"):
            _payload(0.9, bad, 0.9, 0.9, 0.9)

    def test_rejects_boolean_masquerading_as_score(self) -> None:
        with pytest.raises(ValueError, match="must be a number"):
            _payload(True, 0.9, 0.9, 0.9, 0.9)

    def test_rejects_blank_model_name(self) -> None:
        with pytest.raises(ValueError, match="model_name"):
            _payload(0.9, 0.9, 0.9, 0.9, 0.9, model="  ")


class TestPresetMapping:
    """Scores arrive keyed by llm_judge_presets.json criterion names."""

    def test_from_preset_scores_maps_camel_case_names(self) -> None:
        scores = dict.fromkeys(CRITERIA, 0.7)
        payload = EvaluationPayload.from_preset_scores("m", scores)

        assert payload.criterion_scores() == scores

    def test_from_preset_scores_rejects_missing_and_unknown(self) -> None:
        scores = dict.fromkeys(CRITERIA[:-1], 0.7) | {"madeUpCriterion": 0.9}

        with pytest.raises(ValueError, match="missing=.*notAvailableHandling.*unknown=.*made"):
            EvaluationPayload.from_preset_scores("m", scores)


class TestPolicyValidation:
    """Thresholds are configuration, so they're validated like configuration."""

    @pytest.mark.parametrize(
        ("threshold", "floor"),
        [(1.5, 0.2), (0.6, -0.1), (math.nan, 0.2), (0.5, 0.5), (0.3, 0.4)],
    )
    def test_rejects_invalid_policies(self, threshold: float, floor: float) -> None:
        with pytest.raises(ValueError):
            GradingPolicy(confidence_threshold=threshold, critical_floor=floor)

    def test_custom_policy_is_applied(self) -> None:
        strict = DeterministicGrader(GradingPolicy(confidence_threshold=0.9, critical_floor=0.5))

        assert strict.policy.confidence_threshold == 0.9
        assert strict.evaluate(_payload(0.8, 0.8, 0.8, 0.8, 0.8)).passed is False
