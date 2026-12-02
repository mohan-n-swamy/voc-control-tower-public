"""
src/lib/extractors/__init__.py

Re-export the extractor framework ABI.

Import from here in orchestrators and module implementations:

    from src.lib.extractors import ExtractorModule, ExtractorResult, ExtractorContext
"""

from src.lib.extractors.base import ExtractorContext, ExtractorModule, ExtractorResult

__all__ = ["ExtractorContext", "ExtractorModule", "ExtractorResult"]
