"""Unit tests for the smaller infrastructure modules: config, protocol, sinks, compat,
logging, demo fixtures and the schema registry (including a schema contract test)."""

from __future__ import annotations

import json
import logging
import sys
import types
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from backend.compat import apply_a2a_type_aliases
from backend.config import DEFAULT_MODELS, ConfigError, Settings
from backend.db import bigquery_schemas
from backend.db.telemetry_sink import (
    BigQueryTelemetrySink,
    TelemetryWriteError,
    create_bigquery_sink,
)
from backend.demo import FixtureCriterionJudge, FixtureModelsApi
from backend.logging_config import JsonFormatter, configure_logging
from backend.streaming.protocol import (
    AgentDelegation,
    ToolCall,
    UiComponentDelivery,
    card,
    table,
    tabs,
    to_sse,
)
from tests.conftest import SpanFactory


class TestSettings:
    """Environment parsing and validation."""

    def test_defaults_preserve_previous_hardcoded_values(self) -> None:
        settings = Settings.from_env({})

        assert settings.project == "chayan-genai-bb"
        assert settings.location == "us-central1"
        assert settings.models == DEFAULT_MODELS
        assert settings.analysis_profile == "generic"
        assert settings.telemetry_table_id == (
            "chayan-genai-bb.log_analysis_benchmarking.telemetry_spans")
        assert settings.cors_allowed_origins == ()

    def test_reads_overrides(self) -> None:
        settings = Settings.from_env({
            "GOOGLE_CLOUD_PROJECT": "p", "BENCHMARK_MODELS": "a, b ,,c",
            "MODEL_TIMEOUT_S": "2.5", "PORT": "9000",
            "CORS_ALLOWED_ORIGINS": "https://x.example", "ANALYSIS_PROFILE": "netsuite",
            "BIGQUERY_DATASET": "netsuite_benchmarking",
        })

        assert settings.project == "p"
        assert settings.analysis_profile == "netsuite"
        assert settings.bigquery_dataset == "netsuite_benchmarking"  # pre-rename deployments
        assert settings.models == ("a", "b", "c")
        assert settings.model_timeout_s == 2.5
        assert settings.port == 9000
        assert settings.cors_allowed_origins == ("https://x.example",)

    @pytest.mark.parametrize(
        "env",
        [{"PORT": "eighty"}, {"PORT": "0"}, {"MODEL_TIMEOUT_S": "-1"},
         {"BENCHMARK_MODELS": ""}, {"BENCHMARK_MODELS": "a,a"},
         {"MODEL_MAX_CONCURRENCY": "0"}, {"MODEL_RETRY_ATTEMPTS": "0"},
         {"ANALYSIS_PROFILE": " "}],
    )
    def test_rejects_invalid_values(self, env: dict[str, str]) -> None:
        with pytest.raises(ConfigError):
            Settings.from_env(env)


class TestProtocol:
    """Frame encoding is the backend/frontend contract."""

    def test_frames_encode_method_and_params(self) -> None:
        frame = json.loads(AgentDelegation("A", "B", "go").to_json())

        assert frame == {"jsonrpc": "2.0", "method": "onAgentDelegation",
                         "params": {"author": "A", "target": "B", "message": "go"}}

    def test_tool_call_and_ui_delivery_params(self) -> None:
        tool = json.loads(ToolCall("A", "T", {"k": 1}).to_json())["params"]
        ui = json.loads(UiComponentDelivery("A", tabs("id", [card("t", "c")])).to_json())["params"]

        assert tool == {"author": "A", "tool": "T", "arguments": {"k": 1}}
        assert ui["ui_specification"] == "0.9"
        assert ui["payload"]["components"][0] == {"type": "Card", "title": "t", "content": "c"}

    def test_table_builder(self) -> None:
        assert table("T", ["h"], [("v",)]) == {
            "type": "Table", "title": "T", "headers": ["h"], "rows": [["v"]]
        }

    def test_to_sse_escapes_newlines(self) -> None:
        assert to_sse(AgentDelegation("a", "b", "x\ny")).count("\n") == 2


class TestBigQuerySink:
    """Failure semantics: never drop rows silently."""

    def test_successful_insert(self) -> None:
        client = MagicMock()
        client.insert_rows_json.return_value = []

        BigQueryTelemetrySink(client, "p.d.t").write([{"a": 1}])

        client.insert_rows_json.assert_called_once_with("p.d.t", [{"a": 1}])

    def test_empty_write_is_a_no_op(self) -> None:
        client = MagicMock()

        BigQueryTelemetrySink(client, "p.d.t").write([])

        client.insert_rows_json.assert_not_called()

    def test_row_errors_raise(self) -> None:
        client = MagicMock()
        client.insert_rows_json.return_value = [{"index": 0, "errors": ["bad"]}]

        with pytest.raises(TelemetryWriteError, match="rejected 1 of 2 rows"):
            BigQueryTelemetrySink(client, "p.d.t").write([{"a": 1}, {"a": 2}])

    def test_transport_errors_raise_with_cause(self) -> None:
        client = MagicMock()
        client.insert_rows_json.side_effect = ConnectionError("down")

        with pytest.raises(TelemetryWriteError) as excinfo:
            BigQueryTelemetrySink(client, "p.d.t").write([{"a": 1}])
        assert isinstance(excinfo.value.__cause__, ConnectionError)

    def test_factory_uses_project_scoped_client(self) -> None:
        with patch("google.cloud.bigquery.Client") as client_cls:
            sink = create_bigquery_sink("proj", "proj.d.t")

        client_cls.assert_called_once_with(project="proj")
        assert isinstance(sink, BigQueryTelemetrySink)


class TestSchemaContract:
    """Rows produced by ingestion must match the provisioned table schema exactly."""

    def test_span_rows_match_telemetry_schema(self, make_span: SpanFactory) -> None:
        row = make_span("hello").to_bigquery_row()
        schema = bigquery_schemas.BigQuerySchemaRegistry.get_telemetry_span_schema()

        assert list(row) == [field["name"] for field in schema]

    def test_registry_returns_defensive_copies(self) -> None:
        schema = bigquery_schemas.BigQuerySchemaRegistry.get_evaluation_results_schema()
        schema[0]["name"] = "mutated"

        assert bigquery_schemas.EVALUATION_RESULTS_SCHEMA[0]["name"] == "session_id"

    def test_cli_emits_bq_compatible_json(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert bigquery_schemas.main(["evaluation_results"]) == 0

        emitted = json.loads(capsys.readouterr().out)
        assert {f["name"] for f in emitted} >= {"model_name", "passed", "rubric_version"}


class TestCompat:
    """The a2a shim must never fabricate modules."""

    def test_absent_sdk_is_a_no_op(self) -> None:
        assert apply_a2a_type_aliases() is False
        assert "a2a" not in sys.modules

    def test_installed_sdk_gets_missing_aliases(self, monkeypatch: pytest.MonkeyPatch) -> None:
        a2a_types = types.ModuleType("a2a.types")
        compat = types.ModuleType("a2a.compat.v0_3.types")
        setattr(compat, "DataPart", type("DataPart", (), {}))
        setattr(compat, "TextPart", type("TextPart", (), {}))
        monkeypatch.setitem(sys.modules, "a2a", types.ModuleType("a2a"))
        monkeypatch.setitem(sys.modules, "a2a.types", a2a_types)
        monkeypatch.setitem(sys.modules, "a2a.compat", types.ModuleType("a2a.compat"))
        monkeypatch.setitem(sys.modules, "a2a.compat.v0_3", types.ModuleType("a2a.compat.v0_3"))
        monkeypatch.setitem(sys.modules, "a2a.compat.v0_3.types", compat)

        assert apply_a2a_type_aliases() is True
        assert getattr(a2a_types, "DataPart") is getattr(compat, "DataPart")


class TestLogging:
    """Structured JSON logs for Cloud Logging."""

    def test_formatter_emits_structured_fields(self) -> None:
        record = logging.LogRecord("x", logging.WARNING, __file__, 1, "hi %s", ("there",), None)
        record.session_id = "s-1"

        entry = json.loads(JsonFormatter().format(record))

        assert entry["severity"] == "WARNING"
        assert entry["message"] == "hi there"
        assert entry["session_id"] == "s-1"

    def test_formatter_includes_exceptions(self) -> None:
        try:
            raise ValueError("boom")
        except ValueError:
            record = logging.LogRecord("x", logging.ERROR, __file__, 1, "m", (), sys.exc_info())

        assert "ValueError: boom" in json.loads(JsonFormatter().format(record))["exception"]

    def test_configure_logging_is_idempotent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        root = logging.getLogger()
        monkeypatch.setattr(root, "handlers", [])

        configure_logging()
        configure_logging()

        assert sum(isinstance(h.formatter, JsonFormatter) for h in root.handlers) == 1


class TestDemoAdapters:
    """The demo adapters behave like the real ports."""

    async def test_known_model_returns_response_shape(self) -> None:
        api = FixtureModelsApi({"m": {"text": "hi", "total_tokens": 3}})

        response = await api.generate_content(model="m", contents="", config=MagicMock())

        assert (response.text, response.usage_metadata.total_token_count) == ("hi", 3)

    async def test_unknown_model_fails_like_the_real_api(self) -> None:
        api = FixtureModelsApi({})

        with pytest.raises(LookupError):
            await api.generate_content(model="nope", contents="", config=MagicMock())

    def test_judge_rejects_unknown_model(self) -> None:
        with pytest.raises(LookupError):
            FixtureCriterionJudge({}).score("nope", "")


def test_wsgi_module_exposes_configured_app(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    sys.modules.pop("backend.wsgi", None)

    import backend.wsgi as wsgi  # pylint: disable=import-outside-toplevel

    app: Any = wsgi.app
    assert app.test_client().get("/healthz").status_code == 200
