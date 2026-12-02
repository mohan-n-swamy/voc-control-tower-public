# High-Level Design (HLD) — VoC Control Tower — Voice-of-Customer, Staff-360 & Golden Flow

An open-source Voice-of-Customer (VoC), operational quality, Staff-360, and Golden Flow fulfillment control tower built on FastAPI and PostgreSQL — unifying NPS comments, call transcripts, and support chats into a declarative YAML defect taxonomy with pre-LLM PII scrubbing and CAPA workflow bridging.

## 1. System Topology

```mermaid
flowchart LR
    Sources["NPS · Call Audio · Support Chats"] --> Scrub["Pre-LLM PII Scrubber"]
    Scrub --> Extract["Structured LLM Extractor"]
    YAML["rules/voc_taxonomy.yaml"] --> Extract
    Extract --> Ledger["PostgreSQL VoC & Staff-360 Ledger"]
    Ledger --> GF["golden_flow/ Zero-Deviation Metric"]
    Ledger -->|"fatal / systemic"| CAPA["CAPA Bridge (capa-wizard-public)"]
```

## 2. Architectural Decisions and Rejected Alternatives

| Decision | Why It Holds | Rejected Alternative |
|---|---|---|
| Single YAML source of truth (`rules/voc_taxonomy.yaml`) | Keeps Python enums, LLM prompt schemas, fatal-defect gates, and UI dropdowns locked in sync without code edits. | Hardcoding complaint categories separately in prompts, SQL, and React |
| Golden Flow denominator = all started orders | Prevents cancelled or abandoned orders from artificially inflating SLA completion percentages. | Measuring SLA only on completed orders |
| Pre-LLM deterministic PII redaction | Ensures customer phone numbers, emails, and street addresses never leave your VPC in model prompts. | Asking the LLM to ignore PII |

## 3. Data Flow and Failure Boundaries

1. **Configuration Boundary:** Startup validates `.env` variables and declarative config schemas before accepting traffic or running scheduled jobs.
2. **Adapter Boundary:** External services (databases, chat channels, HRMS, warehouses, or LLM providers) sit behind explicit adapter modules so failures stay isolated and testable with local mocks.
3. **Observability and Audit:** State transitions and job executions emit structured logs and deterministic status records rather than mutating state silently.

## 4. Scaling Notes

- **1x to 10x load:** Single-node Docker Compose or process supervisor handles standard team workloads with indexed database queries and bounded worker concurrency.
- **First bottleneck at 10x+:** High-frequency webhook or batch ingestion queues; mitigate by separating the stateless HTTP receiver from background worker processes sharing Redis or PostgreSQL locks.
