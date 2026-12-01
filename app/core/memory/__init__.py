"""L0 memory layer (M-25): MD files behind a stable seam.

``MDStore`` is the only writer/reader of the L0 files; the system-prompt
builder (``app.core.prompt``) and the ``/learn`` endpoint (M-26) both go
through it, so PROMPT_MVP §4.5's memory contract — ``append(file, content)``,
``read(file)``, ``mtime(file)`` — has exactly one implementation.
The M-27 :class:`~app.core.memory.compactor.Compactor` (strategy-based
soft compaction into ``archive/``) and its periodic worker sit on top of the
same seam.
"""

from __future__ import annotations

from app.core.memory.audit import (
    MEMORY_AUDIT_FILENAME,
    drain_memory_audits,
    record_memory_op,
)
from app.core.memory.collection import (
    DEFAULT_COLLECTION_NAME,
    MemoryCollectionSpec,
    get_collection_spec,
    load_collection_spec,
)
from app.core.memory.compactor import (
    STRATEGIES,
    CompactionResult,
    Compactor,
    compaction_worker,
    get_compactor,
    read_last_compacted,
)
from app.core.memory.embeddings import embed_text
from app.core.memory.learn_eval import (
    DATASET_FIELDS,
    LearnEvalReport,
    PatternReuse,
    compute_learn_reuse,
    get_learn_eval_report,
    load_dataset,
    load_snapshot,
    reset_learn_eval_cache,
    score_dataset,
    write_snapshot,
)
from app.core.memory.md_store import (
    DEFAULT_MAX_BYTES,
    FILES,
    MAX_BYTES,
    MDStore,
    get_md_store,
)
from app.core.memory.models import (
    ID_PREFIXES,
    KIND_BY_FILE,
    MemoryItem,
    kind_for,
    next_id,
    parse_entries,
)
from app.core.memory.project import current_project, is_visible_project

__all__ = [
    "DATASET_FIELDS",
    "DEFAULT_COLLECTION_NAME",
    "DEFAULT_MAX_BYTES",
    "FILES",
    "ID_PREFIXES",
    "LearnEvalReport",
    "MemoryCollectionSpec",
    "KIND_BY_FILE",
    "MAX_BYTES",
    "MEMORY_AUDIT_FILENAME",
    "MDStore",
    "MemoryItem",
    "PatternReuse",
    "STRATEGIES",
    "CompactionResult",
    "Compactor",
    "compaction_worker",
    "compute_learn_reuse",
    "current_project",
    "drain_memory_audits",
    "embed_text",
    "get_collection_spec",
    "get_compactor",
    "get_learn_eval_report",
    "get_md_store",
    "is_visible_project",
    "kind_for",
    "load_collection_spec",
    "load_dataset",
    "load_snapshot",
    "next_id",
    "parse_entries",
    "read_last_compacted",
    "record_memory_op",
    "reset_learn_eval_cache",
    "score_dataset",
    "write_snapshot",
]
