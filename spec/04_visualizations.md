# NetSuite AI Benchmarking Platform Visualizations

## 1. System Architecture & GCP Service Mapping

This diagram illustrates the separation of the neural execution layer from the symbolic deterministic layer, mapped across the required Google Cloud Platform services.

```mermaid
graph TD
    %% External Inputs
    GCS[(Cloud Storage)] -->|Upload logs & telemetry| GW[Agent Gateway API<br>Envoy Proxy]
    
    %% Core Orchestration
    subgraph GKE [GKE: Core Orchestration Layer]
        GW -->|Authorized via Agent Identity SPIFFE| SO[Forensic Orchestrator]
    end

    %% Data Processing
    subgraph Data Layer
        SO -->|Trigger| DocAI[Document AI<br>Parse Playbooks]
        DocAI -->|Normalize| BQ[(BigQuery<br>Spans & Schemas)]
    end

    %% Model Execution
    subgraph Neural Execution Layer
        SO -->|Trigger| API[Apigee API<br>Traffic Control]
        API -->|Run Parrallel| M35[Gemini 3.5 Flash]
        API -->|Run Parrallel| M36[Gemini 3.6 Flash]
        API -->|Run Parrallel| M37[Gemini 3.7 Flash]
        API -->|Run Parrallel| M38[Gemini 3.8 Flash]
        M35 & M36 & M37 & M38 -->|Log trace| BQ
    end

    %% Evaluation
    subgraph Symbolic Evaluation Layer
        BQ -->|Fetch traces| CR[Cloud Run<br>Deterministic Grader]
        CR -->|Score >= 0.60| Pass[PASS - Autonomous]
        CR -->|Score < 0.60| HITL[A2UI HITL Review Queue]
    end

    %% Presentation
    BQ -->|Metrics View| L[Looker Dashboards]
    Pass & HITL -->|Consolidate| GDoc[Google Docs<br>Master Report]
```

## 2. Multi-Agent Orchestration (Hub-and-Spoke)

The Agent Mesh follows a Hub-and-Spoke topology centered around the Lead Orchestrator. 

```mermaid
flowchart TD
    Lead((Forensic Orchestrator<br>Agent))
    
    %% Spokes
    Ingest[Log Ingestion Agent<br>Parses & Normalizes]
    Runner[Model Runner Agent<br>Parallel Executions]
    Diag[Diagnostic Agent<br>Crash & Telemetry RCA]
    Score{Deterministic<br>Scoring Agent<br>ZERO LLM CALLS}
    Report[Reporting Agent<br>Doc Generation]
    
    %% Hub Connections
    Lead -->|1. Phase| Ingest
    Lead -->|2. Phase| Runner
    Lead -->|3. Phase| Diag
    Lead -->|4. Phase| Score
    Lead -->|5. Phase| Report

    %% Rules
    Score -.->|Applies llm_judge_presets| Score
    Diag -.->|Enforces Grounded Citations| Diag
```

## 3. Operational Workflow & Phase Gates

The step-by-step lifecycle from file ingestion to final report delivery.

```mermaid
sequenceDiagram
    participant User
    participant GCS as Google Cloud Storage
    participant Lead as Forensic Orchestrator
    participant Mesh as Agent Mesh
    participant Eval as Deterministic Grader
    participant UI as A2UI / Docs
    
    User->>GCS: Upload Test_full_log.json & Telemetry
    GCS-->>Lead: Trigger Upload Event
    
    rect rgb(20, 20, 40)
    Note over Lead,Mesh: Phase 1: Ingestion & Auth
    Lead->>Mesh: Invoke Log_Ingestion_Agent
    Mesh-->>Lead: Normalization Complete (BigQuery)
    end
    
    rect rgb(20, 40, 20)
    Note over Lead,Mesh: Phase 2: Parallel Model Reruns
    Lead->>Mesh: Invoke Model_Runner_Agent
    Mesh-->>Lead: Execution Traces Stored
    end
    
    rect rgb(40, 20, 20)
    Note over Lead,Mesh: Phase 3: Diagnostics
    Lead->>Mesh: Invoke Diagnostic_Agent
    Mesh-->>Lead: Grounded RCAs Generated
    end
    
    rect rgb(40, 40, 20)
    Note over Lead,Eval: Phase 4: Deterministic Scoring
    Lead->>Eval: Request Score (No LLM Calls)
    Eval-->>Lead: Output Confidence Scores
    end
    
    alt Confidence >= 0.60
        Lead->>UI: Auto-Approve & Log
    else Confidence < 0.60
        Lead->>UI: Route to Human-In-The-Loop Queue
    end
    
    rect rgb(20, 40, 40)
    Note over Lead,UI: Phase 5: Reporting
    Lead->>Mesh: Invoke Reporting_Agent
    Mesh->>UI: Generate Google Doc
    end
```
