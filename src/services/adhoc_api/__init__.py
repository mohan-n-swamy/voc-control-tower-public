"""adhoc_api — M15 paste-and-extract manual VOC API on :8018.

Surfaces POST /v1/adhoc/complaint (paste raw email/WhatsApp/screenshot
+ request_id → async multimodal Claude Sonnet 4.6 extractor → structured
llm_* fields → override + lifecycle).

Per docs/plans/m15-adhoc-voc-stage1.md (Stage 1 spec, locked 2026-05-14).
"""
