"""OryaObservability SDK foundation (A-16, A-03, A-17).

Contains shared span infrastructure for agent.permission (A-03) and the
A-16 custom spans (agent.loop, tool.call, memory.write). A-17 adds pending
span attributes and incident tracking for sampler-proxy always-keep spans.

Exports:
    SpanRecord
    get_span_buffer
    clear_span_buffer
    emit_span
    timed_span
    set_pending_span_attributes, take_pending_span_attributes (A-17)
    incident_scope, note_incident (A-17)
    inject_trace_headers, extract_trace_headers, inbound_trace_context (P-19)
"""

from app.core.observability.propagation import (
    extract_trace_headers,
    inbound_trace_context,
    inject_trace_headers,
)
from app.core.observability.spans import (
    SpanRecord,
    active_span_context,
    clear_span_buffer,
    emit_span,
    get_span_buffer,
    incident_scope,
    note_incident,
    peek_active_span_id,
    set_pending_span_attributes,
    set_turn_trace,
    take_pending_span_attributes,
    timed_span,
    turn_trace_context,
)

__all__ = [
    "SpanRecord",
    "active_span_context",
    "clear_span_buffer",
    "emit_span",
    "extract_trace_headers",
    "get_span_buffer",
    "incident_scope",
    "inject_trace_headers",
    "inbound_trace_context",
    "note_incident",
    "peek_active_span_id",
    "set_pending_span_attributes",
    "set_turn_trace",
    "take_pending_span_attributes",
    "timed_span",
    "turn_trace_context",
]
