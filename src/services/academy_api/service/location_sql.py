"""Canonical city/location expression used across academy_api services.

The expression extracts location from user_registry (head_qtr fallback to zone
fallback to region), then canonicalizes common spelling variants to their
single source-of-truth label.

Variants handled:
  - 'bangalore' | 'bengaluru' | 'banglore' → 'Bengaluru'
  - 'noa' | 'noida' → 'Noida'
  - All other values pass through unchanged

This ensures the city filter dropdown and all location aggregates use exactly
one label per city, eliminating fragments like 'Bangalore' / 'Bengaluru' / 'Banglore'.

Single source of truth: this module. Used in training_service.py,
manager_service.py, and routes.py — never duplicated inline.
"""

# Canonical location expression with spelling canonicalization.
# f-string safe: no bare % characters.
LOCATION_SQL = """
CASE
    WHEN LOWER(TRIM(COALESCE(NULLIF(ur.head_qtr, ''), NULLIF(ur.zone, ''), NULLIF(ur.region, '')))) IN ('bangalore', 'bengaluru', 'banglore')
        THEN 'Bengaluru'
    WHEN LOWER(TRIM(COALESCE(NULLIF(ur.head_qtr, ''), NULLIF(ur.zone, ''), NULLIF(ur.region, '')))) IN ('noa', 'noida')
        THEN 'Noida'
    ELSE COALESCE(NULLIF(ur.head_qtr, ''), NULLIF(ur.zone, ''), NULLIF(ur.region, ''))
END
""".strip()
