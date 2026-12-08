"""Deterministic keyword-based evaluation of agent answers.

ID alias rules (profile-supplied): some systems let an answer quote a
human-facing reference in place of an internal numeric ID. NetSuite, for
example, accepts "Bill 155" for internal record ID 7068. An
:class:`AliasRule` waives *only* missing keywords that are purely numeric
IDs, and only when the answer contains at least as many matches of the
rule's pattern. It never waives non-ID keywords such as amounts or names.
The generic profile defines no rules, so matching is strict.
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


@dataclasses.dataclass(frozen=True)
class AliasRule:
    """Accepts references matching ``pattern`` in place of numeric IDs.

    Attributes:
        pattern: Case-insensitive regex for one alias reference (e.g. ``bill\\s*\\d+``).
        note: Explanation recorded on every evaluation the rule changes.
        label: Short suffix appended to each waived keyword (e.g. ``Bill #``).
    """

    pattern: re.Pattern[str]
    note: str
    label: str = "alias"

    @classmethod
    def compile(cls, pattern: str, note: str, label: str = "alias") -> AliasRule:
        """Builds a rule from a pattern string (matched case-insensitively)."""
        return cls(re.compile(pattern, re.IGNORECASE), note, label)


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
    output: str,
    expected_keywords: Sequence[str],
    *,
    alias_rules: Sequence[AliasRule] = (),
) -> KeywordEvaluation:
    """Checks case-insensitively that every expected keyword appears in ``output``."""
    if not expected_keywords:
        return KeywordEvaluation(passed=True, score=1.0, matched=(), missing=())

    haystack = output.lower()
    matched = [kw for kw in expected_keywords if kw.lower() in haystack]
    missing = [kw for kw in expected_keywords if kw.lower() not in haystack]
    note = ""

    id_like = [kw for kw in missing if kw.strip().isdigit()]
    for rule in alias_rules:
        if id_like and len(rule.pattern.findall(output)) >= len(id_like):
            matched += [f"{kw} (accepted as {rule.label})" for kw in id_like]
            missing = [kw for kw in missing if kw not in id_like]
            note = rule.note
            break

    return KeywordEvaluation(
        passed=not missing,
        score=len(matched) / len(expected_keywords),
        matched=tuple(matched),
        missing=tuple(missing),
        note=note,
    )


def evaluate_replay(
    runs: Sequence[HistoricalRun],
    expected_keywords: Sequence[str],
    *,
    alias_rules: Sequence[AliasRule] = (),
) -> KeywordEvaluation:
    """Aggregates per-run evaluations; passes on a majority of passing runs."""
    if not runs:
        return KeywordEvaluation(
            passed=False, score=0.0, matched=(), missing=tuple(expected_keywords), note="No runs"
        )
    evaluations = [
        evaluate_response(run.answer, expected_keywords, alias_rules=alias_rules)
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
