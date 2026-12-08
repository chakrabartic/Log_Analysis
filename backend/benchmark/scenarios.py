"""Discovers ``scenario-*`` directories and builds the evaluation dataset.

Input contract (any test harness that writes this layout can be evaluated):
``scenario-*/config.json`` (questions, expectations, model overrides) and
``scenario-*/test_full_log.json`` (logged runs) are required;
``metadata.json`` (suite display name) and ``llm_judge_presets.json``
(rubric text for criterion presets) are optional.

Fixes relative to the original ``load_all_scenarios``:
  * Model attribution is deterministic. The original took
    ``list(set(models))[0]``, and Python randomizes string hashing per
    process, so a scenario configured with several models could be
    attributed to a different model on every run.
  * ``metadata.json`` and ``llm_judge_presets.json`` are optional, as the
    code's own fallbacks intended. A missing metadata file used to drop the
    whole scenario through a broad ``except``.
  * Malformed questions are skipped with a warning instead of crashing the
    entire run with a ``KeyError``.
  * The run date comes from the timestamp instead of two hardcoded dates.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

logger = logging.getLogger(__name__)

SCENARIO_PREFIX: Final = "scenario-"
UNKNOWN_MODEL: Final = "unknown"
_ISO_DATE: Final = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclasses.dataclass(frozen=True)
class HistoricalRun:
    """One logged agent answer for a question."""

    scenario_id: str
    date: str
    iteration: int | None
    passed: bool
    duration_s: float
    ttft_s: float
    tokens_total: int
    answer: str


@dataclasses.dataclass
class Question:
    """A benchmark question plus every logged run of it, grouped by model."""

    question_id: str
    prompt: str
    test_suite: str
    expected_keywords: list[str]
    expected_metric_ids: list[str]
    criteria: list[str]
    rubrics: list[str]
    historical_runs: dict[str, list[HistoricalRun]] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class ScenarioMeta:
    """Summary metadata for one scenario directory."""

    scenario_id: str
    display_name: str
    model: str
    date: str
    timestamp: str


def _read_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as fp:
        return json.load(fp)


def _read_optional_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return _read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Ignoring unreadable optional file %s: %s", path, exc)
        return default


def _date_tag(timestamp: str) -> str:
    match = _ISO_DATE.match(timestamp)
    return match.group(0) if match else "unknown"


def _resolve_model(scenario_id: str, config: Mapping[str, Any]) -> str:
    overrides = config.get("configurationParameters", {}).get("modelOverrides", {})
    models = sorted({m.strip() for m in overrides.values() if isinstance(m, str) and m.strip()})
    if len(models) > 1:
        logger.warning("%s overrides several models %s; attributing to %s",
                       scenario_id, models, models[0])
    return models[0] if models else UNKNOWN_MODEL


def _parse_question(raw: Mapping[str, Any], suite: str,
                    presets: Mapping[str, Any]) -> Question:
    keywords: list[str] = []
    metric_ids: list[str] = []
    criteria: list[str] = []
    rubrics: list[str] = []
    for expectation in raw.get("expectations", []):
        params = expectation.get("params", {})
        keywords.extend(params.get("expectedKeywords", []))
        metric_ids.extend(params.get("expectedMetricIds", []))
        criterion = params.get("expectedCriterion", {})
        if "definition" in criterion:
            criteria.append(criterion["definition"])
        if "preset" in criterion:
            preset = criterion["preset"]
            rubrics.append(f"{preset}: {presets.get(preset, preset)}")
    return Question(
        question_id=raw["id"],
        prompt=raw["question"],
        test_suite=suite,
        expected_keywords=keywords,
        expected_metric_ids=metric_ids,
        criteria=criteria,
        rubrics=rubrics,
    )


def _parse_run(raw: Mapping[str, Any], scenario_id: str, date: str) -> HistoricalRun:
    calls = raw.get("tokenUsage", {}).get("calls", [])
    return HistoricalRun(
        scenario_id=scenario_id,
        date=date,
        iteration=raw.get("iterationNum"),
        passed=bool(raw.get("passed", False)),
        duration_s=(raw.get("durationToAnswer") or 0) / 1000,
        ttft_s=(raw.get("durationToTtft") or 0) / 1000,
        tokens_total=sum(call.get("totalTokens", 0) for call in calls),
        answer=raw.get("answer") or "",
    )


def load_all_scenarios(data_dir: Path) -> tuple[list[Question], dict[str, ScenarioMeta]]:
    """Builds the de-duplicated question set and per-scenario metadata.

    A question's definition comes from the first scenario (in sorted order)
    that declares it; runs from every scenario are attached to it.
    """
    scenario_dirs = sorted(
        p for p in data_dir.iterdir() if p.is_dir() and p.name.startswith(SCENARIO_PREFIX)
    )
    logger.info("Discovered %d scenario folders in %s", len(scenario_dirs), data_dir)

    questions: dict[str, Question] = {}
    metadata: dict[str, ScenarioMeta] = {}
    for scenario_dir in scenario_dirs:
        meta = _load_scenario(scenario_dir, questions)
        if meta is not None:
            metadata[meta.scenario_id] = meta
    return list(questions.values()), metadata


def _load_scenario(scenario_dir: Path, questions: dict[str, Question]) -> ScenarioMeta | None:
    scenario_id = scenario_dir.name
    try:
        config = _read_json(scenario_dir / "config.json")
        logs: Sequence[Mapping[str, Any]] = _read_json(scenario_dir / "test_full_log.json")
    except FileNotFoundError:
        logger.info("Skipping %s: config.json or test_full_log.json missing", scenario_id)
        return None
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Skipping %s: unreadable required file: %s", scenario_id, exc)
        return None

    meta_json = _read_optional_json(scenario_dir / "metadata.json", {})
    presets = _read_optional_json(scenario_dir / "llm_judge_presets.json", {})
    display_name = meta_json.get("test", {}).get("displayName", scenario_id)
    model = _resolve_model(scenario_id, config)
    timestamp = config.get("timestamp", "")
    date = _date_tag(timestamp)

    _index_questions(scenario_id, config.get("test_script", []), display_name, presets, questions)
    _attach_runs(scenario_id, logs, model, date, questions)
    return ScenarioMeta(scenario_id, display_name, model, date, timestamp)


def _index_questions(
    scenario_id: str,
    raw_questions: Sequence[Mapping[str, Any]],
    suite: str,
    presets: Mapping[str, Any],
    questions: dict[str, Question],
) -> None:
    for raw_question in raw_questions:
        try:
            question = _parse_question(raw_question, suite, presets)
        except (KeyError, TypeError, AttributeError) as exc:
            logger.warning("Skipping malformed question in %s: %r", scenario_id, exc)
            continue
        questions.setdefault(question.question_id, question)


def _attach_runs(
    scenario_id: str,
    logs: Sequence[Mapping[str, Any]],
    model: str,
    date: str,
    questions: dict[str, Question],
) -> None:
    for raw_run in logs:
        question_id = raw_run.get("questionId")
        if question_id in questions:
            run = _parse_run(raw_run, scenario_id, date)
            questions[question_id].historical_runs.setdefault(model, []).append(run)
