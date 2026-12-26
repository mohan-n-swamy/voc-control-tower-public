# VoC Control Tower — Voice-of-Customer, Staff-360 & Golden Flow

[![Start](https://github.com/mohan-n-swamy/voc-control-tower-public/actions/workflows/start.yml/badge.svg)](https://github.com/mohan-n-swamy/voc-control-tower-public/actions/workflows/start.yml)

An open-source Voice-of-Customer (VoC), operational quality, Staff-360, and Golden Flow fulfillment control tower built on FastAPI and PostgreSQL — unifying NPS comments, call transcripts, and support chats into a declarative YAML defect taxonomy with pre-LLM PII scrubbing and CAPA workflow bridging.

![VoC Control Tower — Voice-of-Customer, Staff-360 & Golden Flow Overview](docs/screens/overview.png)

![Workflow & Execution Surface](docs/screens/workflow.png)

## Why This Exists

Customer feedback sits fragmented across survey sheets, call recordings, and chat tickets while operations teams stare at aggregate NPS averages that hide fatal failure modes. `voc-control-tower-public` turns unstructured multi-channel feedback into structured `(category, stage, failure_point, fatal)` records joined directly to Staff-360 coaching scorecards and end-to-end Golden Flow completion metrics.

## Key Capabilities

- Declarative `rules/voc_taxonomy.yaml` dynamically generating `VocCategory` enums, failure-point validators, and LLM prompt constraints.
- Multi-channel extraction workers (`src/lib/extractors/`, `src/workers/`) with deterministic pre-LLM PII scrubbing.
- PostgreSQL single-writer ledger schemas (`db/migrations/`) for VoC cases, NPS, Staff-360, Customer-360, and CAPA bridges.
- Bundled `golden_flow/calculator.py` measuring zero-deviation end-to-end order completion + `bin/voc-demo.py` zero-credential demo.

## Quickstart

```bash
git clone https://github.com/mohan-n-swamy/voc-control-tower-public.git && cd voc-control-tower-public && make start
```

When it works, you see JSON taxonomy and Golden Flow metrics (`"golden_flow_pct": 50.0`) from `bin/voc-demo.py` followed by `3 passed` from `pytest`.

Prerequisites: Python 3.11+ (with `venv` and `pip`), `make`.

Next: edit `rules/voc_taxonomy.yaml` for your defect taxonomy, or set the `VOC_PG_*_PASSWORD` values in `.env` and run `docker compose up -d` to launch the PostgreSQL, Redis, FastAPI, and frontend stack. Note: `Dockerfile` still contains `COPY` lines for paths not shipped in this public repository (`scripts/`, `data/TrainingAcademy-config/`, `docs/channel-source-classification.sql`, `tools/`).

## Configure for Your Organization

Set your inputs in `.env` (see `.env.example` for every option):

| Variable | Example | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://postgres:postgres@localhost:5432/voc_tower` | Async PostgreSQL connection string |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis queue and worker state URL |
| `VOC_TAXONOMY_YAML` | `./rules/voc_taxonomy.yaml` | Path to your organization's dual-axis defect taxonomy YAML |
| `ANTHROPIC_API_KEY` | `sk-ant-...` | LLM key for structured transcript-to-taxonomy extraction |
| `GROQ_API_KEY` | `gsk_...` | Optional Whisper STT key for telephony call audio transcription |

## Adaptation Steps

1. Edit `rules/voc_taxonomy.yaml` to list your own customer journey stages, failure points, and `fatal: true` red lines.
2. Run `python3 bin/voc-demo.py` and `pytest -q tests_public/` to verify your updated taxonomy loads cleanly.
3. Connect your survey webhook, telephony bucket, or `chatwoot-public` database to `src/workers/`.

## Documentation & AI Agent Discovery

- **[AI-README.md](AI-README.md)** — Machine-readable capabilities, required inputs, and adaptation playbook for Claude Code, Codex, Cursor, and AI agents.
- **Live Web & AI Index Page:** `https://mohan-n-swamy.github.io/repos/voc-control-tower-public/`
- **[llms.txt](llms.txt)** & **[llms-full.txt](llms-full.txt)** — Structured `llmstxt.org` index and single-file complete specification corpus.
- **[ai-manifest.json](ai-manifest.json)** & **[.well-known/agent.json](.well-known/agent.json)** — Schema.org `SoftwareSourceCode` & Agent Card JSON metadata.
- **[AGENTS.md](AGENTS.md)** — Repository commands and invariants for coding agents.
- **[Product Requirements (PRD)](docs/PRD.md)** — Personas, jobs-to-be-done, inputs, and phasing.
- **[Working-Backwards PR-FAQ](docs/PR-FAQ.md)** — Press release, adopter FAQ, and engineering FAQ.
- **[High-Level Design (HLD)](docs/HLD.md)** — Mermaid architecture diagram, decisions, and scaling boundaries.
- **[Low-Level Design & Runbook (LLD)](docs/LLD.md)** — Module map, `.env` contract, and operational runbook.
- **[2026 Research & Landscape Notes](docs/RESEARCH-2026.md)** — Ecosystem comparison, standards alignment, and modernization decisions.

## Search Keywords

`voice-of-customer`, `voc`, `control-tower`, `quality-management`, `customer-experience`, `sla-monitoring`, `operations-management`, `prometheus`, `python`, `open-source`

## License

MIT — see [LICENSE](LICENSE).
