"""Per-tenant policy registry (P-06).

Resolution order for a tenant: ``ORYA_TENANT_POLICIES`` JSON → ``tenants:``
in the user config → global defaults (the existing Settings values). Bad
entries are ignored with a warning so a typo cannot take down request
handling; the tenant id itself is always validated before reaching here.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from app.core.config import get_settings, tenants_block

logger = logging.getLogger(__name__)

DEFAULT_TENANT_ID = "00000000-0000-0000-0000-000000000001"
_current_tenant: ContextVar[str | None] = ContextVar(
    "orya_current_tenant", default=None
)


def get_current_tenant() -> str | None:
    """Return the tenant bound to this context, or ``None`` for system work."""
    return _current_tenant.get()


def set_current_tenant(tenant_id: str | None) -> None:
    """Bind a tenant id for the current context (tests/background callers)."""
    _current_tenant.set(tenant_id)


@contextmanager
def with_current_tenant(tenant_id: str | None) -> Iterator[None]:
    """Bind a tenant id for the duration of a ``with`` block."""
    token = _current_tenant.set(tenant_id)
    try:
        yield
    finally:
        _current_tenant.reset(token)


def effective_tenant() -> str:
    """Tenant used for DB isolation.

    No binding means a system/background task → the default tenant; an
    explicitly empty binding is fail-closed (matches no RLS policy row).
    """
    tenant_id = _current_tenant.get()
    return DEFAULT_TENANT_ID if tenant_id is None else tenant_id


@dataclass(frozen=True)
class TenantPolicy:
    tenant_id: str
    rate_limit_rpm: int | None = None
    rate_limit_learn_rpm: int | None = None
    daily_budget_usd: float | None = None
    allowed_models: tuple[str, ...] = ()

    @classmethod
    def from_mapping(cls, tenant_id: str, raw: Any) -> TenantPolicy:
        if not isinstance(raw, dict):
            return cls(tenant_id)
        return cls(
            tenant_id=tenant_id,
            rate_limit_rpm=_positive_int(raw.get("rate_limit_rpm"), "rate_limit_rpm"),
            rate_limit_learn_rpm=_positive_int(
                raw.get("rate_limit_learn_rpm"), "rate_limit_learn_rpm"
            ),
            daily_budget_usd=_positive_float(
                raw.get("daily_budget_usd"), "daily_budget_usd"
            ),
            allowed_models=_models(raw.get("allowed_models")),
        )


def _positive_int(value: Any, field: str) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        logger.warning("ignoring invalid tenant %s=%r", field, value)
        return None
    return parsed if parsed > 0 else None


def _positive_float(value: Any, field: str) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        logger.warning("ignoring invalid tenant %s=%r", field, value)
        return None
    return parsed if parsed > 0 else None


def _models(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)):
        logger.warning("ignoring invalid tenant allowed_models=%r", value)
        return ()
    return tuple(str(item) for item in items if isinstance(item, str) and item)


def get_tenant_policy(tenant_id: str) -> TenantPolicy:
    """Return the effective policy for a tenant (no cache: config is per-call)."""
    raw: dict[str, Any] = {}
    yaml_entry = tenants_block().get(tenant_id)
    if isinstance(yaml_entry, dict):
        raw.update(yaml_entry)
    policies_json = get_settings().tenant_policies_json
    if policies_json:
        try:
            parsed = json.loads(policies_json)
        except (TypeError, ValueError):
            logger.warning("ignoring invalid ORYA_TENANT_POLICIES JSON")
        else:
            if isinstance(parsed, dict):
                env_entry = parsed.get(tenant_id)
                if isinstance(env_entry, dict):
                    raw.update(env_entry)
    return TenantPolicy.from_mapping(tenant_id, raw)
