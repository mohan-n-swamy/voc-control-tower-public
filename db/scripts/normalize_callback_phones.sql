-- normalize_callback_phones.sql
-- One-shot remediation: E.164-normalize customer_phone in nps.callback_queue.
--
-- Context (2026-05-16)
-- --------------------
-- A3-E.164 audit finding: 9,653 phones in nps.callback_queue are bare 10-digit
-- strings or empty strings.  The self-heal UPDATE (ON CONFLICT) previously
-- copied raw phones from GOLD.LOGISTICS.SPECIALIST_SCORECARD (PATIENT_NUMBER)
-- without normalization, propagating the format issue.
--
-- The nps_callback worker is now patched (_normalize_to_e164) so all future
-- INSERTs and self-heal UPDATEs write E.164.  This script backfills the
-- existing 9,653 rows in place.
--
-- Safety rules
-- ------------
--  1. Idempotent: rows already in E.164 (+91XXXXXXXXXX) are unchanged.
--  2. Unrecognized formats → SET customer_phone = NULL (same DROP as the
--     worker).  A NULL phone is safer than a malformed one because the
--     callback dispatch layer checks IS NOT NULL before dialing.
--  3. Audit trail: every UPDATE writes an audit.log_reveal row via the
--     SECURITY DEFINER helper so the reveal is DPDPA-compliant.  The
--     actor is 'normalize_callback_phones_script'.
--  4. Runs inside a single transaction — roll back on any error.
--  5. DO NOT execute on VPS without Opus orchestrator sign-off (per task spec).
--
-- Run as: psql $DATABASE_URL -f db/scripts/normalize_callback_phones.sql
-- Expected: UPDATE <N> (should be ≤ 9,653 for bare-10-digit rows)
-- --------------------------------------------------------------------------

BEGIN;

DO $$
DECLARE
    r         RECORD;
    raw_ph    TEXT;
    norm_ph   TEXT;
    digits    TEXT;
    updated_n INT := 0;
    nulled_n  INT := 0;
BEGIN
    FOR r IN
        SELECT queue_id, customer_phone
          FROM nps.callback_queue
         WHERE customer_phone IS NOT NULL
           AND customer_phone NOT LIKE '+91%'   -- skip already-E.164
    LOOP
        raw_ph  := trim(r.customer_phone);
        norm_ph := NULL;   -- default: DROP

        -- Case 1: already E.164 (defensive, covered by WHERE above but be safe)
        IF raw_ph LIKE '+91%' AND length(raw_ph) = 13 THEN
            digits := substring(raw_ph FROM 4);
            IF digits ~ '^[6-9][0-9]{9}$' AND length(regexp_replace(digits, '(.)\\1*', '', 'g')) > 1 THEN
                norm_ph := raw_ph;
            END IF;

        -- Case 2: '91' prefix, 12 chars
        ELSIF length(raw_ph) = 12 AND raw_ph ~ '^91[6-9][0-9]{9}$' THEN
            digits := substring(raw_ph FROM 3);
            IF length(regexp_replace(digits, '(.)\\1*', '', 'g')) > 1 THEN
                norm_ph := '+' || raw_ph;
            END IF;

        -- Case 3: bare 10-digit
        ELSIF length(raw_ph) = 10 AND raw_ph ~ '^[6-9][0-9]{9}$' THEN
            IF length(regexp_replace(raw_ph, '(.)\\1*', '', 'g')) > 1 THEN
                norm_ph := '+91' || raw_ph;
            END IF;
        END IF;
        -- Everything else: norm_ph stays NULL → UPDATE sets customer_phone = NULL

        -- Write normalized value (or NULL for unrecognized formats)
        UPDATE nps.callback_queue
           SET customer_phone = norm_ph,
               updated_at     = NOW()
         WHERE queue_id = r.queue_id;

        -- DPDPA audit trail via SECURITY DEFINER helper
        PERFORM audit.log_reveal(
            p_field         => 'customer_phone',
            p_accessor      => 'normalize_callback_phones_script',
            p_accessor_role => 'ops_script',
            p_reason        => format(
                'E.164 backfill; queue_id=%s; raw_len=%s; outcome=%s',
                r.queue_id,
                length(r.customer_phone),
                CASE WHEN norm_ph IS NULL THEN 'dropped' ELSE 'normalized' END
            )
        );

        IF norm_ph IS NULL THEN
            nulled_n := nulled_n + 1;
        ELSE
            updated_n := updated_n + 1;
        END IF;
    END LOOP;

    RAISE NOTICE 'normalize_callback_phones: normalized=%, nulled=%', updated_n, nulled_n;
END;
$$;

COMMIT;
