"""Master report generation ("Gemini Model Performance Analysis on NetSuite Scenarios").

Grounding contract: every number or verdict in the report comes from an
input the caller supplied (grader results, run telemetry, diagnostic
findings). The original report filled the "Instruction Following", "Tool
Selection" and "Schema Formatting" columns with values that no component
had measured (e.g. Schema Formatting was always ✅) and always claimed "4
model variants". In a regulator-facing document those are fabricated
claims, so the table now shows the five rubric criteria the grader actually
scored.

All caller-supplied text is escaped before it goes into Markdown, so a
model name containing ``|`` or a newline can't forge table cells or rows.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Final

from backend.agents.deterministic_grader import CRITERIA, EvaluationResult
from backend.agents.diagnostic_agent import DiagnosticReport
from backend.agents.model_runner_agent import ModelRunResult, RunStatus
from backend.markdown_utils import escape_cell as escape_markdown_cell

logger = logging.getLogger(__name__)

REPORT_TITLE: Final = "Gemini Model Performance Analysis on NetSuite Scenarios"


class ReportingAgent:
    """Compiles grader output and telemetry into the regulator-ready report."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id

    def generate_master_report(
        self,
        evaluation_results: Sequence[EvaluationResult],
        *,
        run_results: Sequence[ModelRunResult] = (),
        diagnostics: DiagnosticReport | None = None,
    ) -> str:
        """Renders the report. Pure: same inputs always yield the same document."""
        logger.info("Compiling master report", extra={"session_id": self.session_id})
        sections = [
            f"# {REPORT_TITLE}",
            _executive_summary(evaluation_results),
            _comparative_analysis(evaluation_results),
            _scenario_breakdown(diagnostics),
            _model_performance(run_results),
            _suggested_improvements(evaluation_results),
        ]
        return "\n\n".join(sections) + "\n"


def _executive_summary(results: Sequence[EvaluationResult]) -> str:
    if not results:
        return "## 📌 Executive Summary\nNo evaluation results were supplied."
    passed = sum(r.passed for r in results)
    versions = ", ".join(sorted({escape_markdown_cell(r.rubric_version) for r in results}))
    return (
        "## 📌 Executive Summary\n"
        f"This document compares {len(results)} Gemini model variant(s) using deterministic "
        f"rubric version {versions}. {passed} passed autonomously; "
        f"{len(results) - passed} were routed to human-in-the-loop (HITL) review."
    )


def _comparative_analysis(results: Sequence[EvaluationResult]) -> str:
    header = ["Model Variant", "Overall Status", "Confidence", *CRITERIA]
    lines = [
        "## 📊 Comparative Analysis",
        "| " + " | ".join(header) + " |",
        "|" + "|".join([":---"] * 2 + ["---:"] * (len(header) - 2)) + "|",
    ]
    for result in results:
        status = "🟢 PASS" if result.passed else "🔴 FAIL (HITL)"
        cells = [
            f"**{escape_markdown_cell(result.model_name)}**",
            status,
            f"{result.confidence_score:.2f}",
            *(f"{result.criterion_scores[c]:.2f}" for c in CRITERIA),
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _scenario_breakdown(diagnostics: DiagnosticReport | None) -> str:
    heading = "## 🔍 Scenario Breakdown"
    if diagnostics is None:
        return f"{heading}\nNo diagnostic scan was supplied for this run."
    if not diagnostics.findings:
        return f"{heading}\nDiagnostic scan completed: no crash signatures found in telemetry."
    lines = [heading, "| Span ID | Exception | Classification |", "|:---|:---|:---|"]
    for finding in diagnostics.findings:
        classification = "Known signature" if finding.is_classified else "Unclassified (triage)"
        lines.append(
            f"| `{escape_markdown_cell(finding.span_id)}` "
            f"| {escape_markdown_cell(finding.exception_type)} | {classification} |"
        )
    return "\n".join(lines)


def _model_performance(runs: Sequence[ModelRunResult]) -> str:
    heading = "## Model Performance"
    if not runs:
        return f"{heading}\nNo run telemetry (latency, tokens) was supplied for this report."
    lines = [
        heading,
        "| Model | Run Status | Latency (s) | Total Tokens |",
        "|:---|:---|---:|---:|",
    ]
    for run in runs:
        tokens = "n/a" if run.total_tokens is None else str(run.total_tokens)
        status = run.status.value
        if run.status is RunStatus.ERROR and run.error:
            status = f"{status}: {escape_markdown_cell(run.error)}"
        lines.append(
            f"| {escape_markdown_cell(run.model_name)} | {status} "
            f"| {run.latency_s:.2f} | {tokens} |"
        )
    return "\n".join(lines)


def _suggested_improvements(results: Sequence[EvaluationResult]) -> str:
    heading = "## Suggested Improvements"
    weak: dict[str, list[str]] = {}
    for result in results:
        for criterion in result.critical_criteria:
            weak.setdefault(criterion, []).append(result.model_name)
    if not weak:
        return f"{heading}\nNo criterion fell to the critical floor for any model."
    lines = [heading]
    for criterion in CRITERIA:
        if criterion in weak:
            models = ", ".join(escape_markdown_cell(m) for m in weak[criterion])
            lines.append(
                f"- **{criterion}**: critical failure for {models}; review prompt guidance."
            )
    return "\n".join(lines)
