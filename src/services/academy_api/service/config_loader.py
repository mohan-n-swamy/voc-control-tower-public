"""Compatibility import for service-layer consumers.

Canonical implementation lives at `src.services.academy_api.config_loader`
(LLD §11). C6 and C9 import from this service package path, so this module
re-exports the same class object instead of duplicating constants.
"""

from __future__ import annotations

from src.services.academy_api.config_loader import CourseConfig

__all__ = ["CourseConfig"]
