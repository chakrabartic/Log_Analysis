"""Domain profiles: everything domain-specific about an analysis, as data.

A profile is a directory of JSON files that adapts the domain-neutral engine
to one kind of system, so supporting a new product needs a new folder, not
new code:

    profile.json          name, display name, report title, log format, CLI options
    rubric.json           versioned grading criteria and thresholds
    signatures.json       known failure signatures for crash diagnostics (optional)
    demo_scenario.json    demo log reference, benchmark prompt, fixture outputs/scores
    <log file>            the demo log referenced by demo_scenario.json
    mock_answers.json     ground-truth answers for the CLI's --mock mode (optional)

Profiles ship in ``backend/profiles/<name>/`` and are selected by name. A
directory elsewhere can be loaded by passing a path that contains a path
separator (e.g. ``./profiles/acme``).

Loading is strict and fails fast: unknown keys (usually typos), bad regexes,
off-rubric demo scores and an unparseable demo log all raise
:class:`ProfileError` at startup, never mid-run.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
from collections.abc import Mapping
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any, Final

from backend.agents.deterministic_grader import (
    DEFAULT_CONFIDENCE_THRESHOLD,
    DEFAULT_CRITICAL_FLOOR,
    Criterion,
    DeterministicGrader,
    EvaluationPayload,
    Rubric,
)
from backend.agents.diagnostic_agent import KnownFailureSignature
from backend.agents.log_ingestion_agent import LogFormat, LogFormatSpec, LogIngestionAgent
from backend.benchmark.keyword_eval import AliasRule
from backend.db.telemetry_sink import InMemoryTelemetrySink
from backend.demo import DemoFixture
from backend.pipeline import Scenario

DEFAULT_PROFILE: Final = "generic"
_BUNDLED_PACKAGE: Final = "backend.profiles"
_PROFILE_NAME: Final = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_PLAIN_FILENAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


class ProfileError(ValueError):
    """Raised when a profile can't be found or fails validation."""


@dataclasses.dataclass(frozen=True)
class BenchmarkOptions:
    """Profile-specific behaviour for the offline CLI harness."""

    alias_rules: tuple[AliasRule, ...] = ()
    mock_answers: tuple[tuple[str, str], ...] = ()


@dataclasses.dataclass(frozen=True)
class Profile:  # pylint: disable=too-many-instance-attributes  # flat, validated bundle
    """A validated domain profile."""

    name: str
    display_name: str
    description: str
    report_title: str
    log_format: LogFormatSpec
    rubric: Rubric
    signatures: Mapping[str, KnownFailureSignature]
    demo: DemoFixture
    benchmark: BenchmarkOptions


def available_profiles() -> list[str]:
    """Names of the profiles bundled with the application, sorted."""
    root = resources.files(_BUNDLED_PACKAGE)
    return sorted(
        entry.name for entry in root.iterdir()
        if entry.is_dir() and entry.joinpath("profile.json").is_file()
    )


def load_profile(ref: str = DEFAULT_PROFILE) -> Profile:
    """Loads and validates a profile by bundled name or by directory path.

    Raises:
        ProfileError: If the profile doesn't exist or any file is invalid.
    """
    root = _resolve(ref)
    try:
        return _load(root)
    except ProfileError as exc:
        raise ProfileError(f"Profile {ref!r}: {exc}") from exc
    except (ValueError, KeyError, TypeError, OSError, re.error) as exc:
        raise ProfileError(f"Profile {ref!r} is invalid: {exc}") from exc


def _resolve(ref: str) -> Traversable:
    if os.sep in ref or (os.altsep and os.altsep in ref) or ref.startswith((".", "~")):
        path = Path(ref).expanduser()
        if not path.is_dir():
            raise ProfileError(f"Profile directory not found: {ref}")
        return path
    if not _PROFILE_NAME.fullmatch(ref):
        raise ProfileError(f"Invalid profile name {ref!r}.")
    root = resources.files(_BUNDLED_PACKAGE).joinpath(ref)
    if not root.is_dir() or not root.joinpath("profile.json").is_file():
        raise ProfileError(
            f"Unknown profile {ref!r}. Bundled profiles: {', '.join(available_profiles())}. "
            "Pass a directory path to load a custom profile."
        )
    return root


def _read_json(root: Traversable, filename: str, *, required: bool = True) -> Any:
    entry = root.joinpath(filename)
    if not entry.is_file():
        if required:
            raise ProfileError(f"missing required file {filename}")
        return None
    try:
        return json.loads(entry.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProfileError(f"{filename} is not valid JSON: {exc}") from exc


def _fields(
    data: Any, where: str, *, required: frozenset[str], optional: frozenset[str] = frozenset()
) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ProfileError(f"{where} must be a JSON object.")
    missing = sorted(required - data.keys())
    unknown = sorted(data.keys() - required - optional)
    if missing or unknown:
        raise ProfileError(f"{where}: missing keys {missing}, unknown keys {unknown}.")
    return data


def _text(data: Mapping[str, Any], key: str, where: str) -> str:
    value = data[key]
    if not isinstance(value, str) or not value.strip():
        raise ProfileError(f"{where}.{key} must be a non-empty string.")
    return value


def _load(root: Traversable) -> Profile:
    spec = _fields(
        _read_json(root, "profile.json"), "profile.json",
        required=frozenset({"name", "display_name", "report_title"}),
        optional=frozenset({"description", "log_format", "benchmark"}),
    )
    name = _text(spec, "name", "profile.json")
    if not _PROFILE_NAME.fullmatch(name):
        raise ProfileError(f"profile.json name {name!r} must match {_PROFILE_NAME.pattern}.")
    log_format = _parse_log_format(spec.get("log_format", {}))
    rubric = _parse_rubric(_read_json(root, "rubric.json"))
    return Profile(
        name=name,
        display_name=_text(spec, "display_name", "profile.json"),
        description=str(spec.get("description", "")),
        report_title=_text(spec, "report_title", "profile.json"),
        log_format=log_format,
        rubric=rubric,
        signatures=_parse_signatures(_read_json(root, "signatures.json", required=False) or {}),
        demo=_parse_demo(root, log_format, rubric),
        benchmark=_parse_benchmark(
            spec.get("benchmark", {}), _read_json(root, "mock_answers.json", required=False) or []
        ),
    )


def _parse_log_format(data: Any) -> LogFormatSpec:
    where = "profile.json log_format"
    fields = _fields(data, where, required=frozenset(), optional=frozenset(
        {"format", "message_field", "level_field", "user_visible_field", "text_pattern"}))
    defaults = LogFormatSpec()
    try:
        log_format = LogFormat(fields.get("format", defaults.format.value))
    except ValueError as exc:
        allowed = ", ".join(f.value for f in LogFormat)
        raise ProfileError(f"{where}.format must be one of: {allowed}.") from exc
    pattern = fields.get("text_pattern")
    return LogFormatSpec(
        format=log_format,
        message_field=fields.get("message_field", defaults.message_field),
        level_field=fields.get("level_field", defaults.level_field),
        user_visible_field=fields.get("user_visible_field", defaults.user_visible_field),
        text_pattern=re.compile(pattern) if pattern else defaults.text_pattern,
    )


def _parse_rubric(data: Any) -> Rubric:
    fields = _fields(data, "rubric.json", required=frozenset({"version", "criteria"}),
                     optional=frozenset({"description", "confidence_threshold", "critical_floor"}))
    criteria = fields["criteria"]
    if not isinstance(criteria, list):
        raise ProfileError("rubric.json criteria must be a list.")
    parsed = []
    for i, item in enumerate(criteria):
        entry = _fields(item, f"rubric.json criteria[{i}]", required=frozenset({"name"}),
                        optional=frozenset({"description"}))
        parsed.append(Criterion(entry["name"], str(entry.get("description", ""))))
    return Rubric(
        version=_text(fields, "version", "rubric.json"),
        criteria=tuple(parsed),
        confidence_threshold=fields.get("confidence_threshold", DEFAULT_CONFIDENCE_THRESHOLD),
        critical_floor=fields.get("critical_floor", DEFAULT_CRITICAL_FLOOR),
    )


def _parse_signatures(data: Any) -> dict[str, KnownFailureSignature]:
    if not isinstance(data, dict):
        raise ProfileError("signatures.json must be a JSON object keyed by exception name.")
    signatures = {}
    for exception_name, item in data.items():
        where = f"signatures.json {exception_name!r}"
        entry = _fields(item, where, required=frozenset({"summary", "remediation"}))
        signatures[exception_name] = KnownFailureSignature(
            _text(entry, "summary", where), _text(entry, "remediation", where)
        )
    return signatures


def _parse_demo(root: Traversable, log_format: LogFormatSpec, rubric: Rubric) -> DemoFixture:
    where = "demo_scenario.json"
    data = _fields(_read_json(root, where), where, required=frozenset(
        {"name", "intent", "benchmark_prompt", "log_file", "model_outputs", "criterion_scores"}),
        optional=frozenset({"description"}))
    log_file = _text(data, "log_file", where)
    if not _PLAIN_FILENAME.fullmatch(log_file):
        raise ProfileError(f"{where}.log_file must be a plain file name inside the profile.")
    log_entry = root.joinpath(log_file)
    if not log_entry.is_file():
        raise ProfileError(f"{where}.log_file {log_file!r} not found in the profile.")
    raw_log = log_entry.read_text(encoding="utf-8")
    # The demo log must parse with this profile's own format and field mapping.
    LogIngestionAgent("profile-validation", InMemoryTelemetrySink(),
                      log_format=log_format).parse(raw_log)

    outputs, scores = data["model_outputs"], data["criterion_scores"]
    if not isinstance(outputs, dict) or not isinstance(scores, dict):
        raise ProfileError(f"{where}: model_outputs and criterion_scores must be objects.")
    _validate_demo_outputs(outputs, where)
    _validate_demo_scores(scores, rubric, where)
    return DemoFixture(
        scenario=Scenario(
            name=_text(data, "name", where),
            intent=_text(data, "intent", where),
            benchmark_prompt=_text(data, "benchmark_prompt", where),
            raw_log=raw_log,
        ),
        model_outputs=outputs,
        criterion_scores=scores,
    )


def _validate_demo_outputs(outputs: dict[str, Any], where: str) -> None:
    for model, output in outputs.items():
        entry = _fields(output, f"{where} model_outputs[{model!r}]", required=frozenset({"text"}),
                        optional=frozenset({"total_tokens"}))
        tokens = entry.get("total_tokens")
        if tokens is not None and (isinstance(tokens, bool) or not isinstance(tokens, int)):
            raise ProfileError(f"{where} model_outputs[{model!r}].total_tokens must be an int.")


def _validate_demo_scores(scores: dict[str, Any], rubric: Rubric, where: str) -> None:
    grader = DeterministicGrader(rubric)
    for model, model_scores in scores.items():
        if not isinstance(model_scores, dict):
            raise ProfileError(f"{where} criterion_scores[{model!r}] must be an object.")
        grader.evaluate(EvaluationPayload(model, model_scores))  # validates against the rubric


def _parse_benchmark(data: Any, mock_answers: Any) -> BenchmarkOptions:
    fields = _fields(data, "profile.json benchmark", required=frozenset(),
                     optional=frozenset({"alias_rules"}))
    rules = []
    for i, item in enumerate(fields.get("alias_rules", [])):
        where = f"profile.json benchmark.alias_rules[{i}]"
        entry = _fields(item, where, required=frozenset({"pattern", "note"}),
                        optional=frozenset({"label"}))
        rules.append(AliasRule.compile(
            _text(entry, "pattern", where), _text(entry, "note", where),
            str(entry.get("label", "alias")),
        ))
    if not isinstance(mock_answers, list):
        raise ProfileError("mock_answers.json must be a list.")
    answers = []
    for i, item in enumerate(mock_answers):
        where = f"mock_answers.json[{i}]"
        entry = _fields(item, where, required=frozenset({"pattern", "answer"}))
        answers.append((_text(entry, "pattern", where), _text(entry, "answer", where)))
    return BenchmarkOptions(alias_rules=tuple(rules), mock_answers=tuple(answers))
