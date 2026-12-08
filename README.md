# NetSuite AI Benchmarking Platform

**An explainable benchmarking workbench for Gemini models on NetSuite agent logs.**
It ingests NetSuite test logs, reruns the same prompt across several Gemini models
in parallel, diagnoses system crashes with cited evidence, grades every model with a
deterministic (zero-LLM) rubric, and compiles a master report. Every step streams
live to a browser workbench over Server-Sent Events.

> [!NOTE]
> **Current status: demo mode.** The full pipeline code runs end to end, but model
> outputs and criterion scores come from a bundled synthetic fixture, so a run needs
> no network access, no credentials and no API spend. The live adapters (Gemini
> Enterprise client, BigQuery sink) are implemented and unit tested. Wiring them into
> the workbench is blocked on one open decision: where the per-criterion scores come
> from. See [Roadmap and known limitations](#roadmap-and-known-limitations).

---

## Contents

- [Overview](#overview)
- [Quick start](#quick-start)
- [How it works](#how-it-works)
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
- [Extending the platform](#extending-the-platform)
- [Troubleshooting](#troubleshooting)
- [Project documents](#project-documents)
- [Roadmap and known limitations](#roadmap-and-known-limitations)
- [Contributing](#contributing)

---

## Overview

Performance engineers comparing LLMs on NetSuite workflows need answers they can
defend: *why* a model passed or failed, *which* log line proves a crash happened,
and whether a rerun gives the same verdict. This platform is built around those
requirements:

| Capability | What it means in practice |
| :--- | :--- |
| **Neuro-symbolic separation** | Models generate answers; a deterministic grader with no LLM calls owns every score, confidence value and pass/fail decision. |
| **Mechanical grounding** | Every crash finding cites a telemetry span ID. Unknown failures are reported as *unclassified* rather than given an invented root cause. |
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
git clone <repo-url> log_analysis && cd log_analysis
python3 -m venv .venv && source .venv/bin/activate      # Python 3.11+
pip install -r requirements-dev.txt
python -m backend.app                                   # serves http://localhost:8001
```

Open <http://localhost:8001> and click **Initialize Benchmark Scenario**. The demo run
takes about a second. You should see:

- the trace of all five phases in the **Execution Trace** panel;
- one cited crash finding (a `java.lang.IllegalStateException` in the router), with a
  recovered `TimeoutException` warning correctly ignored;
- a **Deterministic Scorecard**: `gemini-3.5-flash` routed to HITL (confidence 0.50,
  critical failure in `answerRelevance`) and the other three models passing (0.75, 0.61, 0.90);
- **Crash Diagnostics** and **Master Report** tabs.

Then confirm the quality gates are green:

```bash
python -m pytest --cov && python -m mypy && python -m pylint backend tools
```

## How it works

### The five phases

| # | Phase | Agent | Input → output | Failure behaviour |
| :---: | :--- | :--- | :--- | :--- |
| 1 | Ingestion | `LogIngestionAgent` | raw `Test_full_log.json` → citable `TelemetrySpan`s, persisted to a `TelemetrySink` | Invalid log or write failure **stops the run** (`onError`, then `FAILED`) |
| 2 | Model reruns | `ModelRunnerAgent` | the same prompt to every model in parallel → `ModelRunResult` per model (output, latency, tokens) | Per-model errors and timeouts are isolated; that model is marked *not graded* |
| 3 | Diagnostics | `DiagnosticAgent` | spans → `DiagnosticReport` of cited crash findings | n/a (pure function) |
| 4 | Scoring | `DeterministicGrader` | `CriterionJudge` scores → `EvaluationResult` (PASS or HITL) | Missing or invalid scores never reach the grader; that model goes to HITL |
| 5 | Reporting | `ReportingAgent` | results, telemetry and findings → master report (Markdown) | n/a (pure function) |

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
    subgraph Agents["Agents: pure logic"]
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

1. **Neural layers propose, the symbolic layer decides.** Model output and judge scores are
   only *inputs*. Confidence and pass/fail are computed by deterministic Python.
2. **No uncited claims.** Diagnostics cite spans; the report only renders values that were
   actually measured and passed in.
3. **Determinism by construction.** There is no clock, randomness or I/O in the core logic.
   The clock and every adapter are injected.
4. **Fail closed, and visibly.** Invalid data is rejected at the boundary with typed errors,
   and every run ends with a status frame.
5. **Ports and adapters.** Agents depend on small `Protocol`s, so tests use plain fakes and
   live services plug in at a single composition point.

## Core concepts

### Deterministic grading

[`DeterministicGrader`](backend/agents/deterministic_grader.py) applies a versioned
`GradingPolicy` to five criterion scores, each a number in [0, 1]:

| `llm_judge_presets` name | Python field |
| :--- | :--- |
| `answerRelevance` | `answer_relevance` |
| `plannerPlanEffectiveness` | `planner_plan_effectiveness` |
| `plannerExecutionTrajectory` | `planner_execution_trajectory` |
| `partialResultCommunication` | `partial_result_communication` |
| `notAvailableHandling` | `not_available_handling` |

```math
\text{confidence} = \frac{1}{5}\sum_{i=1}^{5} s_i
```

The sum is exactly rounded (`math.fsum`), so the order of the criteria can't change the result.

| Rule | Default | Effect |
| :--- | :--- | :--- |
| Confidence threshold (inclusive) | `0.60` | Below it: FAIL, routed to HITL |
| Critical floor (inclusive) | `0.20` | Any single criterion at or below it fails the model, whatever the mean |
| Rubric version | `2026.11.0` | Stamped on every `EvaluationResult` for audit replay |

Inputs are validated before grading. NaN, ±∞, values outside [0, 1], booleans, a blank
model name, and missing or unknown criterion names all raise `ValueError`. A policy is
also validated: thresholds must be in [0, 1] and the floor must be below the threshold.

> [!IMPORTANT]
> Changing any grading rule changes past verdicts. Bump `RUBRIC_VERSION` with every rule
> change so each stored verdict stays traceable to the rules that produced it.

### Citations and span IDs

Each log entry becomes a `TelemetrySpan` with a **content-addressed** ID:

```text
span-<entry index, 5 digits>-<first 12 hex chars of sha256(session_id, index, canonical JSON of the entry)>
e.g. span-00002-0a9054c6913e
```

- The index points straight at the source line in `Test_full_log.json`.
- Re-ingesting the same log in the same session reproduces the same IDs, so citations
  survive reruns.
- A different session gives different IDs. The workbench starts a new session per click,
  which is why the IDs you see change between runs.

### Crash diagnostics

[`DiagnosticAgent`](backend/agents/diagnostic_agent.py) reports **every** crash, in source order:

- An entry counts as a crash when its text contains a Java-style `…Exception` or `…Error`
  class name **and** its `level` isn't `TRACE`, `DEBUG`, `INFO`, `NOTICE`, `WARN` or
  `WARNING`. A missing level is treated as a possible crash.
- Root causes come only from a curated signature table:

  | Exception | Known failure pattern |
  | :--- | :--- |
  | `IllegalStateException` | NetSuite router session in an invalid state, typically from concurrent writes to a shared session lock |
  | `ConcurrentModificationException` | A collection modified while being iterated |
  | `TimeoutException` | A downstream call exceeded its deadline |

  Anything else is labelled **Unclassified (manual triage)**, and no root cause is asserted.
- **What the user saw** comes from the entry's `answer` field. If the log didn't record
  one, the report says so instead of guessing.
- **What the server logged** is the log text (capped at 2,000 characters) inside a code
  fence the content can't break out of.

### Human-in-the-loop routing

A model lands in the HITL queue when:

| Situation | Scorecard verdict |
| :--- | :--- |
| Confidence below 0.60, or any criterion at or below 0.20 | `HITL`, with every failure reason listed |
| Its model run failed (error or timeout) | `NOT GRADED`, reason `run failed: …` |
| The judge returned no scores or invalid scores | `NOT GRADED`, reason `no valid criterion scores: …` |

## Repository layout

```text
.
├── backend/
│   ├── app.py                  # Flask app factory: routes, validation, security headers, demo wiring
│   ├── wsgi.py                 # Production entry point (gunicorn backend.wsgi:app)
│   ├── config.py               # Settings: typed, validated environment configuration
│   ├── pipeline.py             # ForensicPipeline: phase-gated orchestrator, CriterionJudge port
│   ├── telemetry.py            # TelemetrySpan and content-addressed span IDs
│   ├── demo.py                 # Fixture-backed adapters for demo mode
│   ├── compat.py               # Opt-in a2a SDK type aliases (never fabricates modules)
│   ├── logging_config.py       # JSON structured logging for Cloud Logging
│   ├── markdown_utils.py       # Safe Markdown helpers: cell escaping, unbreakable code fences
│   ├── agents/
│   │   ├── log_ingestion_agent.py   # Phase 1: parse and validate logs, emit spans
│   │   ├── model_runner_agent.py    # Phase 2: parallel, bounded, timed model calls; genai client factory
│   │   ├── diagnostic_agent.py      # Phase 3: grounded crash findings
│   │   ├── deterministic_grader.py  # Phase 4: the symbolic grading layer
│   │   ├── reporting_agent.py       # Phase 5: master report
│   │   └── run_model_comparison.py  # Legacy entry point for the CLI harness
│   ├── benchmark/              # Offline CLI harness
│   │   ├── cli.py              #   argument parsing, orchestration, file output
│   │   ├── scenarios.py        #   scenario-* discovery and parsing
│   │   ├── keyword_eval.py     #   keyword evaluation, smart tolerance, replay majority rule
│   │   ├── mock_responses.py   #   ground-truth answers for --mock
│   │   └── reports.py          #   Markdown and CSV rendering (CSV-injection safe)
│   ├── db/
│   │   ├── bigquery_schemas.py # Table schemas; CLI emits bq-compatible JSON
│   │   └── telemetry_sink.py   # TelemetrySink port, InMemory and BigQuery adapters
│   ├── streaming/protocol.py   # Wire contract: frame types, SSE encoding, async-to-sync bridge
│   └── fixtures/demo_scenario.json  # Synthetic demo log, model outputs and criterion scores
├── frontend/
│   ├── templates/index.html    # Workbench shell (no inline scripts, so the CSP holds)
│   └── static/
│       ├── js/app.js           # SSE client and component factory (Tabs, Table, Card)
│       └── css/style.css
├── tests/
│   ├── unit/                   # Agents, config, protocol, sinks, logging, schemas
│   ├── integration/            # HTTP to SSE end to end; phase gates and failure paths
│   ├── property/               # Hypothesis invariants and fuzzing
│   ├── security/               # Validation, headers, CORS, XSS sinks, CSV injection
│   ├── benchmark/              # CLI harness end to end
│   └── conftest.py             # Shared hermetic fixtures (fixed clock, in-memory sink)
├── tools/generate_diagram.py   # Renders architecture_diagram.jpg
├── spec/                       # Target-state specification (see Project documents)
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
| Production server, locally | `gunicorn --bind 127.0.0.1:8080 --worker-class gthread --threads 8 backend.wsgi:app` | <http://localhost:8080> |
| Different port | `PORT=8002 python -m backend.app` | <http://localhost:8002> |

The development server binds to `127.0.0.1` by default. Set `HOST=0.0.0.0` only if you
deliberately want it reachable from your network.

## Configuration

All configuration comes from environment variables, parsed once into the immutable
[`Settings`](backend/config.py) object and injected into each component.

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `GOOGLE_CLOUD_PROJECT` | `chayan-genai-bb` | GCP project for Gemini and BigQuery |
| `GOOGLE_CLOUD_LOCATION` | `us-central1` | Gemini Enterprise region |
| `BENCHMARK_MODELS` | `gemini-3.5-flash,gemini-3.6-flash,gemini-3.7-flash,gemini-3.8-flash` | Comma-separated model roster (order is preserved in output) |
| `MODEL_TIMEOUT_S` | `60` | Hard deadline per model call, in seconds |
| `MODEL_MAX_CONCURRENCY` | `4` | Maximum model calls in flight at once |
| `MODEL_RETRY_ATTEMPTS` | `3` | SDK-level retry attempts with exponential backoff |
| `BIGQUERY_DATASET` | `netsuite_benchmarking` | Telemetry dataset |
| `BIGQUERY_TELEMETRY_TABLE` | `telemetry_spans` | Telemetry table |
| `CORS_ALLOWED_ORIGINS` | *(empty: CORS disabled)* | Comma-separated origin allowlist |
| `HOST` | `127.0.0.1` | Development server bind address |
| `PORT` | `8001` (container: `8080`) | Development server port; Cloud Run injects its own value |

The app refuses to start, with a `ConfigError`, when a value is malformed: a
non-numeric number, a port outside 1–65535, a non-positive timeout, concurrency or
retry count below 1, an empty or duplicated model roster, or a wildcard (`*`) CORS origin.

## HTTP API reference

| Method and path | Purpose |
| :--- | :--- |
| `GET /` | The workbench UI |
| `GET /static/<path>` | UI assets |
| `GET` or `POST /api/chat/stream` | Run the pipeline and stream frames (SSE) |
| `GET /api/session` | Issue a new session ID |
| `GET /healthz` | Liveness probe |

### `GET` or `POST /api/chat/stream`

Runs one pipeline execution over the configured scenario and streams
[frames](#streaming-protocol) as `text/event-stream`.

> [!NOTE]
> The request supplies the **intent** and **session** only. The log being analysed and
> the benchmark prompt come from the scenario the app was created with (the demo fixture
> by default; see [wiring live mode](#wire-live-mode)).

| Parameter | Type | Required | Rules |
| :--- | :--- | :--- | :--- |
| `prompt` | string | no | Trimmed; blank becomes `Execute master scenario`; at most 2,000 characters |
| `session_id` | string | no | Must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`; generated (`session-<32 hex>`) if missing or empty |

For `GET`, send the parameters as a query string. For `POST`, send a JSON **object** body.
A body that isn't JSON is treated as empty; a JSON value that isn't an object is rejected.

```bash
curl -N http://localhost:8001/api/chat/stream \
  -H 'Content-Type: application/json' \
  -d '{"prompt": "Run NetSuite Test Scenario #1", "session_id": "demo-001"}'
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
| `onToolCall` | `author`, `tool`, `arguments` | A tool is invoked (e.g. `SymbolicEvaluator` with the active policy) | Highlighted trace row |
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

**Example frames:** three from a demo run (19 frames in total), plus the error frame an invalid log produces:

```json
{"jsonrpc": "2.0", "method": "onAgentDelegation",
 "params": {"author": "Forensic_Orchestrator_Agent", "target": "Log_Ingestion_Agent",
            "message": "Phase 1: normalizing test log."}}

{"jsonrpc": "2.0", "method": "onToolCall",
 "params": {"author": "Deterministic_Scoring_Agent", "tool": "SymbolicEvaluator",
            "arguments": {"confidence_threshold": 0.6, "critical_floor": 0.2,
                          "rubric_version": "2026.11.0", "criteria": "llm_judge_presets"}}}

{"jsonrpc": "2.0", "method": "onError",
 "params": {"author": "Log_Ingestion_Agent", "phase": "ingestion",
            "message": "Expected a JSON array of log entries, got dict."}}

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

The harness evaluates logged NetSuite *Ask Oracle* answers (or ground-truth mocks)
across models and writes a Markdown report and a CSV benchmark.

```bash
python -m backend.benchmark.cli --data-dir ./Oct1_data                       # replay logged answers
python -m backend.benchmark.cli --data-dir ./Oct1_data --mock                # ground-truth dry run
python -m backend.benchmark.cli --data-dir ./Oct1_data --no-smart-tolerance  # strict keyword matching
python -m backend.benchmark.cli --data-dir ./Oct1_data \
    --models google.gemini-3.7-flash google.gemini-3.8-flash --output-prefix oct1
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

Scenarios missing a required file are skipped, unreadable files are skipped with a
warning, and malformed questions are skipped individually without stopping the run.

### Flags

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--data-dir PATH` | current directory | Folder containing `scenario-*` directories |
| `--models M [M ...]` | `google.gemini-3.5-flash google.gemini-3.7-flash google.gemini-3.8-flash` | Must match the model names recorded in `modelOverrides` |
| `--mock` | off | Evaluate ground-truth mock answers instead of logged ones |
| `--replay-logs` | (implied) | Accepted for backward compatibility; replay is the default unless `--mock` is set |
| `--smart-tolerance` / `--no-smart-tolerance` | on | Accept bill numbers in place of numeric internal IDs |
| `--output-prefix P` | `local_oct1_evaluation` | Writes `P_report.md` and `P_benchmark.csv` in the current directory |

### Evaluation rules

- **Keyword match:** an answer passes when it contains every expected keyword
  (case-insensitive). Score = matched ÷ expected.
- **Replay mode:** a question passes for a model when at least **50%** of its logged
  runs pass. Latency is the mean `durationToAnswer`. With no logged runs it FAILs with
  the note *No runs*.
- **Mock mode:** uses table-driven ground-truth answers. Latency is a fixed **0.55 s**
  placeholder, because no model is called.
- **Smart tolerance:** waives only missing keywords that are **purely numeric IDs**, and
  only when the answer contains at least as many `bill <number>` references. It never
  waives values such as dollar totals or names.
- **Model attribution:** if a scenario overrides several models, runs are attributed to
  the alphabetically first one (with a warning), so attribution is stable between runs.
- **CSV safety:** cells starting with `=`, `+`, `-`, `@`, tab or CR are prefixed with `'`
  so spreadsheets don't execute them as formulas.

| Exit code | Meaning |
| :---: | :--- |
| `0` | Reports written |
| `1` | No benchmark questions found |
| `2` | `--data-dir` does not exist |

## Data model (BigQuery)

Schemas live in [`backend/db/bigquery_schemas.py`](backend/db/bigquery_schemas.py),
which is the single source of truth. `deploy.sh` creates the tables from it.

**`telemetry_spans`**, written by phase 1 through the BigQuery sink:

| Column | Type | Mode | Notes |
| :--- | :--- | :--- | :--- |
| `session_id` | STRING | REQUIRED | Evaluation session |
| `agent_name` | STRING | REQUIRED | `Log_Ingestion_Agent` |
| `span_id` | STRING | REQUIRED | Content-addressed; encodes the entry index |
| `raw_context` | STRING | NULLABLE | The entry's `message` |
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
python -m pytest                    # all 186 tests (about 2 s)
python -m pytest --cov              # plus the line+branch coverage gate (fails below 90%; currently 99.3%)
python -m pytest tests/integration  # a single suite
python -m pytest -m security        # by marker: integration | security | property | performance
python -m mypy                      # strict mode over backend/, tests/ and tools/
python -m pylint backend tools      # currently 10.00/10
```

| Suite | Tests | What it protects |
| :--- | ---: | :--- |
| `tests/unit/` | 104 | Agent contracts, input validation, config, protocol encoding, sinks, logging, schema contract |
| `tests/integration/` | 19 | HTTP to SSE end to end, phase order, phase gates, failure containment, disconnect cleanup |
| `tests/property/` | 11 | Hypothesis: grading invariants, order independence, ingestion fuzzing, escaping for *any* input |
| `tests/security/` | 23 | 400s on bad input, security headers, CORS policy, XSS sinks, inline scripts, CSV injection |
| `tests/benchmark/` | 29 | Scenario loading, keyword rules, smart tolerance, CLI end to end, legacy entry point |

**Conventions** (enforced by [`pyproject.toml`](pyproject.toml)):

- `filterwarnings = error`: new deprecations and resource leaks fail the build.
- Tests are hermetic: no network, a fixed clock fixture, and in-memory sinks. Fakes are
  preferred to patching; only the SDK-wiring test patches `genai.Client`.
- `asyncio_mode = auto` and `--import-mode=importlib`.

### Status against the GEMINI.md definition of done

[`GEMINI.md`](GEMINI.md) defines four gates. Current status:

| Gate | Status | Notes |
| :--- | :---: | :--- |
| 1. Static type and lint | ✅ | `mypy --strict` clean on 44 files; pylint 10.00/10. Ruff isn't configured. |
| 2. Unit, property and fault injection | ⚠️ Partial | Covered: NaN and boundary scores, hung-model timeouts, isolated model failures, malformed judge scores. Not covered: no test injects HTTP `429`/`503` at the transport layer (retries are delegated to the SDK's `HttpRetryOptions`). |
| 3. Grounding and security | ⚠️ Partial | Covered: every crash finding is cited, the report renders only measured values, and input validation and output encoding are tested. Not covered: there is no token or tool-scope authorization layer, so expired or cross-tenant tokens can't be tested yet. |
| 4. Architectural layering | ❌ | No automated import-closure check exists yet. |

## Observability

- **Structured logs.** Entry points (`backend/wsgi.py` and `python -m backend.app`) install
  a JSON formatter. Every line has `time`, `severity`, `logger` and `message`, plus
  `session_id`, `model`, `phase`, `span_id` and `exception` when present, so Cloud
  Logging can filter by session or severity. Library modules never configure logging when
  imported; only the entry points do.
- **Health.** `GET /healthz` works as a Cloud Run or GKE liveness probe.
- **Run telemetry.** Per-model latency and token usage appear in the trace and in the
  report's *Model Performance* section.

## Security model

| Concern | Control | Location |
| :--- | :--- | :--- |
| Malformed or hostile requests | Typed validation with user-safe 400s; prompt length cap; session ID allowlist regex | `backend/app.py` |
| XSS through log or model content | `textContent`-only rendering; no inline scripts; strict CSP | `frontend/`, `SECURITY_HEADERS` |
| Markdown injection in reports | Cell escaping; code fences longer than any backtick run in the content | `backend/markdown_utils.py` |
| Spreadsheet formula injection | `csv_safe` on every exported cell | `backend/benchmark/reports.py` |
| Cross-origin access | CORS off by default; allowlist only; wildcard rejected at startup | `backend/config.py` |
| Information leakage | Unexpected errors return a generic message; details go to server logs only | `backend/pipeline.py` |
| Very large logs | Ingestion rejects logs with more than 100,000 entries | `backend/agents/log_ingestion_agent.py` |
| Container hardening | Non-root user (UID 10001), minimal `python:3.11-slim` base | `Dockerfile.cloudrun` |
| Public exposure | `deploy.sh` deploys IAM-authenticated by default | `deploy.sh` |
| Supply chain | Pinned runtime dependencies; gunicorn 23.0.0 (fixes CVE-2024-1135 and CVE-2024-6827); test tooling excluded from the image | `requirements*.txt` |

## Deployment

### Container

```bash
docker build -f Dockerfile.cloudrun -t netsuite-benchmarking .
docker run --rm -p 8080:8080 netsuite-benchmarking        # http://localhost:8080
```

The image runs `gunicorn` with one `gthread` worker and 8 threads, bound to `$PORT`
(default `8080`).

### Cloud Run

```bash
./deploy.sh                               # IAM-authenticated service (default)
ALLOW_UNAUTHENTICATED=true ./deploy.sh    # explicit opt-in to public access
```

`deploy.sh` does three things:

1. Creates the BigQuery dataset and both tables from the schema registry if they don't
   exist. It's idempotent and never overwrites existing tables.
2. Builds `Dockerfile.cloudrun` with Cloud Build.
3. Deploys to Cloud Run (2 GiB memory, 2 vCPU) with the GCP environment variables set.

| Variable | Default |
| :--- | :--- |
| `PROJECT_ID` | `chayan-genai-bb` |
| `LOCATION` | `us-central1` |
| `DATASET_NAME` | `netsuite_benchmarking` |
| `SERVICE_NAME` | `deterministic-grader-agent` |
| `IMAGE_URI` | `gcr.io/${PROJECT_ID}/deterministic-grader:latest` |
| `ALLOW_UNAUTHENTICATED` | `false` |
| `PYTHON` | `python3` (used to emit the schemas) |

The deploying identity needs permission to create BigQuery datasets and tables, submit
Cloud Build jobs, and deploy Cloud Run services.

> [!TIP]
> Each open SSE stream holds one gunicorn thread, which means 8 concurrent streams per
> instance. Cloud Run's default request concurrency is higher than that, so consider
> adding `--concurrency=8` to the deploy command. Extra streams then trigger new
> instances instead of queueing behind long-running ones.

## Extending the platform

### Add or change a model

Set `BENCHMARK_MODELS`. In demo mode, also add the model's output and its criterion
scores to `backend/fixtures/demo_scenario.json`. Without them the model shows as
`NOT GRADED (run failed: …)`, which is the same handling a real unknown model gets.

### Wire live mode

Implement a `CriterionJudge` (any object with `score(model_name, output) -> Mapping[str, float]`
that returns the five preset-keyed scores), then compose the live adapters at the app's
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
from backend.demo import DemoScenario
from backend.pipeline import AgentsFactory, CriterionJudge, PipelineAgents


class MyJudge:
    """Your CriterionJudge: returns the five llm_judge_presets scores, each in [0, 1]."""

    def score(self, model_name: str, output: str) -> Mapping[str, float]:
        raise NotImplementedError


def live_agents_factory(settings: Settings, judge: CriterionJudge) -> AgentsFactory:
    client = create_genai_client(settings)  # enterprise=True, SDK retries
    sink = create_bigquery_sink(settings.project, settings.telemetry_table_id)

    def build(session_id: str) -> PipelineAgents:
        return PipelineAgents(
            ingestion=LogIngestionAgent(session_id, sink),
            runner=ModelRunnerAgent.from_settings(session_id, settings, client=client),
            diagnostic=DiagnosticAgent(session_id),
            grader=DeterministicGrader(),
            judge=judge,
            reporter=ReportingAgent(session_id),
        )

    return build


settings = Settings.from_env()
scenario = DemoScenario(  # the log and prompt to analyse
    name="Uploaded scenario",
    benchmark_prompt="Report the July 2025 vendor payment total.",
    raw_log=Path("Test_full_log.json").read_text(encoding="utf-8"),
    model_outputs={},
    criterion_scores={},
)
app = create_app(settings, agents_factory=live_agents_factory(settings, MyJudge()),
                 scenario=scenario)
```

`create_app` currently takes the scenario as a `DemoScenario`; leave its fixture-only
fields (`model_outputs`, `criterion_scores`) empty. A judge may be LLM-backed. Its scores
are still only *inputs*: invalid values are rejected, and the deterministic grader alone
decides the verdict.

### Add a known failure signature

Add an entry to `KNOWN_SIGNATURES` in `backend/agents/diagnostic_agent.py`, with a
reviewed summary and remediation, and add a test in `tests/unit/test_diagnostic_agent.py`.
Phrase the summary as a known pattern to verify, not as a certainty.

### Change grading rules

Construct `DeterministicGrader(GradingPolicy(confidence_threshold=…, critical_floor=…))`
and **bump `RUBRIC_VERSION`**. The property tests in `tests/property/` check the policy
invariants for any thresholds.

### Add a frame type or UI component

1. Add a `Frame` subclass with a unique `METHOD` (or a component builder) in
   `backend/streaming/protocol.py`.
2. Handle it in `app.js`: add an entry to `this.handlers`, or a case in `buildComponent`.
   Render text with `textContent` only.
3. Add the method to `EXPECTED_METHODS` in `tests/integration/test_app_stream.py`.

## Troubleshooting

| Symptom | Cause and fix |
| :--- | :--- |
| `ConfigError: PORT='eighty' is not a valid int` (or similar) at startup | A malformed environment variable. Fix or unset it; see [Configuration](#configuration). |
| `Address already in use` or `Port 8001 is in use by another program` | Run on another port: `PORT=8002 python -m backend.app`. |
| `400 {"error": "'session_id' must match …"}` | Session IDs allow `[A-Za-z0-9._-]`, up to 64 characters, starting with a letter or digit. |
| Trace shows *Connection to the orchestrator was lost.* | The stream ended before `onRunComplete`, usually because the server stopped or a proxy cut the connection. Check the server logs. |
| Span IDs differ between runs | Expected: each click starts a new session, and span IDs are scoped to the session. Same session and same log give the same IDs. |
| `DefaultCredentialsError` | Only the live adapters need credentials. Run `gcloud auth application-default login`. |
| `AttributeError` mentioning `asyncio.timeout` or `datetime.UTC` | The Python version is older than 3.11. |
| Tests fail on a new `DeprecationWarning` | Intentional (`filterwarnings = error`). Fix the cause, or add a narrowly scoped ignore with a comment in `pyproject.toml`. |
| CLI prints `No benchmark questions found` and exits with code 1 | `--data-dir` contains no `scenario-*` folders with both `config.json` and `test_full_log.json`. |

## Project documents

| Document | Contents |
| :--- | :--- |
| [`master_prompt.md`](master_prompt.md) | Original mission, requirements R1–R5, required GCP services, and the done criteria |
| [`spec/01_system_architecture.md`](spec/01_system_architecture.md) | Target-state architecture and GCP service mapping |
| [`spec/02_agent_orchestration.md`](spec/02_agent_orchestration.md) | Agent roster and responsibilities |
| [`spec/03_operational_workflow.md`](spec/03_operational_workflow.md) | Phase-by-phase lifecycle and done criteria |
| [`spec/04_visualizations.md`](spec/04_visualizations.md) | Architecture, orchestration and workflow diagrams |
| [`architecture.md`](architecture.md) | Reference pattern: supervisor orchestration with SSE trace streaming and a dynamic UI |
| [`orchestration.md`](orchestration.md) | Reference pattern: an FCoT hub-and-spoke orchestrator, written for a loan-underwriting domain |
| [`FCot2.md`](FCot2.md) | The Fractal Chain of Thought 2.0 reasoning protocol |
| [`sequential_multi_agent_development_guide.md`](sequential_multi_agent_development_guide.md) | ADK and A2UI integration guidance (source of the `a2a` compatibility shim) |
| [`GEMINI.md`](GEMINI.md) | Engineering protocol and definition of done for this repository |
| `NetSuite_Prompt.pdf`, `ANALYSIS_REPRODUCTION_PROMPTS_AND_PLAYBOOK.md.pdf` | Source prompt and analysis playbook (PDF) |
| `architecture_diagram.jpg` | Rendered by `python -m tools.generate_diagram`; re-run it after topology changes |

> [!NOTE]
> The `spec/` documents describe the **target state**. Several services they mention are
> not implemented yet; the next section lists them.

## Roadmap and known limitations

| Item | Status |
| :--- | :--- |
| Production `CriterionJudge` (LLM judge with structured output, or a deterministic scorer) | **Open decision, and it blocks live mode** |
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
   That is the definition of done in `GEMINI.md`.
3. **Follow the conventions:**
   - Google Python Style Guide, 100-column lines, type hints everywhere, and docstrings
     on the public API.
   - No clock, randomness or I/O in core logic: inject them.
   - Never let model output decide a score or verdict. It may only feed the deterministic grader.
   - Escape all untrusted text for its destination (HTML, Markdown, CSV).
   - Any grading-rule change bumps `RUBRIC_VERSION`.
4. **Describe the why.** In the change description, explain the motivation, any behaviour
   changes, and how you verified them.
