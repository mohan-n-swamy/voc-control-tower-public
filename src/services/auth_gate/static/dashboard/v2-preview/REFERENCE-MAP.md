# cd V2 design packet — REFERENCE-MAP

> **Role:** canonical visual + interactive reference (L4) for VoC Control Tower V2 + FieldSpecialist 360.
> **Status:** received 2026-05-15 18:39 from cd (creative). Layered on top of existing L1/L2/L3 handover docs.
> **Do not edit the packet** — it's the source of visual truth. Production rebuilds mirror this packet visually but follow the API contract in the L2 specs.

## Provenance

- **Origin:** `~/Downloads/VOC- Control tower V2 design from cd.zip` (897 KB, 2026-05-15 18:39)
- **Inspected by Claude (session 2026-05-15 19:00 IST)** — 20 .jsx files (6,697 LOC) · 2 PNGs · 2 CSS · 1 HTML · 1 README
- **Hi-fi prototype.** NOT mockups. Runnable via `python3 -m http.server 8000` in this folder.

## Coverage

| Product | Screens | cd file |
|---|---|---|
| **VoC Workbench** | S0 login · S1 kanban · S2 case · S3 paste · S4 investigation · S5 resolve · S6 promise · S7 capa · S8 search · S9 dashboard · S10 admin · S11 cluster | `screens/s*.jsx` |
| **FieldSpecialist 360** | E1 search+leaderboard · E2 profile · E3 draw · E4 errors | `screens/e*.jsx` |
| **Shared** | AppShell · JourneyStepper · SourceChip · AgentAvatar · SlaDot · ConfidenceBar · Sparkline · KpiCard · Toast · Frame | `shared/components.jsx` |
| **Tokens** | Brand canon (Amber/Green/Grey · Montserrat · JetBrains Mono · spacing · shadows · motion · dark `--ink-*`) | `shared/tokens.css` |
| **Fixtures** | VoC cases + kanban + LLM cards · S9 dashboard data · FieldSpecialist leaderboard + profile | `shared/{data,dashboard-data,specialist-data}.jsx` |
| **Assets** | `lighthouse.png` (S0 hero — DO NOT reuse outside S0) · `emblem-brand.png` (top bar + S9 dark topbar) | `assets/` |

## How this layers on existing handover docs

| Existing doc | Role | cd packet relation |
|---|---|---|
| `docs/ui-kits/voc-frontend-functional-flow.html` (L1, 619 lines) | Functional flow + wireframes | cd packet supersedes wireframes with hi-fi React |
| `docs/ui-kits/voc-frontend-level-2-spec.html` (L2, 1390 lines) | API contract · validation · state · density | **Still authoritative** for API + validation. cd packet shows visual realization of L2 spec. |
| `docs/ui-kits/voc-frontend-design-handover.html` (L3, 2164 lines) | Design tokens · density · icons · state matrix · per-screen feeding scripts | cd packet supersedes the visual design portion. L3 remains authoritative for claude.ai/design feeding scripts + acceptance criteria. |
| `docs/ui-kits/specialist-360-design-handover/L1-functional-flow.html` (530 lines) | E1-E4 functional flow | cd packet supersedes wireframes with hi-fi React |
| `docs/ui-kits/specialist-360-design-handover/L2-spec.html` (719 lines) | E1-E4 API contract incl. `/v1/specialist/_leaderboard` | **Still authoritative** for API. cd packet shows visual realization. |
| `docs/ui-kits/specialist-360-design-handover/L3-design-handover.html` (1411 lines) | E1-E4 design tokens + state matrix + per-screen feed scripts | cd packet supersedes visual. L3 remains authoritative for feed scripts + acceptance criteria. |
| `docs/handover/S9-metrics-from-voc-ct-postgres.md` (950 lines) | S9 metric → Postgres source map (M28 rollups + Snowflake STAGING.PROD_ORDER_DB.ORDERS) | **Still authoritative** for backend. cd packet `screens/s9-dashboard.jsx` is the visual realization. |

## Net-new info from cd packet (not in prior handover docs)

1. **Production chart stack:** Chart.js 4.4.0 + `chartjs-plugin-datalabels` + `chartjs-plugin-annotation` (voc-dashboard prod stack). cd's `s9-dashboard.jsx` `BarGroup` documents the visual contract.
2. **Unified AppShell** — one top bar across both products with nav: Kanban · Intel · **FieldSpecialist 360** · Metrics · Admin.
3. **JourneyStepper 6-step:** Triage → Pre-call → Call → Investigate → Resolve → CAPA. Active dot pulses; previous dots green check; future dots grey.
4. **Order timeline delay-aware connectors:** green/amber/red per gap vs 2× SLA. Inline `+13m / +1h 45m / +2d 4h` chip ABOVE line.
5. **S4 LLM 6-card** ships at 3 confidence variants side-by-side (HIGH ≥0.70 green · MED 0.50-0.69 amber · LOW <0.50 red).
6. **S9 lazy-render** — Training / CAPA / MBR / VPP only render on first click (parity with prod voc-dashboard).
7. **Dark surfaces — 3 places only:** S0 hero · S5 verdict hero · S9 topbar. Use `--ink-*` tokens NOT generic black.
8. **Routing map:** `/login` · `/kanban` · `/case/:id` · `/search` (⌘K modal) · `/metrics` · `/admin/routing` · `/intel/cluster/:id` · `/specialist` · `/specialist/:emp_id` · `/draw/:request_id`.
9. **Tweaks panel** (`tweaks.jsx` + `tweaks-panel.jsx`) — dev tool to toggle tier (agent/viewer) + journey stage on live S1+S2. Strip before shipping OR keep behind feature flag for design iteration.

## Running the prototype

```bash
cd docs/ui-kits/v2-design-from-cd
python3 -m http.server 8000
# open http://localhost:8000/
```

Pan/zoom canvas. Tweaks button (bottom-right) toggles tier + journey state.

## Open follow-ups

| # | Status | Item |
|---|---|---|
| 1 | ✓ DONE 2026-05-15 | L3 handover docs (VoC + FieldSpecialist 360) updated with chart-stack lock + JourneyStepper component + delay-aware timeline + dark-surface 3-place rule (Task #2 + #3). |
| 2 | ✓ DONE 2026-05-15 | `docs/handover/S9-metrics-from-voc-ct-postgres.md` flags Chart.js 4.4.0 as rendering target (Task #4). |
| 3 | pending | Cross-link prod page `src/services/auth_gate/static/dashboard/specialist-360.html` to cite cd `e1-search.jsx` + `e2-profile.jsx` as visual canon. |
| 4 | ✓ DONE 2026-05-15 | Category-parity check ran (LOCKED 2026-05-15) — see `docs/handover/category-parity-check-2026-05-15.md`. 6 drift items found (2 BLOCKER, 2 MEDIUM, 2 LOW). |
| 5 | ⚠ DRIFT — production renderer MUST guard | **cd packet `shared/dashboard-data.jsx` has abbreviation drift** in `CHANNEL_DPMO_MATRIX.categories` (line 60): uses `"Sample Coll."` and `"Cust. Support"` instead of canonical names. `CATEGORY_DONUT` (line 127-136) uses canonical names correctly + lowercase `"Not a complaint"` (canonical = `"Not A Complaint"`). **DO NOT EDIT cd packet** (visual canon). Production renderer MUST: (a) consult `rules/voc_taxonomy.yaml § display_aliases` for the canonical → "Lab DPMO" / "Logistic DPMO" / "CRM DPMO" mapping, (b) NEVER pass cd's abbreviations as query payloads to the API. cd packet is fixture-only; live API filters always use canonical voc_category values. |
| 6 | pending Mohan call | DPMO eligibility question — are `Negative Rating` + `Suggestion` DPMO-eligible? voc-dashboard excludes both; voc-ct S9 SQL §B excludes inconsistently. See parity check action item #7. |

## Versioning

- **v1** 2026-05-15 — received from cd, layered on prior L1/L2/L3 packets.
