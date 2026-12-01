"""W3C TraceContext propagation across the MCP boundary (P-19).

The A-06 turn trace id and A-16 active span id are enough to build a real
``traceparent``: no trace id is hardcoded, injection always goes through
the OpenTelemetry propagator (``BACKLOG6.md`` P-19 forbidden pattern).

``opentelemetry-api`` is the only dependency — no SDK/exporter is needed,
the existing hand-rolled OTLP/HTTP exporter (A-15) stays untouched. Import
failures degrade to a no-op so observability can never break an agent turn.

Public helpers:

* :func:`inject_trace_headers` — outbound headers for ``MCPClient.callTool``.
* :func:`extract_trace_headers` — inbound boundary; binds the turn trace.

Both are fail-soft: outside an agent turn (or with the kill-switch off)
injection returns an empty dict and extraction returns ``None``.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from app.core.config import get_settings
from app.core.observability.spans import (
    active_span_context,
    current_turn_trace_id,
    peek_active_span_id,
    set_turn_trace,
    turn_trace_context,
)

logger = logging.getLogger(__name__)

try:
    from opentelemetry.trace import (
        NonRecordingSpan,
        SpanContext,
        TraceFlags,
        get_current_span,
        set_span_in_context,
    )
    from opentelemetry.trace.propagation.tracecontext import (
        TraceContextTextMapPropagator,
    )

    _PROPAGATOR: Any | None = TraceContextTextMapPropagator()
except ImportError:  # pragma: no cover - dependency always present via pyproject
    _PROPAGATOR = None
    logger.debug("opentelemetry-api unavailable; trace propagation is a no-op")


class _HeaderGetter:
    """OTel ``textmap.Getter`` that tolerates case-insensitive carriers."""

    def get(self, carrier: Mapping[str, str], key: str) -> list[str] | None:
        try:
            value = carrier.get(key)
        except (AttributeError, TypeError):  # pragma: no cover - defensive
            return None
        return [value] if value is not None else None

    def keys(self, carrier: Mapping[str, str]) -> Any:
        return getattr(carrier, "keys", lambda: [])()


_HEADER_GETTER = _HeaderGetter()


def _span_context(trace_id: str, span_id: str) -> Any:
    """A sampled, non-recording W3C span context for pure propagation."""
    return SpanContext(
        trace_id=int(trace_id, 16),
        span_id=int(span_id, 16),
        is_remote=False,
        trace_flags=TraceFlags(TraceFlags.SAMPLED),
    )


def inject_trace_headers() -> dict[str, str]:
    """Build W3C + MCP trace headers for one outbound MCP call (P-19).

    The emitted ``traceparent`` carries a fresh child span id; the open
    ``agent.loop`` / duration span (if any) is reported as
    ``MCP-Parent-Span-Id``. ``tracestate`` is included by the propagator
    whenever a context supplies one.
    """
    headers: dict[str, str] = {}
    if _PROPAGATOR is None:
        return headers
    try:
        if not get_settings().mcp_trace_propagation_enabled:
            return headers
        trace_id = current_turn_trace_id()
        if not trace_id:
            return headers
        parent_span_id = peek_active_span_id()
        span_id = secrets.token_hex(8)
        carrier: dict[str, str] = {}
        context = set_span_in_context(
            NonRecordingSpan(_span_context(trace_id, span_id))
        )
        _PROPAGATOR.inject(carrier, context=context)
        headers.update(carrier)
        headers["MCP-Trace-Id"] = trace_id
        headers["MCP-Span-Id"] = span_id
        if parent_span_id:
            headers["MCP-Parent-Span-Id"] = parent_span_id
    except Exception:  # pragma: no cover - observability never breaks the agent
        logger.debug("trace header injection failed", exc_info=True)
        return {}
    return headers


def extract_trace_headers(
    carrier: Mapping[str, str], *, bind: bool = True
) -> str | None:
    """Read an inbound W3C trace context and (by default) bind the turn trace.

    Used by the local ``oriahs-mcp`` HTTP boundary so downstream spans join
    the caller's trace instead of starting a new one. Returns the extracted
    trace id, or ``None`` when absent/invalid/malformed. ``bind=False`` makes
    the helper pure for :func:`inbound_trace_context`, whose token-based
    scope restores the previous value on exit.
    """
    if _PROPAGATOR is None:
        return None
    try:
        context = _PROPAGATOR.extract(carrier, getter=_HEADER_GETTER)
        span_context = _current_span_context(context)
        if span_context is None or not span_context.is_valid:
            return None
        trace_id = format(span_context.trace_id, "032x")
        if bind:
            set_turn_trace(trace_id)
        return trace_id
    except Exception:  # pragma: no cover - defensive
        logger.debug("trace header extraction failed", exc_info=True)
        return None


def _current_span_context(context: Any) -> Any | None:
    """Return the SpanContext of ``context``'s current span, if any."""
    span = get_current_span(context)
    return span.get_span_context() if span is not None else None


@contextmanager
def inbound_trace_context(carrier: Mapping[str, str]) -> Iterator[str | None]:
    """Accept an inbound trace at the MCP boundary for one request (P-19).

    Binds the trace extracted from ``traceparent`` and the caller's
    ``MCP-Span-Id`` as the active span, so any downstream injection uses
    the MCP span as its parent. Yields the extracted trace id (``None``
    when no valid context was supplied).
    """
    trace_id = extract_trace_headers(carrier, bind=False)
    raw_span = _HEADER_GETTER.get(carrier, "MCP-Span-Id")
    span_id = raw_span[0] if raw_span else secrets.token_hex(8)
    with turn_trace_context(trace_id), active_span_context(span_id):
        yield trace_id
