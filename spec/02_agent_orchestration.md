# Multi-Agent Orchestration Topology

## 1. Supervisor-Worker Mesh
Built on the **Hub-and-Spoke topology** utilizing Google ADK 2.x, the platform decomposes the evaluation lifecycle across highly specialized subagents.

### 1.1 Lead Orchestrator: `Forensic_Orchestrator_Agent`
- **Role**: The centralized routing supervisor. Manages the lifecycle from GCS upload to the final Google Docs report delivery.
- **Rules**: Dispatches tasks sequentially. Enforces the strict rule that downstream models must provide grounded citations. Does not evaluate models itself.

### 1.2 Ingestion & Normalization: `Log_Ingestion_Agent`
- **Role**: Triggers upon GCS upload. Orchestrates Document AI to parse unstructured data and normalizes logs in the formats the active profile declares (JSON array, JSON Lines or plain text), using the profile's field mapping.
- **Rules**: Writes structured, tokenized context spans into BigQuery.

### 1.3 Parallel Execution Runner: `Model_Runner_Agent`
- **Role**: Coordinates parallel API calls through Apigee to `gemini-3.5-flash`, `gemini-3.6-flash`, `gemini-3.7-flash`, and `gemini-3.8-flash`.
- **Rules**: Captures the raw output, latency, and token metrics for identical benchmark prompts. Uses SPIFFE identities via Agent Identity API for secure model invocation.

### 1.4 Diagnostic & Telemetry: `Diagnostic_Agent`
- **Role**: Investigates system failures, specifically service crashes such as concurrency-related `IllegalStateException`s.
- **Rules**: Formats output as "What the User Saw vs What the Server Logged" using side-by-side artifact carousels in the A2UI. Every claim must point to an explicit log line.

### 1.5 Evaluation Grader: `Deterministic_Scoring_Agent` (The Symbolic Layer)
- **Role**: The sole authority on model grading. 
- **Rules**: **ZERO LLM CALLS.** This agent is a deterministic Python microservice deployed on Cloud Run. It accepts model outputs and telemetry data, applies the criteria of the active profile's versioned rubric (for example, the NetSuite profile's five `llm_judge_presets.json` criteria: `answerRelevance`, `plannerPlanEffectiveness`, `plannerExecutionTrajectory`, `partialResultCommunication`, `notAvailableHandling`), and computes confidence values. It mechanically enforces pass/fail boundaries (e.g., `< 0.60` confidence triggers a manual human-in-the-loop review queue).

### 1.6 Reporting & Export: `Reporting_Agent`
- **Role**: Consolidates the deterministic scores and generated diagnostics into the final master report.
- **Rules**: Publishes the master report, titled by the active profile (e.g. "Gemini Model Performance Analysis on NetSuite Scenarios" for the NetSuite profile), to Google Docs. Export format is regulator-ready and auditable.

## 2. A2UI Presentation Layer
The front-end A2UI leverages `onUiComponentDelivery` JSON-RPC frames over SSE to present real-time telemetry. It features an interactive workbench allowing performance engineers to drill down into factor-by-factor scoring justifications, trace execution steps, and review borderline human-in-the-loop cases.
