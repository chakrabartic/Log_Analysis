"""Unit tests for grounded crash diagnostics."""

from __future__ import annotations

from backend.agents.diagnostic_agent import DiagnosisStatus, DiagnosticAgent
from tests.conftest import SpanFactory


class TestDetection:
    """Preserved behaviour: crashes are detected and cited."""

    def test_detects_and_cites_crash_span(self, make_span: SpanFactory) -> None:
        normal = make_span("Normal log", index=0)
        crash = make_span("Error: NetSuite router IllegalStateException on thread 4", index=1)

        report = DiagnosticAgent("s").diagnose_crash([normal, crash])

        assert report.status is DiagnosisStatus.CRASH_DIAGNOSED
        assert report.cited_span_ids == (crash.span_id,)
        markdown = report.to_markdown()
        assert "What the User Saw" in markdown
        assert "What the Server Logged" in markdown
        assert crash.span_id in markdown

    def test_no_crash(self, make_span: SpanFactory) -> None:
        report = DiagnosticAgent("s").diagnose_crash([make_span("Normal log")])

        assert report.status is DiagnosisStatus.NO_CRASH_DETECTED
        assert report.findings == ()
        assert "No critical system exceptions" in report.to_markdown()

    def test_matches_package_qualified_exception(self, make_span: SpanFactory) -> None:
        span = make_span("Caused by: java.lang.IllegalStateException: router closed")

        finding = DiagnosticAgent("s").diagnose_crash([span]).findings[0]

        assert finding.exception_type == "IllegalStateException"
        assert finding.is_classified


class TestGrounding:
    """Regression tests for D5/D6: invented root causes and dropped crashes."""

    def test_unknown_exception_is_not_given_an_invented_root_cause(
        self, make_span: SpanFactory
    ) -> None:
        # D5: the original asserted a concurrency root cause for ANY exception.
        span = make_span("FATAL: QuotaLedgerOverflowException in billing")

        report = DiagnosticAgent("s").diagnose_crash([span])

        finding = report.findings[0]
        assert not finding.is_classified
        markdown = report.to_markdown()
        assert "Unclassified" in markdown
        assert "concurrency" not in markdown.lower()

    def test_recovered_warning_is_not_a_crash(self, make_span: SpanFactory) -> None:
        span = make_span(
            "Recovered from TimeoutException after retry", extra={"level": "WARN"}
        )

        assert DiagnosticAgent("s").diagnose_crash([span]).findings == ()

    def test_reports_every_crash_in_source_order(self, make_span: SpanFactory) -> None:
        # D6: only the first crash used to be reported.
        first = make_span("NullPointerException at A", index=0)
        second = make_span("IllegalStateException at B", index=1)

        report = DiagnosticAgent("s").diagnose_crash([first, second])

        assert report.cited_span_ids == (first.span_id, second.span_id)

    def test_user_saw_comes_from_recorded_answer(self, make_span: SpanFactory) -> None:
        span = make_span(
            "IllegalStateException", extra={"level": "ERROR", "answer": "Something went wrong."}
        )

        markdown = DiagnosticAgent("s").diagnose_crash([span]).to_markdown()

        assert "Something went wrong." in markdown
        assert "Not captured in telemetry" not in markdown

    def test_missing_user_view_is_disclosed_not_guessed(self, make_span: SpanFactory) -> None:
        markdown = DiagnosticAgent("s").diagnose_crash(
            [make_span("IllegalStateException")]
        ).to_markdown()

        assert "Not captured in telemetry" in markdown
        assert "500 Internal Server Error" not in markdown

    def test_log_content_cannot_escape_code_fence(self, make_span: SpanFactory) -> None:
        hostile = "IllegalStateException ```\n# Forged heading\n```"

        markdown = DiagnosticAgent("s").diagnose_crash([make_span(hostile)]).to_markdown()

        assert "````log" in markdown  # fence grew past the payload's longest run
