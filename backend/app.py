"""HTTP layer: the reactive streaming controller and the A2UI host page.

Key changes from the original module:
  * App factory (``create_app``): no import-time side effects. The old
    module configured root logging and rewrote ``sys.modules`` on import.
  * The pipeline is injected (``agents_factory``), so tests and future live
    adapters plug in at the composition root rather than by monkeypatching.
  * Requests are validated (prompt length, session ID charset). Server-
    generated session IDs replace the shared hardcoded
    ``netsuite-log-run-001``, which made every visitor collide on one session.
  * CORS is off by default and allowlist-only when enabled. The UI is served
    same-origin, so the previous ``CORS(app)`` (any origin) was unneeded exposure.
  * Security headers (CSP, nosniff, frame denial) on every response.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Final

from flask import Flask, Response, jsonify, render_template, request

from backend.agents.deterministic_grader import DeterministicGrader
from backend.agents.diagnostic_agent import DiagnosticAgent
from backend.agents.log_ingestion_agent import LogIngestionAgent
from backend.agents.model_runner_agent import ModelRunnerAgent
from backend.agents.reporting_agent import ReportingAgent
from backend.compat import apply_a2a_type_aliases
from backend.config import Settings
from backend.db.telemetry_sink import InMemoryTelemetrySink
from backend.demo import DemoScenario, FixtureCriterionJudge, FixtureModelsApi, load_demo_scenario
from backend.pipeline import AgentsFactory, ForensicPipeline, PipelineAgents, ScenarioInput
from backend.streaming.protocol import iterate_async, to_sse

DEFAULT_PROMPT: Final = "Execute master scenario"
MAX_PROMPT_CHARS: Final = 2_000
SESSION_TTL_S: Final = 3_600
_SESSION_ID_PATTERN: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_FRONTEND_DIR: Final = Path(__file__).resolve().parent.parent / "frontend"

SECURITY_HEADERS: Final[Mapping[str, str]] = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}
_SSE_HEADERS: Final[Mapping[str, str]] = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",  # Stop proxies from buffering real-time chunks.
}


class RequestValidationError(ValueError):
    """A client error; the message is safe to return in a 400 response."""


def new_session_id() -> str:
    """Generates an unguessable, collision-resistant session ID."""
    return f"session-{uuid.uuid4().hex}"


def parse_stream_request(params: Mapping[str, Any]) -> tuple[str, str]:
    """Validates and normalizes ``(prompt, session_id)`` from request params.

    Raises:
        RequestValidationError: On wrong types, oversized prompts or
            session IDs outside ``[A-Za-z0-9._-]{1,64}``.
    """
    prompt = params.get("prompt", DEFAULT_PROMPT)
    session_id = params.get("session_id") or new_session_id()
    if not isinstance(prompt, str) or not isinstance(session_id, str):
        raise RequestValidationError("'prompt' and 'session_id' must be strings.")
    prompt = prompt.strip() or DEFAULT_PROMPT
    if len(prompt) > MAX_PROMPT_CHARS:
        raise RequestValidationError(f"'prompt' exceeds {MAX_PROMPT_CHARS} characters.")
    if not _SESSION_ID_PATTERN.fullmatch(session_id):
        raise RequestValidationError("'session_id' must match [A-Za-z0-9._-]{1,64}.")
    return prompt, session_id


def demo_agents_factory(settings: Settings, scenario: DemoScenario) -> AgentsFactory:
    """Composition root for demo mode: real agents, fixture-backed edges."""

    def build(session_id: str) -> PipelineAgents:
        return PipelineAgents(
            ingestion=LogIngestionAgent(session_id, InMemoryTelemetrySink()),
            runner=ModelRunnerAgent(
                session_id,
                FixtureModelsApi(scenario.model_outputs),
                settings.models,
                timeout_s=settings.model_timeout_s,
                max_concurrency=settings.model_max_concurrency,
            ),
            diagnostic=DiagnosticAgent(session_id),
            grader=DeterministicGrader(),
            judge=FixtureCriterionJudge(scenario.criterion_scores),
            reporter=ReportingAgent(session_id),
        )

    return build


def create_app(
    settings: Settings | None = None,
    *,
    agents_factory: AgentsFactory | None = None,
    scenario: DemoScenario | None = None,
) -> Flask:
    """Builds a configured Flask application.

    Args:
        settings: Process configuration; defaults to :meth:`Settings.from_env`.
        agents_factory: Builds per-session agents; defaults to demo wiring.
        scenario: Log and benchmark prompt to run; defaults to the demo fixture.
    """
    settings = settings or Settings.from_env()
    scenario = scenario or load_demo_scenario()
    agents_factory = agents_factory or demo_agents_factory(settings, scenario)
    apply_a2a_type_aliases()

    app = Flask(
        __name__,
        static_folder=str(_FRONTEND_DIR / "static"),
        template_folder=str(_FRONTEND_DIR / "templates"),
    )
    app.config["SETTINGS"] = settings
    if settings.cors_allowed_origins:
        from flask_cors import CORS  # pylint: disable=import-outside-toplevel

        CORS(app, origins=list(settings.cors_allowed_origins))

    @app.after_request
    def add_security_headers(response: Response) -> Response:
        for header, value in SECURITY_HEADERS.items():
            response.headers.setdefault(header, value)
        return response

    @app.errorhandler(RequestValidationError)
    def handle_validation_error(exc: RequestValidationError) -> tuple[Response, int]:
        return jsonify({"error": str(exc)}), 400

    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    @app.get("/healthz")
    def healthz() -> Response:
        return jsonify({"status": "ok"})

    @app.get("/api/session")
    def session_context_manager() -> Response:
        return jsonify(
            {"session_id": new_session_id(), "lifecycle_state": "ACTIVE", "ttl": SESSION_TTL_S}
        )

    @app.route("/api/chat/stream", methods=["GET", "POST"])
    def reactive_stream_endpoint() -> Response:
        if request.method == "POST":
            body = request.get_json(silent=True)
            if body is None:
                body = {}
            if not isinstance(body, Mapping):
                raise RequestValidationError("Request body must be a JSON object.")
            params: Mapping[str, Any] = body
        else:
            params = request.args
        prompt, session_id = parse_stream_request(params)

        pipeline = ForensicPipeline(agents_factory(session_id))
        frames = pipeline.run(
            ScenarioInput(
                session_id=session_id,
                intent=prompt,
                raw_log=scenario.raw_log,
                benchmark_prompt=scenario.benchmark_prompt,
            )
        )

        def sse_stream() -> Iterator[str]:
            for frame in iterate_async(frames):
                yield to_sse(frame)

        return Response(sse_stream(), mimetype="text/event-stream", headers=dict(_SSE_HEADERS))

    return app


if __name__ == "__main__":
    # Local development server: `python -m backend.app`. Production uses wsgi.py.
    from backend.logging_config import configure_logging  # pylint: disable=ungrouped-imports

    configure_logging()
    _settings = Settings.from_env()
    create_app(_settings).run(host=_settings.host, port=_settings.port, debug=False)
