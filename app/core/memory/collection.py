"""L2 memory collection declaration (P-18) — the OriaHS/Qdrant contract.

The collection is declared in ``infra/oriahs/qdrant_collections.yaml`` so the
infrastructure is reviewable without a live backend. This module is the only
reader of that file: indexing (outbox → OriaHS ``POST /index``) and retrieval
(``memory_search`` via ``oriahs-mcp``) both resolve the same name, dimensions
and payload fields from here.

OriaHS remains the single entry point — nothing in this package talks to
Qdrant directly (ADR-002 / P-18 forbidden pattern).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

#: Repository-relative default; overridable in tests and deployments.
DEFAULT_COLLECTIONS_FILE = (
    Path(__file__).resolve().parents[3] / "infra" / "oriahs" / "qdrant_collections.yaml"
)

DEFAULT_COLLECTION_NAME = "agent_memory"
DEFAULT_GLOBAL_PROJECT = "__global__"
DEFAULT_PAYLOAD_FIELDS = (
    "memory_id",
    "type",
    "project",
    "source",
    "created_at",
    "confidence",
)


@dataclass(frozen=True, slots=True)
class MemoryCollectionSpec:
    """Effective collection contract used by both L2 indexing and search."""

    name: str = DEFAULT_COLLECTION_NAME
    vector_size: int = 1024
    distance: str = "Cosine"
    on_disk_payload: bool = True
    embedding_model: str = "bge-m3"
    global_project: str = DEFAULT_GLOBAL_PROJECT
    payload_fields: tuple[str, ...] = DEFAULT_PAYLOAD_FIELDS


def load_collection_spec(
    name: str = DEFAULT_COLLECTION_NAME,
    path: Path | None = None,
) -> MemoryCollectionSpec:
    """Load a collection declaration, falling back to the built-in defaults.

    Missing/unreadable files, malformed YAML and unknown collection names are
    all non-fatal: the P-18 contract has a single well-known default, so an
    absent declaration must never break a memory operation.
    """
    target = path or DEFAULT_COLLECTIONS_FILE
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return MemoryCollectionSpec()
    if not isinstance(raw, dict):
        return MemoryCollectionSpec()
    collections = raw.get("collections")
    if not isinstance(collections, list):
        return MemoryCollectionSpec()
    entry: dict[str, Any] | None = next(
        (
            item
            for item in collections
            if isinstance(item, dict) and item.get("name") == name
        ),
        None,
    )
    if entry is None:
        return MemoryCollectionSpec(name=name)
    fields = entry.get("payload_fields")
    return MemoryCollectionSpec(
        name=str(entry.get("name") or name),
        vector_size=int(entry.get("vector_size") or 1024),
        distance=str(entry.get("distance") or "Cosine"),
        on_disk_payload=bool(entry.get("on_disk_payload", True)),
        embedding_model=str(entry.get("embedding_model") or "bge-m3"),
        global_project=str(entry.get("global_project") or DEFAULT_GLOBAL_PROJECT),
        payload_fields=tuple(str(item) for item in fields)
        if isinstance(fields, list)
        else DEFAULT_PAYLOAD_FIELDS,
    )


def get_collection_spec() -> MemoryCollectionSpec:
    """Resolve the collection from settings, with the YAML as the declaration."""
    from app.core.config import get_settings

    name = get_settings().memory_search_collection or DEFAULT_COLLECTION_NAME
    return load_collection_spec(name)
