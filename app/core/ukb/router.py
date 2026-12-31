from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Any

from app.core.retrieval.models import RetrievedChunk
from app.core.ukb.config import UKBConfig

"""UKB Router - Unified Knowledge Bus for LSP + Memory + Code + KB."""

logger = logging.getLogger(__name__)


class UKBRouter:
    """Unified Knowledge Bus router for LSP + Memory + Code + KB."""

    def __init__(self, config: UKBConfig | None = None):
        self.config = config or UKBConfig.get_beta_config()

        # Initialize namespaces based on configuration
        self.namespaces = {}
        if self.config.is_namespace_enabled("lsp"):
            self.namespaces["lsp"] = self._lsp_namespace
        if self.config.is_namespace_enabled("memory"):
            self.namespaces["memory"] = self._memory_namespace
        if self.config.is_namespace_enabled("code"):
            self.namespaces["code"] = self._code_namespace
        if self.config.is_namespace_enabled("kb"):
            self.namespaces["kb"] = self._kb_namespace

        # Use configured routing rules
        self.routing_rules = self.config.routing_rules.copy()

        # Cache for results
        self._cache: dict[str, list[RetrievedChunk]] = {}
        self._cache_ttl = self.config.cache_ttl_seconds

        # Metrics counters
        self._metrics = {
            "lookups_total": 0,
            "cache_hits_total": 0,
            "namespace_lookups": dict.fromkeys(self.namespaces.keys(), 0),
            "errors_total": 0,
        }

    async def lookup(
        self,
        query: str,
        capability: str | None = None,
        filters: dict[str, Any] | None = None,
        top_k: int = 5,
        use_cache: bool = True,
    ) -> list[RetrievedChunk]:
        """Unified lookup across all namespaces.

        Args:
            query: Search query
            capability: Specific capability to route to (e.g., "lsp.def", "memory.semantic")
            filters: Filter criteria for results
            top_k: Maximum number of results
            use_cache: Whether to use cached results

        Returns:
            List of retrieved chunks, merged and deduplicated
        """
        self._metrics["lookups_total"] += 1

        # emit_span disabled for now to get UKB working
        # emit_span(
        #     span_type="ukb.lookup",
        #     name="ukb.lookup",
        #     attributes={
        #         "query": query,
        #         "capability": capability,
        #         "top_k": top_k,
        #         "use_cache": use_cache,
        #         "namespace_count": len(self.namespaces),
        #     }
        # )

        """Unified lookup across all namespaces.

            Args:
                query: Search query
                capability: Specific capability to route to (e.g., "lsp.def", "memory.semantic")
                filters: Filter criteria for results
                top_k: Maximum number of results
                use_cache: Whether to use cached results

            Returns:
                List of retrieved chunks, merged and deduplicated
            """
        # emit_span disabled for now to get UKB working
        # with emit_span(
        #     "ukb.lookup",
        #     {
        #         "query": query,
        #         "capability": capability,
        #         "top_k": top_k,
        #         "use_cache": use_cache,
        #     },
        # ) as span:
        # Check cache first
        cache_key = self._generate_cache_key(query, capability, filters)
        logger.debug(f"Cache key for query '{query}': {cache_key}")
        if use_cache and cache_key in self._cache:
            cached_results = self._cache[cache_key]
            logger.debug(f"Cache hit: {len(cached_results)} results")
            if len(cached_results) > 0:
                logger.debug(f"Cache hit for query: {query}")
                # span.set_attribute("cache_hit", True)
                self._metrics["cache_hits_total"] += 1
                return self._filter_and_rank(cached_results, filters, top_k)
        else:
            logger.debug(f"Cache miss for query: {query}")

            # Determine routing
            if capability:
                # Explicit capability routing
                namespace = self._resolve_capability_to_namespace(capability)
                results = await self._lookup_single_namespace(
                    query, namespace, capability, filters
                )
            else:
                # Default: parallel lookup all namespaces
                results = await self._lookup_all_namespaces(query, filters)

            # Merge and deduplicate
            merged_results = self._merge_and_dedup(results)

            # Filter and rank
            final_results = self._filter_and_rank(merged_results, filters, top_k)

            # Cache results
            if use_cache:
                self._cache[cache_key] = final_results

            # span.set_attribute("total_results", len(final_results))
            # span.set_attribute("cache_key", cache_key)
            # span.set_attribute("merged_count", len(merged_results))

            # Record metrics
            # duration_ms = int((time.time() - start_time) * 1000)
            # span.set_attribute("duration_ms", duration_ms)

            # Record namespace lookup metrics
            if capability:
                namespace = self._resolve_capability_to_namespace(capability)
                if namespace in self._metrics["namespace_lookups"]:
                    self._metrics["namespace_lookups"][namespace] += 1

            return final_results

    async def hybrid_search(
        self,
        query: str,
        *,
        rerank: bool = True,
        top_k: int = 5,
        filters: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        """P-25: OriaHS hybrid search adapter for the rerank fallback chain."""
        from app.core.oriahs_client import get_oriahs_client
        from app.core.retrieval.models import (
            RerankUnavailableError,
            VectorStoreUnavailableError,
        )

        try:
            hits = await get_oriahs_client().search(
                query, top_k=top_k, filters=filters, rerank=rerank
            )
        except Exception as exc:  # noqa: BLE001 - mapped to a typed fallback
            if rerank:
                raise RerankUnavailableError(str(exc)) from exc
            raise VectorStoreUnavailableError(str(exc)) from exc

        return [
            RetrievedChunk(
                content=str(hit.get("content") or ""),
                source=str(hit.get("path") or "oriahs"),
                score=float(hit.get("score") or 0.0),
                metadata=hit,
            )
            for hit in hits
        ]

    async def lexical_search(
        self,
        query: str,
        *,
        top_k: int = 5,
        session_id: str | None = None,
    ) -> list[RetrievedChunk]:
        """P-25: L1 FTS5 lexical adapter for the rerank fallback chain."""
        from app.core.memory.sqlitestore import get_sqlite_store
        from app.core.retrieval.models import (
            LexicalSearchUnavailableError,
        )

        try:
            store = await get_sqlite_store()
            rows: list[dict[str, Any]] = []
            seen: set[str] = set()
            for sid in dict.fromkeys(filter(None, (session_id, "global"))):
                for row in await store.search_memories(sid, query, limit=top_k):
                    if row["id"] in seen:
                        continue
                    seen.add(row["id"])
                    rows.append(row)
        except Exception as exc:  # noqa: BLE001 - mapped to a typed fallback
            raise LexicalSearchUnavailableError(str(exc)) from exc

        chunks = []
        for row in rows[:top_k]:
            try:
                rank = max(0.0, float(row.get("relevance_score") or 0.0))
            except (TypeError, ValueError):
                rank = 0.0
            chunks.append(
                RetrievedChunk(
                    content=str(row.get("content") or ""),
                    source="memory.lexical",
                    score=1.0 / (1.0 + rank),
                    metadata={
                        "memory_id": row.get("id"),
                        "session_id": row.get("session_id"),
                    },
                )
            )
        return chunks

    async def _lookup_single_namespace(
        self,
        query: str,
        namespace: str,
        capability: str,
        filters: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        """Lookup in a single namespace."""
        if namespace not in self.namespaces:
            logger.warning(f"Unknown namespace: {namespace}")
            return []

        lookup_func = self.namespaces[namespace]
        try:
            results = await lookup_func(query, capability, filters)
            logger.debug(f"Found {len(results)} results in {namespace} namespace")
            return results
        except Exception as e:
            logger.error(f"Error in {namespace} namespace lookup: {e}")
            return []

    async def _lookup_all_namespaces(
        self,
        query: str,
        filters: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        """Lookup in all namespaces in parallel."""
        tasks = []

        for namespace in self.namespaces:
            task = self._lookup_single_namespace(query, namespace, None, filters)
            tasks.append(task)

        # Run all lookups in parallel
        all_results = await asyncio.gather(*tasks, return_exceptions=True)

        # Flatten results
        results = []
        for namespace_result in all_results:
            if isinstance(namespace_result, Exception):
                logger.error(f"Namespace lookup failed: {namespace_result}")
            elif namespace_result:
                results.extend(namespace_result)

        return results

    def _resolve_capability_to_namespace(self, capability: str) -> str:
        """Resolve capability to namespace."""
        return self.routing_rules.get(capability, "default")

    def _merge_and_dedup(self, results: list[RetrievedChunk]) -> list[RetrievedChunk]:
        """Merge results and remove duplicates."""
        seen_ids = set()
        unique_results = []

        for result in results:
            if result.chunk_id not in seen_ids:
                seen_ids.add(result.chunk_id)
                unique_results.append(result)

        return unique_results

    def _filter_and_rank(
        self,
        results: list[RetrievedChunk],
        filters: dict[str, Any] | None = None,
        top_k: int = 5,
    ) -> list[RetrievedChunk]:
        """Filter and rank results."""
        if not results:
            return []

        # Apply filters
        if filters:
            filtered_results = []
            for result in results:
                if self._matches_filters(result, filters):
                    filtered_results.append(result)
            results = filtered_results

        # Sort by score
        results.sort(key=lambda x: x.score, reverse=True)

        # Return top k
        return results[:top_k]

    def _matches_filters(self, result: RetrievedChunk, filters: dict[str, Any]) -> bool:
        """Check if result matches filters."""
        for key, value in filters.items():
            if key == "source" and result.source != value:
                return False
            elif key == "min_score" and result.score < value:
                return False
            elif key == "max_score" and result.score > value:
                return False
            elif key in result.metadata and result.metadata[key] != value:
                return False
        return True

    def _generate_cache_key(
        self,
        query: str,
        capability: str | None,
        filters: dict[str, Any] | None,
    ) -> str:
        """Generate cache key."""
        import json

        key_data = {
            "query": query,
            "capability": capability,
            "filters": filters,
        }
        return hashlib.md5(json.dumps(key_data).encode()).hexdigest()

    async def _lsp_namespace(
        self,
        query: str,
        capability: str | None,
        filters: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        """LSP namespace lookup through the LSP MCP server."""
        results: list[RetrievedChunk] = []

        try:
            from app.mcp.lsp_mcp import get_lsp_mcp_server

            lsp_mcp = get_lsp_mcp_server()
            if not getattr(lsp_mcp, "initialized", True) and hasattr(
                lsp_mcp, "initialize"
            ):
                await lsp_mcp.initialize()

            capability_map = {
                "lsp.def": "lsp.def",
                "lsp.hover": "lsp.hover",
                "lsp.refs": "lsp.refs",
                "lsp.symbol_search": "lsp.symbol_search",
                "lsp.rename": "lsp.rename",
                "lsp.diagnostics": "lsp.diagnostics",
                "lsp.codeAction": "lsp.codeAction",
                "lsp.format": "lsp.format",
                "lsp.organizeImports": "lsp.organizeImports",
                "lsp.callHierarchy": "lsp.callHierarchy",
            }
            required_args: dict[str, tuple[str, ...]] = {
                "lsp.def": ("file_path", "line", "column"),
                "lsp.hover": ("file_path", "line", "column"),
                "lsp.refs": ("file_path", "line", "column"),
                "lsp.rename": ("file_path", "line", "column", "new_name"),
                "lsp.diagnostics": ("file_path",),
                "lsp.codeAction": ("file_path", "line", "column"),
                "lsp.format": ("file_path",),
                "lsp.organizeImports": ("file_path",),
                "lsp.callHierarchy": ("file_path", "line", "column"),
            }

            # A bare query can only drive symbol search; positional LSP calls
            # need file/line/column supplied through filters.
            tool_name = (
                "lsp.symbol_search"
                if capability is None
                else capability_map.get(capability)
            )
            if tool_name is None:
                results.append(
                    RetrievedChunk(
                        content=f"LSP result for '{query}'",
                        source="lsp",
                        score=0.7,
                        metadata={"capability": capability or "general"},
                    )
                )
                return results

            args: dict[str, Any] = {"query": query}
            if isinstance(filters, dict):
                for key in (
                    "file_path",
                    "line",
                    "column",
                    "workspace",
                    "new_name",
                    "include_declaration",
                    "limit",
                    "direction",
                ):
                    if key in filters:
                        args[key] = filters[key]

            missing = [
                name
                for name in required_args.get(tool_name, ())
                if args.get(name) is None
            ]
            if missing:
                logger.debug(
                    "LSP namespace lookup %s skipped: missing %s",
                    tool_name,
                    ", ".join(missing),
                )
                results.append(
                    RetrievedChunk(
                        content=f"LSP result for '{query}'",
                        source="lsp",
                        score=0.5,
                        metadata={
                            "capability": capability or "general",
                            "degraded": True,
                            "reason": "missing_arguments",
                            "missing": missing,
                        },
                    )
                )
                return results

            tool_result = await lsp_mcp.call_tool(tool_name, args)
            for item in self._lsp_result_items(tool_result):
                metadata = (
                    dict(item["metadata"])
                    if isinstance(item.get("metadata"), dict)
                    else {}
                )
                if isinstance(item.get("location"), dict):
                    metadata.setdefault("file", item["location"].get("file", ""))
                    metadata.setdefault("line", item["location"].get("line", 0))
                for key in ("file", "file_path", "line", "symbol", "name", "kind"):
                    if key in item:
                        metadata.setdefault(key, item[key])
                metadata["capability"] = capability or "general"
                try:
                    score = float(item.get("score", 0.8))
                except (TypeError, ValueError):
                    score = 0.8
                content = item.get("content") or item.get("name")
                if not content:
                    content = json.dumps(item, ensure_ascii=False)
                results.append(
                    RetrievedChunk(
                        content=str(content),
                        source="lsp",
                        score=score,
                        metadata=metadata,
                    )
                )

            if not results and capability is None:
                results.append(
                    RetrievedChunk(
                        content=f"LSP result for '{query}'",
                        source="lsp",
                        score=0.5,
                        metadata={
                            "capability": "general",
                            "degraded": True,
                            "reason": "no_symbols",
                        },
                    )
                )

        except Exception as e:
            logger.warning(f"LSP namespace lookup degraded: {e}")
            results.append(
                RetrievedChunk(
                    content=f"LSP result for '{query}' (fallback)",
                    source="lsp",
                    score=0.5,
                    metadata={"capability": capability or "general", "error": str(e)},
                )
            )

        return results

    @staticmethod
    def _lsp_result_items(tool_result: Any) -> list[dict[str, Any]]:
        """Normalize LSPMCPServer (and legacy content-envelope) responses."""
        if not isinstance(tool_result, dict) or tool_result.get("isError"):
            return []
        metadata = tool_result.get("metadata")
        if isinstance(metadata, dict) and metadata.get("success") is False:
            return []

        payload: Any = None
        if "content" in tool_result:
            content = tool_result.get("content")
            if isinstance(content, list) and content:
                first = content[0]
                payload = first.get("text") if isinstance(first, dict) else first
            elif isinstance(content, str):
                payload = content
        elif "result" in tool_result:
            payload = tool_result.get("result")

        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (TypeError, ValueError):
                return []
        if isinstance(payload, dict):
            if payload.get("success") is False or payload.get("degraded"):
                return []
            symbols = payload.get("symbols")
            if isinstance(symbols, list):
                return [item for item in symbols if isinstance(item, dict)]
            return [payload]
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        return []

    async def _memory_namespace(
        self,
        query: str,
        capability: str | None,
        filters: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        """Memory namespace lookup (mock in BETA, full in PROD)."""
        results = []

        try:
            if capability == "memory.semantic":
                # Mock semantic memory search
                results.append(
                    RetrievedChunk(
                        content="Semantic memory: User prefers Python for data analysis tasks",
                        source="memory",
                        score=0.8,
                        metadata={"type": "semantic", "capability": "preference"},
                    )
                )
            elif capability == "memory.lexical":
                # Mock lexical memory search
                results.append(
                    RetrievedChunk(
                        content="Lexical memory: Previous session discussed pandas DataFrame operations",
                        source="memory",
                        score=0.7,
                        metadata={"type": "lexical", "capability": "context"},
                    )
                )
            else:
                # General memory lookup
                results.append(
                    RetrievedChunk(
                        content=f"Memory result for '{query}'",
                        source="memory",
                        score=0.6,
                        metadata={"capability": capability or "general"},
                    )
                )

        except Exception as e:
            logger.error(f"Memory namespace lookup failed: {e}")

        return results

    async def _code_namespace(
        self,
        query: str,
        capability: str | None,
        filters: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        """Code namespace lookup (mock in BETA)."""
        results = []

        try:
            # Mock code search
            results.append(
                RetrievedChunk(
                    content=f"Code pattern: {query} - Common implementation found in utils.py",
                    source="code",
                    score=0.75,
                    metadata={"file": "utils.py", "capability": "pattern"},
                )
            )

        except Exception as e:
            logger.error(f"Code namespace lookup failed: {e}")

        return results

    async def _kb_namespace(
        self,
        query: str,
        capability: str | None,
        filters: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        """KB namespace lookup (mock in BETA)."""
        results = []

        try:
            # Mock knowledge base lookup
            results.append(
                RetrievedChunk(
                    content=f"KB fact: {query} - Documentation reference available",
                    source="kb",
                    score=0.85,
                    metadata={"type": "fact", "capability": "documentation"},
                )
            )

        except Exception as e:
            logger.error(f"KB namespace lookup failed: {e}")

        return results

    def clear_cache(self) -> None:
        """Clear the result cache."""
        self._cache.clear()
        logger.info("UKB cache cleared")

    def get_cache_stats(self) -> dict[str, Any]:
        """Get cache statistics."""
        return {
            "cache_size": len(self._cache),
            "cache_keys": list(self._cache.keys()),
        }

    def get_supported_namespaces(self) -> list[str]:
        """Get list of supported namespaces."""
        return list(self.namespaces.keys())

    def get_supported_capabilities(self) -> list[str]:
        """Get list of supported capabilities."""
        return list(self.routing_rules.keys())

    def get_metrics(self) -> dict[str, Any]:
        """Get performance metrics."""
        return {
            **self._metrics,
            "cache_size": len(self._cache),
            "cache_hit_rate": (
                self._metrics["cache_hits_total"]
                / max(self._metrics["lookups_total"], 1)
            ),
        }


# Global UKB router instance
_ukb_router: UKBRouter | None = None


def get_ukb_router() -> UKBRouter:
    """Get global UKB router instance."""
    global _ukb_router
    if _ukb_router is None:
        _ukb_router = UKBRouter()
    return _ukb_router


def initialize_ukb_router() -> UKBRouter:
    """Initialize global UKB router."""
    global _ukb_router
    _ukb_router = UKBRouter()
    return _ukb_router
