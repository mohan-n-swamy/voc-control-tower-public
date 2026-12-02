# voc-complaints-api — M16 Phase 1a

Read-only API over `voc_complaints.case` + `voc_complaints.case_action`. Port **:8019**.

**Phase scope**: 5 endpoints (4 read + ops trio). Phase 1b adds `/full`, kanban, assign/PATCH + state transitions; Phase 1c adds reflector ingest + sheet flush + CAPA webhook.

**Spec**: [`docs/plans/m16-voc-complaints-stage1.md §7`](../../../docs/plans/m16-voc-complaints-stage1.md).
**Role**: connects as `voc_orchestrator` (SELECT all + Phase 1b PATCH allowlist per spec §3.2). Even read-only Phase 1a uses orchestrator so one pool serves Phase 1b later.

## Endpoints (Phase 1a)

| Method | Path | Returns | Notes |
|---|---|---|---|
| GET | `/v1/voc/case/{voc_case_id}` | `Case` (50+ cols) | 404 if not found |
| GET | `/v1/voc/case/by-source/{source}/{source_pk}` | `Case` | 400 if source not in enum; 404 if pair not found |
| GET | `/v1/voc/case/by-request/{request_id}` | `{request_id, count, cases: [...]}` | 0..N cases (may be empty) |
| GET | `/v1/voc/cases?specialist_id&customer_id&request_id&since&source&status&assigned_to&limit&offset` | `{count, limit, offset, cases: [...]}` | List filter; `limit` max 200 (default 50) |
| GET | `/healthz` `/readyz` `/metrics` | — | Standard ops (Prometheus exposition) |

## Filters (cases list)

- `source` and `status` accept comma-separated lists; both validate against enums (400 on unknown).
- `since` is ISO-8601; uses `received_at >= since` (PG-side cast).
- All scalars use parameterized SQL (`= %s` / `= ANY(%s)`) — no string-concat.

## Auth

- All `/v1/*` gated by `X-Internal-Key` header (validates against `VOC_CT_INTERNAL_API_KEY`).
- Service runs behind nginx auth-gate (`/voc-complaints/*` route) which injects the internal key + forwards `X-Auth-Email` (PII audit trail).

## Run locally

```bash
uvicorn src.services.voc_complaints_api.main:app --host 0.0.0.0 --port 8019
```

## Tests

```bash
python -m pytest tests/voc_complaints/ -q
```

## Source enum (mig 076)

`nps_flagged · social · adhoc · TelephonyProvider · freshdesk_webhook · legacy_sheet`

## Pipeline status enum (mig 076)

`new · triaged · investigating · resolved · closed · duplicate · reopened`
