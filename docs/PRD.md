# Product Requirements Document — VoC Control Tower — Voice-of-Customer, Staff-360 & Golden Flow

An open-source Voice-of-Customer (VoC), operational quality, Staff-360, and Golden Flow fulfillment control tower built on FastAPI and PostgreSQL — unifying NPS comments, call transcripts, and support chats into a declarative YAML defect taxonomy with pre-LLM PII scrubbing and CAPA workflow bridging.

## 1. Problem

Customer feedback sits fragmented across survey sheets, call recordings, and chat tickets while operations teams stare at aggregate NPS averages that hide fatal failure modes. `voc-control-tower-public` turns unstructured multi-channel feedback into structured `(category, stage, failure_point, fatal)` records joined directly to Staff-360 coaching scorecards and end-to-end Golden Flow completion metrics.

## 2. Users and Jobs-to-be-Done

| Persona | Job-to-be-Done |
|---|---|
| VP Operations / Quality Lead | Spot fatal service-stage defects in real time, track Golden Flow % across cities, and trigger CAPAs on recurring root causes. |
| Customer Experience (CX) Ops | Work from one prioritized workbench combining NPS detractors, call transcripts, and escalated support journeys. |
| Team Lead / Coach | Review Staff-360 defect and praise trends to run targeted skill coaching instead of blanket retraining. |

## 3. Core Capabilities

- Declarative `rules/voc_taxonomy.yaml` dynamically generating `VocCategory` enums, failure-point validators, and LLM prompt constraints.
- Multi-channel extraction workers (`src/lib/extractors/`, `src/workers/`) with deterministic pre-LLM PII scrubbing.
- PostgreSQL single-writer ledger schemas (`db/migrations/`) for VoC cases, NPS, Staff-360, Customer-360, and CAPA bridges.
- Bundled `golden_flow/calculator.py` measuring zero-deviation end-to-end order completion + `bin/voc-demo.py` zero-credential demo.

## 4. Configurable Inputs

Adopters configure the system for their own organization without editing core application logic:

| Variable | Default / Example | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://postgres:postgres@localhost:5432/voc_tower` | Async PostgreSQL connection string |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis queue and worker state URL |
| `VOC_TAXONOMY_YAML` | `./rules/voc_taxonomy.yaml` | Path to your organization's dual-axis defect taxonomy YAML |
| `ANTHROPIC_API_KEY` | `sk-ant-...` | LLM key for structured transcript-to-taxonomy extraction |
| `GROQ_API_KEY` | `gsk_...` | Optional Whisper STT key for telephony call audio transcription |

## 5. Phasing and Stability Exit Criteria

1. **Phase 1 (Local Synthetic Run):** Clone the repository, copy `.env.example` to `.env`, and run the quickstart commands against synthetic seed data. Exit criterion: smoke checks pass with zero external credentials.
2. **Phase 2 (Read-Only Shadow Wiring):** Connect read-only credentials or webhook listeners in shadow/dry-run mode. Exit criterion: 100 consecutive events or queries reconcile cleanly against source records.
3. **Phase 3 (Production Cutover):** Enable live writes, alerts, or routing behind bounded retry and idempotency guards.

## 6. Non-Goals

- Shipping organization-specific business rules hardcoded in application source.
- Storing credentials, personal customer records, or tenant URLs inside version control.
- Replacing deterministic validation or arithmetic with unconstrained model prompts.
