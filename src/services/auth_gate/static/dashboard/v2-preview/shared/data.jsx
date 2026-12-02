/* Masked fixtures for VoC Control Tower V2.
   Names follow [BRACKETED INITIALS] convention from handover. */

const HUBS = ["BLR-Hub-2", "BLR-Hub-1", "HYD-Hub-3", "MUM-Hub-1", "BLR-Hub-4"];
const CATEGORIES = [
  { id: "sample_collection", label: "Sample Collection", tone: "red" },
  { id: "logistics",         label: "Logistics",         tone: "amber" },
  { id: "lab_excellence",    label: "Lab Excellence",    tone: "green" },
  { id: "customer_support",  label: "Customer Support",  tone: "amber" },
  { id: "behavioural",       label: "Behavioural",       tone: "orange" },
];

const SOURCES = [
  { id: "nps",     label: "NPS",     tone: "orange" },
  { id: "fd",      label: "FD",      tone: "amber" },
  { id: "social",  label: "Social",  tone: "red" },
  { id: "sleuth",  label: "Sleuth",  tone: "outline" },
  { id: "webhook", label: "Webhook", tone: "outline" },
];

const AGENTS = [
  { id: "RK", name: "Ravi K.",     color: "var(--brand-orange)" },
  { id: "SK", name: "Shruti K.",   color: "var(--brand-green)" },
  { id: "MN", name: "Mohan N.",    color: "var(--brand-grey)" },
  { id: "PR", name: "QualityLead R.",   color: "var(--ink-700)" },
  { id: "AB", name: "Aman B.",     color: "var(--brand-orange-130)" },
];

const CASES = [
  // ----- NEW (just-arrived, not yet triaged) -----
  { id: "VOC-26-04532", source: "nps", category: "behavioural", hub: "BLR-Hub-2", city: "BLR",
    nps: 2, age: "12m", sla: "red", assignee: null, lane: "new",
    customer: "[ANANYA K]", mobile_last4: "4488", request_id: "BLR1007556",
    summary: "Phlebotomist was rude during collection; refused to use customer's preferred vein. Customer felt humiliated.",
    quote: "Mujhse argue kar raha tha, vein bhi galat chuni…" },

  { id: "VOC-26-04531", source: "social", category: "sample_collection", hub: "HYD-Hub-3", city: "HYD",
    nps: 1, age: "18m", sla: "red", assignee: null, lane: "new",
    customer: "[RAHUL M]", mobile_last4: "9021", request_id: "HYD1009812",
    summary: "Multi-prick: 3 attempts on same arm. Customer posted on Twitter with photo.",
    quote: "3 baar suiya lagayi, haath bhi sujh gaya…" },

  { id: "VOC-26-04530", source: "nps", category: "logistics", hub: "MUM-Hub-1", city: "MUM",
    nps: 3, age: "26m", sla: "amber", assignee: null, lane: "new",
    customer: "[PRIYA D]", mobile_last4: "6655", request_id: "MUM1000344",
    summary: "Sample picked up but report delayed by 4 hours. Customer had a clinical appointment.",
    quote: "Doctor appointment miss ho gaya, report on time chahiye thi." },

  // ----- TRIAGED -----
  { id: "VOC-26-04519", source: "fd", category: "logistics", hub: "HYD-Hub-3", city: "HYD",
    nps: 3, age: "38m", sla: "amber", assignee: "RK", lane: "triaged",
    customer: "[KARAN T]", mobile_last4: "1102", request_id: "HYD1009601",
    summary: "Delivery boy never arrived within 2-hour window; customer waited 4h before re-scheduling.",
    quote: "Mujhe call bhi nahi kiya, sirf message…" },

  { id: "VOC-26-04518", source: "nps", category: "lab_excellence", hub: "BLR-Hub-2", city: "BLR",
    nps: 4, age: "52m", sla: "amber", assignee: "SK", lane: "triaged",
    customer: "[SNEHA G]", mobile_last4: "7733", request_id: "BLR1007499",
    summary: "Vitamin D test re-do requested due to suspected sample-handling lapse.",
    quote: null },

  // ----- INVESTIGATING -----
  { id: "VOC-26-04488", source: "social", category: "behavioural", hub: "BLR-Hub-2", city: "BLR",
    nps: 2, age: "1h22m", sla: "amber", assignee: "SK", lane: "investigating",
    customer: "[ROHAN J]", mobile_last4: "3344", request_id: "BLR1006918",
    summary: "Customer support agent disconnected mid-call. Customer used profanity in tweet; under social-media watch.",
    quote: "Phone hi kaat diya beech mein…" },

  { id: "VOC-26-04487", source: "nps", category: "customer_support", hub: "MUM-Hub-1", city: "MUM",
    nps: 3, age: "2h", sla: "amber", assignee: "RK", lane: "investigating",
    customer: "[NEHA S]", mobile_last4: "8821", request_id: "MUM1000201",
    summary: "Three follow-ups needed before a callback was scheduled. Customer feels unheard.",
    quote: null },

  { id: "VOC-26-04486", source: "fd", category: "sample_collection", hub: "BLR-Hub-1", city: "BLR",
    nps: 2, age: "2h14m", sla: "red", assignee: "PR", lane: "investigating",
    customer: "[VARUN M]", mobile_last4: "4490", request_id: "BLR1006722",
    summary: "Wrong vial used; sample rejected at lab. Customer informed only after 6h delay.",
    quote: null },

  // ----- RESOLVED -----
  { id: "VOC-26-04412", source: "nps", category: "lab_excellence", hub: "MUM-Hub-1", city: "MUM",
    nps: 4, age: "4h", sla: "green", assignee: "SK", lane: "resolved",
    customer: "[POOJA N]", mobile_last4: "5511", request_id: "MUM1009978",
    summary: "Report had typo in patient name; corrected and re-issued same day. Customer accepted.",
    quote: null, verdict: "clear", capa_severity: 2 },

  { id: "VOC-26-04411", source: "fd", category: "logistics", hub: "BLR-Hub-4", city: "BLR",
    nps: 5, age: "5h", sla: "green", assignee: "MN", lane: "resolved",
    customer: "[ARJUN P]", mobile_last4: "2207", request_id: "BLR1002119",
    summary: "Pickup slot honored after re-scheduling; customer sentiment recovered.",
    quote: null, verdict: "clear", capa_severity: 1 },

  // ----- CLOSED (today) -----
  { id: "VOC-26-04388", source: "nps", category: "behavioural", hub: "HYD-Hub-3", city: "HYD",
    nps: 2, age: "8h", sla: "green", assignee: "RK", lane: "closed",
    customer: "[DIVYA C]", mobile_last4: "9981", request_id: "HYD1009014",
    summary: "Phlebotomist rude with elderly customer. BIP 7d issued; HMO follow-up complete.",
    quote: null, verdict: "clear", capa_severity: 4 },

  // ----- REOPENED -----
  { id: "VOC-26-04344", source: "social", category: "customer_support", hub: "BLR-Hub-2", city: "BLR",
    nps: 1, age: "1d", sla: "red", assignee: "PR", lane: "reopened",
    customer: "[MEERA L]", mobile_last4: "0089", request_id: "BLR1006112",
    summary: "Customer re-tweeted post-resolution; promised refund not received. Re-opened by ops.",
    quote: "Refund nahi aaya, dobara post kar rahi hoon." },
];

// Lane definitions (left → right journey)
const LANES = [
  { id: "new",           title: "New",           count: 12, tone: "orange" },
  { id: "triaged",       title: "Triaged",        count: 8,  tone: "neutral" },
  { id: "investigating", title: "Investigating", count: 15, tone: "neutral" },
  { id: "resolved",      title: "Resolved",      count: 11, tone: "green"  },
  { id: "closed",        title: "Closed today",  count: 23, tone: "green"  },
  { id: "reopened",      title: "Reopened",      count: 2,  tone: "red"    },
];

// Journey for an individual case (state machine)
const JOURNEY = [
  { id: "new",           label: "Triage",        sub: "auto-flagged" },
  { id: "pre_call",      label: "Pre-call",      sub: "enrichment loaded" },
  { id: "call",          label: "Call",          sub: "TelephonyProvider paste" },
  { id: "investigate",   label: "Investigate",   sub: "LLM + notes" },
  { id: "resolve",       label: "Resolve",       sub: "verdict + close" },
  { id: "capa",          label: "CAPA",          sub: "stakeholder handoff" },
];

// Each step optionally declares its SLA from the previous step and the actual
// gap. `actual` exceeding `sla` renders as a coloured connector + inline
// "+Xm" annotation between circles.
const ORDER_TIMELINE = [
  { id: "booked",        label: "Booked",         d: "May 12", t: "20:34", done: true },
  { id: "assigned",      label: "PB assigned",    d: "May 13", t: "07:34", done: true,
    sla_min: 720, actual_min: 660, note_gap: "slotted overnight" },
  { id: "enroute",       label: "PB en-route",    d: "May 13", t: "07:51", done: true,
    sla_min: 30,  actual_min: 17 },
  { id: "arrived",       label: "Arrived",        d: "May 13", t: "08:08", done: true,
    sla_min: 20,  actual_min: 17 },
  { id: "collected",     label: "Sample taken",   d: "May 13", t: "08:21", done: true,
    sla_min: 5,   actual_min: 13, note: "3 prick attempts" },
  { id: "in_transit",    label: "In transit",     d: "May 13", t: "08:40", done: true,
    sla_min: 15,  actual_min: 19 },
  { id: "received",      label: "Lab received",   d: "May 13", t: "11:55", done: true,
    sla_min: 90,  actual_min: 195 },
  { id: "processing",    label: "Processing",     d: "May 13", t: "12:32", done: true,
    sla_min: 30,  actual_min: 37 },
  { id: "qc",            label: "QC",             d: "May 13", t: "13:14", done: true,
    sla_min: 60,  actual_min: 42 },
  { id: "report_ready",  label: "Report ready",   d: "May 13", t: "14:45", done: true,
    sla_min: 60,  actual_min: 91 },
  { id: "report_sent",   label: "Report sent",    d: "May 13", t: "14:47", done: true,
    sla_min: 5,   actual_min: 2 },
  { id: "feedback",      label: "NPS captured",   d: "May 14", t: "08:09", done: true,
    sla_min: null, actual_min: null, note: "NPS 2 — flagged" },
];

const LLM_CARDS = {
  high: [
    { key: "violation",  label: "Violation domain", value: "Behavioural",  conf: 0.84 },
    { key: "specific",   label: "Specific",         value: "Multi-prick",  conf: 0.78 },
    { key: "type",       label: "Type",             value: "SOP breach",   conf: 0.81 },
    { key: "iap",        label: "IAP action",       value: "BIP · 7d",     conf: 0.72 },
    { key: "penalty",    label: "Penalty (₹)",      value: "₹500",         conf: 0.69 },
    { key: "overall",    label: "Overall confidence", value: "High",       conf: 0.77 },
  ],
  medium: [
    { key: "violation",  label: "Violation domain", value: "Behavioural",  conf: 0.62 },
    { key: "specific",   label: "Specific",         value: "Misbehaviour", conf: 0.58 },
    { key: "type",       label: "Type",             value: "Attitude",     conf: 0.65 },
    { key: "iap",        label: "IAP action",       value: "BIP · 7d",     conf: 0.42 },
    { key: "penalty",    label: "Penalty (₹)",      value: "₹500",         conf: 0.51 },
    { key: "overall",    label: "Overall confidence", value: "Medium",     conf: 0.55 },
  ],
  low: [
    { key: "violation",  label: "Violation domain", value: "Behavioural?", conf: 0.41 },
    { key: "specific",   label: "Specific",         value: "Unclear",      conf: 0.32 },
    { key: "type",       label: "Type",             value: "Mixed signal", conf: 0.38 },
    { key: "iap",        label: "IAP action",       value: "Review",       conf: 0.27 },
    { key: "penalty",    label: "Penalty (₹)",      value: "TBD",          conf: 0.21 },
    { key: "overall",    label: "Overall confidence", value: "Low — review", conf: 0.32 },
  ],
};

const TRANSCRIPT = [
  { t: "00:02", who: "agent", text: "Namaste, calling from NorthstarOps regarding your recent test." },
  { t: "00:09", who: "customer", text: "Haan boliye, aapka koi survey aaya tha kya?" },
  { t: "00:14", who: "agent", text: "Aapne kal feedback mein 2/10 diya tha — kya hua tha?" },
  { t: "00:21", who: "customer", text: "Phlebotomist behan ji ne 3 baar suiya lagayi, mere haath bhi sujh gaye." },
  { t: "00:34", who: "customer", text: "Mainne bola dusra haath karo, lekin sun nahi rahi thi.", edited: true },
  { t: "00:48", who: "agent", text: "Bahut sorry suni yeh. Hum is baat ki investigation karenge." },
  { t: "01:02", who: "customer", text: "Refund chahiye aur dobara collection chahiye." },
  { t: "01:14", who: "agent", text: "Refund 24 ghante mein, fresh collection 48 ghante mein arrange karenge." },
];

const NPS_HISTORY = [
  { d: "Apr 02", v: 5 }, { d: "May 11", v: 4 }, { d: "Jun 03", v: 5 },
  { d: "Jul 22", v: 4 }, { d: "Aug 14", v: 4 }, { d: "Sep 28", v: 5 },
  { d: "Oct 30", v: 4 }, { d: "Dec 12", v: 4 }, { d: "Jan 22", v: 4 },
  { d: "Mar 15", v: 5 }, { d: "May 14", v: 2 },
];

// Hub peer percentiles for FieldSpecialist Sample Aumar
const PEER_PERCENTILES = [
  { label: "NPS-2 rate (90d)",         value: 0.082, peer: 0.041, worse: true },
  { label: "Multi-prick rate (90d)",   value: 0.061, peer: 0.024, worse: true },
  { label: "On-time arrival",          value: 0.94,  peer: 0.91,  worse: false },
];

const PRIOR_CAPAS = [
  { id: "CAPA-26-00231", date: "Mar 2", severity: 3, label: "Behavioural — verbal warning", status: "closed" },
  { id: "CAPA-25-04188", date: "Dec 19", severity: 2, label: "SOP — vial mix-up", status: "closed" },
  { id: "CAPA-25-03877", date: "Nov 04", severity: 4, label: "Behavioural — misconduct", status: "BIP 7d issued" },
];

const STAKEHOLDERS = [
  { id: "specialist_1234",   level: "FieldSpecialist",        name: "Ravi Kumar (E-1234)", email: "staff10@ops.example.org" },
  { id: "hub_blr2",      level: "Hub Manager",   name: "Suresh M. — BLR Hub-2", email: "staff11@ops.example.org" },
  { id: "ops_blr",       level: "City Ops",      name: "Ananya R. — BLR Ops", email: "staff12@ops.example.org" },
  { id: "cat_lead_beh",  level: "Category Lead", name: "Vikram S. — Behavioural", email: "staff13@ops.example.org" },
];

const NOTIFICATIONS = [
  { id: "n1", t: "2m ago",  who: "SK", text: "Closed VOC-26-04412 · BIP 1d issued to E-1102", tone: "green" },
  { id: "n2", t: "14m ago", who: "MN", text: "Routed VOC-26-04411 to BLR Hub-4 manager",      tone: "green" },
  { id: "n3", t: "1h ago",  who: "—",  text: "VOC-26-04531 SLA-breach in 8m",                  tone: "red" },
];

const METRICS = {
  volume: { value: 1247, delta: +12, sparkline: [9, 14, 12, 18, 22, 19, 24, 21, 16, 22, 28, 31] },
  nps:    { value: 8.4,  delta: +0.2, sparkline: [7.8, 8.0, 7.9, 8.1, 8.2, 8.0, 8.3, 8.4, 8.4, 8.3, 8.4, 8.4] },
  capa:   { value: 73,   delta: +3,   sparkline: [62, 64, 67, 68, 71, 69, 72, 70, 73, 72, 73, 73] },
  dpmo:   { value: 412,  delta: -18,  sparkline: [510, 488, 470, 462, 450, 444, 432, 430, 420, 418, 415, 412] },
};

const SEGMENTS = {
  hub: [
    { label: "BLR-Hub-2", value: 287, pct: 23 },
    { label: "BLR-Hub-1", value: 231, pct: 19 },
    { label: "HYD-Hub-3", value: 188, pct: 15 },
    { label: "MUM-Hub-1", value: 164, pct: 13 },
    { label: "BLR-Hub-4", value: 142, pct: 11 },
  ],
  category: [
    { label: "Sample Collection", value: 514, pct: 41 },
    { label: "Lab Excellence",    value: 226, pct: 18 },
    { label: "Customer Support",  value: 178, pct: 14 },
    { label: "Behavioural",       value: 165, pct: 13 },
    { label: "Logistics",         value: 164, pct: 13 },
  ],
};

const ROUTING_RULES = [
  { id: "R-019", category: "Behavioural",      scope: "Global",       stakeholder: "Vikram S. — Cat. lead", priority: 1, hits: 142, active: "Feb 12, 2026" },
  { id: "R-020", category: "Sample Collection", scope: "BLR-Hub-2",   stakeholder: "Suresh M. — Hub mgr",    priority: 1, hits: 88,  active: "Feb 14, 2026" },
  { id: "R-021", category: "Lab Excellence",    scope: "Global",       stakeholder: "Dr. P. Iyer — QC",      priority: 2, hits: 64,  active: "Feb 14, 2026" },
  { id: "R-022", category: "Logistics",         scope: "HYD-Hub-3",   stakeholder: "Anil K. — Hub mgr",      priority: 2, hits: 51,  active: "Mar 02, 2026" },
  { id: "R-023", category: "Customer Support",  scope: "Global",       stakeholder: "QualityLead R. — CS lead",    priority: 1, hits: 49,  active: "Mar 18, 2026" },
];

const UNMATCHED = [
  { id: "U-441", at: "12m ago", case: "VOC-26-04532", category: "Behavioural", scope: "BLR-Hub-2", status: "no-rule" },
  { id: "U-440", at: "1h ago",  case: "VOC-26-04518", category: "Lab Excellence", scope: "BLR-Hub-2", status: "no-rule" },
  { id: "U-439", at: "3h ago",  case: "VOC-26-04486", category: "Sample Collection", scope: "BLR-Hub-1", status: "no-rule" },
];

const SEARCH_RESULTS = {
  cases: [
    { id: "VOC-26-04532", title: "Sample Collection · BLR", t: "12m ago", source: "nps" },
    { id: "VOC-26-04488", title: "Customer Support · BLR",  t: "1h ago",  source: "social" },
    { id: "VOC-26-04412", title: "Lab Excellence · MUM",     t: "4h ago",  source: "nps" },
  ],
  specialist: [
    { id: "E-1234", name: "Ravi Kumar", meta: "BLR Hub-2 · 18 visits in 90d · 3 prior CAPAs" },
  ],
  legacy: [
    { id: "VOC-25-04412", title: "resolved · 2024-11-22", t: "5mo ago" },
    { id: "VOC-25-04221", title: "closed · 2024-09-18",   t: "8mo ago" },
  ],
};

const SIMILAR_CLUSTER = {
  id: "CL-021",
  label: "BLR Hub-2 · multi-prick by E-1234",
  summary: "5 NPS-2 cases in 90 days, all sample-collection at BLR-Hub-2, same FieldSpecialist. Pattern: customer reports multi-prick + behavioural pushback.",
  actor: {
    role: "FieldSpecialist",
    name: "Ravi Kumar",
    id: "E-1234",
    hub: "BLR-Hub-2",
    tenure: "2y 3mo",
    visits_90d: 18,
    avg_nps_90d: 4.2,
  },
  reviewer: { name: "Mohan N.", id: "MN", role: "VoC Agent" },
  members: [
    { id: "VOC-26-04532", date: "May 14", nps: 2, status: "investigating", customer: "[ANANYA K]",  customer_full: "Ananya K.",  specialist: "Ravi K.", specialist_id: "E-1234", complaint: "Multi-prick · 3 attempts" },
    { id: "VOC-26-04388", date: "May 11", nps: 2, status: "closed",        customer: "[DIVYA C]",   customer_full: "Divya C.",   specialist: "Ravi K.", specialist_id: "E-1234", complaint: "Misbehaviour with elderly", capa: 4 },
    { id: "VOC-26-04201", date: "Apr 28", nps: 1, status: "closed",        customer: "[FARHAN A]",  customer_full: "Farhan A.",  specialist: "Ravi K.", specialist_id: "E-1234", complaint: "2 pricks · rude tone",       capa: 3 },
    { id: "VOC-26-04098", date: "Apr 14", nps: 2, status: "closed",        customer: "[REKHA M]",   customer_full: "Rekha M.",   specialist: "Ravi K.", specialist_id: "E-1234", complaint: "Vein-pick refused",          capa: 3 },
    { id: "VOC-26-03921", date: "Mar 22", nps: 3, status: "closed",        customer: "[SANJAY P]",  customer_full: "Sanjay P.",  specialist: "Ravi K.", specialist_id: "E-1234", complaint: "Late arrival + argument",    capa: 2 },
  ],
};

Object.assign(window, {
  HUBS, CATEGORIES, SOURCES, AGENTS, CASES, LANES, JOURNEY,
  ORDER_TIMELINE, LLM_CARDS, TRANSCRIPT, NPS_HISTORY,
  PEER_PERCENTILES, PRIOR_CAPAS, STAKEHOLDERS, NOTIFICATIONS,
  METRICS, SEGMENTS, ROUTING_RULES, UNMATCHED, SEARCH_RESULTS, SIMILAR_CLUSTER,
});
