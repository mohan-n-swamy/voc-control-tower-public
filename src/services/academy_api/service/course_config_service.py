"""academy_api — course config write surface (C6 admin panel, v1.1).

Implements C6 course policy CRUD (Tab 1) and course blocks (Tab 2):

Tab 1: Course Policy
  - GET /v1/TrainingAcademy/course-config/ → list 16 courses with tiers, windows, mandatory settings
  - PUT /v1/TrainingAcademy/course-config/{course_name} → admin-only update

Tab 2: Course Blocks (future, stub only)
  - CRUD for course groupings (reporting dimension, never affects policy)

Auth: ADMIN_ALLOWLIST enforcement (server-side, not client-only hide).
  Allowed: staff14@ops.example.org, staff15@ops.example.org, staff16@ops.example.org

Data shape:
  - role_mandatory: text[] of named roles (specialist, RUNNER, CONNECTOR)
    NOT positional boolean array — tenet "states-as-numbers" generalized.
  - dept_mandatory: text[] of department names or empty [] (all depts)
  - tier: Mandatory | Specialised | Mastery
  - last_edited_by / last_edited_at: audit trail (required, never NULL after mig 178)

SQL: parameterized only. Zero f-string / .format SQL.
"""

from __future__ import annotations

__all__ = [
    "ADMIN_ALLOWLIST",
]

ADMIN_ALLOWLIST = {"staff14@ops.example.org", "staff15@ops.example.org", "staff16@ops.example.org"}
