# Operational Workflow & Evaluation Lifecycle

## 1. Automated Lifecycle Phases

The system processes forensic benchmarking through explicit phase gates. If any phase fails grounding or authorization checks, the pipeline halts and reports the exact point of failure.

### Phase 1: Ingestion & Authorization
1. A log file (JSON array, JSON Lines or plain text) and Telemetry directory are uploaded to a designated GCS bucket.
2. The `Forensic_Orchestrator_Agent` detects the upload and provisions a short-lived SPIFFE token via **Agent Identity API**.
3. All network calls pass through the **Agent Gateway API** (Envoy Proxy), which validates the SPIFFE token before allowing access to Doc AI or BigQuery.
4. The `Log_Ingestion_Agent` parses the files (using **Doc AI** for unstructured playbooks) and stages the normalized schema into **BigQuery**.

### Phase 2: Parallel Model Reruns
1. The `Model_Runner_Agent` initiates concurrent requests to `gemini-3.5-flash`, `gemini-3.6-flash`, `gemini-3.7-flash`, and `gemini-3.8-flash` via the **Apigee API**.
2. Each model is fed identical inputs to simulate trajectory planning and tool schema interpretation.
3. Raw trajectories, LLM responses, and latency metrics are logged directly to BigQuery for auditing.

### Phase 3: Root Cause & Diagnostics
1. For failed trajectories or system crashes (e.g., an `IllegalStateException`), the `Diagnostic_Agent` steps in.
2. It performs span extraction from telemetry and performs comparative mapping.
3. A mandatory grounding gate enforces that every generated diagnostic explicitly cites the source log line number or Telemetry Span ID. Uncited lines are stripped.

### Phase 4: Deterministic Scoring (The Symbolic Gate)
1. The `Deterministic_Scoring_Agent` (running independently on **Cloud Run**) retrieves the neural outputs.
2. It applies the explicit, versioned logic defined in the active profile's rubric.
3. It evaluates each rubric criterion; for the NetSuite profile these are:
   - `answerRelevance`
   - `plannerPlanEffectiveness`
   - `plannerExecutionTrajectory`
   - `partialResultCommunication`
   - `notAvailableHandling`
4. If aggregate confidence across all criteria is `>= 0.60`, the run is marked **PASS** (Autonomous fast-path).
5. If `< 0.60` or criteria inherently fail, it routes the evaluation into a **Human-in-the-loop (HITL)** review queue in the A2UI workbench.

### Phase 5: Dashboard & Final Reporting
1. **Looker** updates real-time BI dashboards showing comparative latency, pass/fail rates, and token consumption across the 4 models, utilizing BigQuery views.
2. The `Reporting_Agent` compiles a final structured document using the Google Workspace API.
3. The document is named with the active profile's report title (exactly **"Gemini Model Performance Analysis on NetSuite Scenarios"** for the NetSuite profile) and contains:
   - 📌 Executive Summary
   - 📊 Comparative Analysis
   - 🔍 Scenario Breakdown
   - Model Performance
   - Suggested Improvements

## 2. Done Criteria Validation
- Zero manual step execution post GCS upload.
- All four Gemini models are evaluated and tracked.
- Every claim cites a precise log line or trace span.
- Zero LLM calls are used to determine final grades or pass/fail thresholds.
- CI/CD blocks deployments if the groundedness evaluator detects uncited claims.
- The A2UI bench provides clear "What the User Saw vs What the Server Logged" forensic visualizations.
