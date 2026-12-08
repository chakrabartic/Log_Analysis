"""Pure rendering of benchmark results to Markdown and CSV rows."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from typing import Final

from backend.benchmark.keyword_eval import KeywordEvaluation
from backend.benchmark.scenarios import Question
from backend.markdown_utils import escape_cell, fenced

ANSWER_PREVIEW_CHARS: Final = 400
_FORMULA_PREFIXES: Final = ("=", "+", "-", "@", "\t", "\r")


@dataclasses.dataclass(frozen=True)
class ModelOutcome:
    """One model's result on one question."""

    answer: str
    latency_s: float
    evaluation: KeywordEvaluation


@dataclasses.dataclass(frozen=True)
class Scorecard:
    """Aggregate pass rate and latency for one model."""

    passed: int
    total: int
    avg_latency_s: float

    @property
    def pass_pct(self) -> float:
        """Pass rate as a percentage (0 when there are no questions)."""
        return self.passed / self.total * 100 if self.total else 0.0


Results = Mapping[str, Mapping[str, ModelOutcome]]


def compute_scorecards(
    dataset: Sequence[Question], results: Results, models: Sequence[str]
) -> dict[str, Scorecard]:
    """Aggregates per-model pass counts and mean latency over the dataset."""
    scorecards: dict[str, Scorecard] = {}
    total = len(dataset)
    for model in models:
        outcomes = [results[q.question_id][model] for q in dataset]
        passed = sum(o.evaluation.passed for o in outcomes)
        avg = sum(o.latency_s for o in outcomes) / total if total else 0.0
        scorecards[model] = Scorecard(passed=passed, total=total, avg_latency_s=avg)
    return scorecards


def _preview(answer: str) -> str:
    text = answer.strip()
    if len(text) <= ANSWER_PREVIEW_CHARS:
        return text
    return text[:ANSWER_PREVIEW_CHARS] + "..."


def render_markdown(  # pylint: disable=too-many-arguments
    *,
    dataset: Sequence[Question],
    results: Results,
    scorecards: Mapping[str, Scorecard],
    data_dir: str,
    mode_label: str,
    smart_tolerance: bool,
    generated_at: str,
    profile_name: str = "generic",
) -> str:
    """Renders the local evaluation report. Deterministic for fixed inputs."""
    suites = len({q.test_suite for q in dataset})
    tolerance = "Enabled" if smart_tolerance else "Disabled"
    lines = [
        "# Local Evaluation Report",
        f"> **Data Directory:** `{escape_cell(data_dir)}`  ",
        f"> **Profile:** `{escape_cell(profile_name)}`  ",
        f"> **Execution Mode:** {mode_label}  ",
        f"> **Generated:** {generated_at}  ",
        f"> **Total Questions:** {len(dataset)} across {suites} Test Suite(s)\n",
        "## Performance Scorecard\n",
        "| Model | Pass Rate | Avg Latency | Smart Tolerance |",
        "| :--- | :---: | :---: | :---: |",
    ]
    for model, card in scorecards.items():
        lines.append(
            f"| `{escape_cell(model)}` | **{card.passed}/{card.total} ({card.pass_pct:.1f}%)** "
            f"| {card.avg_latency_s:.2f}s | {tolerance} |"
        )

    lines.append("\n## Question Breakdown\n")
    for index, question in enumerate(dataset, 1):
        lines.extend(_render_question(index, question, results, list(scorecards)))
    return "\n".join(lines)


def _render_question(
    index: int, question: Question, results: Results, models: Sequence[str]
) -> list[str]:
    lines = [
        f"### Question {index}: `{escape_cell(question.question_id)}` "
        f"({escape_cell(question.test_suite)})",
        f"> **Prompt:** \"{escape_cell(question.prompt)}\"\n",
    ]
    if question.expected_keywords:
        keywords = escape_cell(", ".join(question.expected_keywords))
        lines.append(f"- **Expected Keywords:** {keywords}")
    for model in models:
        outcome = results[question.question_id][model]
        badge = "✅ PASS" if outcome.evaluation.passed else "❌ FAIL"
        lines.append(f"\n#### Model: `{escape_cell(model)}` — {badge} ({outcome.latency_s:.2f}s)")
        if outcome.evaluation.note:
            lines.append(f"> ℹ️ *{escape_cell(outcome.evaluation.note)}*\n")
        lines.append(fenced(_preview(outcome.answer)))
    lines.append("\n---\n")
    return lines


def csv_safe(value: str) -> str:
    """Neutralizes spreadsheet formula injection (OWASP "CSV injection").

    Scenario files are external input; a prompt beginning with ``=`` would
    otherwise execute as a formula when the CSV is opened in Sheets/Excel.
    """
    return f"'{value}" if value.startswith(_FORMULA_PREFIXES) else value


def render_csv_rows(
    dataset: Sequence[Question], results: Results, models: Sequence[str]
) -> list[list[str]]:
    """Returns the benchmark table (header first) as CSV-ready, injection-safe rows."""
    header = ["Question ID", "Test Suite", "Prompt", "Expected Keywords"]
    for model in models:
        header += [f"{model} Status", f"{model} Avg Latency (s)"]
    rows = [[csv_safe(h) for h in header]]
    for question in dataset:
        row = [question.question_id, question.test_suite, question.prompt,
               ", ".join(question.expected_keywords)]
        for model in models:
            outcome = results[question.question_id][model]
            row += ["PASS" if outcome.evaluation.passed else "FAIL", f"{outcome.latency_s:.2f}"]
        rows.append([csv_safe(cell) for cell in row])
    return rows
