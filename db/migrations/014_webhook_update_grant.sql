-- 014_webhook_update_grant.sql
-- Phase 1 HMAC live-deploy bug (2026-05-09):
--   Route handler in src/services/freshdesk_webhook/routes.py runs
--     UPDATE webhook.event SET processing_status='processed', processed_at=NOW()
--     WHERE event_id=$1
--   AFTER the initial INSERT, to mark the event as processed once enqueue
--   logic completes. Migration 008 only granted SELECT + INSERT to
--   voc_freshdesk_webhook, so the UPDATE blew up with:
--     "permission denied for table event" → 503 to Freshdesk.
--
-- Caught by the first valid-HMAC roundtrip POST to the public webhook URL.
-- Without this fix, Freshdesk would retry indefinitely on every event.

GRANT UPDATE ON webhook.event TO voc_freshdesk_webhook;

INSERT INTO migrations.applied(name) VALUES ('014_webhook_update_grant') ON CONFLICT DO NOTHING;
