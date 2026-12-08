"""Root-cause diagnostics over telemetry spans, with mandatory citations.

Grounding rules (uncited claims are blocked):
  * Every finding cites the span ID it was derived from.
  * Root-cause text comes only from a curated catalog of *known* failure
    signatures, supplied by the active profile (``signatures.json``). An
    exception without a known signature is reported as "unclassified" rather
    than given a plausible-sounding but invented cause.
  * "What the user saw" is the span's user-visible text, if the profile maps
    a field for it and the log captured one. Otherwise the report says so.
  * Every crash span is reported, not just the first one.
"""

from __future__ import annotations

import dataclasses
import enum
import logging
import re
from collections.abc import Mapping, Sequence
from typing import Final

from backend.markdown_utils import fenced
from backend.telemetry import TelemetrySpan

logger = logging.getLogger(__name__)

# Matches Java-style exception/error class names, optionally package-qualified,
# e.g. "IllegalStateException" or "java.lang.IllegalStateException".
_EXCEPTION_PATTERN: Final = re.compile(
    r"\b(?:[a-zA-Z_$][\w$]*\.)*([A-Z][\w$]*(?:Exception|Error))\b"
)
# Entries logged at these levels are recoveries/notices, not crashes.
_NON_CRASH_LEVELS: Final = frozenset({"TRACE", "DEBUG", "INFO", "NOTICE", "WARN", "WARNING"})
_MAX_SNIPPET_CHARS: Final = 2_000


@dataclasses.dataclass(frozen=True)
class KnownFailureSignature:
    """A curated, reviewed explanation for an exception type."""

    summary: str
    remediation: str

    def __post_init__(self) -> None:
        if not self.summary.strip() or not self.remediation.strip():
            raise ValueError("A failure signature needs a non-empty summary and remediation.")


class DiagnosisStatus(enum.Enum):
    """Overall outcome of a diagnostic scan."""

    NO_CRASH_DETECTED = "NO_CRASH_DETECTED"
    CRASH_DIAGNOSED = "CRASH_DIAGNOSED"


@dataclasses.dataclass(frozen=True)
class CrashFinding:
    """One crash, grounded in exactly one span."""

    span_id: str
    exception_type: str
    server_log: str
    user_saw: str | None
    signature: KnownFailureSignature | None

    @property
    def is_classified(self) -> bool:
        """True when the exception matches a curated failure signature."""
        return self.signature is not None


@dataclasses.dataclass(frozen=True)
class DiagnosticReport:
    """Result of scanning a set of spans."""

    findings: tuple[CrashFinding, ...]

    @property
    def status(self) -> DiagnosisStatus:
        """CRASH_DIAGNOSED if any finding exists."""
        if self.findings:
            return DiagnosisStatus.CRASH_DIAGNOSED
        return DiagnosisStatus.NO_CRASH_DETECTED

    @property
    def cited_span_ids(self) -> tuple[str, ...]:
        """Every span ID the report relies on, in source order."""
        return tuple(f.span_id for f in self.findings)

    def to_markdown(self) -> str:
        """Renders the "What the User Saw vs What the Server Logged" RCA."""
        if not self.findings:
            return "No critical system exceptions found in telemetry."
        return "\n\n---\n\n".join(_render_finding(f) for f in self.findings)


class DiagnosticAgent:
    """Detects crashes in telemetry and produces grounded RCA findings.

    Args:
        session_id: Correlation ID for logs.
        signatures: Known failure signatures keyed by exception class name.
            Defaults to none, in which case every crash is unclassified.
    """

    def __init__(
        self, session_id: str, signatures: Mapping[str, KnownFailureSignature] | None = None
    ) -> None:
        self.session_id = session_id
        self._signatures: Mapping[str, KnownFailureSignature] = dict(signatures or {})

    def diagnose_crash(self, telemetry_spans: Sequence[TelemetrySpan]) -> DiagnosticReport:
        """Scans spans in source order and returns one finding per crash span."""
        logger.info(
            "Executing diagnostic scan over %d spans",
            len(telemetry_spans),
            extra={"session_id": self.session_id},
        )
        findings = tuple(
            finding for span in telemetry_spans if (finding := self._inspect(span)) is not None
        )
        return DiagnosticReport(findings=findings)

    def _inspect(self, span: TelemetrySpan) -> CrashFinding | None:
        if span.level in _NON_CRASH_LEVELS:
            return None
        match = _EXCEPTION_PATTERN.search(span.raw_context)
        if match is None:
            return None
        exception_type = match.group(1)
        return CrashFinding(
            span_id=span.span_id,
            exception_type=exception_type,
            server_log=span.raw_context[:_MAX_SNIPPET_CHARS],
            user_saw=span.user_visible_text,
            signature=self._signatures.get(exception_type),
        )


def _render_finding(finding: CrashFinding) -> str:
    user_saw = (
        fenced(finding.user_saw, "log")
        if finding.user_saw
        else "_Not captured in telemetry: no user-facing response was recorded for this span._"
    )
    if finding.signature:
        rca = (
            f"{finding.signature.summary}\n\n"
            f"**Suggested verification:** {finding.signature.remediation}"
        )
    else:
        rca = (
            f"Unclassified: `{finding.exception_type}` does not match a known failure "
            "signature. Manual triage is required; no root cause is asserted."
        )
    return (
        f"### 🚨 System Crash Diagnostic: `{finding.exception_type}`\n"
        f"**Citation Grounding:** Telemetry Span ID `{finding.span_id}`\n\n"
        f"#### What the User Saw:\n{user_saw}\n\n"
        f"#### What the Server Logged:\n{fenced(finding.server_log, 'log')}\n\n"
        f"#### Root Cause Analysis:\n{rca}"
    )
