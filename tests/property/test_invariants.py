"""Property-based and fuzz tests (Hypothesis) for invariants that must hold for ALL inputs."""

from __future__ import annotations

import datetime
import json

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from backend.agents.deterministic_grader import (
    Criterion,
    DeterministicGrader,
    EvaluationPayload,
    Rubric,
)
from backend.agents.log_ingestion_agent import (
    LogFormat,
    LogFormatSpec,
    LogIngestionAgent,
    LogValidationError,
)
from backend.benchmark.keyword_eval import AliasRule, evaluate_response
from backend.db.telemetry_sink import InMemoryTelemetrySink
from backend.markdown_utils import escape_cell, fenced
from backend.streaming.protocol import AgentThought, to_sse
from backend.telemetry import make_span_id
from tests.conftest import TEST_CRITERIA, TEST_RUBRIC

pytestmark = pytest.mark.property

UNIT = st.floats(min_value=0.0, max_value=1.0, allow_nan=False)
ANY_FLOAT = st.floats(allow_nan=True, allow_infinity=True)
CRITERION_NAMES = st.from_regex(r"[A-Za-z][A-Za-z0-9_]{0,15}", fullmatch=True)
JSON_VALUES = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(),
    lambda children: st.lists(children, max_size=4)
    | st.dictionaries(st.text(max_size=8), children, max_size=4),
    max_leaves=12,
)
FIXED = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


@st.composite
def rubrics(draw: st.DrawFn) -> Rubric:
    """Arbitrary valid rubrics: any criteria names, any consistent thresholds."""
    names = draw(st.lists(CRITERION_NAMES, min_size=1, max_size=8, unique=True))
    threshold = draw(st.floats(min_value=0.01, max_value=1.0))
    floor = draw(st.floats(min_value=0.0, max_value=threshold, exclude_max=True))
    return Rubric("prop", tuple(Criterion(n) for n in names), threshold, floor)


class TestGraderInvariants:
    """The symbolic layer's guarantees, checked over the whole input space."""

    @given(rubrics(), st.data())
    def test_decision_is_consistent_with_any_rubric(self, rubric: Rubric, data: st.DataObject) -> None:
        scores = {name: data.draw(UNIT) for name in rubric.criterion_names}
        result = DeterministicGrader(rubric).evaluate(EvaluationPayload("m", scores))

        expected_pass = (
            min(scores.values()) > rubric.critical_floor
            and result.confidence_score >= rubric.confidence_threshold
        )
        assert result.passed is expected_pass
        assert result.is_hitl_required is (not expected_pass)
        assert 0.0 <= result.confidence_score <= 1.0
        assert bool(result.failure_reasons) is (not result.passed)
        assert tuple(result.criterion_scores) == rubric.criterion_names

    @given(st.lists(UNIT, min_size=5, max_size=5))
    def test_confidence_is_order_independent(self, values: list[float]) -> None:
        grader = DeterministicGrader(TEST_RUBRIC)
        forward = dict(zip(TEST_CRITERIA, values, strict=True))
        backward = dict(reversed(list(forward.items())))

        assert grader.evaluate(EvaluationPayload("m", forward)).confidence_score == \
            grader.evaluate(EvaluationPayload("m", backward)).confidence_score

    @given(st.lists(ANY_FLOAT, min_size=5, max_size=5))
    def test_invalid_scores_never_produce_a_verdict(self, values: list[float]) -> None:
        try:
            payload = EvaluationPayload("m", dict(zip(TEST_CRITERIA, values, strict=True)))
        except ValueError:
            return
        assert all(0.0 <= s <= 1.0 for s in payload.scores.values())


class TestIngestionFuzz:
    """Arbitrary input may only ever fail with the documented, typed error."""

    @settings(suppress_health_check=[HealthCheck.too_slow])
    @given(st.binary(max_size=512) | st.text(max_size=512), st.sampled_from(list(LogFormat)))
    def test_random_payloads_fail_cleanly(self, raw: bytes | str, log_format: LogFormat) -> None:
        agent = LogIngestionAgent("fuzz", InMemoryTelemetrySink(), clock=lambda: FIXED,
                                  log_format=LogFormatSpec(format=log_format))
        try:
            agent.parse(raw)
        except LogValidationError:
            pass

    @given(st.lists(st.dictionaries(st.text(max_size=8), JSON_VALUES, max_size=5), max_size=8),
           st.sampled_from(["json_array", "json_lines"]))
    def test_any_objects_ingest_deterministically(
        self, entries: list[dict[str, object]], encoding: str
    ) -> None:
        raw = (json.dumps(entries) if encoding == "json_array"
               else "".join(json.dumps(e) + "\n" for e in entries))
        agent = LogIngestionAgent("fuzz", InMemoryTelemetrySink(), clock=lambda: FIXED)

        first, second = agent.parse(raw), agent.parse(raw)

        assert first == second
        assert len(first) == len(entries)
        assert len({s.span_id for s in first}) == len(first)  # IDs unique within a log

    @given(st.lists(st.text(alphabet=st.characters(exclude_categories=["Cs"],
                                                   exclude_characters="\r\n"),
                            min_size=1, max_size=40), max_size=10))
    def test_text_lines_map_one_to_one(self, lines: list[str]) -> None:
        # Any character except \r and \n (including U+2028 and \x0b) stays inside its line.
        agent = LogIngestionAgent("fuzz", InMemoryTelemetrySink(), clock=lambda: FIXED,
                                  log_format=LogFormatSpec(format=LogFormat.TEXT))

        spans = agent.parse("\n".join(lines))

        assert [s.source_index for s in spans] == [i for i, line in enumerate(lines)
                                                   if line.strip()]

    @given(st.text(), st.integers(min_value=0, max_value=99_999), JSON_VALUES)
    def test_span_ids_are_stable_and_well_formed(
        self, session: str, index: int, value: object
    ) -> None:
        entry = {"v": value}
        span_id = make_span_id(session, index, entry)

        assert span_id == make_span_id(session, index, entry)
        assert span_id.startswith(f"span-{index:05d}-")


class TestEncodingInvariants:
    """Escaping/encoding must hold for every possible string."""

    @given(st.text())
    def test_escaped_cells_cannot_break_table_structure(self, text: str) -> None:
        cell = escape_cell(text)

        assert "\n" not in cell and "\r" not in cell
        unescaped_pipes = [i for i, ch in enumerate(cell) if ch == "|" and
                           (i == 0 or cell[i - 1] != "\\")]
        assert not unescaped_pipes

    @given(st.text())
    def test_fenced_content_cannot_close_its_fence(self, text: str) -> None:
        block = fenced(text)
        fence = block.split("text", 1)[0]

        assert block.endswith(fence)
        assert fence not in text

    @given(st.text(), st.text())
    def test_sse_frames_are_always_one_data_line(self, author: str, message: str) -> None:
        event = to_sse(AgentThought(author, message))

        assert event.startswith("data: ") and event.endswith("\n\n")
        assert "\n" not in event[:-2]
        assert json.loads(event[6:])["params"] == {"author": author, "message": message}


class TestKeywordEvalInvariants:
    """Alias rules must never waive non-ID keywords."""

    RULE = AliasRule.compile(r"ref\s*\d+", "accepted references", "ref")

    @given(st.text(max_size=80), st.lists(st.text(min_size=1, max_size=10), max_size=5),
           st.booleans())
    def test_score_bounds_and_waiver_scope(
        self, output: str, keywords: list[str], with_rule: bool
    ) -> None:
        result = evaluate_response(output, keywords,
                                   alias_rules=(self.RULE,) if with_rule else ())

        assert 0.0 <= result.score <= 1.0
        assert result.passed is (not result.missing)
        waived = {m.removesuffix(" (accepted as ref)") for m in result.matched
                  if m.endswith(" (accepted as ref)")}
        assert all(kw.strip().isdigit() for kw in waived)
        assert with_rule or not waived  # without rules, matching is strict
