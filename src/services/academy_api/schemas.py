"""Back-compat re-export of models.

Canonical home is models.py (architecture.md). This module exists so any
import of `src.services.academy_api.schemas` (C11 sketch) resolves without
a second copy of the shapes (define-import-error-out-of-existence).
"""

from __future__ import annotations

from src.services.academy_api.models import *  # noqa: F403
from src.services.academy_api.models import __all__ as __all__  # noqa: F401
