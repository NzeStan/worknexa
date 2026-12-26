from __future__ import annotations

import io
from typing import Any

import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.tenants import context
from apps.tenants.services import register_company

PASSWORD = "a-Very-good-passw0rd"


@pytest.fixture(autouse=True)
def _clean_context(db: Any) -> Any:
    context.clear()
    yield
    context.clear()


@pytest.fixture
def make_company(db: Any) -> Any:
    counter = {"n": 0}

    def _make(name: str | None = None, plan: str = "pro") -> tuple[Any, Any]:
        counter["n"] += 1
        n = counter["n"]
        return register_company(company_name=name or f"Company {n}",
                                owner_email=f"owner{n}-{plan}@example.com",
                                owner_password=PASSWORD, plan_code=plan)

    return _make


@pytest.fixture
def company_a(make_company: Any) -> tuple[Any, Any]:
    return make_company("Alpha Ltd")


@pytest.fixture
def company_b(make_company: Any) -> tuple[Any, Any]:
    return make_company("Beta Ltd")


def client_for(user: Any, company: Any | None = None) -> APIClient:
    client = APIClient()
    token = RefreshToken.for_user(user).access_token
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}",
                       **({"HTTP_X_COMPANY_ID": str(company.uuid)} if company else {}))
    return client


@pytest.fixture
def api() -> Any:
    return client_for


def csv_upload(name: str, text: str) -> io.BytesIO:
    f = io.BytesIO(text.encode("utf-8"))
    f.name = name
    return f


def add_member(company: Any, email: str, role_names: list[str], *, scope: str | None = None,
               department: Any = None) -> tuple[Any, Any]:
    """Create a user with roles in a company (inside its tenant context)."""
    from apps.accounts.models import Membership, User
    from apps.permissions.models import Role
    from apps.permissions.services import assign_role

    with context.platform_context():
        user = User.objects.create_user(email=email, password=PASSWORD)
    with context.tenant_context(company):
        m = Membership.objects.create(user=user, company=company)
        for name in role_names:
            assign_role(m, Role.objects.get(name=name), scope=scope, department=department)
    return user, m
