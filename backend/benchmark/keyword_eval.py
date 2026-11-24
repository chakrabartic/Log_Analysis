"""Deterministic keyword-based evaluation of agent answers.

Correctness fix ("smart tolerance"): the original accepted *every* missing
keyword as soon as the answer contained as many "Bill N" mentions as there
were missing keywords. An answer that omitted the dollar total but mentioned
one bill number therefore passed. Tolerance now applies only to missing
keywords that are numeric record IDs, the case it was designed for (bill
numbers quoted in place of internal IDs).
"""

from __future__ import annotations

import dataclasses
import math
import re
from collections.abc import Sequence
from typing import Final

from backend.benchmark.scenarios import HistoricalRun

# A replayed question passes if at least this fraction of its logged runs pass.
REPLAY_PASS_FRACTION: Final = 0.5
_BILL_REFERENCE: Final = re.compile(r"bill\s*\d+")
TOLERANCE_NOTE: Final = "Smart tolerance: accepted bill numbers in lieu of internal IDs"


@dataclasses.dataclass(frozen=True)
class KeywordEvaluation:
    """Outcome of checking one answer (or an aggregate of replayed answers)."""

    passed: bool
    score: float
    matched: tuple[str, ...]
    missing: tuple[str, ...]
    note: str = ""
    run_passes: int | None = None
    run_total: int | None = None


def evaluate_response(
    output: str, expected_keywords: Sequence[str], *, smart_tolerance: bool = True
) -> KeywordEvaluation:
    """Checks case-insensitively that every expected keyword appears in ``output``."""
    if not expected_keywords:
        return KeywordEvaluation(passed=True, score=1.0, matched=(), missing=())

    haystack = output.lower()
    matched = [kw for kw in expected_keywords if kw.lower() in haystack]
    missing = [kw for kw in expected_keywords if kw.lower() not in haystack]
    note = ""

    if missing and smart_tolerance:
        id_like = [kw for kw in missing if kw.strip().isdigit()]
        if id_like and len(_BILL_REFERENCE.findall(haystack)) >= len(id_like):
            matched += [f"{kw} (accepted as Bill #)" for kw in id_like]
            missing = [kw for kw in missing if kw not in id_like]
            note = TOLERANCE_NOTE

    return KeywordEvaluation(
        passed=not missing,
        score=len(matched) / len(expected_keywords),
        matched=tuple(matched),
        missing=tuple(missing),
        note=note,
    )


def evaluate_replay(
    runs: Sequence[HistoricalRun], expected_keywords: Sequence[str], *, smart_tolerance: bool
) -> KeywordEvaluation:
    """Aggregates per-run evaluations; passes on a majority of passing runs."""
    if not runs:
        return KeywordEvaluation(
            passed=False, score=0.0, matched=(), missing=tuple(expected_keywords), note="No runs"
        )
    evaluations = [
        evaluate_response(run.answer, expected_keywords, smart_tolerance=smart_tolerance)
        for run in runs
    ]
    passes = sum(e.passed for e in evaluations)
    first = evaluations[0]
    return KeywordEvaluation(
        passed=passes / len(runs) >= REPLAY_PASS_FRACTION,
        score=math.fsum(e.score for e in evaluations) / len(evaluations),
        matched=first.matched,
        missing=first.missing,
        note=first.note,
        run_passes=passes,
        run_total=len(runs),
    )
