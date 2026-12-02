"""
src.workers — cron worker entry-points for voc-control-tower.

Workers (all spin-up + exit; NOT daemons):

  specialist_sync         §4  — daily specialist.master hydration (HR CSV + Snowflake)
  cdr_import          §5  — TelephonyProvider CDR CSV → nps.callback_queue + TelephonyProvider.call_recording
  stt_worker          §6  — per-call Whisper transcription (Groq → OpenAI fallback)
  llm_extract_worker  §7  — per-call LLM extraction → frozen ExtractionResult
  pattern_detect      §8  — daily cohort pattern scan → pattern.alert
  voc_sheet_sync      §9  — append/reconcile VOC Google Sheet
  social_media_sync   M14 — Konnect Insights poll + own-LLM sentiment evaluator
  training_sheet_sync M5  — 4-tab FieldSpecialist Training Tracker sheet → training.event
  vpp_mp_sync         M5  — VPP & MP tracker tab → training.vpp_mp_event (bridge)
  wow_complaints_sync M5  — WOW Complaints Tracker tab → training.complaint_link

Shared helpers (not entry-points):

  _cli                — ExitCode, emit_summary, setup_worker_logging
  _summary            — Pydantic summary models per worker
  _training_shared    — M5 helpers: date parse · active-specialist JOIN · gws env

Exit codes (LLD §Conventions):
  0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error

Last stdout line of every worker = {"summary": {...}} for orchestrator capture.
"""
