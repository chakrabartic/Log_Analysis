"""Command-line entry point for the local multi-model evaluation harness.

Usage:
    python -m backend.benchmark.cli --data-dir ./runs
    python -m backend.benchmark.cli --data-dir ./runs --profile netsuite
    python -m backend.benchmark.cli --data-dir ./runs --mock --no-smart-tolerance

Domain behaviour comes from the selected profile: ID alias rules (e.g.
NetSuite bill numbers for record IDs) and ground-truth ``--mock`` answers.
With the default ``generic`` profile, matching is strict and mock answers
are generic.

By default the harness evaluates every model found in the scenarios'
``modelOverrides``; pass ``--models`` to choose a subset.
"""

from __future__ import annotations

import argparse
import csv
import logging
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from backend.benchmark.keyword_eval import AliasRule, evaluate_replay, evaluate_response
from backend.benchmark.mock_responses import MockAnswers, generate_mock_answer
from backend.benchmark.reports import (
    ModelOutcome,
    Results,
    compute_scorecards,
    render_csv_rows,
    render_markdown,
)
from backend.benchmark.scenarios import UNKNOWN_MODEL, Question, ScenarioMeta, load_all_scenarios
from backend.profile import DEFAULT_PROFILE, ProfileError, load_profile

# Placeholder latency reported in --mock mode, which never calls a model.
MOCK_LATENCY_S: Final = 0.55
NO_RUNS_ANSWER: Final = "[No logged runs for this model]"
_RULE: Final = "=" * 80


def build_parser() -> argparse.ArgumentParser:
    """Defines the CLI surface."""
    parser = argparse.ArgumentParser(
        description="Evaluate logged test-harness answers across models, locally."
    )
    parser.add_argument("--data-dir", type=Path, default=Path.cwd(),
                        help="Directory containing scenario-* folders (default: cwd).")
    parser.add_argument("--profile", default=DEFAULT_PROFILE,
                        help="Profile name or directory supplying alias rules and mock answers "
                             f"(default: {DEFAULT_PROFILE}).")
    parser.add_argument("--models", nargs="+", default=None,
                        help="Models to evaluate (default: every model found in the scenarios).")
    parser.add_argument("--mock", action="store_true",
                        help="Evaluate mock answers instead of logged ones.")
    parser.add_argument("--replay-logs", action="store_true",
                        help="Evaluate logged answers (the default unless --mock is set).")
    parser.add_argument("--smart-tolerance", action=argparse.BooleanOptionalAction, default=True,
                        help="Apply the profile's ID alias rules (no effect if it defines none).")
    parser.add_argument("--output-prefix", default="local_evaluation",
                        help="Prefix for the generated report files.")
    return parser


def discover_models(scenario_meta: dict[str, ScenarioMeta]) -> list[str]:
    """Models recorded in the scenarios, sorted, excluding unattributed runs."""
    return sorted({m.model for m in scenario_meta.values()} - {UNKNOWN_MODEL})


def evaluate_dataset(
    dataset: Sequence[Question],
    models: Sequence[str],
    *,
    mock: bool,
    alias_rules: Sequence[AliasRule] = (),
    mock_answers: MockAnswers = (),
) -> dict[str, dict[str, ModelOutcome]]:
    """Evaluates every question for every model. Pure: no I/O."""
    results: dict[str, dict[str, ModelOutcome]] = {}
    for question in dataset:
        per_model: dict[str, ModelOutcome] = {}
        for model in models:
            if mock:
                answer = generate_mock_answer(
                    question.question_id, question.prompt, question.expected_keywords,
                    mock_answers,
                )
                evaluation = evaluate_response(
                    answer, question.expected_keywords, alias_rules=alias_rules
                )
                per_model[model] = ModelOutcome(answer, MOCK_LATENCY_S, evaluation)
                continue
            runs = question.historical_runs.get(model, [])
            evaluation = evaluate_replay(runs, question.expected_keywords, alias_rules=alias_rules)
            answer = runs[0].answer if runs else NO_RUNS_ANSWER
            latency = sum(r.duration_s for r in runs) / len(runs) if runs else 0.0
            per_model[model] = ModelOutcome(answer, latency, evaluation)
        results[question.question_id] = per_model
    return results


def _print_progress(dataset: Sequence[Question], results: Results,
                    models: Sequence[str]) -> None:
    print(f"{'#':<3} {'Question ID':<35} {'Model':<25} {'Status':<6} {'Avg Latency':<12}")
    print("-" * 85)
    for index, question in enumerate(dataset, 1):
        for model in models:
            outcome = results[question.question_id][model]
            status = "PASS" if outcome.evaluation.passed else "FAIL"
            print(f"{index:<3} {question.question_id:<35} {model:<25} {status:<6} "
                  f"{outcome.latency_s:>6.2f}s")


def main(argv: Sequence[str] | None = None) -> int:  # pylint: disable=too-many-locals
    """Runs the harness. Returns a process exit code."""
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")

    try:
        profile = load_profile(args.profile)
    except ProfileError as exc:
        print(f"[!] {exc}", file=sys.stderr)
        return 2

    print(_RULE)
    print(f"{profile.display_name}: Local Multi-Model Evaluation Harness")
    print(_RULE)
    print(f"[*] Target Data Directory: {args.data_dir}")
    print(f"[*] Profile: {profile.name}")

    if not args.data_dir.is_dir():
        print(f"[!] Data directory does not exist: {args.data_dir}", file=sys.stderr)
        return 2
    dataset, scenario_meta = load_all_scenarios(args.data_dir)
    print(f"[+] Loaded {len(dataset)} unique benchmark questions "
          f"from {len(scenario_meta)} scenarios.")
    if not dataset:
        print("[!] No benchmark questions found; nothing to evaluate.", file=sys.stderr)
        return 1
    models = args.models or discover_models(scenario_meta)
    if not models:
        print("[!] No models found in the scenarios' modelOverrides; pass --models.",
              file=sys.stderr)
        return 1

    alias_rules = profile.benchmark.alias_rules if args.smart_tolerance else ()
    mode_label = ("Mock Answer Simulation" if args.mock
                  else "Log Replay Verification (Real Agent Answers)")
    tolerance = (f"Enabled ({len(alias_rules)} alias rule(s) from profile)" if alias_rules
                 else "Strict Only")
    print(f"[*] Models: {', '.join(models)}")
    print(f"[*] Execution Mode: {mode_label}")
    print(f"[*] Smart Tolerance: {tolerance}\n")

    results = evaluate_dataset(dataset, models, mock=args.mock, alias_rules=alias_rules,
                               mock_answers=profile.benchmark.mock_answers)
    _print_progress(dataset, results, models)

    scorecards = compute_scorecards(dataset, results, models)
    print("\n" + "=" * 65 + "\nLOCAL EVALUATION SCORECARD\n" + "=" * 65)
    print(f"{'Model':<26} {'Pass Rate':<18} {'Avg Latency':<12}")
    print("-" * 65)
    for model, card in scorecards.items():
        print(f"{model:<26} {card.passed}/{card.total} ({card.pass_pct:.1f}%)      "
              f"{card.avg_latency_s:>6.2f}s")
    print("=" * 65)

    md_path = Path(f"{args.output_prefix}_report.md")
    md_path.write_text(
        render_markdown(
            dataset=dataset, results=results, scorecards=scorecards,
            data_dir=str(args.data_dir), mode_label=mode_label,
            smart_tolerance=bool(alias_rules), profile_name=profile.name,
            generated_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        ),
        encoding="utf-8",
    )
    csv_path = Path(f"{args.output_prefix}_benchmark.csv")
    with csv_path.open("w", newline="", encoding="utf-8") as fp:
        csv.writer(fp).writerows(render_csv_rows(dataset, results, models))

    print(f"\n[+] Generated Markdown Report: {md_path}")
    print(f"[+] Generated CSV Benchmark:    {csv_path}")
    print(_RULE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
