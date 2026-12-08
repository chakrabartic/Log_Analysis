"""Unit tests for the master report: structure, grounding and escaping."""

from __future__ import annotations

import pytest

from backend.agents.deterministic_grader import (
    DeterministicGrader,
    EvaluationPayload,
    EvaluationResult,
)
from backend.agents.diagnostic_agent import DiagnosticAgent, KnownFailureSignature
from backend.agents.model_runner_agent import ModelRunResult, RunStatus
from backend.agents.reporting_agent import DEFAULT_REPORT_TITLE, ReportingAgent
from backend.markdown_utils import escape_cell
from tests.conftest import TEST_CRITERIA, TEST_RUBRIC, SpanFactory

GRADER = DeterministicGrader(TEST_RUBRIC)


def _result(model: str, *scores: float) -> EvaluationResult:
    return GRADER.evaluate(EvaluationPayload(model, dict(zip(TEST_CRITERIA, scores, strict=True))))


PASSING = _result("gemini-3.8-flash", 0.95, 0.9, 0.95, 1.0, 0.95)
FAILING = _result("gemini-3.5-flash", 0.1, 0.5, 0.5, 0.6, 0.55)


def _reporter(title: str = DEFAULT_REPORT_TITLE) -> ReportingAgent:
    return ReportingAgent("test-session-101", TEST_CRITERIA, title=title)


def _report(**kwargs: object) -> str:
    return _reporter().generate_master_report([PASSING, FAILING], **kwargs)  # type: ignore[arg-type]


def required_headings(title: str) -> tuple[str, ...]:
    return (
        f"# {title}",
        "## 📌 Executive Summary",
        "## 📊 Comparative Analysis",
        "## 🔍 Scenario Breakdown",
        "## Model Performance",
        "## Suggested Improvements",
    )


class TestStructure:
    """A title and five sections, in order."""

    def test_contains_title_and_sections_in_order(self) -> None:
        report = _report()

        positions = [report.index(heading) for heading in required_headings(DEFAULT_REPORT_TITLE)]
        assert positions == sorted(positions)

    def test_title_is_configurable(self) -> None:
        title = "Gemini Model Performance Analysis on NetSuite Scenarios"

        report = _reporter(title).generate_master_report([PASSING])

        assert report.startswith(f"# {title}\n")

    def test_columns_follow_the_rubric(self) -> None:
        header = next(line for line in _report().splitlines() if line.startswith("| Model"))

        assert header == "| Model Variant | Overall Status | Confidence | " + \
            " | ".join(TEST_CRITERIA) + " |"

    def test_injects_results_into_comparison_table(self) -> None:
        report = _report()

        assert "**gemini-3.8-flash** | 🟢 PASS" in report
        assert "**gemini-3.5-flash** | 🔴 FAIL (HITL)" in report

    def test_is_deterministic(self) -> None:
        assert _report() == _report()

    @pytest.mark.parametrize(("criteria", "title"), [((), "t"), (("a",), " ")])
    def test_rejects_invalid_configuration(self, criteria: tuple[str, ...], title: str) -> None:
        with pytest.raises(ValueError):
            ReportingAgent("s", criteria, title=title)


class TestGrounding:
    """Every figure must trace back to an input."""

    @pytest.mark.parametrize(("results", "phrase"), [
        (1, "1 passed autonomously; 0 were routed"),
        (2, "1 passed autonomously; 1 was routed"),
    ])
    def test_summary_reflects_actual_counts_with_correct_grammar(
        self, results: int, phrase: str
    ) -> None:
        report = _reporter().generate_master_report([PASSING, FAILING][:results])

        assert f"compares {results} model variant(s)" in report
        assert phrase in report

    def test_measured_scores_appear_in_table(self) -> None:
        assert "| 0.10 |" in _report()  # FAILING's measured relevance score

    def test_criterion_not_scored_renders_as_na(self) -> None:
        report = ReportingAgent("s", (*TEST_CRITERIA, "extra")).generate_master_report([PASSING])

        assert "| n/a |" in report

    def test_improvements_derive_from_critical_criteria(self) -> None:
        assert "**relevance**: critical failure for gemini-3.5-flash" in _report()

    def test_absent_inputs_are_disclosed(self) -> None:
        report = _reporter().generate_master_report([])

        assert "No evaluation results were supplied." in report
        assert "No diagnostic scan was supplied" in report
        assert "No run telemetry" in report
        assert "No criterion fell to the critical floor" in report

    def test_performance_section_uses_run_telemetry(self) -> None:
        runs = [
            ModelRunResult("gemini-3.8-flash", RunStatus.SUCCESS, "ok", None, 1.234, 512),
            ModelRunResult("gemini-3.5-flash", RunStatus.ERROR, None, "Timed out", 60.0),
        ]

        report = _report(run_results=runs)

        assert "| gemini-3.8-flash | SUCCESS | 1.23 | 512 |" in report
        assert "| gemini-3.5-flash | ERROR: Timed out | 60.00 | n/a |" in report

    def test_scenario_breakdown_cites_diagnostic_spans(self, make_span: SpanFactory) -> None:
        crash = make_span("IllegalStateException", index=3)
        signatures = {"IllegalStateException": KnownFailureSignature("s", "r")}
        diagnostics = DiagnosticAgent("s", signatures).diagnose_crash([crash])

        report = _report(diagnostics=diagnostics)

        assert crash.span_id in report
        assert "Known signature" in report

    def test_clean_diagnostic_scan_is_reported(self) -> None:
        report = _report(diagnostics=DiagnosticAgent("s").diagnose_crash([]))

        assert "no crash signatures found" in report


@pytest.mark.security
class TestEscaping:
    """Caller text can't forge Markdown structure."""

    def test_pipes_and_newlines_cannot_forge_cells_or_rows(self) -> None:
        hostile = _result("x | FORGED | 1.00 |\n| evil", 0.9, 0.9, 0.9, 0.9, 0.9)

        report = _reporter().generate_master_report([hostile])

        row = next(line for line in report.splitlines() if "FORGED" in line)
        assert row.count(" | ") == 2 + len(TEST_CRITERIA)  # no extra cells
        assert "\n| evil" not in report

    def test_title_cannot_inject_markdown(self) -> None:
        report = _reporter("Report\n# Forged | heading").generate_master_report([])

        assert report.splitlines()[0] == r"# Report \# Forged \| heading"

    @pytest.mark.parametrize(
        ("raw", "escaped"),
        [("a|b", r"a\|b"), ("<script>", r"\<script\>"), ("line1\nline2", "line1 line2")],
    )
    def test_escape_cell(self, raw: str, escaped: str) -> None:
        assert escape_cell(raw) == escaped
