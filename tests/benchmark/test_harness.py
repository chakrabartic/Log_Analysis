"""Tests for the offline benchmark harness (scenario loading, evaluation, CLI)."""

from __future__ import annotations

import csv
import json
import runpy
import sys
from pathlib import Path
from typing import Any

import pytest

from backend.benchmark import cli
from backend.benchmark.keyword_eval import AliasRule, evaluate_replay, evaluate_response
from backend.benchmark.mock_responses import generate_mock_answer
from backend.benchmark.reports import compute_scorecards, render_markdown
from backend.benchmark.scenarios import HistoricalRun, load_all_scenarios
from backend.profile import load_profile

NETSUITE = load_profile("netsuite").benchmark
BILL_RULES = NETSUITE.alias_rules

MODEL = "google.gemini-3.8-flash"


def write_scenario(  # pylint: disable=too-many-arguments
    root: Path,
    name: str,
    *,
    questions: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    models: dict[str, str] | None = None,
    metadata: dict[str, Any] | None = None,
    timestamp: str = "2026-10-01T12:00:00Z",
) -> Path:
    directory = root / name
    directory.mkdir()
    config = {
        "timestamp": timestamp,
        "configurationParameters": {"modelOverrides": models or {"planner": MODEL}},
        "test_script": questions,
    }
    (directory / "config.json").write_text(json.dumps(config))
    (directory / "test_full_log.json").write_text(json.dumps(runs))
    if metadata is not None:
        (directory / "metadata.json").write_text(json.dumps(metadata))
    return directory


def question(qid: str, keywords: list[str], preset: str | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {"expectedKeywords": keywords}
    if preset:
        params["expectedCriterion"] = {"preset": preset, "definition": "be correct"}
    return {"id": qid, "question": f"Prompt for {qid}?", "expectations": [{"params": params}]}


def read_csv(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as fp:
        return list(csv.reader(fp))


def run_entry(qid: str, answer: str, duration_ms: int = 2000) -> dict[str, Any]:
    return {"questionId": qid, "iterationNum": 1, "answer": answer, "passed": True,
            "durationToAnswer": duration_ms, "tokenUsage": {"calls": [{"totalTokens": 10}]}}


class TestScenarioLoading:
    """Discovery, attribution and robustness."""

    def test_loads_questions_and_attaches_runs(self, tmp_path: Path) -> None:
        write_scenario(tmp_path, "scenario-a", questions=[question("q1", ["7068"], "rubric1")],
                       runs=[run_entry("q1", "Bill 155 (7068)")],
                       metadata={"test": {"displayName": "Suite A"}})
        (tmp_path / "scenario-a" / "llm_judge_presets.json").write_text('{"rubric1": "R"}')

        dataset, meta = load_all_scenarios(tmp_path)

        assert [q.question_id for q in dataset] == ["q1"]
        q1 = dataset[0]
        assert q1.test_suite == "Suite A"
        assert q1.rubrics == ["rubric1: R"]
        assert q1.historical_runs[MODEL][0].tokens_total == 10
        assert q1.historical_runs[MODEL][0].duration_s == 2.0
        assert meta["scenario-a"].date == "2026-10-01"

    def test_missing_metadata_no_longer_drops_scenario(self, tmp_path: Path) -> None:
        write_scenario(tmp_path, "scenario-a", questions=[question("q1", [])], runs=[])

        dataset, meta = load_all_scenarios(tmp_path)

        assert meta["scenario-a"].display_name == "scenario-a"
        assert len(dataset) == 1

    def test_model_attribution_is_deterministic(self, tmp_path: Path) -> None:
        write_scenario(tmp_path, "scenario-a", questions=[question("q1", [])], runs=[],
                       models={"x": "model-b", "y": "model-a"})

        assert load_all_scenarios(tmp_path)[1]["scenario-a"].model == "model-a"

    def test_skips_incomplete_corrupt_and_malformed_inputs(self, tmp_path: Path) -> None:
        write_scenario(tmp_path, "scenario-good",
                       questions=[{"question": "no id"}, question("q1", [])], runs=[])
        (tmp_path / "scenario-empty").mkdir()
        corrupt = write_scenario(tmp_path, "scenario-corrupt", questions=[], runs=[])
        (corrupt / "config.json").write_text("{not json")
        (tmp_path / "scenario-good" / "llm_judge_presets.json").write_text("{bad")
        (tmp_path / "not-a-scenario").mkdir()

        dataset, meta = load_all_scenarios(tmp_path)

        assert list(meta) == ["scenario-good"]
        assert [q.question_id for q in dataset] == ["q1"]

    def test_unparseable_timestamp_is_tagged_unknown(self, tmp_path: Path) -> None:
        write_scenario(tmp_path, "scenario-a", questions=[], runs=[], timestamp="yesterday")

        assert load_all_scenarios(tmp_path)[1]["scenario-a"].date == "unknown"


class TestKeywordEvaluation:
    """Strict by default; alias rules (e.g. NetSuite bill numbers) only waive numeric IDs."""

    def test_all_keywords_present(self) -> None:
        result = evaluate_response("Total is $11,874.90 USD", ["$11,874.90", "usd"])

        assert result.passed and result.score == 1.0

    def test_no_keywords_always_passes(self) -> None:
        assert evaluate_response("anything", []).passed

    def test_bill_numbers_accepted_for_numeric_ids(self) -> None:
        result = evaluate_response("Bill 155, Bill 156", ["7068", "7070"], alias_rules=BILL_RULES)

        assert result.passed
        assert result.note == "Smart tolerance: accepted bill numbers in lieu of internal IDs"
        assert result.matched == ("7068 (accepted as Bill #)", "7070 (accepted as Bill #)")

    def test_matching_is_strict_without_alias_rules(self) -> None:
        assert not evaluate_response("Bill 155, Bill 156", ["7068", "7070"]).passed

    def test_custom_alias_rule(self) -> None:
        rule = AliasRule.compile(r"ticket\s*#\d+", "accepted ticket numbers", "ticket")

        result = evaluate_response("See ticket #12", ["4401"], alias_rules=[rule])

        assert result.passed and result.note == "accepted ticket numbers"

    def test_tolerance_never_waives_non_id_keywords(self) -> None:
        # Regression: one "Bill N" mention used to waive the missing dollar total.
        result = evaluate_response("See bill 1 for details", ["$11,874.90"],
                                   alias_rules=BILL_RULES)

        assert not result.passed
        assert result.missing == ("$11,874.90",)

    def test_too_few_alias_references_do_not_waive(self) -> None:
        assert not evaluate_response("Bill 155", ["7068", "7070"], alias_rules=BILL_RULES).passed

    def test_replay_majority_rule(self) -> None:
        def make(answer: str) -> HistoricalRun:
            return HistoricalRun("s", "d", 1, True, 1.0, 0.1, 5, answer)

        result = evaluate_replay([make("has kw"), make("nope"), make("kw again")], ["kw"])

        assert result.passed and result.run_passes == 2 and result.run_total == 3
        assert result.score == pytest.approx(2 / 3)

    def test_replay_without_runs_fails(self) -> None:
        result = evaluate_replay([], ["kw"])

        assert not result.passed and result.note == "No runs"


class TestMockResponses:
    """Profile-supplied mock answers, with a generic fallback; both carry the keywords."""

    @pytest.mark.parametrize("pattern", [p for p, _ in NETSUITE.mock_answers])
    def test_profile_answers(self, pattern: str) -> None:
        answer = generate_mock_answer(f"suite_{pattern}_x", "prompt", ["kw1", "kw2"],
                                      NETSUITE.mock_answers)

        assert answer.endswith("kw1, kw2")
        assert not answer.startswith("Mock answer for prompt")

    def test_fallback_truncates_prompt(self) -> None:
        answer = generate_mock_answer("unknown", "p" * 100, ["kw"])

        assert f"'{'p' * 60}...'" in answer


class TestReports:
    """Rendering is deterministic and safe."""

    def test_markdown_counts_actual_suites_and_fences_answers(self, tmp_path: Path) -> None:
        write_scenario(tmp_path, "scenario-a", questions=[question("q1", ["kw"])],
                       runs=[run_entry("q1", "kw ``` breakout attempt")])
        dataset, _ = load_all_scenarios(tmp_path)
        results = cli.evaluate_dataset(dataset, [MODEL], mock=False)

        markdown = render_markdown(
            dataset=dataset, results=results,
            scorecards=compute_scorecards(dataset, results, [MODEL]),
            data_dir="d", mode_label="m", smart_tolerance=False, generated_at="T",
            profile_name="netsuite",
        )

        assert "across 1 Test Suite(s)" in markdown
        assert "> **Profile:** `netsuite`" in markdown
        assert "````text" in markdown

    def test_scorecard_with_empty_dataset(self) -> None:
        assert compute_scorecards([], {}, [MODEL])[MODEL].pass_pct == 0.0


class TestCli:
    """End-to-end CLI runs against a temporary scenario tree."""

    @pytest.fixture
    def data_dir(self, tmp_path: Path) -> Path:
        root = tmp_path / "data"
        root.mkdir()
        write_scenario(root, "scenario-a",
                       questions=[question("vendor-payment-total", ["$11,874.90"]),
                                  question("q-untested", ["kw"])],
                       runs=[run_entry("vendor-payment-total", "It is $11,874.90", 3000)])
        return root

    def test_replay_run_writes_reports(self, data_dir: Path, tmp_path: Path,
                                       monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(tmp_path)

        code = cli.main(["--data-dir", str(data_dir), "--models", MODEL, "--output-prefix", "o"])

        assert code == 0
        rows = read_csv(tmp_path / "o_benchmark.csv")
        assert rows[0][-2:] == [f"{MODEL} Status", f"{MODEL} Avg Latency (s)"]
        assert rows[1][-2:] == ["PASS", "3.00"]
        assert rows[2][-2:] == ["FAIL", "0.00"]  # no logged runs for this question
        report = (tmp_path / "o_report.md").read_text(encoding="utf-8")
        assert report.count("*No runs*") == 1  # disclosed for the untested question only

    def test_mock_run_passes_everything(self, data_dir: Path, tmp_path: Path,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(tmp_path)

        assert cli.main(["--data-dir", str(data_dir), "--mock", "--no-smart-tolerance",
                         "--output-prefix", "m"]) == 0
        rows = read_csv(tmp_path / "m_benchmark.csv")
        assert all(cell == "PASS" for row in rows[1:] for cell in row[4::2])

    def test_models_default_to_those_found_in_the_data(
        self, data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.chdir(tmp_path)

        assert cli.main(["--data-dir", str(data_dir), "--output-prefix", "auto"]) == 0

        assert f"[*] Models: {MODEL}" in capsys.readouterr().out

    def test_profile_alias_rules_apply_only_with_that_profile(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        root = tmp_path / "bills"
        root.mkdir()
        write_scenario(root, "scenario-a", questions=[question("q-bills", ["7068"])],
                       runs=[run_entry("q-bills", "Bill 155")])

        def verdict(*flags: str) -> str:
            assert cli.main(["--data-dir", str(root), "--output-prefix", "v", *flags]) == 0
            return read_csv(tmp_path / "v_benchmark.csv")[1][-2]

        assert verdict() == "FAIL"  # generic profile: strict
        assert verdict("--profile", "netsuite") == "PASS"
        assert verdict("--profile", "netsuite", "--no-smart-tolerance") == "FAIL"

    def test_invalid_profile_and_missing_models_return_error_codes(
        self, data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert cli.main(["--data-dir", str(data_dir), "--profile", "nope"]) == 2
        bare = tmp_path / "bare"
        bare.mkdir()
        # Blank model names don't count as models.
        write_scenario(bare, "scenario-a", questions=[question("q", [])], runs=[],
                       models={"planner": "  "})
        assert cli.main(["--data-dir", str(bare)]) == 1
        assert not list(tmp_path.glob("*_report.md"))  # nothing written on error

    def test_smart_tolerance_flag_can_be_turned_off(self) -> None:
        # Regression: store_true + default=True made this impossible before.
        assert cli.build_parser().parse_args(["--no-smart-tolerance"]).smart_tolerance is False

    def test_missing_or_empty_data_dir_returns_error_codes(self, tmp_path: Path) -> None:
        assert cli.main(["--data-dir", str(tmp_path / "missing")]) == 2
        assert cli.main(["--data-dir", str(tmp_path)]) == 1

    def test_legacy_entry_point_still_works(self, data_dir: Path, tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "argv", ["run_model_comparison.py", "--data-dir",
                                          str(data_dir), "--output-prefix", "legacy"])

        with pytest.raises(SystemExit) as excinfo:
            runpy.run_module("backend.agents.run_model_comparison", run_name="__main__")

        assert excinfo.value.code == 0
        assert (tmp_path / "legacy_report.md").exists()
