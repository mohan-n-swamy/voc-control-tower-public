/**
 * vocData.ts — UI metadata + types.
 *
 * 2026-05-16 Phase-2 fixture-rip: removed every constant that was shaped like
 * live data (CASES, fixture cases). Kept only:
 *   - UI metadata (LANES, AGENTS, CATEGORIES) — drives the kanban column layout,
 *     agent-avatar colours, and category-id → human-label lookup. Not "data";
 *     it is enum-style configuration.
 *   - Type definitions (Case) — preserved so screens can keep their props.
 *   - Demo-only constants used by walkthrough screens S3/S4/S5/S6/S7/S8/S10/S11
 *     which are NOT in the pilot. They will be ripped as each flow goes live.
 *
 * Audit: docs/audits/2026-05-16-phase2-fixture-rip-audit.md.
 */

/* ── UI metadata: avatar colour table (5-person pilot team) ── */
export const AGENTS = [
  { id: 'RK', name: 'Ravi K.',   color: 'var(--brand-orange)' },
  { id: 'SK', name: 'Shruti K.', color: 'var(--brand-green)' },
  { id: 'MN', name: 'Mohan N.',  color: 'var(--brand-grey)' },
  { id: 'PR', name: 'QualityLead R.', color: 'var(--ink-700)' },
  { id: 'AB', name: 'Aman B.',   color: 'var(--brand-orange-130)' },
]

/* ── UI metadata: kanban lane structure ──
 * F-012 2026-05-19: `emptyHint` explains what lands in this lane, replacing
 * the bare "Empty" placeholder. Teaches the workflow without changing the
 * 6-column grid. */
export const LANES = [
  { id: 'new',           title: 'New',           count: 0, tone: 'orange',  emptyHint: 'New NPS-flagged complaints land here for triage.' },
  { id: 'triaged',       title: 'Triaged',        count: 0, tone: 'neutral', emptyHint: 'Cases you claim from New move here.' },
  { id: 'investigating', title: 'Investigating',  count: 0, tone: 'neutral', emptyHint: 'Cases under active investigation appear here.' },
  { id: 'resolved',      title: 'Resolved',       count: 0, tone: 'green',   emptyHint: "Cases with a verdict land here before they're closed for the day." },
  { id: 'closed',        title: 'Closed today',   count: 0, tone: 'green',   emptyHint: 'Cases closed today appear here. Resets at midnight IST.' },
  { id: 'reopened',      title: 'Reopened',       count: 0, tone: 'red',     emptyHint: 'Cases the customer disputes after resolution land here.' },
]

/* ── UI metadata: category-id → label + visual tone ── */
export const CATEGORIES = [
  { id: 'sample_collection', label: 'Sample Collection', tone: 'red' },
  { id: 'logistics',         label: 'Logistics',         tone: 'amber' },
  { id: 'lab_excellence',    label: 'Lab Excellence',    tone: 'green' },
  { id: 'customer_support',  label: 'Customer Support',  tone: 'amber' },
  { id: 'behavioural',       label: 'Behavioural',       tone: 'orange' },
]

/* ── Type definition: the kanban-card shape consumed by S1, S2, etc. ── */
export interface Case {
  id: string; source: string; category: string | null; hub: string; city: string
  nps: number; age: string; sla: 'red' | 'amber' | 'green'
  assignee: string | null; lane: string
  customer: string; mobile_last4: string; request_id: string
  summary: string; quote: string | null
  verdict?: string; capa_severity?: number
  voc_case_id?: number  // numeric PK from API — used to fetch /case/{id}/full
}

/* ─────────────────────────────────────────────────────────────────────
 * DEMO-ONLY constants below
 *
 * Used by S3Paste / S4Investigation / S5Resolve / S6Promise / S7CapaModal —
 * walkthrough screens NOT in pilot scope. They will be ripped as each demo
 * flow goes live with real data.
 * ───────────────────────────────────────────────────────────────────── */

// demo-only: used by S5 (post-call pipeline timeline) walkthrough
export const JOURNEY = [
  { id: 'new',         label: 'Triage',       sub: 'auto-flagged' },
  { id: 'pre_call',    label: 'Pre-call',     sub: 'enrichment loaded' },
  { id: 'call',        label: 'Call',         sub: 'TelephonyProvider paste' },
  { id: 'investigate', label: 'Investigate',  sub: 'LLM + notes' },
  { id: 'resolve',     label: 'Resolve',      sub: 'verdict + close' },
  { id: 'capa',        label: 'CAPA',         sub: 'stakeholder handoff' },
]

// demo-only: used by S4 walkthrough order-timeline panel as a baseline
export const ORDER_TIMELINE = [
  { id: 'booked',       label: 'Booked',       d: 'May 12', t: '20:34', note: undefined, sla_min: undefined,  actual_min: undefined },
  { id: 'assigned',     label: 'PB assigned',  d: 'May 13', t: '07:34', note: 'slotted overnight', sla_min: 720, actual_min: 660 },
  { id: 'enroute',      label: 'PB en-route',  d: 'May 13', t: '07:51', note: undefined, sla_min: 30,  actual_min: 17 },
  { id: 'arrived',      label: 'Arrived',      d: 'May 13', t: '08:08', note: undefined, sla_min: 20,  actual_min: 17 },
  { id: 'collected',    label: 'Sample taken', d: 'May 13', t: '08:21', note: '3 prick attempts', sla_min: 5, actual_min: 13 },
  { id: 'in_transit',   label: 'In transit',   d: 'May 13', t: '08:40', note: undefined, sla_min: 15,  actual_min: 19 },
  { id: 'received',     label: 'Lab received', d: 'May 13', t: '11:55', note: undefined, sla_min: 90,  actual_min: 195 },
  { id: 'processing',   label: 'Processing',   d: 'May 13', t: '12:32', note: undefined, sla_min: 30,  actual_min: 37 },
  { id: 'qc',           label: 'QC',           d: 'May 13', t: '13:14', note: undefined, sla_min: 60,  actual_min: 42 },
  { id: 'report_ready', label: 'Report ready', d: 'May 13', t: '14:45', note: undefined, sla_min: 60,  actual_min: 91 },
  { id: 'report_sent',  label: 'Report sent',  d: 'May 13', t: '14:47', note: undefined, sla_min: 5,   actual_min: 2 },
  { id: 'feedback',     label: 'NPS captured', d: 'May 14', t: '08:09', note: 'NPS 2 — flagged', sla_min: undefined, actual_min: undefined },
]

// demo-only: used by S4 walkthrough LLM-cards panel
export const LLM_CARDS: Record<string, { key: string; label: string; value: string; conf: number }[]> = {
  high: [
    { key: 'violation', label: 'Violation domain',    value: 'Behavioural',  conf: 0.84 },
    { key: 'specific',  label: 'Specific',            value: 'Multi-prick',  conf: 0.78 },
    { key: 'type',      label: 'Type',                value: 'SOP breach',   conf: 0.81 },
    { key: 'iap',       label: 'IAP action',          value: 'BIP · 7d',     conf: 0.72 },
    { key: 'penalty',   label: 'Penalty (₹)',         value: '₹500',         conf: 0.69 },
    { key: 'overall',   label: 'Overall confidence',  value: 'High',         conf: 0.77 },
  ],
  medium: [
    { key: 'violation', label: 'Violation domain',    value: 'Behavioural',  conf: 0.62 },
    { key: 'specific',  label: 'Specific',            value: 'Misbehaviour', conf: 0.58 },
    { key: 'type',      label: 'Type',                value: 'Attitude',     conf: 0.65 },
    { key: 'iap',       label: 'IAP action',          value: 'BIP · 7d',     conf: 0.42 },
    { key: 'penalty',   label: 'Penalty (₹)',         value: '₹500',         conf: 0.51 },
    { key: 'overall',   label: 'Overall confidence',  value: 'Medium',       conf: 0.55 },
  ],
  low: [
    { key: 'violation', label: 'Violation domain',    value: 'Behavioural?', conf: 0.41 },
    { key: 'specific',  label: 'Specific',            value: 'Unclear',      conf: 0.32 },
    { key: 'type',      label: 'Type',                value: 'Mixed signal', conf: 0.38 },
    { key: 'iap',       label: 'IAP action',          value: 'Review',       conf: 0.27 },
    { key: 'penalty',   label: 'Penalty (₹)',         value: 'TBD',          conf: 0.21 },
    { key: 'overall',   label: 'Overall confidence',  value: 'Low — review', conf: 0.32 },
  ],
}

// demo-only: used by S4 walkthrough transcript panel
export const TRANSCRIPT = [
  { t: '00:02', who: 'agent',    text: 'Namaste, calling from NorthstarOps regarding your recent test.',               edited: false },
  { t: '00:09', who: 'customer', text: 'Haan boliye, aapka koi survey aaya tha kya?',                                   edited: false },
  { t: '00:14', who: 'agent',    text: 'Aapne kal feedback mein 2/10 diya tha — kya hua tha?',                           edited: false },
  { t: '00:21', who: 'customer', text: 'Phlebotomist behan ji ne 3 baar suiya lagayi, mere haath bhi sujh gaye.',        edited: false },
  { t: '00:34', who: 'customer', text: 'Mainne bola dusra haath karo, lekin sun nahi rahi thi.',                         edited: true  },
  { t: '00:48', who: 'agent',    text: 'Bahut sorry suni yeh. Hum is baat ki investigation karenge.',                    edited: false },
  { t: '01:02', who: 'customer', text: 'Refund chahiye aur dobara collection chahiye.',                                   edited: false },
  { t: '01:14', who: 'agent',    text: 'Refund 24 ghante mein, fresh collection 48 ghante mein arrange karenge.',        edited: false },
]

// demo-only: used by S4 walkthrough customer-record panel
export const NPS_HISTORY = [
  { d: 'Apr 02', v: 5 }, { d: 'May 11', v: 4 }, { d: 'Jun 03', v: 5 },
  { d: 'Jul 22', v: 4 }, { d: 'Aug 14', v: 4 }, { d: 'Sep 28', v: 5 },
  { d: 'Oct 30', v: 4 }, { d: 'Dec 12', v: 4 }, { d: 'Jan 22', v: 4 },
  { d: 'Mar 15', v: 5 }, { d: 'May 14', v: 2 },
]

// demo-only: used by S4 walkthrough FieldSpecialist prior-CAPAs panel
export const PRIOR_CAPAS = [
  { id: 'CAPA-26-00231', date: 'Mar 2',  severity: 3, label: 'Behavioural — verbal warning', status: 'closed' },
  { id: 'CAPA-25-04188', date: 'Dec 19', severity: 2, label: 'SOP — vial mix-up',            status: 'closed' },
  { id: 'CAPA-25-03877', date: 'Nov 04', severity: 4, label: 'Behavioural — misconduct',     status: 'BIP 7d issued' },
]

// demo-only: used by S7 walkthrough CAPA-routing modal
export const STAKEHOLDERS = [
  { id: 'specialist_1234',  level: 'FieldSpecialist',        name: 'Ravi Kumar (E-1234)',      email: 'staff10@ops.example.org' },
  { id: 'hub_blr2',     level: 'Hub Manager',   name: 'Suresh M. — BLR Hub-2',   email: 'staff11@ops.example.org' },
  { id: 'ops_blr',      level: 'City Ops',      name: 'Ananya R. — BLR Ops',     email: 'staff12@ops.example.org' },
  { id: 'cat_lead_beh', level: 'Category Lead', name: 'Vikram S. — Behavioural', email: 'staff13@ops.example.org' },
]

// demo-only: used by S8 walkthrough search-results panel
export const SEARCH_RESULTS = {
  cases: [
    { id: 'VOC-26-04532', title: 'Sample Collection · BLR', t: '12m ago', source: 'nps' },
    { id: 'VOC-26-04488', title: 'Customer Support · BLR',  t: '1h ago',  source: 'social' },
    { id: 'VOC-26-04412', title: 'Lab Excellence · MUM',    t: '4h ago',  source: 'nps' },
  ],
  specialist: [
    { id: 'E-1234', name: 'Ravi Kumar', meta: 'BLR Hub-2 · 18 visits in 90d · 3 prior CAPAs' },
  ],
  legacy: [
    { id: 'VOC-25-04412', title: 'resolved · 2024-11-22', t: '5mo ago' },
    { id: 'VOC-25-04221', title: 'closed · 2024-09-18',   t: '8mo ago' },
  ],
}

// demo-only: used by S9Metrics walkthrough (separate from S9Dashboard pilot)
export const METRICS = {
  volume: { value: 1247, delta: 12,   sparkline: [9, 14, 12, 18, 22, 19, 24, 21, 16, 22, 28, 31] },
  nps:    { value: 8.4,  delta: 0.2,  sparkline: [7.8, 8.0, 7.9, 8.1, 8.2, 8.0, 8.3, 8.4, 8.4, 8.3, 8.4, 8.4] },
  capa:   { value: 73,   delta: 3,    sparkline: [62, 64, 67, 68, 71, 69, 72, 70, 73, 72, 73, 73] },
  dpmo:   { value: 412,  delta: -18,  sparkline: [510, 488, 470, 462, 450, 444, 432, 430, 420, 418, 415, 412] },
}

// demo-only: used by S9Metrics walkthrough
export const SEGMENTS = {
  hub: [
    { label: 'BLR-Hub-2', value: 287, pct: 23 },
    { label: 'BLR-Hub-1', value: 231, pct: 19 },
    { label: 'HYD-Hub-3', value: 188, pct: 15 },
    { label: 'MUM-Hub-1', value: 164, pct: 13 },
    { label: 'BLR-Hub-4', value: 142, pct: 11 },
  ],
  category: [
    { label: 'Sample Collection', value: 514, pct: 41 },
    { label: 'Lab Excellence',    value: 226, pct: 18 },
    { label: 'Customer Support',  value: 178, pct: 14 },
    { label: 'Behavioural',       value: 165, pct: 13 },
    { label: 'Logistics',         value: 164, pct: 13 },
  ],
}

// demo-only: used by S10Admin walkthrough routing-rules table
export const ROUTING_RULES = [
  { id: 'R-019', category: 'Behavioural',       scope: 'Global',     stakeholder: 'Vikram S. — Cat. lead', priority: 1, hits: 142, active: 'Feb 12, 2026' },
  { id: 'R-020', category: 'Sample Collection', scope: 'BLR-Hub-2', stakeholder: 'Suresh M. — Hub mgr',   priority: 1, hits: 88,  active: 'Feb 14, 2026' },
  { id: 'R-021', category: 'Lab Excellence',    scope: 'Global',     stakeholder: 'Dr. P. Iyer — QC',     priority: 2, hits: 64,  active: 'Feb 14, 2026' },
  { id: 'R-022', category: 'Logistics',         scope: 'HYD-Hub-3', stakeholder: 'Anil K. — Hub mgr',     priority: 2, hits: 51,  active: 'Mar 02, 2026' },
  { id: 'R-023', category: 'Customer Support',  scope: 'Global',     stakeholder: 'QualityLead R. — CS lead',  priority: 1, hits: 49,  active: 'Mar 18, 2026' },
]

// demo-only: used by S10Admin walkthrough unmatched-events table
export const UNMATCHED = [
  { id: 'U-441', at: '12m ago', case: 'VOC-26-04532', category: 'Behavioural',       scope: 'BLR-Hub-2' },
  { id: 'U-440', at: '1h ago',  case: 'VOC-26-04518', category: 'Lab Excellence',    scope: 'BLR-Hub-2' },
  { id: 'U-439', at: '3h ago',  case: 'VOC-26-04486', category: 'Sample Collection', scope: 'BLR-Hub-1' },
]

// demo-only: used by S10Admin walkthrough notifications panel
export const NOTIFICATIONS = [
  { id: 'n1', t: '2m ago',  who: 'SK', text: 'Closed VOC-26-04412 · BIP 1d issued to E-1102',    tone: 'green' },
  { id: 'n2', t: '14m ago', who: 'MN', text: 'Routed VOC-26-04411 to BLR Hub-4 manager',         tone: 'green' },
  { id: 'n3', t: '1h ago',  who: '—',  text: 'VOC-26-04531 SLA-breach in 8m',                    tone: 'red'   },
  { id: 'n4', t: '2h ago',  who: 'RK', text: 'Closed VOC-26-04388 · BIP 7d issued to E-1102',    tone: 'green' },
  { id: 'n5', t: '3h ago',  who: 'PR', text: 'Routed VOC-26-04344 to BLR-Hub-2 (reopen)',        tone: 'amber' },
  { id: 'n6', t: '5h ago',  who: 'MN', text: 'VOC-26-04486 SLA-breached (15m over)',             tone: 'red'   },
]

// demo-only: used by S11Similar walkthrough cluster panel
export const SIMILAR_CLUSTER = {
  id: 'CL-021',
  label: 'BLR Hub-2 · multi-prick by E-1234',
  actor: { role: 'FieldSpecialist', name: 'Ravi Kumar', id: 'E-1234', hub: 'BLR-Hub-2', tenure: '2y 3mo', visits_90d: 18, avg_nps_90d: 4.2 },
  members: [
    { id: 'VOC-26-04532', date: 'May 14', nps: 2, status: 'investigating', customer: '[ANANYA K]',  customer_full: 'Ananya K.',  specialist: 'Ravi K.', specialist_id: 'E-1234', complaint: 'Multi-prick · 3 attempts',     capa: undefined },
    { id: 'VOC-26-04388', date: 'May 11', nps: 2, status: 'closed',        customer: '[DIVYA C]',   customer_full: 'Divya C.',   specialist: 'Ravi K.', specialist_id: 'E-1234', complaint: 'Misbehaviour with elderly',    capa: 4 },
    { id: 'VOC-26-04201', date: 'Apr 28', nps: 1, status: 'closed',        customer: '[FARHAN A]',  customer_full: 'Farhan A.',  specialist: 'Ravi K.', specialist_id: 'E-1234', complaint: '2 pricks · rude tone',         capa: 3 },
    { id: 'VOC-26-04098', date: 'Apr 14', nps: 2, status: 'closed',        customer: '[REKHA M]',   customer_full: 'Rekha M.',   specialist: 'Ravi K.', specialist_id: 'E-1234', complaint: 'Vein-pick refused',            capa: 3 },
    { id: 'VOC-26-03921', date: 'Mar 22', nps: 3, status: 'closed',        customer: '[SANJAY P]',  customer_full: 'Sanjay P.',  specialist: 'Ravi K.', specialist_id: 'E-1234', complaint: 'Late arrival + argument',      capa: 2 },
  ] as { id: string; date: string; nps: number; status: string; customer: string; customer_full: string; specialist: string; specialist_id: string; complaint: string; capa?: number }[],
}

// demo-only: used by S4 walkthrough peer-percentile panel
export const PEER_PERCENTILES = [
  { label: 'NPS-2 rate (90d)',       value: 0.082, peer: 0.041, worse: true  },
  { label: 'Multi-prick rate (90d)', value: 0.061, peer: 0.024, worse: true  },
  { label: 'On-time arrival',        value: 0.94,  peer: 0.91,  worse: false },
]
