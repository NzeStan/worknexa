from __future__ import annotations

import logging
from typing import Any

from django.core.serializers.json import DjangoJSONEncoder

logger = logging.getLogger("worknexa.audit")


def _jsonable(data: dict[str, Any]) -> dict[str, Any]:
    import json

    return json.loads(json.dumps(data, cls=DjangoJSONEncoder))


def log_action(action: str, *, company: Any = None, actor: Any = None, target: Any = None,
               changes: dict[str, Any] | None = None, ip: str | None = None) -> None:
    """Record a sensitive action. Never raises: auditing must not break the operation."""
    from apps.tenants import context

    from .models import AuditLog

    company_id = getattr(company, "pk", company) or context.current_company_id()
    if company_id is None:
        logger.info("platform action %s by %s: %s", action, actor, changes)
        return
    if actor is not None and not getattr(actor, "is_authenticated", False):
        actor = None
    # Write as that company so row-level security accepts the entry even when called from
    # platform code (sign-up, plan changes) or a background task.
    with context.tenant_context(company_id):
        _write(AuditLog, company_id, actor, action, target, changes, ip)


def _write(model: Any, company_id: int, actor: Any, action: str, target: Any,
           changes: dict[str, Any] | None, ip: str | None) -> None:
    model.all_objects.create(
        company_id=company_id,
        actor=actor,
        action=action,
        target_type=target._meta.label_lower if target is not None else "",
        target_id=str(getattr(target, "uuid", None) or getattr(target, "pk", "") or ""),
        changes=_jsonable(changes or {}),
        ip_address=ip,
    )
