"""DFC package - Dynamic Fast Context."""

from .dfc import (
    DFC,
    BackgroundCompactor,
    CompactSummary,
    HeatCache,
    active_dfc,
    dfc_scope,
    ensure_dfc,
    get_dfc,
    initialize_dfc,
)
from .integration import DFCIntegration, get_dfc_integration, initialize_dfc_integration
from .metrics import DFCMetrics, get_dfc_metrics

__all__ = [
    "DFC",
    "HeatCache",
    "CompactSummary",
    "BackgroundCompactor",
    "active_dfc",
    "dfc_scope",
    "ensure_dfc",
    "get_dfc",
    "initialize_dfc",
    "DFCMetrics",
    "get_dfc_metrics",
    "DFCIntegration",
    "get_dfc_integration",
    "initialize_dfc_integration",
]
