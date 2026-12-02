"""Fill the FieldSpecialist surveys GOLD stopped loading, for every Snowflake reader — one rewrite.

GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES stopped loading at 2026-10-13 06:40 UTC. GOLD's
SPECIALIST_SCORECARD kept loading its task rows (one per task x patient) but the 28 survey columns
it left-joins from that table went NULL. The surveys themselves kept arriving in the feedback
service: STAGING.PROD_FEEDBACK.FEEDBACKS, survey 1 = specialist_feedback.

Rule (Mohan, 2026-10-26): read staging/raw over GOLD, but every week already reported tallies
unchanged. So, for surveys created on or after STAGING_FROM only:
- SPECIALIST_FEEDBACK_RESPONSES -> GOLD before STAGING_FROM, staging from it.
- SPECIALIST_SCORECARD          -> GOLD task rows as they are; a row GOLD left without a survey
                               takes the staging survey with the same (request_id, FieldSpecialist name).
That key reproduced all 142,839 GOLD survey-to-task pairs of 7 Sep-11 Oct; task_id alone
missed 9% (requests with several tasks for one FieldSpecialist).

rewrite() runs inside SnowflakeTransport.query, so no caller changes. The GOLD names inside the
injected SQL carry RAW_MARK and are never rewritten again. Check: scripts/check_gold_feedback_patch.sh.
"""
from __future__ import annotations

import re

STAGING_FROM = "2026-10-12"  # Monday of the first week GOLD lost
RAW_MARK = "/*gold_raw*/"

_FR = "GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES"
_SC = "GOLD.LOGISTICS.SPECIALIST_SCORECARD"

# SPECIALIST_FEEDBACK_RESPONSES column order; the scorecard's first 28 columns are the same.
FR_COLS = ("ID", "SURVEY_ID", "FEEDBACK_UUID", "FEEDBACK_TOKEN", "STATUS", "HUB_NAME", "CITY_CODE",
           "SPECIALIST_ID", "REQUEST_ID", "SPECIALIST_NAME", "SPECIALIST_PHOTO", "SCHEDULED_AT", "SPECIALIST_NPS",
           "SPECIALIST_NAVIGATION", "SPECIALIST_EXPERIENCE", "SPECIALIST_PRICK", "SPECIALIST_APPEARANCE",
           "SPECIALIST_FEEDBACK_COMMENTS", "SPECIALIST_PRICK_COUNT", "SPECIALIST_SINGLE_NEEDLE_PRICK",
           "SPECIALIST_NEEDLE_PRICK_EXPERIENCE", "CREATED_BY", "CREATED_AT", "OPENED_AT",
           "LAST_AUTOSAVE_AT", "COMPLETED_AT", "DELETED_AT", "EMP_ID")
# The scorecard's task columns, after FR_COLS, in GOLD order.
SC_TASK_COLS = ("SCHEDULED_ON", "specialist", "TASK_ID", "OMS_REQUEST_ID", "CITY", "E_DATE",
                "RESCHEDULED_BY", "RESCHEDULE_REASON", "CANCELLED_BY", "CANCELLED_ON",
                "RESCHEDULED_REQUEST_ID", "RNR_RSCHEDULE_ID", "COLLECTION_TYPE", "TASK_STATUS",
                "CREATED_ON", "ARRIVED_TIME", "SLOT_TIME", "TASK_CREATED_ON", "CANCELLED_REQUEST_ID",
                "VP_REQUEST_ID", "PATIENT_NAME", "PATIENT_NUMBER", "PATIENT_AGE", "PATIENT_GENDER",
                "VALIDATION")


def _staging_fr(since: str | None) -> str:
    """Staging rebuild of SPECIALIST_FEEDBACK_RESPONSES; `since` limits it to surveys created from then."""
    where = f" AND f0.CREATED_AT >= '{since}'" if since else ""
    return f"""(SELECT f.ID, f.SURVEY_ID, f.FEEDBACK_UUID, f.FEEDBACK_TOKEN, f.STATUS,
  f.m:hub_name::string HUB_NAME, f.m:city_code::string CITY_CODE, f.m:specialist_id::number SPECIALIST_ID,
  f.m:request_id::string REQUEST_ID, f.m:specialist_name::string SPECIALIST_NAME, f.m:specialist_photo::string SPECIALIST_PHOTO,
  TRY_TO_TIMESTAMP_TZ(f.m:scheduled_at::string, 'YYYY-MM-DD"T"HH24:MI:SSTZHTZM')::TIMESTAMP_NTZ SCHEDULED_AT,
  f.r:specialist_nps::number SPECIALIST_NPS, f.r:specialist_navigation::string SPECIALIST_NAVIGATION,
  f.r:specialist_experience::string SPECIALIST_EXPERIENCE, f.r:specialist_prick::string SPECIALIST_PRICK,
  f.r:specialist_appearance::string SPECIALIST_APPEARANCE, f.r:specialist_feedback_comments::string SPECIALIST_FEEDBACK_COMMENTS,
  f.r:specialist_prick_count::string SPECIALIST_PRICK_COUNT, f.r:specialist_single_needle_prick::string SPECIALIST_SINGLE_NEEDLE_PRICK,
  f.r:specialist_needle_prick_experience::string SPECIALIST_NEEDLE_PRICK_EXPERIENCE,
  f.CREATED_BY, f.CREATED_AT, f.OPENED_AT, f.LAST_AUTOSAVE_AT, f.COMPLETED_AT, f.DELETED_AT,
  TRY_TO_NUMBER(e.EMP_ID::string) EMP_ID
FROM (SELECT f0.*, PARSE_JSON(f0.FEEDBACK_METADATA) m, PARSE_JSON(f0.RESPONSE_DATA) r
      FROM STAGING.PROD_FEEDBACK.FEEDBACKS f0 WHERE f0.SURVEY_ID = 1{where}) f
LEFT JOIN STAGING.PROD_DISPATCH_API.specialist e ON e.ID = f.m:specialist_id::number)"""


_FR_LIST = ", ".join(FR_COLS)

FR_PATCHED = (f"(SELECT {_FR_LIST} FROM {_FR} {RAW_MARK} WHERE CREATED_AT < '{STAGING_FROM}' "
              f"UNION ALL SELECT {_FR_LIST} FROM {_staging_fr(STAGING_FROM)} s_)")

SC_PATCHED = ("(SELECT "
              + ", ".join(f"IFF(g_.ID IS NULL, f_.{c}, g_.{c}) {c}" for c in FR_COLS) + ", "
              + ", ".join(f"g_.{c}" for c in SC_TASK_COLS)
              + f" FROM {_SC} {RAW_MARK} g_ LEFT JOIN {_staging_fr(STAGING_FROM)} f_"
              " ON g_.ID IS NULL AND f_.REQUEST_ID = g_.OMS_REQUEST_ID AND f_.SPECIALIST_NAME = g_.specialist)")

_REF = re.compile(r"\b(FROM|JOIN)(\s+)(" + re.escape(_SC) + "|" + re.escape(_FR) + r")\b(?!\s*/\*gold_raw\*/)",
                  re.IGNORECASE)
_NEXT_WORD = re.compile(r"(?:\s+|/\*.*?\*/)*\s*([A-Za-z_][A-Za-z0-9_]*)", re.DOTALL)
_NOT_ALIAS = {"WHERE", "GROUP", "ORDER", "LEFT", "RIGHT", "INNER", "OUTER", "FULL", "CROSS", "JOIN",
              "ON", "LIMIT", "QUALIFY", "HAVING", "UNION", "WINDOW", "NATURAL", "USING", "AS"}


def rewrite(sql: str) -> str:
    """Single pass. A reference with no alias keeps its table name as the alias, so qualified
    columns like `SPECIALIST_SCORECARD.SPECIALIST_ID` still resolve. `AS x` is kept as written."""
    def sub(m: re.Match) -> str:
        nxt = _NEXT_WORD.match(sql, m.end())
        word = nxt.group(1).upper() if nxt else ""
        has_alias = bool(nxt) and (word == "AS" or word not in _NOT_ALIAS)
        alias = "" if has_alias else " " + m.group(3).split(".")[-1]
        patched = SC_PATCHED if m.group(3).upper() == _SC else FR_PATCHED
        return m.group(1) + m.group(2) + patched + alias
    return _REF.sub(sub, sql)
