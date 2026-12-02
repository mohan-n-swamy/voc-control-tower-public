# AGENTS.md — VoC Control Tower — Voice-of-Customer, Staff-360 & Golden Flow

Read this file first before modifying `voc-control-tower-public`.

## Purpose

An open-source Voice-of-Customer (VoC), operational quality, Staff-360, and Golden Flow fulfillment control tower built on FastAPI and PostgreSQL — unifying NPS comments, call transcripts, and support chats into a declarative YAML defect taxonomy with pre-LLM PII scrubbing and CAPA workflow bridging.

## Commands

```bash
python3 bin/voc-demo.py                 # run offline VoC taxonomy & Golden Flow demonstration
pytest -q tests_public/                 # run taxonomy, fatal-flag & Golden Flow unit tests
docker compose up -d                    # launch PostgreSQL, Redis, FastAPI services & frontend
```

## Module Map

  - `rules/voc_taxonomy.yaml`: Declarative categories, operational stages, failure points, and `fatal` booleans
  - `src/shared/voc_taxonomy.py`: Dynamic enum loader, `(category, failure_point)` validator, and prompt formatter
  - `src/lib/extractors/ & src/workers/`: NPS, telephony call STT, and helpdesk transcript extraction pipelines
  - `src/services/`: VoC workbench API, Staff-360 aggregation, and Customer-360 reveal-audited service
  - `golden_flow/calculator.py`: End-to-end zero-deviation fulfillment percentage and disruption breakdown calculator
  - `db/migrations/`: PostgreSQL schema migrations with role-isolated single-writer grants

## Invariants

1. Keep all organization names, credentials, domains, and thresholds in `.env` or external config files. Never hardcode company names, host IPs, or secrets in source files.
2. Deterministic business logic belongs in code and lookup tables, not inside LLM prompts.
3. Update `docs/HLD.md`, `docs/LLD.md`, and `.env.example` in the same commit whenever an interface or environment variable changes.
4. Run the repository smoke check and secret scan before opening a pull request.
