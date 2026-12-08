"""The forensic benchmarking pipeline (supervisor / hub-and-spoke orchestrator).

Domain-neutral: everything domain-specific (log format, rubric, failure
signatures, report title) is injected through the agents, which the
composition root builds from the active profile. The pipeline runs the real
agents in phase order and derives every frame from their actual outputs:

    1. Ingestion    -> LogIngestionAgent      (citable spans)
    2. Model reruns -> ModelRunnerAgent       (parallel, isolated, timed)
    3. Diagnostics  -> DiagnosticAgent        (grounded RCA)
    4. Scoring      -> DeterministicGrader    (symbolic layer, zero LLM calls)
    5. Reporting    -> ReportingAgent         (master report)

Phase gates: a phase failure emits a structured ``onError`` frame and a
terminal ``onRunComplete(FAILED)``, so a run can't end silently half-done
(the spec's "no orphaned runs" requirement). Unexpected exceptions are
logged server-side with a stack trace and shown to the user generically, so
internals never leak to the client.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from typing import Final, Protocol

from backend.agents.deterministic_grader import (
    DeterministicGrader,
    EvaluationPayload,
    EvaluationResult,
)
from backend.agents.diagnostic_agent import DiagnosticAgent, DiagnosticReport
from backend.agents.log_ingestion_agent import LogIngestionAgent, LogValidationError
from backend.agents.model_runner_agent import ModelRunnerAgent, ModelRunResult, RunStatus
from backend.agents.reporting_agent import ReportingAgent
from backend.db.telemetry_sink import TelemetryWriteError
from backend.streaming.protocol import (
    AgentDelegation,
    AgentThought,
    Frame,
    PipelineError,
    RunComplete,
    ToolCall,
    UiComponentDelivery,
    card,
    table,
    tabs,
)
from backend.telemetry import TelemetrySpan

logger = logging.getLogger(__name__)

ORCHESTRATOR: Final = "Forensic_Orchestrator_Agent"
INGESTION: Final = "Log_Ingestion_Agent"
RUNNER: Final = "Model_Runner_Agent"
DIAGNOSTIC: Final = "Diagnostic_Agent"
SCORER: Final = "Deterministic_Scoring_Agent"
REPORTER: Final = "Reporting_Agent"

_CONTEXT_SPAN_LIMIT: Final = 200


class CriterionJudge(Protocol):
    """Produces per-criterion scores in [0, 1] for one model output.

    This is the neural/symbolic seam: a judge may be model-backed, but its
    scores are only *inputs* to the deterministic grader, which alone decides
    confidence and pass/fail.
    """

    def score(self, model_name: str, output: str) -> Mapping[str, float]:
        """Returns scores keyed by the active rubric's criterion names."""


@dataclasses.dataclass(frozen=True)
class Scenario:
    """The log to analyse and the prompt every model receives.

    Attributes:
        name: Human-readable label.
        intent: Default intent shown when a run starts (e.g. the UI button's prompt).
        benchmark_prompt: The identical task sent to every model.
        raw_log: The log content, in any format the ingestion agent accepts.
    """

    name: str
    intent: str
    benchmark_prompt: str
    raw_log: str


@dataclasses.dataclass(frozen=True)
class ScenarioInput:
    """Everything a run needs from the caller."""

    session_id: str
    intent: str
    raw_log: str
    benchmark_prompt: str


@dataclasses.dataclass(frozen=True)
class PipelineAgents:
    """The agents for one session. Built per run by a factory (see app.py)."""

    ingestion: LogIngestionAgent
    runner: ModelRunnerAgent
    diagnostic: DiagnosticAgent
    grader: DeterministicGrader
    judge: CriterionJudge
    reporter: ReportingAgent


AgentsFactory = Callable[[str], PipelineAgents]


class _PhaseFailed(Exception):
    """Internal control flow: a phase emitted its error frame; stop the run."""

    def __init__(self, frame: PipelineError) -> None:
        super().__init__(frame.message)
        self.frame = frame


@dataclasses.dataclass(frozen=True)
class _Ungraded:
    model_name: str
    reason: str


class ForensicPipeline:
    """Runs one scenario through all five phases, streaming frames as it goes."""

    def __init__(self, agents: PipelineAgents) -> None:
        self._agents = agents

    async def run(self, scenario: ScenarioInput) -> AsyncIterator[Frame]:
        """Yields frames in execution order; always ends with ``RunComplete``."""
        logger.info("Launching forensic pipeline", extra={"session_id": scenario.session_id})
        yield AgentThought(
            ORCHESTRATOR,
            f"Decomposing request: {scenario.intent!r}. Executing 5 phases with phase gates.",
        )
        try:
            yield AgentDelegation(ORCHESTRATOR, INGESTION, "Phase 1: normalizing test log.")
            spans = self._ingest(scenario)
            yield AgentThought(INGESTION, f"Ingested {len(spans)} citable telemetry spans.")

            runner = self._agents.runner
            yield AgentDelegation(
                ORCHESTRATOR, RUNNER,
                f"Phase 2: parallel reruns across {', '.join(runner.target_models)}.",
            )
            runs = await runner.execute_parallel_evaluation(
                _log_context(spans), scenario.benchmark_prompt
            )
            for run in runs:
                yield AgentThought(RUNNER, _describe_run(run))

            yield AgentDelegation(ORCHESTRATOR, DIAGNOSTIC, "Phase 3: crash diagnostics.")
            diagnostics = self._agents.diagnostic.diagnose_crash(spans)
            yield AgentThought(DIAGNOSTIC, _describe_diagnostics(diagnostics))

            rubric = self._agents.grader.rubric
            yield AgentDelegation(
                ORCHESTRATOR, SCORER, "Phase 4: deterministic scoring (zero LLM calls)."
            )
            yield ToolCall(
                SCORER,
                "SymbolicEvaluator",
                {
                    "confidence_threshold": rubric.confidence_threshold,
                    "critical_floor": rubric.critical_floor,
                    "rubric_version": rubric.version,
                    "criteria": list(rubric.criterion_names),
                },
            )
            graded, ungraded = self._grade(runs)
            for result in graded:
                yield AgentThought(SCORER, _describe_grade(result))
            for item in ungraded:
                yield AgentThought(SCORER, f"{item.model_name}: NOT GRADED ({item.reason}); HITL.")

            report = self._agents.reporter.generate_master_report(
                graded, run_results=runs, diagnostics=diagnostics
            )
            yield AgentDelegation(ORCHESTRATOR, REPORTER, "Phase 5: compiling master report.")
            yield UiComponentDelivery(
                ORCHESTRATOR, _summary_view(graded, ungraded, diagnostics, report)
            )
        except _PhaseFailed as failure:
            yield failure.frame
            yield RunComplete(scenario.session_id, "FAILED")
            return
        # Last-resort boundary so the stream always terminates with a structured frame.
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("Pipeline crashed", extra={"session_id": scenario.session_id})
            yield PipelineError(
                ORCHESTRATOR, "internal",
                f"Internal error; reference session {scenario.session_id} in server logs.",
            )
            yield RunComplete(scenario.session_id, "FAILED")
            return
        yield RunComplete(scenario.session_id, "COMPLETED")

    def _ingest(self, scenario: ScenarioInput) -> list[TelemetrySpan]:
        try:
            return self._agents.ingestion.process_test_log(scenario.raw_log)
        except LogValidationError as exc:
            raise _PhaseFailed(PipelineError(INGESTION, "ingestion", str(exc))) from exc
        except TelemetryWriteError as exc:
            logger.error("Telemetry write failed: %s", exc,
                         extra={"session_id": scenario.session_id})
            raise _PhaseFailed(
                PipelineError(INGESTION, "ingestion", "Telemetry could not be persisted.")
            ) from exc

    def _grade(
        self, runs: Sequence[ModelRunResult]
    ) -> tuple[list[EvaluationResult], list[_Ungraded]]:
        graded: list[EvaluationResult] = []
        ungraded: list[_Ungraded] = []
        for run in runs:
            if run.status is not RunStatus.SUCCESS or run.output is None:
                ungraded.append(_Ungraded(run.model_name, f"run failed: {run.error}"))
                continue
            try:
                scores = self._agents.judge.score(run.model_name, run.output)
                result = self._agents.grader.evaluate(EvaluationPayload(run.model_name, scores))
            except (LookupError, ValueError) as exc:
                # Missing, invalid or off-rubric judge scores never become a verdict; route to HITL.
                ungraded.append(_Ungraded(run.model_name, f"no valid criterion scores: {exc}"))
                continue
            graded.append(result)
        return graded, ungraded


def _log_context(spans: Sequence[TelemetrySpan]) -> str:
    """Renders spans as cited context lines, e.g. ``[span-00002-ab12] message``."""
    lines = [f"[{s.span_id}] {s.raw_context}" for s in spans[:_CONTEXT_SPAN_LIMIT]]
    if len(spans) > _CONTEXT_SPAN_LIMIT:
        lines.append(f"... {len(spans) - _CONTEXT_SPAN_LIMIT} further spans omitted.")
    return "\n".join(lines)


def _describe_run(run: ModelRunResult) -> str:
    if run.status is RunStatus.SUCCESS:
        tokens = "n/a" if run.total_tokens is None else run.total_tokens
        return f"{run.model_name}: SUCCESS in {run.latency_s:.2f}s ({tokens} tokens)."
    return f"{run.model_name}: ERROR after {run.latency_s:.2f}s ({run.error})."


def _describe_diagnostics(report: DiagnosticReport) -> str:
    if not report.findings:
        return "No crash signatures found in telemetry."
    cited = ", ".join(report.cited_span_ids)
    return f"{len(report.findings)} crash finding(s), each cited: {cited}."


def _describe_grade(result: EvaluationResult) -> str:
    verdict = "PASS (autonomous)" if result.passed else "FAIL -> HITL review queue"
    return f"{result.model_name}: confidence {result.confidence_score:.2f} => {verdict}."


def _summary_view(
    graded: Sequence[EvaluationResult],
    ungraded: Sequence[_Ungraded],
    diagnostics: DiagnosticReport,
    report_markdown: str,
) -> dict[str, object]:
    rows = [
        [r.model_name, "PASS" if r.passed else "HITL", f"{r.confidence_score:.2f}",
         "; ".join(r.failure_reasons) or "-"]
        for r in graded
    ]
    rows += [[u.model_name, "NOT GRADED", "-", u.reason] for u in ungraded]
    return tabs(
        "agent_execution_summary_tabs",
        [
            table("Deterministic Scorecard",
                  ["Model", "Verdict", "Confidence", "Failure Reasons"], rows),
            card("Crash Diagnostics", diagnostics.to_markdown()),
            card("Master Report", report_markdown),
        ],
    )
