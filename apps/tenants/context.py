"""The current company ("tenant") for the running request, task or shell block.

Company-owned queries read this context. With no context they fail closed: the ORM manager
raises and PostgreSQL row-level security returns no rows. Platform code that genuinely spans
companies (sign-up, billing, migrations) uses :func:`platform_context`.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from django.db import connection

from apps.core.exceptions import TenantContextMissing


@dataclass(frozen=True)
class _State:
    company_id: int | None = None
    platform: bool = False


_state: ContextVar[_State] = ContextVar("worknexa_tenant", default=_State())  # noqa: B039 (frozen)


def current_company_id() -> int | None:
    return _state.get().company_id


def is_platform() -> bool:
    return _state.get().platform


def require_company_id() -> int:
    company_id = current_company_id()
    if company_id is None:
        raise TenantContextMissing("No company context is set for this operation")
    return company_id


def _apply_db(state: _State) -> None:
    """Mirror the context into PostgreSQL session settings read by the RLS policies."""
    if connection.vendor != "postgresql":
        return
    if connection.in_atomic_block and connection.needs_rollback:
        # The transaction (or savepoint) is being rolled back, which also reverts any
        # set_config made inside it; issuing SQL now is not allowed.
        return
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT set_config('app.current_company', %s, false), "
            "set_config('app.bypass_rls', %s, false)",
            [str(state.company_id) if state.company_id else "", "on" if state.platform else "off"],
        )


def _set(state: _State) -> Any:
    token = _state.set(state)
    _apply_db(state)
    return token


def _reset(token: Any) -> None:
    _state.reset(token)
    _apply_db(_state.get())


@contextlib.contextmanager
def tenant_context(company: Any) -> Iterator[None]:
    """Run a block as one company. Accepts a Company instance or its primary key."""
    company_id = getattr(company, "pk", company)
    if company_id is None:
        raise TenantContextMissing("tenant_context needs a saved company")
    token = _set(_State(company_id=int(company_id)))
    try:
        yield
    finally:
        _reset(token)


@contextlib.contextmanager
def platform_context() -> Iterator[None]:
    """Run a block with access to every company. Use only in platform-level code."""
    token = _set(_State(platform=True))
    try:
        yield
    finally:
        _reset(token)


def enter_tenant(company: Any) -> Any:
    """Non-block form used by views; pair with :func:`exit_tenant`."""
    return _set(_State(company_id=int(getattr(company, "pk", company))))


def exit_tenant(token: Any) -> None:
    _reset(token)


def clear() -> None:
    """Drop any context (start and end of each request)."""
    _state.set(_State())
    _apply_db(_State())
