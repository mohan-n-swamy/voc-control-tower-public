"""voc_complaints_api — M16 Phase 1a read API on :8019.

Surfaces 5 read endpoints over voc_complaints.case + case_action:
  GET /v1/voc/case/{voc_case_id}
  GET /v1/voc/case/by-source/{source}/{source_pk}
  GET /v1/voc/case/by-request/{request_id}
  GET /v1/voc/cases  (list filter)
  + /healthz, /readyz, /metrics

Spec: docs/plans/m16-voc-complaints-stage1.md §7 (Phase 1a subset).
"""
