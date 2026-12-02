# M18 audit — G-guards patch for `ops/data-quality-check.sh`

> Patch instructions for the main session to merge after M11 W1 TelephonyProvider lands.
> DO NOT edit `ops/data-quality-check.sh` directly from this branch — the
> main session is sequencing data-quality changes for M11. Apply this patch
> after M11's data-quality additions land.

## Where to insert

Append a new block **AFTER** the M10 customer_360 G-guards (the block
containing `# G11 — shared-mobile-flag rate (should be rare).` and its
`check_threshold` call, currently ending around line 720), but **BEFORE**
the `# ──────── Summary ────────` section.

The exact insertion anchor:
```
# G11 — shared-mobile-flag rate (should be rare).
check_threshold \
    "customer_360.customer is_shared_mobile_flag rate (%)" \
    "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE is_shared_mobile_flag) / GREATEST(COUNT(*), 1), 2) FROM customer_360.customer" \
    1 le \
    "%s%% of customers flagged as shared-mobile (cap 1%%; spike = name-normalize bug or clinic surge)"

# ─────────────────────────────────────────────────────────────────────────
# Summary
# ─────────────────────────────────────────────────────────────────────────
```

Insert the block below BETWEEN the `G11 ...` `check_threshold` call and the
`# ──────── Summary ────────` divider.

## Block to insert

```bash
# ─────────────────────────────────────────────────────────────────────────
# audit (M18) — single-writer + helper presence + row count + activity.
# Spec: docs/plans/audit-spec.md §10
# ─────────────────────────────────────────────────────────────────────────

# M18-G1 — single-writer GRANT invariant on audit.pii_access.
# Only voc_audit (the canonical writer) may hold INSERT/UPDATE/DELETE/TRUNCATE.
# Superusers (voc_ct_admin, postgres) are allowed implicitly via ownership.
check_threshold \
    "audit.pii_access single-writer GRANT invariant" \
    "SELECT COUNT(*) FROM information_schema.table_privileges WHERE table_schema='audit' AND table_name='pii_access' AND privilege_type IN ('INSERT','UPDATE','DELETE','TRUNCATE') AND grantee NOT IN ('voc_audit','voc_ct_admin','postgres')" \
    0 le \
    "%s non-owner write-grants on audit.pii_access (must be 0)"

# M18-G2 — row count floor. Pre-existing ~800 rows must survive any mig.
check_threshold \
    "audit.pii_access row count" \
    "SELECT COUNT(*) FROM audit.pii_access" \
    800 ge \
    "%s audit.pii_access rows (floor 800; PRESERVE per canon §6)"

# M18-G3 — helper exists + SECURITY DEFINER.
# Without the helper, callers can't write at all (since direct INSERT is revoked).
check_threshold \
    "audit.log_reveal SECURITY DEFINER helper present" \
    "SELECT COUNT(*) FROM pg_proc WHERE proname='log_reveal' AND pronamespace='audit'::regnamespace AND prosecdef=true" \
    1 ge \
    "%s audit.log_reveal SECURITY DEFINER fns present (expect 1)"

# M18-G4 — no-inline-INSERT regression detector (DB side).
# The customer_360 reveal fns should call audit.log_reveal, not inline INSERT.
# This counts fns whose source body INSERTs into audit.pii_access — should
# be 0 after mig 062 (mig 057's fns are CREATE OR REPLACE'd in mig 062).
check_threshold \
    "no fn body inline-INSERTs into audit.pii_access" \
    "SELECT COUNT(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname IN ('customer_360','public','audit') AND p.proname <> 'log_reveal' AND p.prosrc ~* 'insert\\s+into\\s+audit\\.pii_access'" \
    0 le \
    "%s function bodies inline-INSERT audit.pii_access (must be 0 except helper)"

# M18-G5 — audit activity freshness.
# Audit rows should accumulate during business use. A drought of >7d means
# either (a) reveals are happening and audit-writes are silently failing, or
# (b) the workbench is unused. Either way: investigate.
# Threshold = 7d (168h). Adjust upward if VOC volume slows in production.
check_threshold \
    "audit.pii_access most-recent row age (hours)" \
    "SELECT COALESCE(EXTRACT(EPOCH FROM (NOW() - MAX(accessed_at)))::int / 3600, 9999)::int FROM audit.pii_access" \
    168 le \
    "%s hours since last audit row (cap 168h = 7d)"
```

## Why no direct modification

`ops/data-quality-check.sh` is being mutated by the main session for M11
(`TelephonyProvider` schema may add its own invariants). Two concurrent edits at the
end of the file risk merge conflicts. This patch file isolates M18's
contribution so the main session can apply it as a single block in the
correct order after M11 ships.

## Apply procedure (main session)

1. Read this file.
2. Open `ops/data-quality-check.sh`.
3. Locate the anchor (G11 customer_360 block + Summary divider).
4. Insert the block above between them.
5. Run `bash ops/data-quality-check.sh` (or `--warn-only` if pre-deploy)
   to confirm new invariants pass against the post-mig-062 DB.
6. Commit.

## Verification

After patch + mig 062 applied, expected output:
```
[PASS] audit.pii_access single-writer GRANT invariant       0 non-owner write-grants on audit.pii_access (must be 0)
[PASS] audit.pii_access row count                           N audit.pii_access rows (floor 800; PRESERVE per canon §6)
[PASS] audit.log_reveal SECURITY DEFINER helper present     1 audit.log_reveal SECURITY DEFINER fns present (expect 1)
[PASS] no fn body inline-INSERTs into audit.pii_access      0 function bodies inline-INSERT audit.pii_access (must be 0 except helper)
[PASS] audit.pii_access most-recent row age (hours)         N hours since last audit row (cap 168h = 7d)
```
