"""Unit tests for the master report: required structure, grounding and escaping."""

from __future__ import annotations

import pytest

from backend.agents.deterministic_grader import DeterministicGrader, EvaluationPayload
from backend.agents.diagnostic_agent import DiagnosticAgent
from backend.agents.model_runner_agent import ModelRunResult, RunStatus
from backend.agents.reporting_agent import REPORT_TITLE, ReportingAgent
from backend.markdown_utils import escape_cell as escape_markdown_cell
from tests.conftest import SpanFactory

REQUIRED_HEADINGS = (
    f"# {REPORT_TITLE}",
    "## 📌 Executive Summary",
    "## 📊 Comparative Analysis",
    "## 🔍 Scenario Breakdown",
    "## Model Performance",
    "## Suggested Improvements",
)

GRADER = DeterministicGrader()
PASSING = GRADER.evaluate(EvaluationPayload("gemini-3.8-flash", 0.95, 0.9, 0.95, 1.0, 0.95))
FAILING = GRADER.evaluate(EvaluationPayload("gemini-3.5-flash", 0.1, 0.5, 0.5, 0.6, 0.55))


def _report(**kwargs: object) -> str:
    return ReportingAgent("test-session-101").generate_master_report(
        [PASSING, FAILING], **kwargs  # type: ignore[arg-type]
    )


class TestStructure:
    """The spec mandates an exact title and five sections."""

    def test_contains_required_title_and_sections_in_order(self) -> None:
        report = _report()

        positions = [report.index(heading) for heading in REQUIRED_HEADINGS]
        assert positions == sorted(positions)

    def test_injects_results_into_comparison_table(self) -> None:
        report = _report()

        assert "**gemini-3.8-flash** | 🟢 PASS" in report
        assert "**gemini-3.5-flash** | 🔴 FAIL (HITL)" in report

    def test_is_deterministic(self) -> None:
        assert _report() == _report()


class TestGrounding:
    """Regression for D7: every figure must trace back to an input."""

    def test_summary_reflects_actual_counts(self) -> None:
        report = ReportingAgent("s").generate_master_report([PASSING])

        assert "compares 1 Gemini model variant(s)" in report
        assert "4 Gemini flash model variants" not in report

    def test_table_columns_are_the_measured_rubric_criteria(self) -> None:
        report = _report()

        assert "answerRelevance" in report
        for unmeasured in ("Instruction Following", "Tool Selection", "Schema Formatting"):
            assert unmeasured not in report
        assert "| 0.10 |" in report  # FAILING's measured answerRelevance score

    def test_improvements_derive_from_critical_criteria(self) -> None:
        report = _report()

        assert "**answerRelevance**: critical failure for gemini-3.5-flash" in report

    def test_absent_inputs_are_disclosed(self) -> None:
        report = ReportingAgent("s").generate_master_report([])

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
        diagnostics = DiagnosticAgent("s").diagnose_crash([crash])

        report = _report(diagnostics=diagnostics)

        assert crash.span_id in report
        assert "Known signature" in report

    def test_clean_diagnostic_scan_is_reported(self) -> None:
        report = _report(diagnostics=DiagnosticAgent("s").diagnose_crash([]))

        assert "no crash signatures found" in report


@pytest.mark.security
class TestEscaping:
    """Regression for D8: caller text could forge Markdown table structure."""

    def test_pipes_and_newlines_cannot_forge_cells_or_rows(self) -> None:
        hostile = GRADER.evaluate(
            EvaluationPayload("x | FORGED | 1.00 |\n| evil", 0.9, 0.9, 0.9, 0.9, 0.9)
        )

        report = ReportingAgent("s").generate_master_report([hostile])

        row = next(line for line in report.splitlines() if "FORGED" in line)
        assert row.count(" | ") == 2 + len(hostile.criterion_scores)  # no extra cells
        assert "\n| evil" not in report

    @pytest.mark.parametrize(
        ("raw", "escaped"),
        [("a|b", r"a\|b"), ("<script>", r"\<script\>"), ("line1\nline2", "line1 line2")],
    )
    def test_escape_markdown_cell(self, raw: str, escaped: str) -> None:
        assert escape_markdown_cell(raw) == escaped
