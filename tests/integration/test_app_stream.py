"""Integration tests: HTTP -> pipeline -> all five agents -> SSE frames."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from flask import Flask
from flask.testing import FlaskClient

from backend.app import create_app
from backend.config import Settings

pytestmark = pytest.mark.integration

EXPECTED_METHODS = {
    "onAgentThought", "onAgentDelegation", "onToolCall",
    "onUiComponentDelivery", "onError", "onRunComplete",
}


@pytest.fixture
def app() -> Flask:
    flask_app = create_app(Settings())
    flask_app.config["TESTING"] = True
    return flask_app


@pytest.fixture
def client(app: Flask) -> Iterator[FlaskClient]:
    with app.test_client() as test_client:
        yield test_client


def parse_sse(body: str) -> list[dict[str, Any]]:
    """Parses an SSE body into JSON-RPC frames, asserting framing is well-formed."""
    events = [chunk for chunk in body.split("\n\n") if chunk.strip()]
    frames = []
    for event in events:
        assert event.startswith("data: "), f"malformed SSE event: {event[:80]!r}"
        assert "\n" not in event, "a frame must be a single SSE data line"
        frames.append(json.loads(event.removeprefix("data: ")))
    return frames


def stream(client: FlaskClient, **payload: str) -> list[dict[str, Any]]:
    response = client.post("/api/chat/stream", json=payload)
    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("text/event-stream")
    return parse_sse(response.get_data(as_text=True))


class TestStreamContract:
    """The wire contract the A2UI client depends on."""

    def test_stream_endpoint_schema_compliance(self, client: FlaskClient) -> None:
        # Original contract test, preserved.
        frames = stream(client, prompt="Run benchmark analysis", session_id="test-session-123")

        first = frames[0]
        assert first["jsonrpc"] == "2.0"
        assert "method" in first
        assert "params" in first

    def test_every_frame_is_a_known_jsonrpc_notification(self, client: FlaskClient) -> None:
        for frame in stream(client, prompt="p", session_id="s-1"):
            assert frame["jsonrpc"] == "2.0"
            assert frame["method"] in EXPECTED_METHODS
            assert isinstance(frame["params"], dict)
            assert "id" not in frame  # notifications carry no id

    def test_sse_response_disables_proxy_buffering(self, client: FlaskClient) -> None:
        response = client.get("/api/chat/stream?session_id=s-1")

        assert response.headers["Cache-Control"] == "no-cache"
        assert response.headers["X-Accel-Buffering"] == "no"

    def test_get_and_post_produce_equivalent_streams(self, client: FlaskClient) -> None:
        via_post = stream(client, prompt="same", session_id="s-eq")
        via_get = parse_sse(
            client.get("/api/chat/stream?prompt=same&session_id=s-eq").get_data(as_text=True)
        )

        assert [f["method"] for f in via_get] == [f["method"] for f in via_post]


class TestPipelineExecution:
    """Frames are derived from the real agents, in phase order."""

    def test_runs_all_five_phases_in_order_and_completes(self, client: FlaskClient) -> None:
        frames = stream(client, prompt="p", session_id="s-phases")

        delegations = [f["params"]["target"] for f in frames if f["method"] == "onAgentDelegation"]
        assert delegations == [
            "Log_Ingestion_Agent", "Model_Runner_Agent", "Diagnostic_Agent",
            "Deterministic_Scoring_Agent", "Reporting_Agent",
        ]
        assert frames[-1] == {
            "jsonrpc": "2.0", "method": "onRunComplete",
            "params": {"session_id": "s-phases", "status": "COMPLETED"},
        }

    def test_scorecard_reflects_deterministic_grader(self, client: FlaskClient) -> None:
        frames = stream(client, prompt="p", session_id="s-score")

        ui = next(f for f in frames if f["method"] == "onUiComponentDelivery")["params"]
        scorecard = ui["payload"]["components"][0]
        assert scorecard["type"] == "Table"
        verdicts = {row[0]: (row[1], row[2]) for row in scorecard["rows"]}
        assert verdicts == {  # generic profile demo fixture
            "gemini-3.5-flash": ("HITL", "0.27"), "gemini-3.6-flash": ("PASS", "0.76"),
            "gemini-3.7-flash": ("HITL", "0.53"), "gemini-3.8-flash": ("PASS", "0.91"),
        }

    def test_tool_call_announces_the_active_rubric(self, client: FlaskClient) -> None:
        frames = stream(client, prompt="p", session_id="s-rubric")

        tool = next(f for f in frames if f["method"] == "onToolCall")["params"]["arguments"]
        assert tool["rubric_version"] == "generic-2026.12.0"
        assert tool["criteria"][1] == "evidenceGrounding"

    def test_diagnostics_cite_spans_and_skip_recovered_warning(self, client: FlaskClient) -> None:
        frames = stream(client, prompt="p", session_id="s-diag")

        thought = next(f for f in frames if f["params"].get("author") == "Diagnostic_Agent")
        assert thought["params"]["message"].startswith("1 crash finding(s), each cited: span-")

    def test_report_tab_uses_profile_title(self, client: FlaskClient) -> None:
        frames = stream(client, prompt="p", session_id="s-report")

        ui = next(f for f in frames if f["method"] == "onUiComponentDelivery")["params"]
        report = ui["payload"]["components"][2]["content"]
        assert report.startswith("# Model Performance Analysis\n")

    def test_reruns_produce_identical_decisions(self, client: FlaskClient) -> None:
        def decisions() -> Any:
            frames = stream(client, prompt="p", session_id="s-replay")
            ui = next(f for f in frames if f["method"] == "onUiComponentDelivery")["params"]
            return ui["payload"]["components"][:2]  # scorecard + diagnostics

        assert decisions() == decisions()


class TestAuxiliaryEndpoints:
    """Session, health and UI host endpoints."""

    def test_session_endpoint_issues_unique_ids(self, client: FlaskClient) -> None:
        first = client.get("/api/session").get_json()
        second = client.get("/api/session").get_json()

        assert first["lifecycle_state"] == "ACTIVE"
        assert first["ttl"] == 3600
        assert first["session_id"] != second["session_id"]

    def test_missing_session_id_is_generated(self, client: FlaskClient) -> None:
        frames = stream(client, prompt="p")

        assert frames[-1]["params"]["session_id"].startswith("session-")

    def test_healthz(self, client: FlaskClient) -> None:
        response = client.get("/healthz")

        assert response.status_code == 200
        assert response.get_json() == {"status": "ok"}

    def test_index_and_static_assets_are_served(self, client: FlaskClient) -> None:
        page = client.get("/")
        script = client.get("/static/js/app.js")

        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert "<h1>Log Analysis Benchmarking Workbench</h1>" in html
        assert 'data-prompt="Run checkout incident scenario"' in html
        assert script.status_code == 200
        script.close()


class TestNetSuiteProfile:
    """The bundled NetSuite profile reproduces the pre-generalization behaviour exactly."""

    @pytest.fixture
    def netsuite(self) -> Iterator[FlaskClient]:
        with create_app(Settings(analysis_profile="netsuite")).test_client() as test_client:
            yield test_client

    def test_verdicts_title_and_branding(self, netsuite: FlaskClient) -> None:
        frames = stream(netsuite, prompt="p", session_id="smoke-1")

        ui = next(f for f in frames if f["method"] == "onUiComponentDelivery")["params"]
        scorecard, _, report = ui["payload"]["components"]
        assert {row[0]: (row[1], row[2]) for row in scorecard["rows"]} == {
            "gemini-3.5-flash": ("HITL", "0.50"), "gemini-3.6-flash": ("PASS", "0.75"),
            "gemini-3.7-flash": ("PASS", "0.61"), "gemini-3.8-flash": ("PASS", "0.90"),
        }
        assert report["content"].startswith(
            "# Gemini Model Performance Analysis on NetSuite Scenarios\n")
        assert b"NetSuite AI Log Analysis Benchmarking Workbench" in netsuite.get("/").data

    def test_span_ids_match_pre_generalization_runs(self, netsuite: FlaskClient) -> None:
        # Same content-addressed citation the NetSuite workbench produced before profiles existed.
        frames = stream(netsuite, prompt="p", session_id="smoke-1")

        thought = next(f for f in frames if f["params"].get("author") == "Diagnostic_Agent")
        assert "span-00002-2e8a03651949" in thought["params"]["message"]
