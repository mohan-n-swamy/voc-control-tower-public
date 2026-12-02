# Low-Level Design (LLD) & Operations Runbook — VoC Control Tower — Voice-of-Customer, Staff-360 & Golden Flow

This document defines the module responsibilities, environment contract, and operational procedures for `voc-control-tower-public`.

## 1. Module and File Inventory

| Path | Responsibility |
|---|---|
| `rules/voc_taxonomy.yaml` | Declarative categories, operational stages, failure points, and `fatal` booleans |
| `src/shared/voc_taxonomy.py` | Dynamic enum loader, `(category, failure_point)` validator, and prompt formatter |
| `src/lib/extractors/ & src/workers/` | NPS, telephony call STT, and helpdesk transcript extraction pipelines |
| `src/services/` | VoC workbench API, Staff-360 aggregation, and Customer-360 reveal-audited service |
| `golden_flow/calculator.py` | End-to-end zero-deviation fulfillment percentage and disruption breakdown calculator |
| `db/migrations/` | PostgreSQL schema migrations with role-isolated single-writer grants |

## 2. Environment Variable Contract

| Variable | Default / Example | Required | Description |
|---|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://postgres:postgres@localhost:5432/voc_tower` | Yes | Async PostgreSQL connection string |
| `REDIS_URL` | `redis://localhost:6379/0` | Yes | Redis queue and worker state URL |
| `VOC_TAXONOMY_YAML` | `./rules/voc_taxonomy.yaml` | Yes | Path to your organization's dual-axis defect taxonomy YAML |
| `ANTHROPIC_API_KEY` | `sk-ant-...` | Yes | LLM key for structured transcript-to-taxonomy extraction |
| `GROQ_API_KEY` | `gsk_...` | Yes | Optional Whisper STT key for telephony call audio transcription |

## 3. Extension Recipe

1. Edit `rules/voc_taxonomy.yaml` to list your own customer journey stages, failure points, and `fatal: true` red lines.
2. Run `python3 bin/voc-demo.py` and `pytest -q tests_public/` to verify your updated taxonomy loads cleanly.
3. Connect your survey webhook, telephony bucket, or `chatwoot-public` database to `src/workers/`.

## 4. Operations Runbook

### 1. Validate taxonomy YAML and Golden Flow math

```bash
pytest -q tests_public/
```

### 2. Run local synthetic demo

```bash
python3 bin/voc-demo.py
```

### 3. Apply database migrations

```bash
psql "$DATABASE_URL" -f db/migrations/001_extensions_and_ledger.sql
```
