"""Command-line entry point for the local multi-model evaluation harness.

Usage:
    python -m backend.benchmark.cli --data-dir ./Oct1_data
    python -m backend.benchmark.cli --data-dir ./Oct1_data --mock --no-smart-tolerance

CLI fixes relative to the original ``run_model_comparison.py``:
  * ``--smart-tolerance`` and ``--replay-logs`` were ``store_true`` flags with
    ``default=True``, so they could never be turned off. Smart tolerance is
    now a ``--smart-tolerance/--no-smart-tolerance`` toggle. Replay is simply
    the default whenever ``--mock`` isn't given; ``--replay-logs`` is still
    accepted so existing scripts keep working.
  * ``--data-dir`` defaulted to the *script's own directory*
    (``backend/agents``); it now defaults to the current working directory,
    as its help text always claimed.
  * Returns an exit code (non-zero if no scenarios were found) for CI use.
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

from backend.benchmark.keyword_eval import evaluate_replay, evaluate_response
from backend.benchmark.mock_responses import generate_groundtruth_mock
from backend.benchmark.reports import (
    ModelOutcome,
    Results,
    compute_scorecards,
    render_csv_rows,
    render_markdown,
)
from backend.benchmark.scenarios import Question, load_all_scenarios

DEFAULT_MODELS: Final = ("google.gemini-3.5-flash", "google.gemini-3.7-flash",
                         "google.gemini-3.8-flash")
# Placeholder latency reported in --mock mode, which never calls a model.
MOCK_LATENCY_S: Final = 0.55
NO_RUNS_ANSWER: Final = "[No logged runs for this model]"
_RULE: Final = "=" * 80


def build_parser() -> argparse.ArgumentParser:
    """Defines the CLI surface."""
    parser = argparse.ArgumentParser(
        description="Run Ask Oracle test questions across Gemini models locally."
    )
    parser.add_argument("--data-dir", type=Path, default=Path.cwd(),
                        help="Directory containing scenario-* folders (default: cwd).")
    parser.add_argument("--models", nargs="+", default=list(DEFAULT_MODELS),
                        help="Models to evaluate.")
    parser.add_argument("--mock", action="store_true",
                        help="Evaluate synthetic ground-truth answers instead of logged ones.")
    parser.add_argument("--replay-logs", action="store_true",
                        help="Evaluate logged answers (the default unless --mock is set).")
    parser.add_argument("--smart-tolerance", action=argparse.BooleanOptionalAction, default=True,
                        help="Accept bill numbers in place of numeric internal IDs.")
    parser.add_argument("--output-prefix", default="local_oct1_evaluation",
                        help="Prefix for the generated report files.")
    return parser


def evaluate_dataset(
    dataset: Sequence[Question], models: Sequence[str], *, mock: bool, smart_tolerance: bool
) -> dict[str, dict[str, ModelOutcome]]:
    """Evaluates every question for every model. Pure: no I/O."""
    results: dict[str, dict[str, ModelOutcome]] = {}
    for question in dataset:
        per_model: dict[str, ModelOutcome] = {}
        for model in models:
            if mock:
                answer = generate_groundtruth_mock(
                    question.question_id, question.prompt, question.expected_keywords
                )
                evaluation = evaluate_response(
                    answer, question.expected_keywords, smart_tolerance=smart_tolerance
                )
                per_model[model] = ModelOutcome(answer, MOCK_LATENCY_S, evaluation)
                continue
            runs = question.historical_runs.get(model, [])
            evaluation = evaluate_replay(
                runs, question.expected_keywords, smart_tolerance=smart_tolerance
            )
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


def main(argv: Sequence[str] | None = None) -> int:
    """Runs the harness. Returns a process exit code."""
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")

    print(_RULE)
    print("Ask Oracle AI Agent — Local Multi-Model Evaluation Harness")
    print(_RULE)
    print(f"[*] Target Data Directory: {args.data_dir}")

    if not args.data_dir.is_dir():
        print(f"[!] Data directory does not exist: {args.data_dir}", file=sys.stderr)
        return 2
    dataset, scenario_meta = load_all_scenarios(args.data_dir)
    print(f"[+] Loaded {len(dataset)} unique ERP benchmark questions "
          f"from {len(scenario_meta)} scenarios.")
    if not dataset:
        print("[!] No benchmark questions found; nothing to evaluate.", file=sys.stderr)
        return 1

    mode_label = ("Synthetic Mock Simulation" if args.mock
                  else "Log Replay Verification (Real Agent Answers)")
    tolerance = ("Enabled (accepts Bill Numbers for numeric IDs)" if args.smart_tolerance
                 else "Strict Only")
    print(f"[*] Execution Mode: {mode_label}")
    print(f"[*] Smart Tolerance: {tolerance}\n")

    results = evaluate_dataset(dataset, args.models, mock=args.mock,
                               smart_tolerance=args.smart_tolerance)
    _print_progress(dataset, results, args.models)

    scorecards = compute_scorecards(dataset, results, args.models)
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
            smart_tolerance=args.smart_tolerance,
            generated_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        ),
        encoding="utf-8",
    )
    csv_path = Path(f"{args.output_prefix}_benchmark.csv")
    with csv_path.open("w", newline="", encoding="utf-8") as fp:
        csv.writer(fp).writerows(render_csv_rows(dataset, results, args.models))

    print(f"\n[+] Generated Markdown Report: {md_path}")
    print(f"[+] Generated CSV Benchmark:    {csv_path}")
    print(_RULE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
