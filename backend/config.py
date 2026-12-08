"""Typed, validated runtime configuration loaded from the environment.

Before this module existed, the GCP project, BigQuery table, model roster and
network bind settings were hardcoded independently in four files. A single
immutable ``Settings`` object is now the only source of truth; every component
receives the values it needs through its constructor, which also makes each
component trivially configurable in tests.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Mapping
from typing import TypeVar

DEFAULT_PROJECT = "chayan-genai-bb"
DEFAULT_LOCATION = "us-central1"
DEFAULT_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash",
    "gemini-3.6-flash",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
)


class ConfigError(ValueError):
    """Raised when an environment variable holds an invalid value."""


@dataclasses.dataclass(frozen=True)
class Settings:  # pylint: disable=too-many-instance-attributes  # flat config value object
    """Immutable process configuration. Construct via :meth:`from_env`."""

    project: str = DEFAULT_PROJECT
    location: str = DEFAULT_LOCATION
    models: tuple[str, ...] = DEFAULT_MODELS
    analysis_profile: str = "generic"
    bigquery_dataset: str = "log_analysis_benchmarking"
    telemetry_table: str = "telemetry_spans"
    model_timeout_s: float = 60.0
    model_max_concurrency: int = 4
    model_retry_attempts: int = 3
    cors_allowed_origins: tuple[str, ...] = ()
    host: str = "127.0.0.1"
    port: int = 8001

    def __post_init__(self) -> None:
        if not self.models:
            raise ConfigError("At least one benchmark model must be configured.")
        if len(set(self.models)) != len(self.models):
            raise ConfigError(f"Duplicate model IDs configured: {self.models}")
        if self.model_timeout_s <= 0:
            raise ConfigError("model_timeout_s must be positive.")
        if self.model_max_concurrency < 1:
            raise ConfigError("model_max_concurrency must be >= 1.")
        if self.model_retry_attempts < 1:
            raise ConfigError("model_retry_attempts must be >= 1.")
        if not 0 < self.port < 65536:
            raise ConfigError(f"port out of range: {self.port}")
        if not self.analysis_profile.strip():
            raise ConfigError("analysis_profile must be a profile name or directory path.")
        if "*" in self.cors_allowed_origins:
            raise ConfigError("Wildcard CORS origin is not permitted; list origins explicitly.")

    @property
    def telemetry_table_id(self) -> str:
        """Fully-qualified BigQuery table ID for telemetry spans."""
        return f"{self.project}.{self.bigquery_dataset}.{self.telemetry_table}"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Builds settings from environment variables, falling back to defaults.

        Args:
            environ: Mapping to read from. Defaults to ``os.environ``; tests
                pass an explicit dict so they never depend on the host shell.

        Raises:
            ConfigError: If any variable is present but malformed.
        """
        env = os.environ if environ is None else environ
        defaults = cls()
        return cls(
            project=env.get("GOOGLE_CLOUD_PROJECT", defaults.project),
            location=env.get("GOOGLE_CLOUD_LOCATION", defaults.location),
            models=_csv(env, "BENCHMARK_MODELS", defaults.models),
            analysis_profile=env.get("ANALYSIS_PROFILE", defaults.analysis_profile),
            bigquery_dataset=env.get("BIGQUERY_DATASET", defaults.bigquery_dataset),
            telemetry_table=env.get("BIGQUERY_TELEMETRY_TABLE", defaults.telemetry_table),
            model_timeout_s=_number(env, "MODEL_TIMEOUT_S", defaults.model_timeout_s, float),
            model_max_concurrency=_number(
                env, "MODEL_MAX_CONCURRENCY", defaults.model_max_concurrency, int
            ),
            model_retry_attempts=_number(
                env, "MODEL_RETRY_ATTEMPTS", defaults.model_retry_attempts, int
            ),
            cors_allowed_origins=_csv(env, "CORS_ALLOWED_ORIGINS", defaults.cors_allowed_origins),
            host=env.get("HOST", defaults.host),
            port=_number(env, "PORT", defaults.port, int),
        )


def _csv(env: Mapping[str, str], key: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = env.get(key)
    if raw is None:
        return default
    return tuple(item.strip() for item in raw.split(",") if item.strip())


_N = TypeVar("_N", int, float)


def _number(env: Mapping[str, str], key: str, default: _N, kind: type[_N]) -> _N:
    raw = env.get(key)
    if raw is None:
        return default
    try:
        return kind(raw)
    except ValueError as exc:
        raise ConfigError(f"{key}={raw!r} is not a valid {kind.__name__}") from exc
