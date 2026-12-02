# voc-control-tower — State of System

Generated: 2026-05-17T20:17:32Z
Commit:    a3c2298
Branch:    main

## Summary
- PG tables: 53 total · 36 green · 0 yellow · 17 red
- Timers:    70 total · 59 green · 10 yellow · 1 red
- Services:  70 total · 59 green · 10 yellow · 1 red
- LLM cost (cumulative recorded): $?

---

## PG data inventory · 2026-05-18

_Live DB on ops_host VPS · 126 total tables · 53 with ≥100 rows shown_

| table | rows | size | latest\_row | freshness\_col | verdict |
|---|---|---|---|---|---|
| `customer_360.customer` | 1.0M | 487.6 MB | 2026-05-17 | created_at | 🟢 GREEN |
| `customer_360.order_patient` | 2.8M | 891.4 MB | 2026-05-17 | created_at | 🟢 GREEN |
| `specialist.master` | 3.1K | 7.4 MB | 2026-05-17 | created_at | 🟢 GREEN |
| `specialist_360.identity` | 3.1K | 1.9 MB | 2026-05-17 | created_at | 🟢 GREEN |
| `incident_intelligence.case_embedding` | 13.6K | 123.6 MB | 2026-05-17 | generated_at | 🟢 GREEN |
| `nps.callback_queue` | 22.1K | 8.5 MB | 2026-05-17 | updated_at | 🟢 GREEN |
| `nps.response` | 356.5K | 192.9 MB | 2026-05-17 | inserted_at | 🟢 GREEN |
| `penalty.event` | 20.6K | 23.4 MB | 2026-05-17 | updated_at | 🟢 GREEN |
| `request_journey.event` | 2.1M | 0 B | 2026-05-17 | inserted_at | 🟢 GREEN |
| `request_journey.event_dead_letter` | 4.1M | 796.9 MB | 2026-05-17 | inserted_at | 🟢 GREEN |
| `request_journey.event_y2026m05` | 306.1K | 121.4 MB | 2026-05-17 | inserted_at | 🟢 GREEN |
| `request_journey.journey` | 2.0M | 941.5 MB | 2026-05-17 | created_at | 🟢 GREEN |
| `social.post` | 3.4K | 8.8 MB | 2026-05-17 | refreshed_at | 🟢 GREEN |
| `training.mple_module_event` | 1.5K | 1.2 MB | 2026-05-17 | refreshed_at | 🟢 GREEN |
| `voc.complaint` | 14.2K | 14.0 MB | 2026-05-17 | inserted_at | 🟢 GREEN |
| `voc_complaints.case` | 14.3K | 12.3 MB | 2026-05-17 | inserted_at | 🟢 GREEN |
| `voc_complaints.case_action` | 14.7K | 6.0 MB | 2026-05-17 | action_at | 🟢 GREEN |
| `cdr.call_transcript` | 957 | 3.0 MB | 2026-05-16 | transcribed_at | 🟢 GREEN |
| `specialist.vpp_painful_per_1000_90d` | 616 | 408.0 KB | 2026-05-16 | refreshed_at | 🟢 GREEN |
| `specialist.vpp_painful_per_1000_lifetime` | 1.8K | 528.0 KB | 2026-05-16 | refreshed_at | 🟢 GREEN |
| `workbench.case_summary` | 15.8K | 32.4 MB | 2026-05-16 | edited_at | 🟢 GREEN |
| `specialist.event` | 6.1K | 12.5 MB | 2026-05-15 | inserted_at | 🟢 GREEN |
| `specialist.hubs` | 274 | 200.0 KB | 2026-05-15 | created_at | 🟢 GREEN |
| `hub_org.hub` | 209 | 200.0 KB | 2026-05-15 | created_at | 🟢 GREEN |
| `training.user_registry` | 756 | 672.0 KB | 2026-05-15 | created_at | 🟢 GREEN |
| `training.complaint_link` | 259 | 360.0 KB | 2026-05-14 | refreshed_at | 🟢 GREEN |
| `training.event` | 2.3K | 2.5 MB | 2026-05-14 | inserted_at | 🟢 GREEN |
| `training.vpp_mp_event` | 245 | 400.0 KB | 2026-05-14 | refreshed_at | 🟢 GREEN |
| `coc_catalog.violation_rule` | 175 | 448.0 KB | 2026-05-13 | created_at | 🟢 GREEN |
| `request_journey.event_y2025m11` | 162 | 176.0 KB | 2026-05-13 | inserted_at | 🟢 GREEN |
| `request_journey.event_y2025m12` | 280 | 280.0 KB | 2026-05-13 | inserted_at | 🟢 GREEN |
| `request_journey.event_y2026m01` | 826 | 512.0 KB | 2026-05-13 | inserted_at | 🟢 GREEN |
| `request_journey.event_y2026m02` | 421.7K | 156.8 MB | 2026-05-13 | inserted_at | 🟢 GREEN |
| `request_journey.event_y2026m03` | 746.4K | 276.0 MB | 2026-05-13 | inserted_at | 🟢 GREEN |
| `request_journey.event_y2026m04` | 671.8K | 248.4 MB | 2026-05-13 | inserted_at | 🟢 GREEN |
| `penalty.enrich_unmatched` | 1.8K | 608.0 KB | 2026-05-12 | inserted_at | 🟢 GREEN |
| `audit.pii_access` | 9.7K | 2.3 MB | — | — | 🔴 RED |
| `cdr.import_row` | 7.1K | 6.6 MB | — | — | 🔴 RED |
| `specialist.context_aggregate` | 1.1K | 1.8 MB | — | — | 🔴 RED |
| `specialist.feedback_pick` | 1.6K | 872.0 KB | — | — | 🔴 RED |
| `specialist.master_history` | 8.1K | 1.5 MB | — | — | 🔴 RED |
| `specialist.person_link` | 3.1K | 464.0 KB | — | — | 🔴 RED |
| `specialist.scorecard` | 1.1M | 2.7 GB | — | — | 🔴 RED |
| `freshdesk_recent.fetch_log` | 20.9K | 4.2 MB | — | — | 🔴 RED |
| `freshdesk_recent.interaction` | 311 | 200.0 KB | — | — | 🔴 RED |
| `incident_intelligence.cluster_membership` | 12.7K | 2.2 MB | — | — | 🔴 RED |
| `migrations.applied` | 102 | 32.0 KB | — | — | 🔴 RED |
| `nps.queue_state_log` | 5.5K | 1.6 MB | — | — | 🔴 RED |
| `orders.b2c_demographics` | 3.5K | 552.0 KB | — | — | 🔴 RED |
| `rbac.access_log` | 348 | 272.0 KB | — | — | 🔴 RED |
| `roster.daily` | 63.0K | 83.0 MB | — | — | 🔴 RED |
| `social.fetch_log` | 494 | 192.0 KB | — | — | 🔴 RED |
| `voc_metrics.daily_rollup` | 2.1K | 784.0 KB | — | — | 🔴 RED |

_+ 73 config/reference tables with < 100 rows (schemas: customer_360 adhoc voc voc_complaints freshdesk_voc rbac orchestrator incident_intelligence request_journey training voc_metrics extractor penalty specialist_360 hub_org orders workbench coc_catalog TelephonyProvider email specialist nps webhook sync cdr stakeholder_routing pattern ) — expected stale, omitted._

## LLM-cost rollup

| table | calls | total\_usd | earliest\_at | latest\_at |
|---|---|---|---|---|
| `adhoc.extractor_log` | 0 | $0.00 | — | — |
| `cdr.call_summary_llm` | 1 | $0.02 | 2026-05-16 | 2026-05-16 |
| `incident_intelligence.case_embedding` | 13758 | $0.00 | 2026-05-15 | 2026-05-17 |
| `nps.extraction` | 0 | $0.00 | — | — |
| `TelephonyProvider.call_summary` | 0 | $0.00 | — | — |
| `workbench.case_summary` | 15911 | $117.07 | 2026-05-11 | 2026-05-16 |
| `workbench.case_summary_current` | 15909 | $117.00 | 2026-05-11 | 2026-05-16 |
| `workbench.extraction_history` | 0 | $0.00 | — | — |

_Approximate total LLM spend tracked in DB: ~$234_

## VPS timers & services · 2026-05-17

Timers: 49 total · 38 green · 10 yellow · 1 red
Services: 21 total · 21 green · 0 yellow · 0 red

### A — systemd timers

| timer | last\_run (UTC) | next\_run (UTC) | cadence | result | verdict |
|---|---|---|---|---|---|
| voc-ct-nps-response-sync.timer | 2026-05-17 19:15 | 2026-05-17 20:18 | 1h | success | ✅ GREEN |
| voc-ct-call-summary-backfill.timer | 2026-05-17 20:13 | 2026-05-17 20:18 | 5m | exit-code | ⚠️ YELLOW |
| voc-ct-pipeline-sweeper.timer | 2026-05-17 20:13 | 2026-05-17 20:18 | 5m | exit-code | ⚠️ YELLOW |
| voc-ct-m20-routing.timer | 2026-05-17 20:14 | 2026-05-17 20:19 | 5m | success | ✅ GREEN |
| voc-ct-case-summary-backfill.timer | 2026-05-17 19:17 | 2026-05-17 20:19 | 1h | exit-code | ⚠️ YELLOW |
| voc-ct-scorecard-sync.timer | 2026-05-17 19:17 | 2026-05-17 20:19 | 1h | success | ✅ GREEN |
| voc-ct-customer-360-sync.timer | 2026-05-17 19:20 | 2026-05-17 20:20 | 1h | success | ✅ GREEN |
| voc-ct-voc-complaints-refresh.timer | 2026-05-17 20:05 | 2026-05-17 20:20 | 15m | success | ✅ GREEN |
| voc-ct-voc-summary.timer | 2026-05-17 20:15 | 2026-05-17 20:20 | 5m | success | ✅ GREEN |
| voc-ct-m23-embed.timer | 2026-05-17 20:17 | 2026-05-17 20:22 | 5m | success | ✅ GREEN |
| voc-ct-voc-complaints-reflect.timer | 2026-05-17 20:08 | 2026-05-17 20:23 | 15m | success | ✅ GREEN |
| voc-ct-capa-sla-breach.timer | 2026-05-17 20:08 | 2026-05-17 20:23 | 15m | success | ✅ GREEN |
| voc-ct-voc-complaints-sheet-flush.timer | 2026-05-17 20:10 | 2026-05-17 20:25 | 15m | success | ✅ GREEN |
| voc-ct-freshdesk-voc-ingestor.timer | 2026-05-17 20:13 | 2026-05-17 20:28 | 15m | success | ✅ GREEN |
| voc-ct-voc-category-classify.timer | 2026-05-17 20:00 | 2026-05-17 20:30 | 30m | exit-code | ⚠️ YELLOW |
| voc-ct-request-journey-sync.timer | 2026-05-17 19:30 | 2026-05-17 20:30 | 1h | success | ✅ GREEN |
| voc-ct-social-media-evaluate-sentiment.timer | 2026-05-17 20:01 | 2026-05-17 20:31 | 30m | success | ✅ GREEN |
| voc-ct-social-media-refresh.timer | 2026-05-17 19:30 | 2026-05-17 20:31 | 1h | success | ✅ GREEN |
| voc-ct-voc-metrics-orders-count-sync.timer | 2026-05-17 19:30 | 2026-05-17 20:31 | 1h | success | ✅ GREEN |
| voc-ct-specialist-360-identity-sync.timer | 2026-05-17 19:45 | 2026-05-17 20:45 | 1h | success | ✅ GREEN |
| voc-ct-freshdesk-recent-refresh.timer | 2026-05-17 20:01 | 2026-05-17 21:00 | 1h | exit-code | ⚠️ YELLOW |
| voc-ct-nps-callback.timer | 2026-05-17 20:00 | 2026-05-17 21:00 | 1h | success | ✅ GREEN |
| voc-ct-voc-complaints-sheet-gap.timer | 2026-05-17 20:17 | 2026-05-17 21:17 | 1h | success | ✅ GREEN |
| voc-ct-hub-org-sync.timer | 2026-05-16 21:30 | 2026-05-17 21:30 | 24h | success | ✅ GREEN |
| voc-ct-specialist-360-orders-sync.timer | 2026-05-16 22:30 | 2026-05-17 22:30 | 24h | success | ✅ GREEN |
| voc-ct-pattern-detect.timer | 2026-05-16 22:30 | 2026-05-17 22:30 | 24h | success | ✅ GREEN |
| voc-ct-specialist-360-vpp-painful-per-1000-sync.timer | 2026-05-16 22:40 | 2026-05-17 22:40 | 24h | success | ✅ GREEN |
| voc-ct-specialist-360-penalty-sync.timer | 2026-05-16 22:45 | 2026-05-17 22:45 | 24h | success | ✅ GREEN |
| voc-ct-specialist-360-feedback-pick.timer | 2026-05-16 22:50 | 2026-05-17 22:50 | 24h | success | ✅ GREEN |
| voc-ct-coc-contradiction-detector.timer | 2026-05-16 22:55 | 2026-05-17 22:55 | 24h | success | ✅ GREEN |
| voc-ct-coc-source-drift.timer | 2026-05-16 23:00 | 2026-05-17 23:00 | 24h | success | ✅ GREEN |
| voc-ct-specialist-360-refresh-mat-views.timer | 2026-05-16 23:05 | 2026-05-17 23:05 | 24h | success | ✅ GREEN |
| voc-ct-specialist-360-mple-sync.timer | 2026-05-16 23:30 | 2026-05-17 23:30 | 24h | success | ✅ GREEN |
| voc-ct-mple-user-registry-sync.timer | 2026-05-16 23:30 | 2026-05-17 23:30 | 24h | success | ✅ GREEN |
| voc-ct-request-journey-event-sync.timer | 2026-05-17 02:30 | 2026-05-18 02:30 | 24h | success | ✅ GREEN |
| voc-ct-m28-rollup.timer | 2026-05-17 03:00 | 2026-05-18 03:00 | 24h | success | ✅ GREEN |
| voc-ct-m23-cluster.timer | 2026-05-17 03:30 | 2026-05-18 03:30 | 24h | success | ✅ GREEN |
| voc-ct-roster-sync.timer | 2026-05-17 03:30 | 2026-05-18 03:30 | 24h | success | ✅ GREEN |
| voc-ct-event-dead-letter-purge.timer | 2026-05-17 03:33 | 2026-05-18 03:33 | 24h | exit-code | ⚠️ YELLOW |
| voc-ct-csv-output-purge.timer | 2026-05-17 03:45 | 2026-05-18 03:45 | 24h | success | ✅ GREEN |
| voc-ct-specialist-master-sync.timer | 2026-05-17 04:00 | 2026-05-18 04:00 | 24h | success | ✅ GREEN |
| voc-ct-training-sheet-sync.timer | 2026-05-17 04:30 | 2026-05-18 04:30 | 24h | success | ✅ GREEN |
| voc-ct-vpp-mp-sync.timer | 2026-05-17 04:45 | 2026-05-18 04:45 | 24h | exit-code | ⚠️ YELLOW |
| voc-ct-wow-complaints-sync.timer | 2026-05-17 04:50 | 2026-05-18 04:50 | 24h | exit-code | ⚠️ YELLOW |
| voc-ct-mple-module-sync.timer | 2026-05-17 05:00 | 2026-05-18 05:00 | 24h | success | ✅ GREEN |
| voc-ct-data-quality.timer | 2026-05-17 06:04 | 2026-05-18 06:02 | 24h | exit-code | ⚠️ YELLOW |
| voc-ct-voc-sheet-sync.timer | 2026-05-17 17:30 | 2026-05-18 17:30 | 24h | success | ✅ GREEN |
| voc-ct-nps-comment-extract.timer | 2026-05-17 20:15 | 2026-05-18 20:15 | 24h | exit-code | ⚠️ YELLOW |
| voc-ct-request-journey-partition-maintainer.timer | n/a | 2026-06-01 03:00 | unknown | success | 🔴 RED |

### B — docker containers

| container | port | uptime | health | verdict |
|---|---|---|---|---|
| voc-ct-voc-orchestrator | 8001/tcp, 8003/tcp, 127.0.0.1: | 1h 11m | healthy | ✅ GREEN |
| voc-ct-auth-gate | 8001-8003/tcp, 127.0.0.1:8005- | 1h 27m | healthy | ✅ GREEN |
| voc-ct-specialist-360 | 8001-8003/tcp, 127.0.0.1:8006- | 1h 30m | healthy | ✅ GREEN |
| voc-ct-voc-complaints | 8001-8003/tcp, 127.0.0.1:8019- | 4h 49m | healthy | ✅ GREEN |
| voc-ct-customer-360 | 8001-8003/tcp, 127.0.0.1:8013- | 7h 5m | healthy | ✅ GREEN |
| voc-ct-hub-org | 8001-8003/tcp, 127.0.0.1:8008- | 1d 3h | healthy | ✅ GREEN |
| voc-ct-roster | 8001-8003/tcp, 127.0.0.1:8011- | 1d 3h | healthy | ✅ GREEN |
| voc-ct-audit | 8001-8003/tcp, 127.0.0.1:8015- | 1d 3h | healthy | ✅ GREEN |
| voc-ct-freshdesk-recent | 8001-8003/tcp, 127.0.0.1:8016- | 1d 3h | healthy | ✅ GREEN |
| voc-ct-email-dispatch | 8001-8002/tcp, 127.0.0.1:8003- | 1d 3h | healthy | ✅ GREEN |
| voc-ct-nps | 8001-8003/tcp, 127.0.0.1:8012- | 1d 3h | healthy | ✅ GREEN |
| voc-ct-adhoc | 8001-8003/tcp, 127.0.0.1:8018- | 1d 3h | healthy | ✅ GREEN |
| voc-ct-coc-catalog | 8001-8003/tcp, 127.0.0.1:8007- | 1d 3h | healthy | ✅ GREEN |
| voc-ct-social-media | 8001-8003/tcp, 127.0.0.1:8017- | 1d 3h | healthy | ✅ GREEN |
| voc-ct-penalty | 8001-8003/tcp, 127.0.0.1:8010- | 1d 3h | healthy | ✅ GREEN |
| voc-ct-freshdesk-webhook | 127.0.0.1:8001->8001/tcp, 8002 | 1d 3h | healthy | ✅ GREEN |
| voc-ct-request-journey | 8001-8003/tcp, 127.0.0.1:8009- | 1d 3h | healthy | ✅ GREEN |
| voc-ct-case-summary | 8001-8003/tcp, 127.0.0.1:8004- | 1d 3h | healthy | ✅ GREEN |
| voc-ct-telephony | 8001-8003/tcp, 127.0.0.1:8014- | 1d 3h | healthy | ✅ GREEN |
| voc-ct-db | 127.0.0.1:5434->5432/tcp | 1d 3h | healthy | ✅ GREEN |
| voc-ct-redis | 127.0.0.1:6379->6379/tcp | 1d 3h | healthy | ✅ GREEN |
