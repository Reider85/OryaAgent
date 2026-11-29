"""Hooks framework (B-04, B-05; P-02 post-write reindex).

This package contains various hooks for the OryaAgent hooks framework.
"""

# Import to ensure hooks are registered when the module is loaded
from . import (
    auto_format,
    auto_lint,
    cache_invalidation,
    delete_after_rm,
    examples,
    reindex_on_write,
)

__all__ = [
    "auto_format",
    "auto_lint",
    "cache_invalidation",
    "delete_after_rm",
    "examples",
    "reindex_on_write",
]
