"""Retrieval orchestrator with 7 strategies and heuristics-based decision making."""

from __future__ import annotations

from app.core.retrieval.heuristics import (
    HeuristicResult,
    HeuristicsEngine,
    get_heuristics_engine,
)
from app.core.retrieval.models import (
    LexicalSearchUnavailableError,
    RerankDecision,
    RerankUnavailableError,
    RetrievalStrategy,
    RetrievedChunk,
    StrategyDecision,
    VectorStoreUnavailableError,
)
from app.core.retrieval.orchestrator import (
    RetrievalOrchestrator,
    get_retrieval_orchestrator,
    initialize_retrieval_orchestrator,
)
from app.core.retrieval.rerank_policy import (
    RerankPolicy,
    get_rerank_policy,
    set_rerank_policy,
)
from app.core.retrieval.strategies import (
    BaseStrategy,
    CodeLookupStrategy,
    DegradedStrategy,
    ExplicitRecallStrategy,
    NoneStrategy,
    SpeculativePrefetchStrategy,
    StandardStrategy,
    TopicContinuationStrategy,
    get_available_strategies,
    get_strategy,
)

__all__ = [
    # Main orchestrator
    "get_retrieval_orchestrator",
    "initialize_retrieval_orchestrator",
    "RetrievalOrchestrator",
    # Models
    "RetrievalStrategy",
    "StrategyDecision",
    "RetrievedChunk",
    "RerankDecision",
    "RerankUnavailableError",
    "VectorStoreUnavailableError",
    "LexicalSearchUnavailableError",
    # RerankPolicy (P-25)
    "RerankPolicy",
    "get_rerank_policy",
    "set_rerank_policy",
    # Heuristics
    "get_heuristics_engine",
    "HeuristicsEngine",
    "HeuristicResult",
    # Strategies
    "get_strategy",
    "get_available_strategies",
    "BaseStrategy",
    "NoneStrategy",
    "StandardStrategy",
    "TopicContinuationStrategy",
    "SpeculativePrefetchStrategy",
    "ExplicitRecallStrategy",
    "CodeLookupStrategy",
    "DegradedStrategy",
]
