# MISSION

Develop a **Production-Ready Agentic Solution** for AI-assisted analysis of application and agent logs from any system, root cause forensics, and comparative LLM performance benchmarking, taken **from concept to production** using **Google's AI Black Belt methodology**. It acts as a **trusted automated forensic advisor** that **assists engineers and product teams** to optimize trajectory planning and fine-tune model accuracy.

Build it as a **new multi-agent system** using **Google ADK 2.x** and **A2UI**, composed of **multiple subagents** derived from both the **standard benchmark analysis workflow** and the requirements below.

**Work markdown-first:** author the specification as markdown files, then stop and wait for my review before writing any code. You decide what markdown files are needed and how to structure the repo — that's your call, not mine.

---

# REQUIREMENTS

## R1 — Production-Ready Agentic Solution
Production-ready, not a prototype. Concept to production. Follows the AI Black Belt methodology with explicit phase gates. Acts as a trusted advisor, assists developers and performance engineers, and increases evaluation efficiency.

## R2 — Accuracy and Explainability
Build an **"explainable AI benchmarking workbench"** that gives **engineers clear insights** and **justifies model evaluation scores based on specific criteria**. Prioritize **accuracy** and **reliability**; **minimize hallucinations** — these are **critical performance and trajectory decisions**.

Implement **deterministic, auditable, and traceable** evaluation models, referred to as **"neuro-symbolic deterministic AI"**: a neural layer (LLM/embeddings) for generating comparative responses, assessing relevance, and planning trajectories, bound to a symbolic layer (explicit versioned evaluation rules defined in a per-domain rubric, e.g. a profile's `rubric.json`) that owns every score, pass/fail status, and decision. Same inputs + same evaluator version ⇒ identical output and identical decision trace. Ensure **transparency** and **satisfy engineering audit requirements**.

## R3 — Streamline Analysis Workflows
**Log ingestion**, **automated model reruns** (gemini-3.6-flash, gemini-3.7-flash, gemini-3.8-flash), **performance comparison**, and **generating master reports** — all **without manual re-entry**. Manage the **entire evaluation lifecycle** so no test run becomes **fragmented** or **orphaned**. Support **autonomous processing for high-confidence evaluations**, with a **human-in-the-loop workflow for out-of-bounds or low-confidence grading cases**.

## R4 — Operational Efficiency
**Automate manual forensic workflows**: parsing application and agent logs in common formats (JSON arrays, JSON Lines, plain text), running parallel LLM API requests, applying LLM judge rubrics, and generating detailed markdown tables comparing model behavior (e.g., instruction following, tool selection, schema interpretation, query generation, long-context handling, retry behavior, structured-output reliability).

## R5 — Accuracy (hard constraint)
Highly accurate and reliable. **Strict requirement: the AI must not hallucinate**, given its critical role in system optimization. Enforce this mechanically, not aspirationally — every factual performance finding and error claim must carry a resolvable citation to a specific log line, transaction number, or trace span in the telemetry. Uncited claims are blocked, not warned about.

## R6 — Domain Neutrality
The engine is domain-neutral. Everything domain-specific (log format and field names, scoring rubric, known failure signatures, report title and branding, and benchmark alias rules) lives in a **domain profile**: a directory of validated data files. Supporting a new system means adding a profile, not changing code. NetSuite is one bundled profile (its original brief is preserved in `prompts/examples/netsuite_master_prompt.md`).

---

# REQUIRED APIs & SERVICES

Use every one of these, for the stated purpose:

| Service | Purpose |
|:---|:---|
| **Google Cloud Storage API** | Upload raw trace files, application logs, telemetry logs, and final benchmark reports into a cloud storage bucket |
| **Document AI (Doc AI) API** | Ingest unstructured log files, execution traces, or playbook manuals for parsing and token/context analysis to minimize hallucination rates |
| **BigQuery API** | Ingest structured JSON logs and span telemetry data into BigQuery for high-performance comparative queries and SQL analytics |
| **Apigee API** | API orchestration to enable modular agent integration and secure access to the Gemini model execution backends |
| **Looker API** | Support creating a semantic layer and dashboards for visualizing LLM latency, token usage, and pass/fail rates across models |
| **Agent Gateway API** | Envoy-based egress/ingress proxying for securing tool-level authorization of log execution runners |
| **Agent Identity API** | SPIFFE-based token down-scoping for securing tool-level authorization across the multi-agent orchestration |
| **Google Kubernetes Engine (GKE) API** | Container deployment for the core multi-agent orchestration layer and parallel model runners alongside Cloud Run |
| **Cloud Run API** | Deploy agent microservices and specific evaluators into a serverless environment |

---

# SUBAGENTS

Derive the subagent set from the standard log forensics and LLM benchmarking workflow — log ingestion, data normalization, parallel LLM rerun orchestration, telemetry trace extraction, evaluation grading (based on the active profile's rubric), root cause analysis of system failures (like service crashes and concurrency exceptions such as `IllegalStateException`), comparative analysis reporting, and Google Docs delivery — and extend it as the requirements above demand.

Propose the roster in your spec and justify each agent. Two constraints on the design:
- The scoring and grading agent is the symbolic layer: deterministic, versioned, **zero LLM calls** for final scoring decisions. No model may produce a final score, confidence value, or pass/fail classification outside of the deterministic bounds of the defined rubric (e.g., confidence threshold >= 0.60 for PASS).
- Every other agent's output is grounded and cited, or it is blocked.

---

# DONE MEANS

- A log file or scenario directory uploaded to Cloud Storage flows end to end into a comprehensive comparative analysis across all 4 Gemini models (gemini-3.5-flash, gemini-3.6-flash, gemini-3.7-flash, gemini-3.8-flash) with zero manual step execution.
- Parallel LLM runs are executed for 3.6, 3.7, and 3.8 Flash, evaluating their outputs against the active profile's rubric criteria (the NetSuite profile uses the five `llm_judge_presets.json` criteria: answerRelevance, plannerPlanEffectiveness, plannerExecutionTrajectory, partialResultCommunication, notAvailableHandling).
- Every model behavior evaluation traces back to a specific line in the source log or a trace span in the Telemetry directory; reruns produce identical decision traces.
- The benchmarking workbench shows factor-by-factor scoring justification with evidence drill-down, legible to a developer or performance engineer.
- System crashes (e.g., a service crashing with `IllegalStateException` due to concurrency) are automatically diagnosed, presenting a clear contrast of "What the User Saw vs What the Server Logged".
- High-confidence evaluations (confidence >= 0.60 across all criteria) go straight through; failures and borderline cases land in a review queue with a brief of the failing criteria.
- No rerun query or scenario evaluation can end up fragmented or orphaned.
- Every tool call is authorized through Agent Gateway with a down-scoped SPIFFE identity.
- A regulator-ready audit pack of the LLM evaluation run can be exported.
- Groundedness evals gate CI at zero uncited claims.
- All nine services provisioned in Terraform; agent functions on Cloud Run, containers on GKE alongside.
- A final Google Doc is created, named with the active profile's report title (the NetSuite profile requires exactly "Gemini Model Performance Analysis on NetSuite Scenarios"), containing:
  - 📌 Executive Summary
  - 📊 Comparative Analysis
  - 🔍 Scenario Breakdown
  - Model Performance
  - Suggested Improvements

---

Verify current ADK 2.x and A2UI APIs against official Google docs before designing. Flag anything you can't confirm rather than guessing.
