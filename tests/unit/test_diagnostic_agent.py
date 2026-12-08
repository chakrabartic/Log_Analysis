"""Unit tests for grounded crash diagnostics."""

from __future__ import annotations

import pytest

from backend.agents.diagnostic_agent import (
    DiagnosisStatus,
    DiagnosticAgent,
    KnownFailureSignature,
)
from tests.conftest import SpanFactory

SIGNATURES = {
    "IllegalStateException": KnownFailureSignature(
        summary="An operation ran while shared state was invalid.",
        remediation="Serialize writes to the shared state.",
    ),
}


def _agent() -> DiagnosticAgent:
    return DiagnosticAgent("test-session", SIGNATURES)


class TestDetection:
    """Crashes are detected and cited."""

    def test_detects_and_cites_crash_span(self, make_span: SpanFactory) -> None:
        normal = make_span("Normal log", index=0)
        crash = make_span("Error: router IllegalStateException on thread 4", index=1)

        report = _agent().diagnose_crash([normal, crash])

        assert report.status is DiagnosisStatus.CRASH_DIAGNOSED
        assert report.cited_span_ids == (crash.span_id,)
        markdown = report.to_markdown()
        assert "What the User Saw" in markdown
        assert "What the Server Logged" in markdown
        assert crash.span_id in markdown

    def test_no_crash(self, make_span: SpanFactory) -> None:
        report = _agent().diagnose_crash([make_span("Normal log")])

        assert report.status is DiagnosisStatus.NO_CRASH_DETECTED
        assert report.findings == ()
        assert "No critical system exceptions" in report.to_markdown()

    @pytest.mark.parametrize(
        ("line", "exception"),
        [
            ("Caused by: java.lang.IllegalStateException: router closed", "IllegalStateException"),
            ("Traceback ... KeyError: 'order_id'", "KeyError"),
            ("System.InvalidOperationException: Collection was modified",
             "InvalidOperationException"),
        ],
    )
    def test_matches_exception_names_across_languages(
        self, make_span: SpanFactory, line: str, exception: str
    ) -> None:
        finding = _agent().diagnose_crash([make_span(line)]).findings[0]

        assert finding.exception_type == exception


class TestGrounding:
    """No invented root causes, no dropped crashes, no guessed user views."""

    def test_signature_catalog_is_injected(self, make_span: SpanFactory) -> None:
        span = make_span("IllegalStateException")

        classified = _agent().diagnose_crash([span]).findings[0]
        unclassified = DiagnosticAgent("s").diagnose_crash([span]).findings[0]

        assert classified.is_classified
        assert not unclassified.is_classified  # no catalog means no asserted causes

    def test_unknown_exception_is_not_given_an_invented_root_cause(
        self, make_span: SpanFactory
    ) -> None:
        report = _agent().diagnose_crash([make_span("FATAL: QuotaLedgerOverflowException")])

        assert not report.findings[0].is_classified
        markdown = report.to_markdown()
        assert "Unclassified" in markdown
        assert "shared state" not in markdown

    @pytest.mark.parametrize("level", ["WARN", "INFO", "DEBUG"])
    def test_non_crash_levels_are_ignored(self, make_span: SpanFactory, level: str) -> None:
        span = make_span("Recovered from TimeoutException after retry", level=level)

        assert _agent().diagnose_crash([span]).findings == ()

    def test_reports_every_crash_in_source_order(self, make_span: SpanFactory) -> None:
        first = make_span("NullPointerException at A", index=0)
        second = make_span("IllegalStateException at B", index=1)

        report = _agent().diagnose_crash([first, second])

        assert report.cited_span_ids == (first.span_id, second.span_id)

    def test_user_saw_comes_from_the_span(self, make_span: SpanFactory) -> None:
        span = make_span("IllegalStateException", level="ERROR", user_saw="Something went wrong.")

        markdown = _agent().diagnose_crash([span]).to_markdown()

        assert "Something went wrong." in markdown
        assert "Not captured in telemetry" not in markdown

    def test_missing_user_view_is_disclosed_not_guessed(self, make_span: SpanFactory) -> None:
        markdown = _agent().diagnose_crash([make_span("IllegalStateException")]).to_markdown()

        assert "Not captured in telemetry" in markdown
        assert "500 Internal Server Error" not in markdown

    def test_log_content_cannot_escape_code_fence(self, make_span: SpanFactory) -> None:
        hostile = "IllegalStateException ```\n# Forged heading\n```"

        markdown = _agent().diagnose_crash([make_span(hostile)]).to_markdown()

        assert "````log" in markdown  # fence grew past the payload's longest run

    @pytest.mark.parametrize("field", ["summary", "remediation"])
    def test_signatures_require_text(self, field: str) -> None:
        values = {"summary": "s", "remediation": "r"} | {field: " "}

        with pytest.raises(ValueError, match="non-empty"):
            KnownFailureSignature(**values)
