"""Data models for RetrievalOrchestrator."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)


class RetrievalStrategy(Enum):
    """Enumeration of retrieval strategies."""

    NONE = "none"
    STANDARD = "standard"
    TOPIC_CONTINUATION = "topic_continuation"
    SPECULATIVE_PREFETCH = "speculative_prefetch"
    EXPLICIT_RECALL = "explicit_recall"
    CODE_LOOKUP = "code_lookup"
    DEGRADED = "degraded"


@dataclass
class StrategyDecision:
    """Represents a strategy decision with reasoning."""

    strategy: RetrievalStrategy
    confidence: float
    reasoning: str
    heuristics_matched: list[str] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "strategy": self.strategy.value,
            "confidence": self.confidence,
            "reasoning": self.reasoning,
            "heuristics_matched": self.heuristics_matched,
            "context": self.context,
        }


@dataclass
class RerankDecision:
    """Rerank policy outcome for one query (P-25)."""

    apply_rerank: bool
    from_cache: bool = False
    top_k_pre: int = 20
    top_k_post: int = 8
    reason: str = "default"

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "apply_rerank": self.apply_rerank,
            "from_cache": self.from_cache,
            "top_k_pre": self.top_k_pre,
            "top_k_post": self.top_k_post,
            "reason": self.reason,
        }


class RerankUnavailableError(Exception):
    """Cross-encoder rerank failed; fall back to plain hybrid search (P-25)."""


class VectorStoreUnavailableError(Exception):
    """Vector layer failed; fall back to lexical search (P-25)."""


class LexicalSearchUnavailableError(Exception):
    """Lexical layer failed; degrade to an empty result (P-25)."""


@dataclass
class RetrievedChunk:
    """Enhanced retrieved chunk with DFC integration."""

    content: str
    source: str
    score: float = 1.0
    metadata: dict[str, Any] = field(default_factory=dict)
    chunk_id: str = None
    strategy_used: RetrievalStrategy = None
    promoted_to_dfc: bool = False

    def __post_init__(self):
        """Generate chunk ID if not provided."""
        if self.chunk_id is None:
            self.chunk_id = self._generate_chunk_id()

    def _generate_chunk_id(self) -> str:
        """Generate unique chunk ID."""
        content_hash = hashlib.sha256(self.content.encode()).hexdigest()
        return f"{self.source}_{content_hash[:8]}"

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "content": self.content,
            "source": self.source,
            "score": self.score,
            "metadata": self.metadata,
            "chunk_id": self.chunk_id,
            "strategy_used": self.strategy_used.value if self.strategy_used else None,
            "promoted_to_dfc": self.promoted_to_dfc,
        }

    def promote_to_dfc(self, key: str) -> None:
        """Mark this chunk as promoted to DFC."""
        self.promoted_to_dfc = True
        self.metadata["promoted_key"] = key
