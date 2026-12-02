/* global window */
/* FieldSpecialist 360 fixtures.
   PII pre-masked per spec: names [BRACKET UPPER], phones ••••••XXXX,
   specialist_ids in 10K-99K range, request_ids carry city prefix. */

const SPECIALIST_LEADERBOARD = {
  metric: "vpp_per_1000",
  window: "90d",
  best: [
    { rank: 1,  emp_id: "EH12345", specialist_id: 10234, name: "Rajesh K.",   hub: "BLR-EastHub", city: "BLR", value: 3.1,  unit: "/1000", draws: 280, tenure: "2y 4m" },
    { rank: 2,  emp_id: "EH12892", specialist_id: 10398, name: "Sunita D.",   hub: "BLR-MetroHub", city: "BLR", value: 3.6,  unit: "/1000", draws: 245, tenure: "3y 1m" },
    { rank: 3,  emp_id: "EH14021", specialist_id: 11241, name: "Vinod S.",    hub: "HYD-WestHub",    city: "HYD", value: 3.8,  unit: "/1000", draws: 312, tenure: "1y 9m" },
    { rank: 4,  emp_id: "EH13344", specialist_id: 11804, name: "Anjali P.",   hub: "MUM-NorthHub",     city: "MUM", value: 4.2,  unit: "/1000", draws: 198, tenure: "2y 11m" },
    { rank: 5,  emp_id: "EH15010", specialist_id: 12188, name: "Karthik R.",  hub: "BLR-TechHub",  city: "BLR", value: 4.4,  unit: "/1000", draws: 221, tenure: "1y 4m" },
    { rank: 6,  emp_id: "EH11772", specialist_id: 10901, name: "Pooja N.",    hub: "DEL-SouthHub",       city: "DEL", value: 4.7,  unit: "/1000", draws: 188, tenure: "4y 2m" },
    { rank: 7,  emp_id: "EH16004", specialist_id: 12922, name: "Sneha L.",    hub: "BLR-CentralHub",         city: "BLR", value: 4.9,  unit: "/1000", draws: 167, tenure: "8m" },
    { rank: 8,  emp_id: "EH12110", specialist_id: 11055, name: "Mahesh T.",   hub: "HYD-CentralHub",     city: "HYD", value: 5.1,  unit: "/1000", draws: 264, tenure: "3y 7m" },
    { rank: 9,  emp_id: "EH14887", specialist_id: 12041, name: "Divya C.",    hub: "MUM-EastHub",       city: "MUM", value: 5.4,  unit: "/1000", draws: 142, tenure: "1y 1m" },
    { rank: 10, emp_id: "EH13501", specialist_id: 11628, name: "Arjun M.",    hub: "BLR-EastHub", city: "BLR", value: 5.5,  unit: "/1000", draws: 209, tenure: "2y 6m" },
  ],
  worst: [
    { rank: 1,  emp_id: "EH18840", specialist_id: 14122, name: "Arun R.",     hub: "HYD-WestHub",    city: "HYD", value: 44.8, unit: "/1000", draws: 110, tenure: "8m" },
    { rank: 2,  emp_id: "EH17302", specialist_id: 13881, name: "Anita P.",    hub: "MUM-NorthHub",     city: "MUM", value: 38.2, unit: "/1000", draws: 132, tenure: "1y 2m" },
    { rank: 3,  emp_id: "EH19011", specialist_id: 14501, name: "Ramesh G.",   hub: "BLR-TechHub",  city: "BLR", value: 34.5, unit: "/1000", draws: 124, tenure: "1y" },
    { rank: 4,  emp_id: "EH16240", specialist_id: 13402, name: "Priya N.",    hub: "DEL-WestHub",      city: "DEL", value: 31.0, unit: "/1000", draws: 156, tenure: "1y 8m" },
    { rank: 5,  emp_id: "EH18102", specialist_id: 14021, name: "Kiran S.",    hub: "HYD-Hub-3",       city: "HYD", value: 29.7, unit: "/1000", draws: 144, tenure: "11m" },
    { rank: 6,  emp_id: "EH15998", specialist_id: 12977, name: "Asha M.",     hub: "BLR-MetroHub", city: "BLR", value: 27.3, unit: "/1000", draws: 178, tenure: "2y" },
    { rank: 7,  emp_id: "EH17440", specialist_id: 13720, name: "Manoj K.",    hub: "MUM-WestHub",      city: "MUM", value: 25.8, unit: "/1000", draws: 121, tenure: "1y 5m" },
    { rank: 8,  emp_id: "EH16622", specialist_id: 13311, name: "Reema T.",    hub: "DEL-SouthHub",       city: "DEL", value: 24.4, unit: "/1000", draws: 134, tenure: "10m" },
    { rank: 9,  emp_id: "EH18715", specialist_id: 14188, name: "Surya V.",    hub: "BLR-CentralHub",         city: "BLR", value: 22.9, unit: "/1000", draws: 109, tenure: "6m" },
    { rank: 10, emp_id: "EH17880", specialist_id: 13901, name: "Lakshmi B.",  hub: "HYD-CentralHub",     city: "HYD", value: 21.4, unit: "/1000", draws: 167, tenure: "1y 3m" },
  ],
};

const SPECIALIST_PROFILE = {
  emp_id: "EH12345",
  specialist_id: 10234,
  name: "Rajesh Kumar",
  initials: "RK",
  stripe: "L2",
  status: "active",
  hub: "BLR-EastHub",
  city: "BLR",
  shift: "8 AM - 4 PM · full-time",
  doj: "5 Feb 2024",
  tenure: "1y 3m",
  dob_year: 1991,
  phone_last4: "4488",
  hmo_name: "Dr. Priya S.",
  hmo_email: "staff9@ops.example.org",
  address_city: "Bengaluru",
  address_state: "Karnataka",

  // Chip strip — 90d / lifetime
  chips: [
    { key: "nps",      label: "Avg NPS",          k90: 4.6,   lifetime: 4.4,   unit: "/ 5"      },
    { key: "vpp",      label: "VPP painful /1k",  k90: 12.4,  lifetime: 11.0,  unit: ""         },
    { key: "ontime",   label: "On-time arrival",  k90: "92%", lifetime: "91%", unit: ""         },
    { key: "draws",    label: "Total draws",      k90: 187,   lifetime: 1243,  unit: ""         },
  ],
  sparse: false,

  violations: [
    { date: "12 May", reason: "Late arrival to slot",         category: "Grooming",    issue: "minor",  points: -3,  request_id: "BLR1007556" },
    { date: "06 Apr", reason: "Rude tone with customer",      category: "Behavioural", issue: "attitude", points: -5, request_id: "BLR1007920" },
    { date: "22 Mar", reason: "Re-used glove between draws",  category: "SOP",         issue: "fatal",  points: -10, request_id: "BLR1006401" },
    { date: "04 Mar", reason: "Missed pre-call to customer",  category: "Behavioural", issue: "minor",  points: -2,  request_id: "BLR1008812" },
    { date: "12 Feb", reason: "Wrong vial used",              category: "SOP",         issue: "major",  points: -7,  request_id: "BLR1001093" },
  ],

  training: [
    { name: "SOP Refresher · Q1",      kind: "course",  status: "completed", score: 88,  date: "10 Apr" },
    { name: "Pediatric VPP",           kind: "role",    status: "overdue",   score: null, date: "due 30 Apr" },
    { name: "Customer empathy",        kind: "course",  status: "completed", score: 76,  date: "18 Mar" },
    { name: "Vacutainer handling",     kind: "role",    status: "completed", score: 92,  date: "02 Mar" },
    { name: "First-aid recertification", kind: "comp", status: "pending",   score: null, date: "due 15 May" },
  ],

  feedback_best: [
    { quote: "Very gentle. Got my baby's sample in one prick, didn't even cry.",                                request_id: "BLR1009822", nps: 5, date: "11 May" },
    { quote: "On time, polite, and explained the test. Couldn't ask for more.",                                request_id: "BLR1002201", nps: 5, date: "09 May" },
    { quote: "Best phlebo we've had at home. My mother is terrified of needles and he made her feel at ease.", request_id: "BLR1008044", nps: 5, date: "02 May" },
  ],

  feedback_worst: [
    { quote: "Pricked me 3 times before getting blood. Very painful. He didn't even apologise.", request_id: "BLR1007556", nps: 2, date: "14 May" },
    { quote: "Was 25 minutes late and didn't call to inform.",                                   request_id: "BLR1007920", nps: 2, date: "06 Apr" },
    { quote: "Felt rough handling. Bruise lasted 4 days.",                                       request_id: "BLR1006401", nps: 1, date: "22 Mar" },
  ],
};

const DRAW_DETAIL = {
  request_id: "BLR1007556",
  scheduled_at: "12 May 2026 · 08:30",
  arrived_time: "08:48",
  minutes_late: 18,
  nps: 2,
  nps_max: 5,
  nps_comment: "Pricked me 3 times before getting blood. Very painful. He didn't even apologise.",
  vpp_painful: true,
  vpp_scale: 6,
  specialist_name: "Rajesh Kumar",
  specialist_id: 10234,
  specialist_emp: "EH12345",
  specialist_hub: "BLR-EastHub",
  patient_name: "[ANANYA K]",
  patient_full: "Ananya Krishnan",
  patient_mobile_last4: "4488",
  patient_mobile_full: "+91 98765 44488",
  attempts: 3,
  voc_complaint_count: 1,
  voc_case_id: "VOC-26-04532",
};

const SPECIALIST_SEARCH_RESULTS = [
  { emp_id: "EH12345", specialist_id: 10234, initials: "RK", name: "Rajesh K.", hub: "BLR-EastHub", city: "BLR", stripe: "L2", status: "active" },
  { emp_id: "EH22841", specialist_id: 12918, initials: "RM", name: "Rajesh M.", hub: "HYD-WestHub",    city: "HYD", stripe: "L1", status: "active" },
  { emp_id: "EH11103", specialist_id:  8827, initials: "RP", name: "Rajesh P.", hub: "BLR-TechHub",  city: "BLR", stripe: "L2", status: "exited" },
  { emp_id: "EH33920", specialist_id: 14488, initials: "RG", name: "Rajesh G.", hub: "MUM-NorthHub",     city: "MUM", stripe: "L1", status: "active" },
];

Object.assign(window, { SPECIALIST_LEADERBOARD, SPECIALIST_PROFILE, DRAW_DETAIL, SPECIALIST_SEARCH_RESULTS });
