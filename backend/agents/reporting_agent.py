"""Master report generation.

The title and the rubric criteria come from the active profile, so the same
renderer serves any domain. The NetSuite profile, for example, sets the
exact document title its specification requires.

Grounding contract: every number or verdict in the report comes from an
input the caller supplied (grader results, run telemetry, diagnostic
findings). The comparison table shows only the rubric criteria the grader
actually scored. No column is filled with values that nothing measured.

All caller-supplied text is escaped before it goes into Markdown, so a
model name containing ``|`` or a newline can't forge table cells or rows.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Final

from backend.agents.deterministic_grader import EvaluationResult
from backend.agents.diagnostic_agent import DiagnosticReport
from backend.agents.model_runner_agent import ModelRunResult, RunStatus
from backend.markdown_utils import escape_cell as escape_markdown_cell

logger = logging.getLogger(__name__)

DEFAULT_REPORT_TITLE: Final = "Model Performance Analysis"


class ReportingAgent:
    """Compiles grader output and telemetry into the audit-ready master report.

    Args:
        session_id: Correlation ID for logs.
        criteria: Rubric criterion names, in the column order to render.
        title: Document title (H1).
    """

    def __init__(
        self, session_id: str, criteria: Sequence[str], *, title: str = DEFAULT_REPORT_TITLE
    ) -> None:
        if not criteria:
            raise ValueError("criteria must not be empty.")
        if not title.strip():
            raise ValueError("title must be a non-empty string.")
        self.session_id = session_id
        self._criteria = tuple(criteria)
        self._title = title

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
            f"# {escape_markdown_cell(self._title)}",
            _executive_summary(evaluation_results),
            _comparative_analysis(evaluation_results, self._criteria),
            _scenario_breakdown(diagnostics),
            _model_performance(run_results),
            _suggested_improvements(evaluation_results, self._criteria),
        ]
        return "\n\n".join(sections) + "\n"


def _executive_summary(results: Sequence[EvaluationResult]) -> str:
    if not results:
        return "## 📌 Executive Summary\nNo evaluation results were supplied."
    passed = sum(r.passed for r in results)
    routed = len(results) - passed
    versions = ", ".join(sorted({escape_markdown_cell(r.rubric_version) for r in results}))
    return (
        "## 📌 Executive Summary\n"
        f"This document compares {len(results)} model variant(s) using deterministic "
        f"rubric version {versions}. {passed} passed autonomously; {routed} "
        f"{'was' if routed == 1 else 'were'} routed to human-in-the-loop (HITL) review."
    )


def _comparative_analysis(results: Sequence[EvaluationResult], criteria: Sequence[str]) -> str:
    header = ["Model Variant", "Overall Status", "Confidence",
              *(escape_markdown_cell(c) for c in criteria)]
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
            *(_score_cell(result, c) for c in criteria),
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


def _score_cell(result: EvaluationResult, criterion: str) -> str:
    score = result.criterion_scores.get(criterion)
    return "n/a" if score is None else f"{score:.2f}"


def _suggested_improvements(results: Sequence[EvaluationResult], criteria: Sequence[str]) -> str:
    heading = "## Suggested Improvements"
    weak: dict[str, list[str]] = {}
    for result in results:
        for criterion in result.critical_criteria:
            weak.setdefault(criterion, []).append(result.model_name)
    if not weak:
        return f"{heading}\nNo criterion fell to the critical floor for any model."
    lines = [heading]
    for criterion in criteria:
        if criterion in weak:
            models = ", ".join(escape_markdown_cell(m) for m in weak[criterion])
            lines.append(
                f"- **{escape_markdown_cell(criterion)}**: critical failure for {models}; "
                "review prompt guidance."
            )
    return "\n".join(lines)
