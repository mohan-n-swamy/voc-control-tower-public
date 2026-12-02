# V2 Preview — stakeholder demo mode

> Deployed: 2026-05-15 by Mohan (Task #10 / Path C hybrid plan).
> URL: https://app.example.org/dashboard/v2-preview/
> Auth: Google SSO (ops.example.org) via nginx auth_request — same gate as `/dashboard/`.

## What this is

The cd V2 design packet (16 screens — S0-S11 VoC workbench + E1-E4 FieldSpecialist 360) served AS-IS under the existing auth_gate. **Preview-mode only** — backend endpoints are NOT yet wired; cd packet's mock-fixture fallbacks render the screens with sample data so stakeholders can visually approve the design.

## What works

- Pan/zoom design canvas (open `/dashboard/v2-preview/` to see all 16 artboards laid out)
- Tweaks button (bottom-right) — toggle tier (agent / viewer) and journey stage on live S1+S2
- All visual states (LLM 6-card at 3 confidence levels, kanban drag, S3 paste pipeline animation, etc.)
- Google SSO gating (unauthed users redirect to `/auth/login`)

## What does NOT work yet

| Surface | What's mocked | Backend blocker tracked as |
|---|---|---|
| E1 search results + Best/Worst leaderboard | Mock fixture (4 search results + 10 best + 10 worst per metric/window) | Task #11 — `/v1/specialist/_leaderboard` endpoint |
| E2 FieldSpecialist profile | Mock profile + mock segments | exists at `/specialist-360/v1/specialist/{id}` but cd packet fetches root `/v1/...` — needs URL rewrite OR endpoint mount |
| S9 metrics dashboard | Static fixtures (NPS trend, DPMO, MBR fan-out, CAPA, VPP) | Tasks #12 (orders_count_sync) + #13 (12 fresh-SQL endpoints) |
| S1 kanban cards | Local React state with mock cases | Phase 2 — wire to `/v1/voc/kanban` |
| S2 case page | Mock JSON | Phase 2 — wire to `/v1/voc/case/{id}/full` |
| S3 TelephonyProvider paste | Animated indeterminate progress bars (no real STT) | Phase 2 — POST `/attach-TelephonyProvider` |

This is intentional. Stakeholders see the design + interactions; backend integration follows in Phase 2 (Tasks #11-#15).

## Source of truth

- **Visual canon** (this dir): `docs/ui-kits/v2-design-from-cd/`
- **Layered handover docs**: `docs/ui-kits/voc-frontend-{functional-flow,level-2-spec,design-handover}.html` + `docs/ui-kits/specialist-360-design-handover/`
- **REFERENCE-MAP**: `docs/ui-kits/v2-design-from-cd/REFERENCE-MAP.md`

## Deploy mechanism

Static files baked into the auth_gate Docker image at build. Container: `voc-ct-auth-gate:8005`. Nginx location `/dashboard/` proxies to it. To update preview:

```bash
# Locally
cp -R docs/ui-kits/v2-design-from-cd/* src/services/auth_gate/static/dashboard/v2-preview/

# On VPS
ssh ops_host
cd /path/to/voc-control-tower
git pull
docker compose up -d --build voc-ct-auth-gate
```

## When to retire this preview

When Task #15 (Vite production build) lands. Atomic cutover: `/v2/preview/` → `/v2/` (real build). Both can coexist briefly during cutover for rollback.
