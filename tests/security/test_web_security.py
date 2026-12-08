"""Security tests: input validation, output encoding, headers and CORS policy."""

from __future__ import annotations

import json
import re
import shutil
from importlib import resources
from pathlib import Path

import pytest
from flask.testing import FlaskClient

from backend.app import MAX_PROMPT_CHARS, SECURITY_HEADERS, create_app
from backend.benchmark.reports import csv_safe
from backend.config import ConfigError, Settings
from backend.profile import load_profile

pytestmark = pytest.mark.security

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"


@pytest.fixture
def client() -> FlaskClient:
    return create_app(Settings()).test_client()


class TestInputValidation:
    """Malformed requests are rejected with 400 before any pipeline work starts."""

    @pytest.mark.parametrize(
        "query",
        [
            f"prompt={'x' * (MAX_PROMPT_CHARS + 1)}",
            "session_id=../../etc/passwd",
            "session_id=" + "a" * 65,
            "session_id=%3Cscript%3E",
            "session_id=-leading-dash",
        ],
    )
    def test_rejects_invalid_query_params(self, client: FlaskClient, query: str) -> None:
        response = client.get(f"/api/chat/stream?{query}")

        assert response.status_code == 400
        assert "error" in response.get_json()

    @pytest.mark.parametrize(
        "body", [["a", "list"], {"prompt": 123}, {"session_id": ["x"]}, "a string"]
    )
    def test_rejects_invalid_json_bodies(self, client: FlaskClient, body: object) -> None:
        assert client.post("/api/chat/stream", json=body).status_code == 400

    def test_prompt_at_limit_is_accepted(self, client: FlaskClient) -> None:
        response = client.post(
            "/api/chat/stream", json={"prompt": "x" * MAX_PROMPT_CHARS, "session_id": "ok-1"}
        )
        assert response.status_code == 200
        response.close()


class TestHeadersAndCors:
    """Defence-in-depth headers; CORS closed unless explicitly allowlisted."""

    @pytest.mark.parametrize("path", ["/", "/healthz", "/api/session"])
    def test_security_headers_on_every_response(self, client: FlaskClient, path: str) -> None:
        response = client.get(path)

        for header, value in SECURITY_HEADERS.items():
            assert response.headers[header] == value

    def test_cors_disabled_by_default(self, client: FlaskClient) -> None:
        response = client.get("/api/session", headers={"Origin": "https://evil.example"})

        assert "Access-Control-Allow-Origin" not in response.headers

    def test_cors_allowlist_is_enforced(self) -> None:
        allowed = "https://workbench.example"
        client = create_app(Settings(cors_allowed_origins=(allowed,))).test_client()

        ok = client.get("/api/session", headers={"Origin": allowed})
        denied = client.get("/api/session", headers={"Origin": "https://evil.example"})

        assert ok.headers.get("Access-Control-Allow-Origin") == allowed
        assert "Access-Control-Allow-Origin" not in denied.headers

    def test_wildcard_cors_is_refused_at_startup(self) -> None:
        with pytest.raises(ConfigError, match="Wildcard"):
            Settings(cors_allowed_origins=("*",))


class TestFrontendHardening:
    """Static guards: these fail the build if an XSS sink is reintroduced."""

    def test_profile_text_is_html_escaped_in_the_page(self, tmp_path: Path) -> None:
        root = tmp_path / "hostile"
        shutil.copytree(Path(str(resources.files("backend.profiles"))) / "generic", root)
        spec = json.loads((root / "profile.json").read_text(encoding="utf-8"))
        spec["display_name"] = "<script>alert(1)</script>"
        (root / "profile.json").write_text(json.dumps(spec), encoding="utf-8")
        demo = json.loads((root / "demo_scenario.json").read_text(encoding="utf-8"))
        demo["intent"] = '" onclick="alert(2)'
        (root / "demo_scenario.json").write_text(json.dumps(demo), encoding="utf-8")

        html = create_app(Settings(), profile=load_profile(str(root))).test_client().get(
            "/").get_data(as_text=True)

        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
        assert 'data-prompt="&#34; onclick=&#34;alert(2)"' in html

    def test_client_never_assigns_html_from_data(self) -> None:
        source = (FRONTEND / "static/js/app.js").read_text(encoding="utf-8")

        assert not re.search(r"\.(innerHTML|outerHTML)\s*=|insertAdjacentHTML|document\.write",
                             source)

    def test_template_has_no_inline_script(self) -> None:
        html = (FRONTEND / "templates/index.html").read_text(encoding="utf-8")

        for script in re.findall(r"<script\b[^>]*>(.*?)</script>", html, flags=re.S):
            assert not script.strip(), "inline scripts are blocked by the CSP"


class TestCsvInjection:
    """Exported CSVs must not execute formulas from scenario content."""

    @pytest.mark.parametrize("payload", ["=HYPERLINK(\"http://x\")", "+1+1", "-2", "@SUM(A1)"])
    def test_formula_prefixes_are_neutralized(self, payload: str) -> None:
        assert csv_safe(payload) == f"'{payload}"

    def test_ordinary_values_are_untouched(self) -> None:
        assert csv_safe("vendor-payment-total") == "vendor-payment-total"
