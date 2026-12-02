/* global window */
/* VOC Dashboard fixtures — 6-week + 12-month paired data for WBR cards,
   plus MBR + CAPA + VPP fixtures. Shape mirrors voc-dashboard/generate_html.py. */

const WBR_WEEKS = ["30Mar", "06Apr", "13Apr", "20Apr", "27Apr", "04May"];
const WBR_MONTHS = ["Jun'25", "Jul'25", "Aug'25", "Sep'25", "Oct'25", "Nov'25", "Dec'25", "Jan'26", "Feb'26", "Mar'26", "Apr'26", "May'26"];

const WBR_GRID = [
  // Row 1
  // NPS is on a 0-5 scale (NOT classic 0-100). Target ≥4.0, green ≥4.0, amber ≥3.5.
  // See db/migrations/055_nps_response_init.sql (CHECK nps BETWEEN 0 AND 5).
  { name: "NPS",                       owner: "Mohan N",  target: "≥4.0", rag_dir: "high", green: 4.0, amber: 3.5,
    weeks: [4.1, 4.2, 4.1, 4.3, 4.2, 4.1], months: [3.8, 3.9, 4.0, 4.0, 4.0, 4.1, 4.1, 4.2, 4.1, 4.1, 4.2, 4.1] },
  { name: "Company Overall DPMO",      owner: "Mohan N",  target: "<50",  rag_dir: "low",  green: 50, amber: 55,
    weeks: [51.2, 48.7, 46.1, 47.5, 49.3, 47.3], months: [58.2, 55.8, 53.1, 54.6, 52.3, 51.0, 49.8, 50.2, 51.4, 49.9, 47.9, 47.6] },
  // Row 2
  { name: "No. of orders",             owner: "Ops",      target: "—",   rag_dir: "high", green: 19000, amber: 17000,
    weeks: [19987, 19345, 19884, 20571, 21001, 21138], months: [16210, 16544, 17104, 17890, 18430, 18988, 19412, 19601, 19840, 20102, 20440, 20871] },
  { name: "Painful Prick Rate /1K",    owner: "S. Coll.", target: "<2",   rag_dir: "low",  green: 2, amber: 3,
    weeks: [2.6, 2.4, 2.1, 2.2, 2.5, 2.3], months: [3.6, 3.2, 3.0, 2.9, 3.1, 2.7, 2.5, 2.6, 2.4, 2.5, 2.3, 2.3] },
  // Row 3 — Google Business Review counts normalized per 1,000 completed orders.
  // NOT percentages. Sources: social.post (M14) + voc_metrics.daily_rollup(orders_count).
  { name: "Google Ratings > 3 /1K",    owner: "Mkt.",     target: "≥15",  rag_dir: "high", green: 15, amber: 10,
    weeks: [12.4, 13.1, 14.0, 14.6, 15.2, 15.8], months: [8.2, 9.0, 9.8, 10.6, 11.4, 12.2, 13.0, 13.8, 14.4, 15.0, 15.4, 15.8] },
  { name: "Negative ratings ≤ 3 /1K",  owner: "Mkt.",     target: "<0.5", rag_dir: "low",  green: 0.5, amber: 1.0,
    weeks: [0.7, 0.6, 0.6, 0.5, 0.5, 0.4], months: [1.2, 1.1, 1.0, 0.9, 0.8, 0.8, 0.7, 0.7, 0.6, 0.6, 0.5, 0.4] },
  // Row 4
  { name: "Defects (count)",           owner: "QC",       target: "—",    rag_dir: "low",  green: 200, amber: 250,
    weeks: [261, 224, 198, 215, 232, 219], months: [340, 320, 298, 282, 266, 254, 248, 240, 232, 224, 218, 212] },
  { name: "Social Media (mentions)",   owner: "Mkt.",     target: "—",    rag_dir: "low",  green: 30, amber: 50,
    weeks: [54, 48, 39, 41, 47, 38], months: [78, 71, 66, 60, 56, 52, 49, 47, 43, 41, 39, 38] },
  // Divider — "DPMO Contribution by Function & Owner"
  // Row 5
  { name: "Booking DPMO",              owner: "Booking",   target: "<8",  rag_dir: "low",  green: 8, amber: 10,
    weeks: [9.1, 8.6, 8.2, 7.9, 7.7, 7.4], months: [10.4, 9.8, 9.4, 9.0, 8.7, 8.4, 8.2, 7.9, 7.7, 7.6, 7.5, 7.4] },
  { name: "Sample Collection DPMO",    owner: "S. Coll.", target: "<28",  rag_dir: "low",  green: 28, amber: 32,
    weeks: [31.2, 29.8, 28.7, 28.1, 27.6, 27.1], months: [36.1, 34.8, 33.4, 32.5, 31.7, 30.8, 30.1, 29.4, 28.7, 28.1, 27.5, 27.1] },
  // Row 6
  { name: "Lab DPMO",                  owner: "Lab",       target: "<12", rag_dir: "low",  green: 12, amber: 16,
    weeks: [14.1, 13.5, 12.8, 12.4, 11.9, 11.7], months: [16.0, 15.4, 14.8, 14.4, 13.9, 13.5, 13.1, 12.7, 12.4, 12.0, 11.8, 11.7] },
  { name: "Logistic DPMO",             owner: "Log.",      target: "<6",  rag_dir: "low",  green: 6, amber: 9,
    weeks: [7.4, 6.9, 6.6, 6.3, 6.1, 5.9], months: [9.2, 8.8, 8.4, 8.0, 7.6, 7.3, 7.0, 6.8, 6.5, 6.3, 6.0, 5.9] },
  // Row 7
  { name: "CRM DPMO",                  owner: "CS",        target: "<9",  rag_dir: "low",  green: 9, amber: 12,
    weeks: [11.0, 10.5, 9.9, 9.4, 9.2, 9.1], months: [13.4, 12.8, 12.3, 11.7, 11.2, 10.8, 10.4, 10.0, 9.7, 9.4, 9.2, 9.1] },
  { name: "Medical DPMO",              owner: "Medical",   target: "<5",  rag_dir: "low",  green: 5, amber: 7,
    weeks: [4.8, 4.5, 4.3, 4.2, 4.0, 3.9], months: [6.6, 6.2, 5.8, 5.5, 5.3, 5.0, 4.8, 4.6, 4.4, 4.2, 4.0, 3.9] },
  // Row 8
  { name: "Technical DPMO",            owner: "Tech",      target: "<3",  rag_dir: "low",  green: 3, amber: 4.5,
    weeks: [3.1, 2.9, 2.7, 2.6, 2.5, 2.4], months: [4.4, 4.2, 4.0, 3.8, 3.6, 3.4, 3.2, 3.1, 3.0, 2.8, 2.6, 2.4] },
  { name: "TAT (avg hours)",           owner: "Ops",       target: "<6",  rag_dir: "low",  green: 6, amber: 8,
    weeks: [6.2, 6.1, 5.9, 5.7, 5.6, 5.4], months: [7.4, 7.2, 7.0, 6.8, 6.5, 6.3, 6.2, 6.1, 6.0, 5.8, 5.6, 5.4] },
];

const WBR_SUMMARY_KPIS = [
  { label: "NPS Weekly",          value: 83.2, unit: "",   delta: -1.5,  target: "≥85", tone: "amber" },
  { label: "DPMO This Week",      value: 47.3, unit: "",   delta: -2.0,  target: "<50", tone: "green" },
  { label: "Top 3 Categories",    value: null, items: ["Sample Collection · 38%", "Lab Excellence · 18%", "Customer Support · 14%"] },
  { label: "Top 3 Sub-categories",value: null, items: ["Late sample collection · 13.4%", "Wrong sample · 4.5%", "Painful prick · 3.7%"] },
];

const CHANNEL_DPMO_MATRIX = {
  categories: ["Booking", "Sample Coll.", "Lab Excellence", "Logistics", "Cust. Support", "Medical", "Technical"],
  channels: ["D2C", "B2C", "Partner", "ServiceHub", "Amazon", "Overall"],
  // dpmo per [channel][category]; "Overall" column at end
  rows: [
    { channel: "D2C",     vals: [16.6, 42.8, 18.4, 9.1, 12.2, 4.6, 2.7, 116.0] },
    { channel: "B2C",     vals: [12.9, 39.4, 14.8, 7.7, 9.8,  4.2, 2.3,  98.4] },
    { channel: "Partner", vals: [21.0, 48.6, 22.7, 11.5, 14.4, 5.9, 3.8, 161.2] },
    { channel: "ServiceHub",     vals: [22.5, 52.3, 24.1, 12.7, 16.0, 6.4, 4.0, 168.1] },
    { channel: "Amazon",  vals: [10.1, 34.2, 12.5, 6.6, 8.1, 3.7, 2.0,  87.7] },
    { channel: "Overall", vals: [16.6, 43.5, 18.5,  9.5, 12.1, 4.9, 2.8, 119.4], overall: true },
  ],
};

const SUBCAT_WEEK_HEATMAP = {
  weeks: WBR_WEEKS,
  rows: [
    { subcat: "Late sample collection",  vals: [14.2, 13.8, 12.7, 12.3, 11.9, 11.4] },
    { subcat: "Wrong sample",            vals: [ 4.1,  4.0,  3.8,  3.7,  3.5,  3.4] },
    { subcat: "Painful prick",           vals: [ 2.6,  2.4,  2.1,  2.2,  2.5,  2.3] },
    { subcat: "Multiple pricks",         vals: [ 1.7,  1.6,  1.5,  1.4,  1.4,  1.3] },
    { subcat: "Sample leakage",          vals: [ 1.2,  1.1,  1.0,  0.9,  0.9,  0.8] },
    { subcat: "Report typo",             vals: [ 0.9,  0.8,  0.8,  0.7,  0.7,  0.7] },
    { subcat: "Report delay > 24h",      vals: [ 2.4,  2.2,  2.0,  1.9,  1.7,  1.6] },
    { subcat: "Agent rude / unhelpful",  vals: [ 1.4,  1.3,  1.2,  1.2,  1.1,  1.0] },
    { subcat: "Refund delayed",          vals: [ 0.7,  0.6,  0.6,  0.6,  0.5,  0.5] },
    { subcat: "Booking glitch",          vals: [ 1.0,  0.9,  0.9,  0.8,  0.8,  0.7] },
  ],
};

const MBR_KPIS = [
  { label: "Total complaints",   value: "13,611", delta: -6.2 },
  { label: "Avg DPMO",            value: 47.6,    delta: -2.3 },
  { label: "CAPA closure",        value: "73%",   delta: +3 },
  { label: "Avg NPS",             value: 83.6,    delta: +0.4 },
  { label: "Painful prick /1K",   value: 2.3,     delta: -0.0 },
];

const MBR_CHANNEL_DPMO = [
  { ch: "D2C",     val: 38.2, color: "var(--brand-orange)" },
  { ch: "B2C",     val: 31.4, color: "var(--brand-green)" },
  { ch: "Partner", val: 52.1, color: "var(--sla-red)" },
  { ch: "ServiceHub",     val: 56.8, color: "var(--sla-red)" },
  { ch: "Amazon",  val: 28.7, color: "var(--brand-green)" },
  { ch: "Overall", val: 47.6, color: "var(--brand-text)" },
];

const TOP10_SUBCATS = [
  { name: "Late sample collection", count: 1827, mom: -8.2, share: 13.4 },
  { name: "Wrong sample",           count: 612,  mom: +4.1, share: 4.5 },
  { name: "Painful prick",          count: 511,  mom: -1.4, share: 3.7 },
  { name: "Report delay > 24h",     count: 488,  mom: -3.0, share: 3.6 },
  { name: "Multiple pricks",        count: 410,  mom: -0.5, share: 3.0 },
  { name: "Agent rude / unhelpful", count: 372,  mom: -2.1, share: 2.7 },
  { name: "Report typo",            count: 318,  mom: +0.4, share: 2.3 },
  { name: "Sample leakage",         count: 281,  mom: -4.2, share: 2.1 },
  { name: "Refund delayed",         count: 247,  mom: -1.0, share: 1.8 },
  { name: "Booking glitch",         count: 220,  mom: +1.8, share: 1.6 },
];

const TOP_BY_CITY = [
  { city: "BLR", subcat: "Late sample collection", count: 782 },
  { city: "HYD", subcat: "Wrong sample",           count: 318 },
  { city: "MUM", subcat: "Painful prick",          count: 281 },
  { city: "DEL", subcat: "Report delay > 24h",     count: 244 },
  { city: "NOA", subcat: "Agent rude",             count: 161 },
];

const CATEGORY_DONUT = [
  { name: "Sample Collection", count: 5142, color: "var(--brand-orange)" },
  { name: "Lab Excellence",    count: 2261, color: "var(--brand-orange-130)" },
  { name: "Customer Support",  count: 1788, color: "var(--brand-orange-50)" },
  { name: "Logistics",         count: 1502, color: "var(--brand-green)" },
  { name: "Booking",           count: 1320, color: "var(--brand-green-130)" },
  { name: "Medical",           count: 612,  color: "var(--brand-grey-50)" },
  { name: "Technical",         count: 397,  color: "var(--brand-grey)" },
  { name: "Not a complaint",   count: 589,  color: "var(--brand-border)" },
];

const CAPA_FLAGS = [
  { label: "Open CAPAs",                value: 47, tone: "orange" },
  { label: "Overdue (SLA breach)",      value: 8,  tone: "red" },
  { label: "Closed this week",           value: 23, tone: "green" },
  { label: "Re-opened",                  value: 3,  tone: "amber" },
];

const VPP_KPIS = [
  { label: "VPP entries · 7d",   value: 184 },
  { label: "Multi-prick rate",   value: "1.4%" },
  { label: "Top hub",            value: "BLR-Hub-2" },
  { label: "Top FieldSpecialist",         value: "Ravi K. · E-1234" },
];

const VPP_ROWS = [
  { date: "May 14", req: "BLR1007556", city: "BLR", hub: "BLR-Hub-2", specialist: "Ravi K. (E-1234)", attempts: 3, issue: "Multi-prick", customer: "[ANANYA K]" },
  { date: "May 14", req: "HYD1009812", city: "HYD", hub: "HYD-Hub-3", specialist: "Kiran S. (E-1102)", attempts: 3, issue: "Multi-prick", customer: "[RAHUL M]" },
  { date: "May 13", req: "BLR1007401", city: "BLR", hub: "BLR-Hub-1", specialist: "Asha P. (E-1340)",   attempts: 2, issue: "Painful",     customer: "[KARAN T]" },
  { date: "May 13", req: "MUM1000201", city: "MUM", hub: "MUM-Hub-1", specialist: "Yash D. (E-1521)",   attempts: 2, issue: "Painful",     customer: "[NEHA S]" },
  { date: "May 12", req: "BLR1007018", city: "BLR", hub: "BLR-Hub-2", specialist: "Ravi K. (E-1234)",   attempts: 2, issue: "Multi-prick", customer: "[VARUN M]" },
  { date: "May 12", req: "HYD1009014", city: "HYD", hub: "HYD-Hub-3", specialist: "Kiran S. (E-1102)", attempts: 2, issue: "Painful",     customer: "[DIVYA C]" },
];

const TRAINING_WBR_GRID = [
  { name: "FieldSpecialist CSAT",           target: "≥4.5", weeks: [4.31, 4.34, 4.38, 4.40, 4.42, 4.43], months: [4.18, 4.22, 4.25, 4.28, 4.30, 4.32, 4.34, 4.36, 4.38, 4.40, 4.41, 4.43] },
  { name: "E-NPS",                 target: "≥60",  weeks: [54.2, 55.8, 57.1, 58.4, 59.2, 60.1], months: [48.4, 50.1, 51.8, 52.9, 54.2, 55.4, 56.6, 57.4, 58.2, 58.9, 59.5, 60.1] },
  { name: "VPP score",             target: "≥85",  weeks: [82.4, 83.1, 83.8, 84.2, 84.9, 85.3], months: [77.8, 79.0, 80.2, 81.0, 81.8, 82.6, 83.0, 83.5, 84.1, 84.5, 85.0, 85.3] },
  { name: "NHT certification %",   target: "100%", weeks: [88.4, 90.1, 91.8, 92.6, 93.4, 94.1], months: [78.4, 81.0, 83.2, 85.0, 86.8, 88.2, 89.6, 90.6, 91.5, 92.4, 93.2, 94.1] },
  { name: "Retraining due",        target: "<5%",  weeks: [7.1, 6.4, 6.0, 5.7, 5.4, 5.2], months: [9.4, 8.8, 8.2, 7.8, 7.4, 7.0, 6.6, 6.2, 5.9, 5.6, 5.3, 5.2] },
  { name: "Recertification rate",  target: "≥95%", weeks: [91.4, 92.0, 92.5, 92.9, 93.3, 93.7], months: [86.4, 87.8, 88.6, 89.4, 90.2, 90.8, 91.4, 91.9, 92.4, 92.9, 93.4, 93.7] },
];

Object.assign(window, {
  WBR_WEEKS, WBR_MONTHS, WBR_GRID, WBR_SUMMARY_KPIS,
  CHANNEL_DPMO_MATRIX, SUBCAT_WEEK_HEATMAP,
  MBR_KPIS, MBR_CHANNEL_DPMO, TOP10_SUBCATS, TOP_BY_CITY, CATEGORY_DONUT,
  CAPA_FLAGS, VPP_KPIS, VPP_ROWS, TRAINING_WBR_GRID,
});
