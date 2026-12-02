# Handoff — VoC Control Tower V2 (+ FieldSpecialist 360)

A two-product front-end for Northstar Operations:

1. **VoC Control Tower** — the agent workbench for triaging, investigating, and resolving voice-of-customer cases (NPS, FreshDesk, social, webhooks).
2. **FieldSpecialist 360** — a read-only 360° view of every phlebotomist, with Best/Worst leaderboard, draw drill-down, and deep-link from VoC case pages.

Both share one app shell, one brand canon (NorthstarOps), one nav, and one set of primitives. They live in the same React tree on the design canvas.

---

## About the design files

The files in this bundle are **design references built in React + inline JSX inside HTML**. They are prototypes — runnable in a browser via Babel's in-browser transformer — that show intended layout, interactions, and content.

**They are not production code to copy directly.** The task is to **recreate these designs in the target codebase's existing environment** (whatever framework / styling system / routing / state library the production codebase uses), following its established patterns.

If the target codebase has no front-end yet, React + TypeScript + a flat CSS file (or CSS Modules / vanilla-extract) using the same token names defined here would be a clean starting point.

---

## Fidelity

**High-fidelity (hifi)** throughout. Final colours, typography, spacing, iconography, and interaction behaviour are all locked. Recreate pixel-perfect using the codebase's existing libraries where possible:

- Use the existing component library (buttons, cards, chips, inputs) — match their visual language to the tokens listed below.
- Where the codebase has no equivalent, build from scratch following the spec in `screens/*.jsx`.

---

## What ships

Twenty artboards on one design canvas (`index.html`), organised by user journey:

### VoC Control Tower (`screens/s*.jsx`)

| # | Screen | File | Purpose |
|---|---|---|---|
| S0 | Login / SSO landing | `s0-login.jsx` | Cinematic dark lighthouse hero · Google SSO · one decision, no clutter |
| S1 | Kanban / Triage queue | `s1-kanban.jsx` | 6 lanes (state machine) · drag between lanes · claim · SLA dots |
| S2 | Case page (two-column workbench) | `s2-case.jsx` | The spine. Identity strip + Journey Stepper + 6 sections (BLUF, FD, timeline, tests, customer, FieldSpecialist) + Ready-to-call gate |
| S3 | TelephonyProvider paste pipeline | `s3-paste.jsx` | Animated 3-stage pipeline (fetch → STT → paraphrase) |
| S4 | Investigation + LLM 6-card | `s4-investigation.jsx` | 6-card LLM understanding grid with confidence bars · editable cards · transcript player · auto-save notes · promise items |
| S5 | Verdict & Close | `s5-resolve.jsx` | Dark hero recommended-action card · clarity radio · pilot-mode routing preview |
| S6 | Customer promise list | `s6-s7-promise-capa.jsx` | Standalone promise tracking surface |
| S7 | Launch CAPA modal | `s6-s7-promise-capa.jsx` | Stakeholder selection + email preview + pilot-mode banner |
| S8 | Global ⌘K search | `s8-s11.jsx` | Always-on header search · grouped results by entity type |
| S9 | Metrics dashboard | `s9-dashboard.jsx` | 5 tabs (VOC WBR · Training WBR · MBR · CAPA · VPP). VOC WBR is the canonical Mon-AM view: 9 paired cards (Trailing 6 weeks + Trailing 12 months line charts), Category × Channel DPMO matrix, Subcategory × Week heatmap, Appendix |
| S10 | Admin · routing rules | `s8-s11.jsx` | 3 tabs (Rules / Unmatched / Notifications) |
| S11 | Similar cases cluster | `s8-s11.jsx` | Recurrence pattern grouped by FieldSpecialist + customers affected |

### FieldSpecialist 360 (`screens/e*.jsx`)

| # | Screen | File | Purpose |
|---|---|---|---|
| E1 | Search landing + Best/Worst leaderboard | `e1-search.jsx` | Search any FieldSpecialist; toggle metric (VPP / NPS) · window (90d / lifetime) · count (10 / 5). Results replace leaderboard when searching |
| E2 | Profile detail (360° view) | `e2-profile.jsx` | 320px sticky identity sidebar + main column: 4 chip strip · violations · training · feedback picks |
| E3 | Draw drill-down | `e3-e4-draw-fallback.jsx` | Single hero card per `request_id`: NPS, VPP, FieldSpecialist, NPS quote, linked VOC case |
| E4 | Error / fallback states | `e3-e4-draw-fallback.jsx` | emp_id no-resolve · 404 · sparse-leaderboard empty |

---

## Layout overview

### Global app shell (`shared/components.jsx` → `AppShell`)
- **Top bar** 56px sticky · ORG emblem (`assets/emblem-brand.png`) + product name `VoC Control Tower v2` + breadcrumbs · nav (Kanban · Intel · **FieldSpecialist 360** · Metrics · Admin) · ⌘K search input · tier pill · bell · avatar
- The same shell wraps every screen in both products. The `active` prop highlights the current nav item with an orange pill background.

### Case page two-column (S2)
- Outer max-width 1232px
- `grid-template-columns: 1fr 400px`, gap 16px
- Left: worksheet (sections §5 BLUF, §7 timeline, §8 tests, §11 ready-to-call gate)
- Right: sticky context rail at `top: 188px` (sections §9 customer, §10 FieldSpecialist, §6 FD threads)

### FieldSpecialist 360 profile (E2)
- Outer max-width 1240px
- `grid-template-columns: 320px 1fr`, gap 24px
- Left: 320px identity sidebar, `position: sticky; top: 128px`
- Right: main column (chip strip → violations → training → feedback picks)

### Metrics dashboard (S9)
- Dark topbar `#0A0A0F` with brand wordmark and record count
- Tab nav 48px with orange underline on the active tab
- Each WBR card has a two-panel layout: `grid-template-columns: 1fr 1fr` for Trailing 6 weeks | Trailing 12 months line charts

---

## Design tokens

All tokens are defined in `shared/tokens.css` and consumed via CSS custom properties. Source of truth is the NorthstarOps brand canon.

### Colours

| Token | Hex | Use |
|---|---|---|
| `--brand-orange` | `#F7941D` | Primary CTA · active nav · highlight |
| `--brand-orange-130` | `#FF970A` | Hover state for primary |
| `--brand-orange-50` | `#FFCB84` | Subtle highlight ring |
| `--brand-orange-30` | `#FFDFB5` | Banner borders |
| `--brand-orange-15` | `#FFF4E6` | Callout background |
| `--brand-orange-deep` | `#B86A00` | Text on orange-15 (contrast 4.5:1) |
| `--brand-green` | `#17A578` | Success · SLA-green · viewer tier |
| `--brand-green-130` | `#01B37A` | Hover state for secondary |
| `--brand-green-15` | `#E5F7F1` | Info-box bg |
| `--brand-green-deep` | `#0E7A55` | Text on green-15 |
| `--brand-grey` | `#616262` | Neutral body |
| `--brand-grey-50` | `#878888` | Disabled / placeholder |
| `--brand-bg` | `#FFFFFF` | Card bg · page bg |
| `--brand-bg-soft` | `#F5F5F5` | Page section fill · skeleton base |
| `--brand-bg-softer` | `#FAFAFA` | Nested fill inside a card |
| `--brand-border` | `#E5E5E5` | Card border · table line |
| `--brand-border-soft` | `#EFEFEF` | Inner row divider |
| `--brand-text` | `#1F1F1F` | Body text |
| `--brand-text-muted` | `#484848` | Heading · secondary |
| `--brand-text-soft` | `#6E6E6E` | Small / caption |
| `--brand-text-disabled` | `#A4A4A4` | Disabled · masked |
| `--sla-red` | `#C0392B` | SLA breach · error · "worst" column |
| `--sla-amber` | `#E58C18` | Approaching SLA · medium confidence |
| `--sla-green` | `#17A578` | Healthy SLA |
| `--conf-high` / `--conf-med` / `--conf-low` | matches above | LLM confidence colour-gating |
| `--ink-900` | `#0B0D10` | S0 hero · S5 verdict dark hero · S9 topbar |
| `--ink-800` | `#14181D` | Dark surface |
| `--ink-line` | `#2F3640` | Border on dark |
| `--ink-text` | `#E8ECF1` | Body on dark |
| `--ink-text-soft` | `#9AA3AE` | Secondary on dark |

### Typography

- `--font`: `"Montserrat", system-ui, sans-serif` — body, headings, UI labels (Google Fonts import at top of `tokens.css`)
- `--font-mono`: `"JetBrains Mono", ui-monospace, monospace` — IDs, numbers, mono labels in dashboard charts
- Feature settings on body: `font-feature-settings: "tnum" 1, "ss01" 1` (tabular numbers + stylistic set 1)

Scale:

| Token | Style | Use |
|---|---|---|
| `.ty-display` | 700 · 32px / 1.10 · -0.02em | Page hero (S0, S9 H1) |
| `.ty-h1` | 600 · 24px / 1.20 · -0.01em | Page title |
| `.ty-h2` | 600 · 18px / 1.30 | Section heading |
| `.ty-h3` | 600 · 15px / 1.40 | Card title |
| `.ty-body` | 400 · 14px / 1.50 | Default body |
| `.ty-caption` | 400 · 12px / 1.40 | Metadata, "saved just now" |
| `.ty-micro` | 600 · 11px / 1.30 · uppercase · .04em | Eyebrow labels, pill text |

### Spacing (8pt grid + 4pt half-step)

`--s-1: 4px` · `--s-2: 8px` · `--s-3: 12px` · `--s-4: 16px` · `--s-5: 24px` · `--s-6: 32px` · `--s-7: 48px` · `--s-8: 64px`

### Radii / shadows

| Token | Value | Use |
|---|---|---|
| `--r-sm` | 6px | Chip · pill · small badge |
| `--r-md` | 10px | Button · input · toast |
| `--r-lg` | 14px | Card · modal |
| `--r-xl` | 18px | Hero card |
| `--r-pill` | 999px | Status pills · avatars |
| `--sh-1` | `0 1px 2px rgba(20,24,29,.06), 0 1px 1px rgba(20,24,29,.04)` | Resting card |
| `--sh-2` | `0 6px 16px rgba(20,24,29,.08), 0 2px 6px rgba(20,24,29,.04)` | Hover card |
| `--sh-3` | `0 18px 40px rgba(20,24,29,.12), 0 6px 12px rgba(20,24,29,.06)` | Modal / floating |
| `--sh-ring-orange` | `0 0 0 3px rgba(247,148,29,.22)` | Input focus ring |

### Motion

- **Micro** (hover, focus, colour tween): `150ms ease`
- **Short** (card lift, toast slide): `250ms ease-out`
- **Medium** (confidence bar morph, panel reveal): `400ms ease-out`
- **Skeleton shimmer**: `1200ms linear infinite`

---

## Component vocabulary

Shared primitives live in `shared/components.jsx`. Recreate these as base building blocks:

| Component | What it is |
|---|---|
| `AppShell` | Page chrome — top bar + content slot. Props: `active`, `tier`, `breadcrumbs`, `dense` |
| `JourneyStepper` | Horizontal 6-step progress (Triage → Pre-call → Call → Investigate → Resolve → CAPA). Active dot pulses; previous dots green check; future dots grey |
| `SourceChip` | Pill for case source — NPS / Social / FreshDesk / Sleuth / Webhook — coloured by source |
| `AgentAvatar` | Initials avatar; lookups by id from `AGENTS` data |
| `SlaDot` | 8px coloured dot (green / amber / red) with optional age caption |
| `ConfidenceBar` | Horizontal bar with track, RAG-gated fill colour, percentage label |
| `Sparkline` | Inline SVG sparkline (filled + line + final dot) |
| `KpiCard` | Label + big number + delta indicator + sparkline |
| `Toast` | Floating toast with green/amber/red left accent |
| `Frame` | Standardised artboard wrapper (mostly internal to the canvas) |

### Buttons

- `.btn` base — 36px tall, weight 600, 8px gap for icon, 0.12s transition
- `.btn--primary` — orange bg, white text (CTA, "Search", "Launch CAPA")
- `.btn--green` — green bg (secondary CTAs like "Continue", confirmation)
- `.btn--ghost` — transparent bg, border `--brand-border`
- `.btn--ink` — dark surface (used in dark hero contexts)
- `.btn--link` — green text, no chrome
- Size modifiers: `.btn--sm` (28px), `.btn--lg` (44px)

### Chips / pills

- `.chip` — 22px tall pill. Variants `--orange`, `--green`, `--red`, `--amber`, `--ink`, `--outline`. `.chip--dot::before` adds a leading dot.
- `.sla-dot` — 8px coloured dot with white halo (used inside cards beside an ID).

### Status pills

Capitalised, dot-prefixed: `ACTIVE` (green), `EXITED` (red), `IN PROGRESS` (amber), etc. See `FieldSpecialist 360 / E1 / E2`.

---

## Interactions & behaviour

### Kanban (S1)
- Cards are HTML5 `draggable`. Dragging a card sets `dragId`, hover-state lane sets `hoverLane`. On drop, the case's `lane` is updated and a toast confirms.
- Claim button on unowned cards → assigns to `MN` (current user) and moves to `triaged` lane.
- Filter chips (All / Mine / Unassigned) are client-side; SLA-red cards always sort to the top of each lane.

### S3 paste pipeline
- Pasting any URL into the input + clicking "Attach & transcribe" kicks off a 3-stage animated pipeline: `fetching` → `transcribing` → `paraphrasing` → `done`.
- Each stage's progress bar runs an indeterminate CSS keyframe animation (`@keyframes indet` defined in `index.html`).
- Active stage's icon dot has the pulse animation (`@keyframes pulse`).

### S4 LLM 6-card grid
- Each card has a pencil button. Click toggles an inline `<input>` for the value, autofocus, blur or Enter commits.
- Confidence colour-gating: ≥0.70 green, 0.50–0.69 amber, <0.50 red.
- The artboard set ships three variants (high / medium / low) side-by-side on the canvas so the trust gradient is visible without a hidden tweak.

### S5 verdict
- Clarity radio: `clear` (default if LLM `overall_confidence` ≥ 0.75) enables the CTA. `unclear` disables it and shows the v1.1 deferred state.
- Routing preview ("Will notify mohan + QualityLead") shown before commit per Principle 4 (auditable).

### Order timeline (S2 §7)
- 12-step horizontal stepper with **delay-aware connectors**:
  - Green connector when on-time; amber for ≤2× SLA; red for >2× SLA.
  - Inline `+13m` / `+1h 45m` / `+2d 4h` chip sits above the connector line (never below — avoids collision with time/label).
- Date label appears above the circle whenever the date changes from the previous step (so a single-day order shows one label; a multi-day order shows date markers at each transition).
- Annotations card below the timeline highlights the flagged step ("3 prick attempts").

### FieldSpecialist 360 leaderboard (E1)
- Metric semantics **flip** with the metric chip:
  - VPP /1000: Best = lowest values, Worst = highest values
  - Avg NPS: Best = highest values, Worst = lowest values
- Sparse-data floor `100` draws for leaderboard candidacy (vs `10` on the detail page chip strip).
- Click a card → `openDetail(emp_id)` deep-links to E2 (`?emp_id=...`).
- When the user types in the search input, the leaderboard is **replaced** by the results table (DOM-level removal, not opacity fade) — single clear focus.

### S9 dashboard
- 5 tabs with lazy render (Training / CAPA / MBR / VPP only render on first click — same as voc-dashboard production).
- Week stepper buttons (◂ / ⟲ / ▸) only on WBR + Training WBR tabs.
- WBR card line charts: hand-rolled SVG with HTML data labels (crisp at native resolution). For long series, labels thin to every 3rd point + first/last to avoid overlap. Target line shown as dashed orange annotation. RAG colouring on the latest point.

### Tweaks panel (`tweaks.jsx`)
- Toggles Viewer tier (agent / viewer — affects PII masking on S1 + S2) and active Journey stage (drives S2 stepper position).
- Wired via the host's `__edit_mode_*` postMessage protocol; persists across reload.

---

## State management

- **S1 Kanban**: local React state for `cases`, `dragId`, `hoverLane`, `filter`, `toast`. In production, replace with the real `/v1/voc/kanban` poll loop + WebSocket for state-machine transitions.
- **S2 Case page**: hydrate from `GET /v1/voc/case/{id}/full` (single 11-panel composer call). PII reveal toggles a local `piiRevealed` flag that re-renders the case header strip.
- **S3 paste**: local `phase` machine (`idle` → `fetching` → `transcribing` → `paraphrasing` → `done`) driven by setInterval in the prototype. Production: POST `/attach-TelephonyProvider`, poll `/TelephonyProvider-status` every 3s.
- **S4 investigation**: per-card `editing` state for inline-edit; `notes` and `promises` arrays. In production, debounce 800ms on textarea typing → `PATCH /case/{id}`.
- **S5 verdict**: `clarity` state. Submit fires `POST /resolve` → on 200, `POST /close` → on 200, M20 routing fires async.
- **E1 leaderboard**: `metric` / `window` / `count` chips control filter; `q` controls search-vs-leaderboard view. In production, both toggle changes refire `GET /v1/specialist/_leaderboard?kind=best` + `kind=worst` in parallel.
- **E2 profile**: in production, 5 parallel fetches on mount (profile + violations + training + feedback-best + feedback-worst). Each renders into its placeholder host as it lands; no waterfall.

---

## Data fixtures

All mock data is centralised:

- `shared/data.jsx` — VoC fixtures (cases, kanban lanes, journey stepper, order timeline with SLA gaps, LLM card sets at 3 confidence levels, NPS history, FieldSpecialist stats, FD threads)
- `shared/dashboard-data.jsx` — Metrics dashboard fixtures (WBR grid with 6w/12m paired data, MBR KPIs, Top 10 subcats, channel matrix, training metrics, CAPA flags, VPP rows)
- `shared/specialist-data.jsx` — FieldSpecialist 360 fixtures (leaderboard best/worst, profile, draw drill-down, search results)

**PII convention** (all fixtures): names rendered as `[BRACKET UPPER]` (e.g. `[ANANYA K]`), phones as `•••••• 4488`, specialist_ids in 10K–99K range, request_ids carry city prefix (`BLR1007556`, `HYD1009812`).

---

## Assets

- `assets/lighthouse.png` — S0 hero oilpainting (NorthstarOps-supplied; **do not reuse outside S0**)
- `assets/emblem-brand.png` — NorthstarOps emblem; used in app shell topbar, S0 login header, S9 dashboard dark topbar

Icons are an inline-SVG Lucide-style set in `shared/icons.jsx` (Lucide names, 1.5px stroke). Production should swap to `lucide-react` or the codebase's icon library.

---

## Tier visibility

- `voc_agent`: full access; can mutate; sees PII on reveal (audit-logged)
- `org_viewer`: read-only; PII masked end-to-end; aggregates only

Both surfaces respect the tier:
- S1 kanban: viewers see all lanes but the claim button is hidden
- S2 case page: PII (full name, full phone, tests) is masked unless `agent` taps "Reveal PII (logged)"
- E2 FieldSpecialist profile: phone last-4 only; full phone reveal is role-gated (`quality_lead` / `hr` / `training`, not `voc_agent`)

---

## File map

```
/
├── index.html                   ← entry · composes design canvas + all 8 sections
├── design-canvas.jsx            ← starter component · pan/zoom canvas
├── tweaks-panel.jsx             ← starter component · tweaks shell + host protocol
├── tweaks.jsx                   ← VoC-specific tweak controls (tier + journey)
├── shared/
│   ├── tokens.css               ← CSS custom properties (colours, type, spacing, motion)
│   ├── colors_and_type.css      ← original ORG brand canon (reference)
│   ├── icons.jsx                ← Lucide-style inline SVG icon set
│   ├── components.jsx           ← AppShell, JourneyStepper, SourceChip, ConfidenceBar, Sparkline, KpiCard, Toast
│   ├── data.jsx                 ← VoC fixtures
│   ├── dashboard-data.jsx       ← S9 metrics fixtures
│   └── specialist-data.jsx          ← FieldSpecialist 360 fixtures
├── screens/
│   ├── s0-login.jsx             ← Cinematic lighthouse hero
│   ├── s1-kanban.jsx            ← 6-lane kanban
│   ├── s2-case.jsx              ← Case page (two-column workbench)
│   ├── s3-paste.jsx             ← TelephonyProvider paste pipeline
│   ├── s4-investigation.jsx     ← LLM 6-card + transcript + notes + promises
│   ├── s5-resolve.jsx           ← Verdict + dark hero recommendation
│   ├── s6-s7-promise-capa.jsx   ← Customer promise list + CAPA launch modal
│   ├── s8-s11.jsx               ← Global search + admin + similar cluster
│   ├── s9-dashboard.jsx         ← 5-tab metrics dashboard
│   ├── e1-search.jsx            ← FieldSpecialist 360 search + Best/Worst leaderboard
│   ├── e2-profile.jsx           ← FieldSpecialist 360 profile detail
│   └── e3-e4-draw-fallback.jsx  ← Draw drill-down + error/sparse states
└── assets/
    ├── lighthouse.png
    └── ui-emblem.png
```

---

## Implementation notes

1. **Routing** — every screen is reachable by a clear URL. Suggested mapping:
   - `/login` → S0
   - `/kanban` → S1 (default landing for `voc_agent` and `org_viewer`)
   - `/case/:id` → S2 (case page; S3/S4/S5 are sections within this page, not separate routes)
   - `/search` → S8 modal overlay (any page can ⌘K to open)
   - `/metrics` → S9
   - `/admin/routing` → S10
   - `/intel/cluster/:id` → S11
   - `/specialist` → E1
   - `/specialist/:emp_id` → E2
   - `/draw/:request_id` → E3

2. **Auth gate** — both products sit behind Google SSO restricted to `@ops.example.org`. S0 is the only pre-auth surface.

3. **Density** — S9 dashboard cards target ~140-180px tall; kanban cards 100-120px; case-page sections 200-340px. Avoid going below these — the spec calls out "balanced-dense" — high information per row is intentional.

4. **Dark surfaces** — three places only:
   - S0 hero (cinematic lighthouse)
   - S5 verdict recommended-action hero card
   - S9 dashboard topbar
   - Use `--ink-*` tokens (NOT generic `#000` or `rgba(0,0,0,…)`).

5. **The `[BRACKET UPPER]` PII pattern** is load-bearing — preserve it in fixtures and rendering. It signals "this is a masked customer name" to the agent immediately.

6. **Tweaks panel is dev-only** in production — strip it before shipping, OR keep it behind a feature flag for design iteration.

7. **The dashboard charts** (S9) are hand-rolled SVG + HTML labels in the prototype to avoid a charting-library dependency. In production, use Chart.js 4.4.0 + `chartjs-plugin-datalabels` + `chartjs-plugin-annotation` (the existing voc-dashboard production stack) — the visual contract is documented in `screens/s9-dashboard.jsx` `BarGroup` component.

---

## Running this prototype locally

The bundle is self-contained HTML + React via in-browser Babel. Just serve the folder:

```bash
cd design_handoff_voc_specialist
python3 -m http.server 8000
# open http://localhost:8000/
```

The design canvas allows pan / zoom / focus on any artboard. Use the Tweaks button (bottom right) to toggle tier and journey state on the live S1 + S2 screens.
