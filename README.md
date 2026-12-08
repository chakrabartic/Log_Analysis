# Log Analysis Benchmarking Platform

**An explainable, domain-neutral workbench for benchmarking Gemini models on application and agent logs.**
It ingests logs from any system (JSON, JSON Lines or plain text), reruns the same analysis
prompt across several models in parallel, diagnoses crashes with cited evidence, grades
every model with a deterministic (zero-LLM) rubric, and compiles a master report. Every
step streams live to a browser workbench over Server-Sent Events.

Everything domain-specific (log format, field names, scoring rubric, known failure
signatures, report title) lives in a **domain profile**: a folder of validated JSON files.
Supporting a new product means adding a profile, not changing code. Two profiles ship
with the platform: `generic` (the default) and `netsuite`.

> [!NOTE]
> **Current status: demo mode.** The full pipeline code runs end to end, but model
> outputs and criterion scores come from the active profile's synthetic demo fixture, so a
> run needs no network access, no credentials and no API spend. The live adapters (Gemini
> Enterprise client, BigQuery sink) are implemented and unit tested. Wiring them into the
> workbench is blocked on one open decision: where the per-criterion scores come from. See
> [Roadmap and known limitations](#roadmap-and-known-limitations).

---

## Contents

- [Overview](#overview)
- [Quick start](#quick-start)
- [How it works](#how-it-works)
- [Domain profiles](#domain-profiles)
- [Log formats](#log-formats)
- [Core concepts](#core-concepts)
- [Repository layout](#repository-layout)
- [Installation and local development](#installation-and-local-development)
- [Configuration](#configuration)
- [HTTP API reference](#http-api-reference)
- [Streaming protocol](#streaming-protocol)
- [Frontend workbench](#frontend-workbench)
- [Offline benchmark harness (CLI)](#offline-benchmark-harness-cli)
- [Data model (BigQuery)](#data-model-bigquery)
- [Testing and quality gates](#testing-and-quality-gates)
- [Observability](#observability)
- [Security model](#security-model)
- [Deployment](#deployment)
- [Migrating from the NetSuite-specific version](#migrating-from-the-netsuite-specific-version)
- [Extending the platform](#extending-the-platform)
- [Troubleshooting](#troubleshooting)
- [Project documents](#project-documents)
- [Roadmap and known limitations](#roadmap-and-known-limitations)
- [Contributing](#contributing)

---

## Overview

Engineers comparing LLMs on log analysis need answers they can defend: *why* a model
passed or failed, *which* log line proves a crash happened, and whether a rerun gives
the same verdict. The platform is built around those requirements:

| Capability | What it means in practice |
| :--- | :--- |
| **Domain-neutral engine** | Log format, field names, rubric, failure signatures and branding all come from a profile, so the code has no knowledge of any particular product. |
| **Neuro-symbolic separation** | Models generate answers; a deterministic grader with no LLM calls owns every score, confidence value and pass/fail decision. |
| **Mechanical grounding** | Every crash finding cites a telemetry span ID that points at the exact source line. Unknown failures are reported as *unclassified* rather than given an invented root cause. |
| **Reproducibility** | Span IDs are content-addressed and grading is a pure function, so the same inputs produce identical decisions. Each verdict records the rubric version that produced it. |
| **Human-in-the-loop routing** | Low-confidence results, critical criterion failures, failed model runs and missing or invalid scores all go to a HITL review queue. Nothing is silently passed. |
| **Phase gates** | A failing phase emits a structured error and a terminal frame. A run can't end half-done or vanish without a status. |
| **Live, inspectable runs** | The browser workbench streams each agent's work, draws the hand-offs, and renders a scorecard, the crash diagnostics and the master report. |
| **Offline harness** | A CLI replays logged answers from `scenario-*` folders and produces Markdown and CSV benchmark reports. |

Target stack: Gemini Enterprise through `google-genai` (`genai.Client(enterprise=True)`),
BigQuery telemetry, and Cloud Run. The agents are plain, strictly typed Python classes
behind injectable interfaces (ports). Migrating them onto Google ADK is a roadmap item.

## Quick start

```bash
git clone git@github.com:chakrabartic/Log_Analysis.git && cd Log_Analysis
python3 -m venv .venv && source .venv/bin/activate      # Python 3.11+
pip install -r requirements-dev.txt
python -m backend.app                                   # serves http://localhost:8001
```

Open <http://localhost:8001> and click **Initialize Benchmark Scenario**. The `generic`
profile's demo analyses a synthetic checkout-service incident (JSON Lines) and takes
about a second. You should see:

- the profile's display name, *Log Analysis Benchmarking Workbench*, as the page heading;
- the trace of all five phases in the **Execution Trace** panel;
- one cited crash finding (a `java.lang.IllegalStateException` in the inventory service,
  with the message the customer was shown). A recovered `TimeoutException` warning is
  correctly ignored;
- a **Deterministic Scorecard**: `gemini-3.6-flash` (0.76) and `gemini-3.8-flash` (0.91)
  pass; `gemini-3.5-flash` (0.27, critical failures in `evidenceGrounding` and
  `rootCauseAccuracy`) and `gemini-3.7-flash` (0.53, below threshold) go to HITL review;
- **Crash Diagnostics** and **Master Report** tabs.

Switch profiles with one environment variable:

```bash
ANALYSIS_PROFILE=netsuite python -m backend.app         # NetSuite Ask Oracle agent logs
```

Then confirm the quality gates are green:

```bash
python -m pytest --cov && python -m mypy && python -m pylint backend tools
```

## How it works

### The five phases

| # | Phase | Agent | Input → output | Profile supplies | Failure behaviour |
| :---: | :--- | :--- | :--- | :--- | :--- |
| 1 | Ingestion | `LogIngestionAgent` | raw log → citable `TelemetrySpan`s, persisted to a `TelemetrySink` | Log format and field mapping | Invalid log or write failure **stops the run** (`onError`, then `FAILED`) |
| 2 | Model reruns | `ModelRunnerAgent` | the same prompt to every model in parallel → `ModelRunResult` per model (output, latency, tokens) | (none) | Per-model errors and timeouts are isolated; that model is marked *not graded* |
| 3 | Diagnostics | `DiagnosticAgent` | spans → `DiagnosticReport` of cited crash findings | Failure-signature catalog | n/a (pure function) |
| 4 | Scoring | `DeterministicGrader` | `CriterionJudge` scores → `EvaluationResult` (PASS or HITL) | Rubric (criteria, thresholds, version) | Missing, invalid or off-rubric scores never become a verdict; that model goes to HITL |
| 5 | Reporting | `ReportingAgent` | results, telemetry and findings → master report (Markdown) | Report title and criteria columns | n/a (pure function) |

The orchestrator is [`ForensicPipeline`](backend/pipeline.py). It runs the phases in
order and derives every streamed frame from the agents' actual outputs.

### System architecture

```mermaid
flowchart LR
    subgraph Browser
        UI["Workbench client<br/>frontend/static/js/app.js"]
    end
    subgraph Server["Flask app (backend/app.py)"]
        API["Streaming controller<br/>validation, CSP, CORS"]
        P["ForensicPipeline<br/>backend/pipeline.py"]
    end
    PR[("Domain profile<br/>backend/profiles/name")]
    subgraph Agents["Agents: pure, domain-neutral logic"]
        I["LogIngestionAgent"]
        R["ModelRunnerAgent"]
        D["DiagnosticAgent"]
        G["DeterministicGrader<br/>zero LLM calls"]
        Rep["ReportingAgent"]
    end
    subgraph Ports["Ports and their adapters"]
        TS["TelemetrySink<br/>InMemory or BigQuery"]
        AM["AsyncModelsApi<br/>fixture or google-genai"]
        CJ["CriterionJudge<br/>fixture; production TBD"]
    end
    UI -- "GET or POST /api/chat/stream" --> API
    API -- "SSE: JSON-RPC 2.0 frames" --> UI
    API --> P
    PR -. "format, rubric, signatures, title" .-> API
    P --> I & R & D & G & Rep
    I --> TS
    R --> AM
    P --> CJ
```

### Run lifecycle and phase gates

```mermaid
flowchart LR
    S(["Request"]) --> P1["1. Ingest"] --> P2["2. Model reruns"] --> P3["3. Diagnostics"]
    P3 --> P4["4. Scoring"] --> P5["5. Report"] --> OK(["onRunComplete: COMPLETED"])
    P1 -->|"invalid log or sink failure"| E["onError"]
    P1 & P2 & P3 & P4 & P5 -->|"unexpected exception"| E
    E --> KO(["onRunComplete: FAILED"])
```

### Request sequence

```mermaid
sequenceDiagram
    participant UI as Workbench
    participant API as Flask app
    participant P as ForensicPipeline
    participant A as Agents
    UI->>API: GET /api/chat/stream (prompt, session_id)
    API->>P: run(ScenarioInput)
    P-->>UI: onAgentThought (plan)
    loop Phases 1 to 5
        P-->>UI: onAgentDelegation (hand-off)
        P->>A: invoke agent
        A-->>P: typed result
        P-->>UI: onAgentThought or onToolCall (result summary)
    end
    P-->>UI: onUiComponentDelivery (scorecard, diagnostics, report)
    P-->>UI: onRunComplete (COMPLETED or FAILED)
```

### Design principles

1. **Domain knowledge is data.** It lives in profiles, never in the engine.
2. **Neural layers propose, the symbolic layer decides.** Model output and judge scores are
   only *inputs*. Confidence and pass/fail are computed by deterministic Python.
3. **No uncited claims.** Diagnostics cite spans; the report only renders values that were
   actually measured and passed in.
4. **Determinism by construction.** There is no clock, randomness or I/O in the core logic.
   The clock and every adapter are injected.
5. **Fail closed, and visibly.** Invalid data and invalid profiles are rejected at the
   boundary with typed errors, and every run ends with a status frame.
6. **Ports and adapters.** Agents depend on small `Protocol`s, so tests use plain fakes and
   live services plug in at a single composition point.

## Domain profiles

A profile adapts the domain-neutral engine to one kind of system. It's selected with
`ANALYSIS_PROFILE` (web app) or `--profile` (CLI), and it's validated in full when it
loads, so a broken profile stops startup instead of failing mid-run.

### Bundled profiles

| Profile | For | Log format | Rubric | Notes |
| :--- | :--- | :--- | :--- | :--- |
| [`generic`](backend/profiles/generic) (default) | Any application or agent log | `auto` (JSON array, JSON Lines or plain text) | `generic-2026.12.0`: a **draft** rubric for judging a model's log analysis | Strict keyword matching in the CLI; demo is a checkout-service incident |
| [`netsuite`](backend/profiles/netsuite) | NetSuite Ask Oracle agent logs (`Test_full_log.json`) | `json_array`; `answer` is the user-visible field | `2026.11.0`: the agent's five `llm_judge_presets.json` criteria (`answerRelevance`, `plannerPlanEffectiveness`, `plannerExecutionTrajectory`, `partialResultCommunication`, `notAvailableHandling`) | Report title *Gemini Model Performance Analysis on NetSuite Scenarios*, plus the bill-number alias rule and ground-truth mock answers from the original NetSuite workbench. See its [README](backend/profiles/netsuite/README.md). |

### Profile files

| File | Required | Contents |
| :--- | :---: | :--- |
| `profile.json` | yes | `name`, `display_name`, `report_title`, optional `description`, optional `log_format`, optional `benchmark.alias_rules` |
| `rubric.json` | yes | `version`, `criteria` (list of `{name, description}`), optional `confidence_threshold` (default 0.60), `critical_floor` (default 0.20) and `description` |
| `signatures.json` | no | `{"<ExceptionName>": {"summary": "…", "remediation": "…"}}` (curated root-cause catalog) |
| `demo_scenario.json` | yes | `name`, `intent` (the UI button's prompt), `benchmark_prompt`, `log_file`, `model_outputs`, `criterion_scores`, optional `description` |
| *(demo log)* | yes | The file named by `log_file`, in the profile's own log format |
| `mock_answers.json` | no | `[{"pattern": "…", "answer": "…"}]`: ground-truth answers for the CLI's `--mock` mode |

`profile.json` field reference:

```json
{
  "name": "acme",
  "display_name": "ACME Platform Log Analysis Workbench",
  "description": "Optional free text.",
  "report_title": "ACME Model Performance Analysis",
  "log_format": {
    "format": "auto",
    "message_field": "message",
    "level_field": "level",
    "user_visible_field": "user_message",
    "text_pattern": "^(?P<timestamp>\\S+) (?P<level>[A-Z]+) (?P<message>.*)$"
  },
  "benchmark": {
    "alias_rules": [
      {"pattern": "ticket\\s*#\\d+", "note": "Accepted ticket numbers for internal IDs", "label": "ticket"}
    ]
  }
}
```

### Validation rules

Loading fails with a `ProfileError` naming the file and field when any of these is true:

- A required file or key is missing, or an **unknown key** is present (this catches typos).
- `name` doesn't match `[a-z0-9][a-z0-9_-]{0,63}`, or a display string is empty.
- `log_format.format` isn't one of `auto`, `json_array`, `json_lines`, `text`, or `text_pattern` isn't a valid regex.
- The rubric has no criteria, duplicate or invalid criterion names, thresholds outside [0, 1], or a critical floor at or above the confidence threshold.
- A signature lacks a summary or a remediation.
- `log_file` isn't a plain file name inside the profile, or the demo log doesn't parse with the profile's own format.
- A demo score is out of range, or doesn't cover exactly the rubric's criteria.

### Create a profile

1. Copy a bundled profile: `cp -r backend/profiles/generic ./profiles/acme`.
2. Edit `profile.json`: name, branding, and the field names your logs use.
3. Define your criteria in `rubric.json` and give it a fresh `version`.
4. Add signatures you have actually verified to `signatures.json` (or delete the file).
5. Replace the demo log and fixture scores with a representative, **synthetic** example.
6. Run it: `ANALYSIS_PROFILE=./profiles/acme python -m backend.app`. A value containing a
   path separator is loaded from disk; a bare name refers to a bundled profile.

To ship a profile with the application, put it in `backend/profiles/<name>/`.
`tests/unit/test_profiles.py` then validates it along with the others.

## Log formats

Ingestion turns every entry into a `TelemetrySpan`. The profile's `log_format` decides
how a payload is split into entries and which fields are read.

| `format` | Entry framing | Span index |
| :--- | :--- | :--- |
| `json_array` | A JSON array of objects | Array position |
| `json_lines` | One JSON object per line (blank lines skipped; `\r\n` tolerated) | 0-based physical line number |
| `text` | One entry per line, split into fields by `text_pattern` | 0-based physical line number |
| `auto` | Detects the format: starts with `[` → `json_array`; every non-blank line starts with `{` → `json_lines`; otherwise `text` | As above |

- **Content that looks like JSON must parse as JSON.** A truncated JSON array, or a JSON
  Lines file with one broken line, is rejected with the line number. It is never
  silently re-read as text.
- **Only `\n` separates lines.** Characters such as U+2028 can legally appear inside JSON
  strings and don't split a record.
- **Field mapping.** `message_field` (default `message`) is the evidence text,
  `level_field` (default `level`) is the severity (normalized to upper case), and
  `user_visible_field` (optional) is what the end user was shown. If entries lack the
  message field, a warning names the field, which usually means the profile's mapping is wrong.
- **Default text pattern:** an optional ISO-8601 timestamp, an optional (bracketed) level
  (`TRACE` … `CRITICAL`), then the message. A line that doesn't match becomes a message
  with no level. The named groups in a custom `text_pattern` become fields.

Example: with the default pattern, this plain-text log

```text
2026-12-01T10:00:03Z ERROR java.lang.IllegalStateException: lock held
[WARN] Recovered from TimeoutException
free text line
```

becomes three spans with levels `ERROR`, `WARN` and none. The first span's payload is
`{"timestamp": "2026-12-01T10:00:03Z", "level": "ERROR", "message": "java.lang.IllegalStateException: lock held"}`.

## Core concepts

### Deterministic grading

[`DeterministicGrader`](backend/agents/deterministic_grader.py) applies the active
profile's `Rubric` to criterion scores, each a number in [0, 1]:

```math
\text{confidence} = \frac{1}{n}\sum_{i=1}^{n} s_i
```

where *n* is the number of rubric criteria. The sum is exactly rounded (`math.fsum`), so
the order of the criteria can't change the result.

| Rule | Default | Effect |
| :--- | :--- | :--- |
| Confidence threshold (inclusive) | `0.60` | Below it: FAIL, routed to HITL |
| Critical floor (inclusive) | `0.20` | Any single criterion at or below it fails the model, whatever the mean |
| Rubric version | per profile | Stamped on every `EvaluationResult` for audit replay |

Scores are validated before grading. NaN, ±∞, values outside [0, 1], booleans, a blank
model name, and any missing or unknown criterion are rejected. NaN matters most, because
it would otherwise pass: every comparison with NaN is false.

The `generic` profile's **draft** rubric:

| Criterion | Description |
| :--- | :--- |
| `answerRelevance` | The answer addresses the question that was asked. |
| `evidenceGrounding` | Every factual claim is supported by, and points to, specific log entries. |
| `rootCauseAccuracy` | The stated cause is consistent with the logged evidence. |
| `completeness` | All failures and events relevant to the question are covered. |
| `uncertaintyHandling` | Gaps in the evidence are stated plainly instead of guessed at. |

> [!IMPORTANT]
> Changing any grading rule changes past verdicts. Give `rubric.json` a new `version` with
> every change so each stored verdict stays traceable to the rules that produced it.

### Citations and span IDs

Each log entry becomes a `TelemetrySpan` with a **content-addressed** ID:

```text
span-<entry index, 5 digits>-<first 12 hex chars of sha256(session_id, index, canonical JSON of the entry)>
e.g. span-00002-56c68c78f7fe
```

- The index points straight at the source entry. For line-based formats it's the
  physical line (0-based).
- Re-ingesting the same log in the same session reproduces the same IDs, so citations
  survive reruns.
- A different session gives different IDs. The workbench starts a new session per click,
  which is why the IDs you see change between runs.

### Crash diagnostics

[`DiagnosticAgent`](backend/agents/diagnostic_agent.py) reports **every** crash, in source order:

- An entry counts as a crash when its text contains an exception or error class name
  (`…Exception` or `…Error`, optionally package-qualified, e.g.
  `java.lang.IllegalStateException`, `KeyError`, `System.InvalidOperationException`) **and**
  its level isn't `TRACE`, `DEBUG`, `INFO`, `NOTICE`, `WARN` or `WARNING`. A missing level
  is treated as a possible crash.
- Root causes come only from the profile's `signatures.json`. Anything not in the catalog
  is labelled **Unclassified (manual triage)**, and no root cause is asserted. With no
  catalog at all, every crash is unclassified.
- **What the user saw** comes from the profile's `user_visible_field`. If the log didn't
  record one, the report says so instead of guessing.
- **What the server logged** is the log text (capped at 2,000 characters) inside a code
  fence the content can't break out of.

### Human-in-the-loop routing

| Situation | Scorecard verdict |
| :--- | :--- |
| Confidence below the threshold, or any criterion at or below the critical floor | `HITL`, with every failure reason listed |
| Its model run failed (error or timeout) | `NOT GRADED`, reason `run failed: …` |
| The judge returned missing, invalid or off-rubric scores | `NOT GRADED`, reason `no valid criterion scores: …` |

## Repository layout

```text
.
├── backend/
│   ├── app.py                  # Flask app factory: routes, validation, security headers, demo wiring
│   ├── wsgi.py                 # Production entry point (gunicorn backend.wsgi:app)
│   ├── config.py               # Settings: typed, validated environment configuration
│   ├── profile.py              # Domain profile loader and strict validation
│   ├── pipeline.py             # ForensicPipeline, Scenario, CriterionJudge port
│   ├── telemetry.py            # TelemetrySpan and content-addressed span IDs
│   ├── demo.py                 # Fixture-backed model and judge adapters for demo mode
│   ├── compat.py               # Opt-in a2a SDK type aliases (never fabricates modules)
│   ├── logging_config.py       # JSON structured logging for Cloud Logging
│   ├── markdown_utils.py       # Safe Markdown helpers: cell escaping, unbreakable code fences
│   ├── agents/
│   │   ├── log_ingestion_agent.py   # Phase 1: formats, field mapping, citable spans
│   │   ├── model_runner_agent.py    # Phase 2: parallel, bounded, timed model calls; genai client factory
│   │   ├── diagnostic_agent.py      # Phase 3: grounded crash findings
│   │   ├── deterministic_grader.py  # Phase 4: Rubric and the symbolic grading layer
│   │   ├── reporting_agent.py       # Phase 5: master report
│   │   └── run_model_comparison.py  # Legacy entry point for the CLI harness
│   ├── benchmark/              # Offline CLI harness
│   │   ├── cli.py              #   arguments, profile selection, orchestration, file output
│   │   ├── scenarios.py        #   scenario-* discovery and parsing
│   │   ├── keyword_eval.py     #   keyword evaluation, alias rules, replay majority rule
│   │   ├── mock_responses.py   #   profile mock answers with a generic fallback
│   │   └── reports.py          #   Markdown and CSV rendering (CSV-injection safe)
│   ├── db/
│   │   ├── bigquery_schemas.py # Table schemas; CLI emits bq-compatible JSON
│   │   └── telemetry_sink.py   # TelemetrySink port, InMemory and BigQuery adapters
│   ├── streaming/protocol.py   # Wire contract: frame types, SSE encoding, async-to-sync bridge
│   └── profiles/               # Bundled domain profiles (data only)
│       ├── generic/            #   default: auto-detected formats, draft generic rubric
│       └── netsuite/           #   NetSuite Ask Oracle agent logs
├── frontend/
│   ├── templates/index.html    # Workbench shell; title and run intent come from the profile
│   └── static/
│       ├── js/app.js           # SSE client and component factory (Tabs, Table, Card)
│       └── css/style.css
├── tests/
│   ├── unit/                   # Agents, profiles, config, protocol, sinks, logging, schemas
│   ├── integration/            # HTTP to SSE end to end, for both bundled profiles
│   ├── property/               # Hypothesis invariants and fuzzing (any rubric, every log format)
│   ├── security/               # Validation, headers, CORS, XSS sinks, escaping, CSV injection
│   ├── benchmark/              # CLI harness end to end
│   └── conftest.py             # Shared hermetic fixtures (fixed clock, test rubric, in-memory sink)
├── prompts/                    # Mission prompt, engineering protocol and reference guides
├── spec/                       # Target-state specification
├── tools/generate_diagram.py   # Renders architecture_diagram.jpg
├── FCot2.md                    # Fractal Chain of Thought 2.0 reasoning protocol
├── Dockerfile.cloudrun         # Production image (non-root, gunicorn gthread)
├── deploy.sh                   # BigQuery provisioning, Cloud Build and Cloud Run deploy
├── pyproject.toml              # pytest, coverage, mypy and pylint configuration
├── requirements.txt            # Runtime dependencies (pinned)
└── requirements-dev.txt        # Runtime plus test, lint and tooling dependencies
```

## Installation and local development

### Prerequisites

| Requirement | Needed for |
| :--- | :--- |
| Python **3.11+** (the container uses 3.11; the test suite currently runs on 3.14) | Everything (the code uses `asyncio.timeout` and `datetime.UTC`) |
| Google Cloud SDK (`gcloud`, `bq`) | Live adapters and deployment only |
| Docker | Building the container locally (optional) |

### Set up

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt     # use requirements.txt for runtime-only installs
```

### Google Cloud authentication (live adapters and deployment only)

Demo mode needs no credentials. For the live Gemini or BigQuery adapters:

```bash
gcloud init
gcloud config set project chayan-genai-bb
gcloud auth application-default login

export GOOGLE_GENAI_USE_VERTEXAI=true          # platform convention; the client also passes enterprise=True
export GOOGLE_CLOUD_PROJECT="chayan-genai-bb"
export GOOGLE_CLOUD_LOCATION="us-central1"
```

### Run

| Mode | Command | URL |
| :--- | :--- | :--- |
| Development server | `python -m backend.app` | <http://localhost:8001> |
| Another profile | `ANALYSIS_PROFILE=netsuite python -m backend.app` | <http://localhost:8001> |
| Custom profile directory | `ANALYSIS_PROFILE=./profiles/acme python -m backend.app` | <http://localhost:8001> |
| Production server, locally | `gunicorn --bind 127.0.0.1:8080 --worker-class gthread --threads 8 backend.wsgi:app` | <http://localhost:8080> |
| Different port | `PORT=8002 python -m backend.app` | <http://localhost:8002> |

The development server binds to `127.0.0.1` by default. Set `HOST=0.0.0.0` only if you
deliberately want it reachable from your network.

## Configuration

All configuration comes from environment variables, parsed once into the immutable
[`Settings`](backend/config.py) object and injected into each component.

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `ANALYSIS_PROFILE` | `generic` | Bundled profile name, or a path to a profile directory |
| `GOOGLE_CLOUD_PROJECT` | `chayan-genai-bb` | GCP project for Gemini and BigQuery |
| `GOOGLE_CLOUD_LOCATION` | `us-central1` | Gemini Enterprise region |
| `BENCHMARK_MODELS` | `gemini-3.5-flash,gemini-3.6-flash,gemini-3.7-flash,gemini-3.8-flash` | Comma-separated model roster (order is preserved in output) |
| `MODEL_TIMEOUT_S` | `60` | Hard deadline per model call, in seconds |
| `MODEL_MAX_CONCURRENCY` | `4` | Maximum model calls in flight at once |
| `MODEL_RETRY_ATTEMPTS` | `3` | SDK-level retry attempts with exponential backoff |
| `BIGQUERY_DATASET` | `log_analysis_benchmarking` | Telemetry dataset (was `netsuite_benchmarking`) |
| `BIGQUERY_TELEMETRY_TABLE` | `telemetry_spans` | Telemetry table |
| `CORS_ALLOWED_ORIGINS` | *(empty: CORS disabled)* | Comma-separated origin allowlist |
| `HOST` | `127.0.0.1` | Development server bind address |
| `PORT` | `8001` (container: `8080`) | Development server port; Cloud Run injects its own value |

The app refuses to start when a value is malformed: a non-numeric number, a port outside
1–65535, a non-positive timeout, concurrency or retry count below 1, an empty or
duplicated model roster, a wildcard (`*`) CORS origin, or a profile that doesn't exist or
fails validation. Bad settings raise `ConfigError`; profile problems raise `ProfileError`.

## HTTP API reference

| Method and path | Purpose |
| :--- | :--- |
| `GET /` | The workbench UI (title and run intent from the active profile) |
| `GET /static/<path>` | UI assets |
| `GET` or `POST /api/chat/stream` | Run the pipeline and stream frames (SSE) |
| `GET /api/session` | Issue a new session ID |
| `GET /healthz` | Liveness probe |

### `GET` or `POST /api/chat/stream`

Runs one pipeline execution over the configured scenario and streams
[frames](#streaming-protocol) as `text/event-stream`.

> [!NOTE]
> The request supplies the **intent** and **session** only. The log being analysed and
> the benchmark prompt come from the scenario the app was created with: the active
> profile's demo scenario by default (see [wiring live mode](#wire-live-mode)).

| Parameter | Type | Required | Rules |
| :--- | :--- | :--- | :--- |
| `prompt` | string | no | Trimmed; blank becomes `Execute master scenario`; at most 2,000 characters |
| `session_id` | string | no | Must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`; generated (`session-<32 hex>`) if missing or empty |

For `GET`, send the parameters as a query string. For `POST`, send a JSON **object** body.
A body that isn't JSON is treated as empty; a JSON value that isn't an object is rejected.

```bash
curl -N http://localhost:8001/api/chat/stream \
  -H 'Content-Type: application/json' \
  -d '{"prompt": "Run checkout incident scenario", "session_id": "demo-001"}'
```

**Responses**

| Status | Body | When |
| :--- | :--- | :--- |
| `200` | SSE stream; headers include `Cache-Control: no-cache` and `X-Accel-Buffering: no` | Valid request. Pipeline failures are reported *inside* the stream (`onError`) |
| `400` | `{"error": "<user-safe message>"}` | Validation failure, e.g. `{"error": "'session_id' must match [A-Za-z0-9._-]{1,64}."}` |

### `GET /api/session`

```json
{"session_id": "session-f28a1b7868c64d97b5800e22cbe38770", "lifecycle_state": "ACTIVE", "ttl": 3600}
```

Stateless: it generates a fresh, unguessable ID on every call. No server-side session
store exists yet, so `ttl` is informational.

### `GET /healthz`

```json
{"status": "ok"}
```

### Response headers (every route)

| Header | Value |
| :--- | :--- |
| `Content-Security-Policy` | `default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'` |
| `X-Content-Type-Options` | `nosniff` |
| `X-Frame-Options` | `DENY` |
| `Referrer-Policy` | `no-referrer` |

## Streaming protocol

Each SSE event is a single `data:` line holding a **JSON-RPC 2.0 notification**
(`jsonrpc`, `method`, `params`, and no `id`). The definitions live in
[`backend/streaming/protocol.py`](backend/streaming/protocol.py), which is the contract
the client in `app.js` relies on.

| Method | `params` | Emitted when | Rendered as |
| :--- | :--- | :--- | :--- |
| `onAgentThought` | `author`, `message` | An agent reports progress or a result | Trace row |
| `onAgentDelegation` | `author`, `target`, `message` | The orchestrator hands a phase to an agent | Topology card (`author` ➔ `target`) |
| `onToolCall` | `author`, `tool`, `arguments` | A tool is invoked (e.g. `SymbolicEvaluator` with the active rubric) | Highlighted trace row |
| `onUiComponentDelivery` | `author`, `ui_specification` (`"0.9"`), `payload` | Final results are ready | Component factory (see below) |
| `onError` | `author`, `phase` (`ingestion` or `internal`), `message` | A phase failed | Red trace row |
| `onRunComplete` | `session_id`, `status` (`COMPLETED` or `FAILED`) | Always the last frame | Closes the stream |

**Guarantees**

- `onRunComplete` is always the final frame. On failure, `onError` immediately precedes it.
- Frames are always one line: newlines inside values are JSON-escaped, so a frame can never
  split into multiple SSE fields.
- Error messages are safe to show users. Unexpected exceptions become
  `Internal error; reference session <id> in server logs.`, and the stack trace goes to
  the server log only.

**Example frames:** three from a `generic` demo run (19 frames in total), plus the error
frame a truncated log produces:

```json
{"jsonrpc": "2.0", "method": "onAgentDelegation",
 "params": {"author": "Forensic_Orchestrator_Agent", "target": "Log_Ingestion_Agent",
            "message": "Phase 1: normalizing test log."}}

{"jsonrpc": "2.0", "method": "onToolCall",
 "params": {"author": "Deterministic_Scoring_Agent", "tool": "SymbolicEvaluator",
            "arguments": {"confidence_threshold": 0.6, "critical_floor": 0.2,
                          "rubric_version": "generic-2026.12.0",
                          "criteria": ["answerRelevance", "evidenceGrounding", "rootCauseAccuracy",
                                       "completeness", "uncertaintyHandling"]}}}

{"jsonrpc": "2.0", "method": "onError",
 "params": {"author": "Log_Ingestion_Agent", "phase": "ingestion",
            "message": "Invalid JSON payload provided to LogIngestionAgent."}}

{"jsonrpc": "2.0", "method": "onRunComplete",
 "params": {"session_id": "demo-001", "status": "COMPLETED"}}
```

**UI component payloads** (`onUiComponentDelivery.params.payload`):

| Component | Shape |
| :--- | :--- |
| `Tabs` | `{"type": "Tabs", "id": str, "components": [component, ...]}` |
| `Table` | `{"type": "Table", "title": str, "headers": [str], "rows": [[str]]}` |
| `Card` | `{"type": "Card", "title": str, "content": str}` (content is shown as plain text) |

The final delivery is a `Tabs` with three children: a **Deterministic Scorecard**
`Table` (Model, Verdict, Confidence, Failure Reasons), a **Crash Diagnostics** `Card`,
and a **Master Report** `Card`.

## Frontend workbench

The client in [`frontend/static/js/app.js`](frontend/static/js/app.js) is dependency-free:

- **Profile-driven branding.** The page title and heading come from the profile's
  `display_name`; the button's run intent comes from the demo scenario's `intent`. Both are
  HTML-escaped by the template engine.
- **One stream at a time.** Starting a run closes any previous `EventSource`, and every
  run gets a new session ID (`crypto.randomUUID()`).
- **Explicit lifecycle.** The stream closes on `onRunComplete`. If the connection drops
  before that, the trace shows *Connection to the orchestrator was lost.*
- **Component factory.** Renders `Tabs` (with working tab switching and ARIA roles),
  `Table` and `Card`. Unknown component types render a visible placeholder.
- **XSS-safe by construction.** All server-provided text goes through `textContent`,
  never `innerHTML`. A security test fails the build if an HTML sink is added back.
- **CSP-compatible.** No inline scripts or handlers; the script loads from `/static/`.

## Offline benchmark harness (CLI)

The harness evaluates logged agent answers (or mock answers) from test-harness output
folders across models, and writes a Markdown report and a CSV benchmark.

```bash
python -m backend.benchmark.cli --data-dir ./runs                          # replay logged answers
python -m backend.benchmark.cli --data-dir ./runs --profile netsuite       # NetSuite alias rules and mocks
python -m backend.benchmark.cli --data-dir ./runs --mock                   # mock-answer dry run
python -m backend.benchmark.cli --data-dir ./runs --models m1 m2 --output-prefix nightly
```

The legacy entry point `python backend/agents/run_model_comparison.py …` accepts the same flags.

### Expected data layout

```text
<data-dir>/
└── scenario-<name>/              # only directories starting with "scenario-" are scanned, in sorted order
    ├── config.json               # required
    ├── test_full_log.json        # required
    ├── metadata.json             # optional: test.displayName becomes the test-suite name
    └── llm_judge_presets.json    # optional: preset name -> rubric text
```

| File | Fields read |
| :--- | :--- |
| `config.json` | `timestamp` (ISO date prefix), `configurationParameters.modelOverrides` (the model a run is attributed to), `test_script[]` with `id`, `question`, `expectations[].params.{expectedKeywords, expectedMetricIds, expectedCriterion.{definition, preset}}` |
| `test_full_log.json` | An array of runs: `questionId`, `iterationNum`, `answer`, `passed`, `durationToAnswer` (ms), `durationToTtft` (ms), `tokenUsage.calls[].totalTokens` |

Any test harness that writes this layout can be evaluated. Scenarios missing a required
file are skipped, unreadable files are skipped with a warning, and malformed questions
are skipped individually without stopping the run.

### Flags

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--data-dir PATH` | current directory | Folder containing `scenario-*` directories |
| `--profile NAME_OR_PATH` | `generic` | Supplies ID alias rules and mock answers |
| `--models M [M ...]` | every model found in the scenarios | Must match the names recorded in `modelOverrides` |
| `--mock` | off | Evaluate mock answers instead of logged ones |
| `--replay-logs` | (implied) | Accepted for backward compatibility; replay is the default unless `--mock` is set |
| `--smart-tolerance` / `--no-smart-tolerance` | on | Apply the profile's ID alias rules (no effect if it defines none) |
| `--output-prefix P` | `local_evaluation` | Writes `P_report.md` and `P_benchmark.csv` in the current directory |

### Evaluation rules

- **Keyword match:** an answer passes when it contains every expected keyword
  (case-insensitive). Score = matched ÷ expected.
- **Replay mode:** a question passes for a model when at least **50%** of its logged
  runs pass. Latency is the mean `durationToAnswer`. With no logged runs it FAILs with
  the note *No runs*.
- **Mock mode:** uses the profile's `mock_answers.json` where a pattern matches the
  question ID, and a generic keyword-bearing answer otherwise. Latency is a fixed
  **0.55 s** placeholder, because no model is called.
- **ID alias rules** (profile-supplied): waive only missing keywords that are **purely
  numeric IDs**, and only when the answer contains at least as many matches of the rule's
  pattern. For example, the NetSuite profile accepts `Bill 155` for record ID `7068`. A
  rule never waives values such as amounts or names. The generic profile defines none,
  so matching is strict.
- **Model attribution:** if a scenario overrides several models, runs are attributed to
  the alphabetically first one (with a warning). Blank model names are ignored.
- **CSV safety:** cells starting with `=`, `+`, `-`, `@`, tab or CR are prefixed with `'`
  so spreadsheets don't execute them as formulas.

| Exit code | Meaning |
| :---: | :--- |
| `0` | Reports written |
| `1` | No benchmark questions, or no models, found |
| `2` | `--data-dir` doesn't exist, or the profile is unknown or invalid |

## Data model (BigQuery)

Schemas live in [`backend/db/bigquery_schemas.py`](backend/db/bigquery_schemas.py),
which is the single source of truth. `deploy.sh` creates the tables from it.

**`telemetry_spans`**, written by phase 1 through the BigQuery sink:

| Column | Type | Mode | Notes |
| :--- | :--- | :--- | :--- |
| `session_id` | STRING | REQUIRED | Evaluation session |
| `agent_name` | STRING | REQUIRED | `Log_Ingestion_Agent` |
| `span_id` | STRING | REQUIRED | Content-addressed; encodes the entry or line index |
| `raw_context` | STRING | NULLABLE | The entry's message field |
| `normalized_json` | JSON | NULLABLE | Canonical JSON of the whole entry |
| `timestamp` | TIMESTAMP | REQUIRED | Ingestion time (UTC) |

**`evaluation_results`**: the schema is provisioned, but the pipeline doesn't write to it yet (see roadmap):

| Column | Type | Mode |
| :--- | :--- | :--- |
| `session_id`, `model_name` | STRING | REQUIRED |
| `passed`, `is_hitl_required` | BOOLEAN | REQUIRED |
| `confidence_score` | FLOAT | REQUIRED |
| `failure_reasons` | STRING | REPEATED |
| `rubric_version` | STRING | NULLABLE |

```bash
python -m backend.db.bigquery_schemas telemetry_spans > telemetry_spans.json   # bq-compatible schema
```

A contract test checks that the rows the ingestion agent produces match this schema
column for column.

## Testing and quality gates

```bash
python -m pytest                    # all 276 tests (about 2 s)
python -m pytest --cov              # plus the line+branch coverage gate (fails below 90%; currently 99.4%)
python -m pytest tests/integration  # a single suite
python -m pytest -m security        # by marker: integration | security | property | performance
python -m mypy                      # strict mode over backend/, tests/ and tools/
python -m pylint backend tools      # currently 10.00/10
```

| Suite | Tests | What it protects |
| :--- | ---: | :--- |
| `tests/unit/` | 185 | Agents, rubric rules, all log formats, profile loading and validation, config, protocol, sinks, logging, schema contract |
| `tests/integration/` | 22 | HTTP to SSE end to end for both bundled profiles, phase gates, failure containment, NetSuite parity, disconnect cleanup |
| `tests/property/` | 11 | Hypothesis: grading invariants for *any* valid rubric, ingestion fuzzing for every format, escaping, alias-rule scope |
| `tests/security/` | 24 | 400s on bad input, security headers, CORS policy, XSS sinks, profile text escaping, inline scripts, CSV injection |
| `tests/benchmark/` | 34 | Scenario loading, keyword and alias rules, mock answers, model discovery, profile selection, CLI end to end |

**Conventions** (enforced by [`pyproject.toml`](pyproject.toml)):

- `filterwarnings = error`: new deprecations and resource leaks fail the build.
- Tests are hermetic: no network, a fixed clock fixture, a neutral test rubric, and
  in-memory sinks. Fakes are preferred to patching; only the SDK-wiring test patches
  `genai.Client`.
- **NetSuite parity guard.** An integration test asserts that the `netsuite` profile
  reproduces the original workbench's verdicts and its exact content-addressed span IDs.
- `asyncio_mode = auto` and `--import-mode=importlib`.

### Status against the GEMINI.md definition of done

[`prompts/GEMINI.md`](prompts/GEMINI.md) defines four gates. Current status:

| Gate | Status | Notes |
| :--- | :---: | :--- |
| 1. Static type and lint | ✅ | `mypy --strict` clean on 46 files; pylint 10.00/10. Ruff isn't configured. |
| 2. Unit, property and fault injection | ⚠️ Partial | Covered: NaN and boundary scores, hung-model timeouts, isolated model failures, malformed and off-rubric judge scores, malformed logs in every format. Not covered: no test injects HTTP `429`/`503` at the transport layer (retries are delegated to the SDK's `HttpRetryOptions`). |
| 3. Grounding and security | ⚠️ Partial | Covered: every crash finding is cited, the report renders only measured values, and input validation and output encoding are tested. Not covered: there is no token or tool-scope authorization layer, so expired or cross-tenant tokens can't be tested yet. |
| 4. Architectural layering | ❌ | No automated import-closure check exists yet. |

## Observability

- **Structured logs.** Entry points (`backend/wsgi.py` and `python -m backend.app`) install
  a JSON formatter. Every line has `time`, `severity`, `logger` and `message`, plus
  `session_id`, `model`, `phase`, `span_id` and `exception` when present, so Cloud
  Logging can filter by session or severity. Library modules never configure logging when
  imported; only the entry points do.
- **Profile misconfiguration.** Ingestion logs a warning when entries lack the profile's
  message field.
- **Health.** `GET /healthz` works as a Cloud Run or GKE liveness probe.
- **Run telemetry.** Per-model latency and token usage appear in the trace and in the
  report's *Model Performance* section.

## Security model

| Concern | Control | Location |
| :--- | :--- | :--- |
| Malformed or hostile requests | Typed validation with user-safe 400s; prompt length cap; session ID allowlist regex | `backend/app.py` |
| XSS through log, model or profile content | `textContent`-only rendering; template autoescaping; no inline scripts; strict CSP | `frontend/`, `SECURITY_HEADERS` |
| Markdown injection in reports | Cell and title escaping; code fences longer than any backtick run in the content | `backend/markdown_utils.py` |
| Spreadsheet formula injection | `csv_safe` on every exported cell | `backend/benchmark/reports.py` |
| Untrusted profile files | Strict schema (unknown keys rejected); profile names and `log_file` restricted to plain names, so a profile can't reach outside its own directory | `backend/profile.py` |
| Cross-origin access | CORS off by default; allowlist only; wildcard rejected at startup | `backend/config.py` |
| Information leakage | Unexpected errors return a generic message; details go to server logs only | `backend/pipeline.py` |
| Very large logs | Ingestion rejects logs with more than 100,000 entries | `backend/agents/log_ingestion_agent.py` |
| Container hardening | Non-root user (UID 10001), minimal `python:3.11-slim` base | `Dockerfile.cloudrun` |
| Public exposure | `deploy.sh` deploys IAM-authenticated by default | `deploy.sh` |
| Supply chain | Pinned runtime dependencies; gunicorn 23.0.0 (fixes CVE-2024-1135 and CVE-2024-6827); test tooling excluded from the image | `requirements*.txt` |

## Deployment

### Container

```bash
docker build -f Dockerfile.cloudrun -t log-analysis-workbench .
docker run --rm -p 8080:8080 -e ANALYSIS_PROFILE=generic log-analysis-workbench   # http://localhost:8080
```

The image runs `gunicorn` with one `gthread` worker and 8 threads, bound to `$PORT`
(default `8080`). Bundled profiles ship inside the image.

### Cloud Run

```bash
./deploy.sh                                   # IAM-authenticated service, generic profile
ANALYSIS_PROFILE=netsuite ./deploy.sh         # deploy with another bundled profile
ALLOW_UNAUTHENTICATED=true ./deploy.sh        # explicit opt-in to public access
```

`deploy.sh` does three things:

1. Creates the BigQuery dataset and both tables from the schema registry if they don't
   exist. It's idempotent and never overwrites existing tables.
2. Builds `Dockerfile.cloudrun` with Cloud Build.
3. Deploys to Cloud Run (2 GiB memory, 2 vCPU), passing the GCP settings,
   `ANALYSIS_PROFILE` and `BIGQUERY_DATASET` to the service.

| Variable | Default |
| :--- | :--- |
| `PROJECT_ID` | `chayan-genai-bb` |
| `LOCATION` | `us-central1` |
| `DATASET_NAME` | `log_analysis_benchmarking` |
| `SERVICE_NAME` | `log-analysis-workbench` |
| `IMAGE_URI` | `gcr.io/${PROJECT_ID}/log-analysis-workbench:latest` |
| `ANALYSIS_PROFILE` | `generic` |
| `ALLOW_UNAUTHENTICATED` | `false` |
| `PYTHON` | `python3` (used to emit the schemas) |

The deploying identity needs permission to create BigQuery datasets and tables, submit
Cloud Build jobs, and deploy Cloud Run services.

> [!TIP]
> Each open SSE stream holds one gunicorn thread, which means 8 concurrent streams per
> instance. Cloud Run's default request concurrency is higher than that, so consider
> adding `--concurrency=8` to the deploy command. Extra streams then trigger new
> instances instead of queueing behind long-running ones.

## Migrating from the NetSuite-specific version

Releases before the generic rename hardcoded NetSuite behaviour. Everything still exists,
now as the `netsuite` profile.

**Keep an existing deployment on its current resources.** The default dataset, service
and image names changed, so pass the old names explicitly:

```bash
DATASET_NAME=netsuite_benchmarking SERVICE_NAME=deterministic-grader-agent \
IMAGE_URI=gcr.io/<project>/deterministic-grader:latest ANALYSIS_PROFILE=netsuite ./deploy.sh
```

**Behaviour changes**

| Before | Now |
| :--- | :--- |
| NetSuite rubric, title, signatures and demo always active | Selected with `ANALYSIS_PROFILE=netsuite` (default `generic`) |
| Ingestion accepted only a JSON array with fixed field names | `auto`, `json_array`, `json_lines` or `text`, with configurable fields |
| CLI `--models` defaulted to three hardcoded NetSuite model names | Defaults to every model found in the data |
| CLI smart tolerance always accepted bill numbers | Only when the profile defines alias rules (`--profile netsuite`) |
| CLI output prefix `local_oct1_evaluation` | `local_evaluation` |
| BigQuery dataset `netsuite_benchmarking`; service `deterministic-grader-agent` | `log_analysis_benchmarking`; `log-analysis-workbench` |
| Report summary said "Gemini model variant(s)"; "1 were routed" | "model variant(s)"; singular and plural handled correctly |

**Python API changes** (no callers outside this repository were found)

| Before | Now |
| :--- | :--- |
| `EvaluationPayload(model, answer_relevance=…, …)`, `EvaluationPayload.from_preset_scores(…)` | `EvaluationPayload(model, {criterion: score})` |
| `GradingPolicy`, `CRITERIA`, `RUBRIC_VERSION`, `DeterministicGrader()` | `Rubric(version, criteria, …)`, `DeterministicGrader(rubric)` (both usually come from the profile) |
| `ReportingAgent(session_id)`, `REPORT_TITLE` | `ReportingAgent(session_id, criteria, title=…)`, `DEFAULT_REPORT_TITLE` |
| `DiagnosticAgent(session_id)` with built-in `KNOWN_SIGNATURES` | `DiagnosticAgent(session_id, signatures)` |
| `LogIngestionAgent(session_id, sink)` | `LogIngestionAgent(session_id, sink, log_format=LogFormatSpec(…))` |
| `create_app(settings, scenario=DemoScenario)`, `load_demo_scenario()` | `create_app(settings, profile=…, scenario=Scenario)`, `load_profile(…)` |
| `evaluate_response(…, smart_tolerance=True)` | `evaluate_response(…, alias_rules=profile.benchmark.alias_rules)` |

## Extending the platform

### Support a new system

Create a profile (see [Create a profile](#create-a-profile)). No code changes are needed
for new log fields, criteria, failure signatures or branding.

### Add or change a model

Set `BENCHMARK_MODELS`. In demo mode, also add the model's output and its criterion
scores to the profile's `demo_scenario.json`. Without them the model shows as
`NOT GRADED (run failed: …)`, which is the same handling a real unknown model gets.

### Wire live mode

Implement a `CriterionJudge` (any object with `score(model_name, output) -> Mapping[str, float]`
that returns one score per rubric criterion), then compose the live adapters at the app's
composition point:

```python
from collections.abc import Mapping
from pathlib import Path

from backend.agents.deterministic_grader import DeterministicGrader
from backend.agents.diagnostic_agent import DiagnosticAgent
from backend.agents.log_ingestion_agent import LogIngestionAgent
from backend.agents.model_runner_agent import ModelRunnerAgent, create_genai_client
from backend.agents.reporting_agent import ReportingAgent
from backend.app import create_app
from backend.config import Settings
from backend.db.telemetry_sink import create_bigquery_sink
from backend.pipeline import AgentsFactory, CriterionJudge, PipelineAgents, Scenario
from backend.profile import Profile, load_profile


class MyJudge:
    """Your CriterionJudge: returns one score in [0, 1] per rubric criterion."""

    def score(self, model_name: str, output: str) -> Mapping[str, float]:
        raise NotImplementedError


def live_agents_factory(
    settings: Settings, profile: Profile, judge: CriterionJudge
) -> AgentsFactory:
    client = create_genai_client(settings)  # enterprise=True, SDK retries
    sink = create_bigquery_sink(settings.project, settings.telemetry_table_id)

    def build(session_id: str) -> PipelineAgents:
        return PipelineAgents(
            ingestion=LogIngestionAgent(session_id, sink, log_format=profile.log_format),
            runner=ModelRunnerAgent.from_settings(session_id, settings, client=client),
            diagnostic=DiagnosticAgent(session_id, profile.signatures),
            grader=DeterministicGrader(profile.rubric),
            judge=judge,
            reporter=ReportingAgent(
                session_id, profile.rubric.criterion_names, title=profile.report_title
            ),
        )

    return build


settings = Settings.from_env()
profile = load_profile(settings.analysis_profile)
scenario = Scenario(
    name="Production incident 2026-12-01",
    intent="Analyse checkout failures",
    benchmark_prompt="Explain why orders failed and cite the supporting log lines.",
    raw_log=Path("service.log.jsonl").read_text(encoding="utf-8"),
)
app = create_app(
    settings,
    profile=profile,
    agents_factory=live_agents_factory(settings, profile, MyJudge()),
    scenario=scenario,
)
```

A judge may be LLM-backed. Its scores are still only *inputs*: invalid or off-rubric
values are rejected, and the deterministic grader alone decides the verdict.

### Add a known failure signature

Add an entry to the profile's `signatures.json` with a reviewed summary and remediation.
Phrase the summary as a known pattern to verify, not as a certainty.

### Change grading rules

Edit the profile's `rubric.json` (criteria, `confidence_threshold`, `critical_floor`)
and **give it a new `version`**. The property tests check the grading invariants for any
valid rubric.

### Add a frame type or UI component

1. Add a `Frame` subclass with a unique `METHOD` (or a component builder) in
   `backend/streaming/protocol.py`.
2. Handle it in `app.js`: add an entry to `this.handlers`, or a case in `buildComponent`.
   Render text with `textContent` only.
3. Add the method to `EXPECTED_METHODS` in `tests/integration/test_app_stream.py`.

## Troubleshooting

| Symptom | Cause and fix |
| :--- | :--- |
| `ProfileError: Unknown profile 'x'` | Not a bundled profile name. Use `generic`, `netsuite`, or a path containing a separator (`./profiles/x`). |
| `ProfileError: … unknown keys ['…']` | A typo in a profile file; the message names the file and key. |
| `ProfileError: … demo log …` or `Criterion mismatch` at startup | The demo log doesn't parse with the profile's `log_format`, or demo scores don't match the rubric's criteria. |
| Crash findings show *Not captured in telemetry* | The profile's `user_visible_field` is unset, or the log doesn't contain that field. |
| Warning `N of M entries lack the 'message' field` | The profile's `message_field` doesn't match your logs. |
| `ConfigError: PORT='eighty' is not a valid int` (or similar) at startup | A malformed environment variable. Fix or unset it; see [Configuration](#configuration). |
| `Address already in use` or `Port 8001 is in use by another program` | Run on another port: `PORT=8002 python -m backend.app`. |
| `400 {"error": "'session_id' must match …"}` | Session IDs allow `[A-Za-z0-9._-]`, up to 64 characters, starting with a letter or digit. |
| Trace shows *Connection to the orchestrator was lost.* | The stream ended before `onRunComplete`, usually because the server stopped or a proxy cut the connection. Check the server logs. |
| Span IDs differ between runs | Expected: each click starts a new session, and span IDs are scoped to the session. Same session and same log give the same IDs. |
| `DefaultCredentialsError` | Only the live adapters need credentials. Run `gcloud auth application-default login`. |
| `AttributeError` mentioning `asyncio.timeout` or `datetime.UTC` | The Python version is older than 3.11. |
| Tests fail on a new `DeprecationWarning` | Intentional (`filterwarnings = error`). Fix the cause, or add a narrowly scoped ignore with a comment in `pyproject.toml`. |
| CLI prints `No benchmark questions found` or `No models found` and exits with code 1 | `--data-dir` has no usable `scenario-*` folders, or no `modelOverrides`; pass `--models`. |

## Project documents

| Document | Contents |
| :--- | :--- |
| [`prompts/master_prompt.md`](prompts/master_prompt.md) | Mission, requirements R1–R6 (R6: domain neutrality), required GCP services, and the done criteria |
| [`prompts/examples/netsuite_master_prompt.md`](prompts/examples/netsuite_master_prompt.md) | The original NetSuite-specific brief, preserved verbatim |
| [`prompts/GEMINI.md`](prompts/GEMINI.md) | Engineering protocol and definition of done for this repository |
| [`spec/01_system_architecture.md`](spec/01_system_architecture.md) | Target-state architecture, GCP service mapping and domain profiles |
| [`spec/02_agent_orchestration.md`](spec/02_agent_orchestration.md) | Agent roster and responsibilities |
| [`spec/03_operational_workflow.md`](spec/03_operational_workflow.md) | Phase-by-phase lifecycle and done criteria |
| [`spec/04_visualizations.md`](spec/04_visualizations.md) | Architecture, orchestration and workflow diagrams |
| [`backend/profiles/netsuite/README.md`](backend/profiles/netsuite/README.md) | What the NetSuite profile contains and how it maps to the original workbench |
| [`prompts/architecture.md`](prompts/architecture.md) | Reference pattern: supervisor orchestration with SSE trace streaming and a dynamic UI |
| [`prompts/orchestration.md`](prompts/orchestration.md) | Reference pattern: an FCoT hub-and-spoke orchestrator, written for a loan-underwriting domain |
| [`prompts/sequential_multi_agent_development_guide.md`](prompts/sequential_multi_agent_development_guide.md) | ADK and A2UI integration guidance (source of the `a2a` compatibility shim) |
| [`FCot2.md`](FCot2.md) | The Fractal Chain of Thought 2.0 reasoning protocol |
| `architecture_diagram.jpg` | Rendered by `python -m tools.generate_diagram`; re-run it after topology changes |

> [!NOTE]
> The `spec/` documents describe the **target state**. Several services they mention are
> not implemented yet; the next section lists them.

## Roadmap and known limitations

| Item | Status |
| :--- | :--- |
| Production `CriterionJudge` (LLM judge with structured output, or a deterministic scorer) | **Open decision, and it blocks live mode** |
| Review of the `generic` profile's draft rubric (criteria and thresholds) | **Needs owner sign-off** before generic verdicts are relied on |
| Persisting `EvaluationResult`s to `evaluation_results` | Schema ready; writer not implemented |
| Accepting uploaded logs and scenarios through the API or Cloud Storage | Not implemented; the scenario is fixed when the app is created |
| Target-state services from `spec/`: Cloud Storage triggers, Document AI, Apigee, Looker, Agent Gateway, Agent Identity (SPIFFE), GKE, Terraform, Google Docs delivery | Not implemented |
| Migrating the agents onto Google ADK | Not started; the agents are plain Python classes behind typed ports |
| Application-level authentication and authorization | Not implemented; rely on Cloud Run IAM (`deploy.sh` default) |
| Server-side session store | Not implemented; `/api/session` is stateless |
| Executed browser tests (Playwright) for `app.js` | Not implemented; frontend checks are static, plus manual browser verification |
| GEMINI.md gates 2–4 gaps (transport-level 429/503 tests, token/scope tests, import-closure check) | See the [definition-of-done status](#status-against-the-geminimd-definition-of-done) |
| Moving images from `gcr.io` (Container Registry is deprecated) to Artifact Registry | `IMAGE_URI` is already overridable |
| CI pipeline running the quality gates | Not set up; the commands are listed under [Testing and quality gates](#testing-and-quality-gates) |

## Contributing

1. **Branch and change.** Keep changes small and focused. Every behaviour change ships
   with tests.
2. **Run the gates.** `pytest --cov`, `mypy` and `pylint` must all pass with zero warnings.
   That is the definition of done in `prompts/GEMINI.md`.
3. **Follow the conventions:**
   - Google Python Style Guide, 100-column lines, type hints everywhere, and docstrings
     on the public API.
   - Domain knowledge belongs in profiles, not in engine code.
   - No clock, randomness or I/O in core logic: inject them.
   - Never let model output decide a score or verdict. It may only feed the deterministic grader.
   - Escape all untrusted text for its destination (HTML, Markdown, CSV).
   - Any grading-rule change gets a new rubric `version`.
4. **Describe the why.** In the change description, explain the motivation, any behaviour
   changes, and how you verified them.
