"""Tests for domain profiles: bundled profiles, custom directories and strict validation."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from backend.agents.log_ingestion_agent import LogFormat
from backend.config import DEFAULT_MODELS
from backend.profile import ProfileError, available_profiles, load_profile

BUNDLED = Path(str(resources.files("backend.profiles")))

Editor = Callable[[str, Callable[[Any], Any]], Path]


@pytest.fixture
def custom_profile(tmp_path: Path) -> Editor:
    """Copies the generic profile to tmp_path and lets a test edit one JSON file."""
    root = tmp_path / "custom"
    shutil.copytree(BUNDLED / "generic", root)

    def edit(filename: str, change: Callable[[Any], Any]) -> Path:
        path = root / filename
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(change(data)), encoding="utf-8")
        return root

    return edit


def _with(data: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return data | changes


class TestBundledProfiles:
    """The shipped profiles load, validate and cover the default model roster."""

    def test_available_profiles(self) -> None:
        assert available_profiles() == ["generic", "netsuite"]

    @pytest.mark.parametrize("name", ["generic", "netsuite"])
    def test_demo_covers_default_roster(self, name: str) -> None:
        demo = load_profile(name).demo

        assert set(demo.model_outputs) == set(DEFAULT_MODELS)
        assert set(demo.criterion_scores) == set(DEFAULT_MODELS)
        assert demo.scenario.raw_log.strip()

    def test_generic_profile_is_domain_neutral(self) -> None:
        profile = load_profile("generic")
        text = json.dumps({
            "display": profile.display_name, "title": profile.report_title,
            "scenario": profile.demo.scenario.benchmark_prompt,
            "criteria": profile.rubric.criterion_names,
        }).lower()

        assert "netsuite" not in text
        assert profile.log_format.format is LogFormat.AUTO
        assert profile.benchmark.alias_rules == ()
        assert profile.benchmark.mock_answers == ()

    def test_netsuite_profile_preserves_previous_behaviour(self) -> None:
        profile = load_profile("netsuite")

        assert profile.report_title == "Gemini Model Performance Analysis on NetSuite Scenarios"
        assert profile.rubric.version == "2026.11.0"
        assert profile.rubric.criterion_names == (
            "answerRelevance", "plannerPlanEffectiveness", "plannerExecutionTrajectory",
            "partialResultCommunication", "notAvailableHandling",
        )
        assert profile.log_format.format is LogFormat.JSON_ARRAY
        assert profile.log_format.user_visible_field == "answer"
        assert profile.benchmark.alias_rules[0].pattern.search("see Bill 155")
        assert len(profile.benchmark.mock_answers) == 9
        assert "NetSuite router" in profile.signatures["IllegalStateException"].summary


class TestResolution:
    """Profiles resolve by bundled name or by directory path."""

    def test_loads_custom_directory(self, custom_profile: Editor) -> None:
        root = custom_profile("profile.json", lambda d: _with(d, name="acme"))

        assert load_profile(str(root)).name == "acme"

    @pytest.mark.parametrize("ref", ["does-not-exist", "UPPER", "../etc"])
    def test_unknown_or_unsafe_names_fail(self, ref: str) -> None:
        with pytest.raises(ProfileError):
            load_profile(ref)

    def test_missing_directory_fails(self, tmp_path: Path) -> None:
        with pytest.raises(ProfileError, match="not found"):
            load_profile(str(tmp_path / "nope"))

    def test_error_lists_bundled_profiles(self) -> None:
        with pytest.raises(ProfileError, match="generic, netsuite"):
            load_profile("acme")


class TestValidation:
    """Every profile defect fails at load time, never mid-run."""

    @pytest.mark.parametrize(
        ("filename", "change", "message"),
        [
            ("profile.json", lambda d: _with(d, titel="typo"), r"unknown keys \['titel'\]"),
            ("profile.json", lambda d: {k: v for k, v in d.items() if k != "report_title"},
             r"missing keys \['report_title'\]"),
            ("profile.json", lambda d: _with(d, name="Bad Name"), "must match"),
            ("profile.json", lambda d: _with(d, display_name=""), "non-empty string"),
            ("profile.json", lambda d: _with(d, log_format={"format": "xml"}),
             "format must be one of"),
            ("profile.json", lambda d: _with(d, log_format={"text_pattern": "("}), "invalid"),
            ("profile.json", lambda d: _with(d, benchmark={"alias_rules": [{"pattern": "x"}]}),
             r"missing keys \['note'\]"),
            ("rubric.json", lambda d: _with(d, criteria=[]), "at least one criterion"),
            ("rubric.json", lambda d: _with(d, critical_floor=0.9), "strictly below"),
            ("rubric.json", lambda d: _with(d, criteria="not-a-list"), "must be a list"),
            ("signatures.json", lambda d: {"X": {"summary": "s"}},
             r"missing keys \['remediation'\]"),
            ("signatures.json", lambda d: ["not", "an", "object"], "keyed by exception name"),
            ("demo_scenario.json", lambda d: _with(d, log_file="../profile.json"),
             "plain file name"),
            ("demo_scenario.json", lambda d: _with(d, log_file="missing.jsonl"), "not found"),
            ("demo_scenario.json",
             lambda d: _with(d, criterion_scores={"m": {"answerRelevance": 0.5}}),
             "Criterion mismatch"),
            ("demo_scenario.json",
             lambda d: _with(d, model_outputs={"m": {"text": "t", "total_tokens": "many"}}),
             "must be an int"),
            ("profile.json", lambda d: ["not", "an", "object"], "must be a JSON object"),
            ("demo_scenario.json", lambda d: _with(d, model_outputs=[]), "must be objects"),
            ("demo_scenario.json", lambda d: _with(d, criterion_scores={"m": [0.5]}),
             r"criterion_scores\['m'\] must be an object"),
        ],
    )
    def test_rejects_invalid_profiles(
        self, custom_profile: Editor, filename: str, change: Callable[[Any], Any], message: str
    ) -> None:
        root = custom_profile(filename, change)

        with pytest.raises(ProfileError, match=message):
            load_profile(str(root))

    def test_demo_log_must_parse_with_the_profile_format(self, custom_profile: Editor) -> None:
        root = custom_profile("profile.json",
                              lambda d: _with(d, log_format={"format": "json_array"}))

        with pytest.raises(ProfileError, match="Expected a JSON array|Invalid JSON"):
            load_profile(str(root))  # the generic demo log is JSON Lines

    def test_missing_required_file(self, custom_profile: Editor) -> None:
        root = custom_profile("profile.json", lambda d: d)
        (root / "rubric.json").unlink()

        with pytest.raises(ProfileError, match="missing required file rubric.json"):
            load_profile(str(root))

    def test_invalid_json_file(self, custom_profile: Editor) -> None:
        root = custom_profile("profile.json", lambda d: d)
        (root / "rubric.json").write_text("{not json", encoding="utf-8")

        with pytest.raises(ProfileError, match="rubric.json is not valid JSON"):
            load_profile(str(root))

    def test_optional_files_may_be_absent(self, custom_profile: Editor) -> None:
        root = custom_profile("profile.json", lambda d: d)
        (root / "signatures.json").unlink()

        assert load_profile(str(root)).signatures == {}

    def test_mock_answers_are_validated(self, custom_profile: Editor) -> None:
        root = custom_profile("profile.json", lambda d: d)
        (root / "mock_answers.json").write_text('{"not": "a list"}', encoding="utf-8")

        with pytest.raises(ProfileError, match="must be a list"):
            load_profile(str(root))
