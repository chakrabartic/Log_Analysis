# AI Log Analysis & Forensic Benchmarking: System Architecture

## 1. Executive Summary
The AI Log Analysis and Benchmarking platform is a **Production-Ready Agentic Solution**, targeting Google ADK 2.x and A2UI, for analysing application and agent logs from any system. It serves as an explainable AI benchmarking workbench for engineers, providing automated parallel evaluations of Gemini models (3.5-flash, 3.6-flash, 3.7-flash, 3.8-flash) against logs from the system under analysis. The system emphasizes **zero hallucinations**, grounded citations, and a strict separation of neural generation from deterministic, symbolic scoring.

## 2. Infrastructure & GCP Service Mapping

The platform leverages nine core Google Cloud Platform APIs to establish a secure, high-performance, and auditable pipeline.

| Service | Architecture Role & Purpose |
| :--- | :--- |
| **Google Cloud Storage (GCS)** | Landing zone for raw trace files, application and agent logs, telemetry, and the final benchmark report outputs. |
| **Document AI** | Ingests and parses unstructured playbook manuals and complex log traces to minimize hallucination rates during context extraction. |
| **BigQuery** | Central data warehouse for structured JSON logs, span telemetry, and versioned evaluation results. Enables high-performance SQL analytics. |
| **Apigee API** | API Gateway and orchestration layer. Provides modular integration and secure, throttled access to the underlying Gemini model backends. |
| **Looker** | Semantic layer and BI presentation. Dashboards visualize LLM latency, token usage, pass/fail rates, and confidence scores across models. |
| **Agent Gateway API** | Envoy-based egress/ingress proxy. Enforces secure, tool-level authorization for log execution runners. |
| **Agent Identity API** | Issues SPIFFE-based down-scoped tokens for short-lived, least-privilege tool execution across the multi-agent orchestration mesh. |
| **Google Kubernetes Engine (GKE)** | Hosts the core ADK 2.x multi-agent orchestration layer and the parallel execution runners for high-throughput model evaluation. |
| **Cloud Run** | Serverless deployment target for stateless agent microservices and the versioned deterministic evaluator endpoints. |

## 3. Core Architectural Principles

### 3.1 Neuro-Symbolic Deterministic Evaluation
The core evaluation engine is split into two layers:
1. **Neural Layer**: Gemini models summarize intent, plan trajectories, and extract telemetry insights.
2. **Symbolic Layer (The Judge)**: A strictly versioned, deterministic codebase executing the rules of the active profile's rubric (`rubric.json`). **No LLM is permitted to output a final pass/fail classification or score.** The symbolic layer calculates final scores deterministically; for example, enforcing `confidence >= 0.60` to issue a PASS. Identical inputs yield identical evaluations, satisfying strict audit requirements.

### 3.2 Grounded Output Enforcement
All neural subagents are constrained by mechanical grounding rules. Every factual claim, performance finding, or root-cause diagnosis must contain a resolvable citation (e.g., pointing to a line in the source log or a specific BigQuery span ID). Uncited outputs are programmatically blocked by the Supervisor.

### 3.3 Zero Orphaned Workflows
To prevent fragmented evaluation states, all scenarios are state-managed within BigQuery and orchestrator session state. A scenario run is only complete when all four Gemini flash models have executed, the deterministic grader has scored them, and the results are synchronized into the final reporting pipeline.

### 3.4 Domain Profiles
The engine is domain-neutral. Everything specific to one system lives in a **domain profile**: a directory of validated JSON files that is selected at startup (`ANALYSIS_PROFILE`).

| Profile file | Contents |
| :--- | :--- |
| `profile.json` | Display name, report title, log format and field mapping, benchmark alias rules |
| `rubric.json` | Versioned grading criteria and thresholds used by the symbolic layer |
| `signatures.json` | Curated known failure signatures for root-cause diagnostics |
| `demo_scenario.json` (+ log file) | Offline demo scenario with fixture model outputs and criterion scores |
| `mock_answers.json` | Optional ground-truth answers for offline benchmark dry runs |

Profiles are validated in full when they load; an invalid profile stops startup rather than failing mid-run. Two profiles are bundled: `generic` (the default) and `netsuite` (NetSuite Ask Oracle agent logs).
