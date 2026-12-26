"""Company sign-up and activation."""

from __future__ import annotations

from typing import Any

from django.db import transaction

from apps.audit.services import log_action
from apps.core.exceptions import InvalidInput, NotAllowed

from .context import platform_context, tenant_context
from .models import Company


@transaction.atomic
def register_company(*, company_name: str, owner_email: str, owner_password: str,
                     owner_first_name: str = "", owner_last_name: str = "",
                     plan_code: str = "free", **profile: Any) -> tuple[Company, Any]:
    """Create a company with its owner, starter roles and plan defaults."""
    from apps.accounts.models import Membership, User
    from apps.features.models import Plan
    from apps.features.services import enable_plan_defaults
    from apps.permissions.services import assign_role, seed_starter_roles

    email = owner_email.strip().lower()
    with platform_context():
        if User.objects.filter(email=email).exists():
            raise NotAllowed("An account with this email exists; sign in and add the company "
                             "from your account", code="account_exists")
        plan = Plan.objects.filter(code=plan_code, is_public=True).first()
        if plan is None:
            raise InvalidInput(f"Unknown plan {plan_code!r}", code="unknown_plan")
        company = Company.objects.create(name=company_name.strip(), plan=plan,
                                         email=profile.pop("email", "") or email, **profile)
        user = User.objects.create_user(email=email, password=owner_password,
                                        first_name=owner_first_name, last_name=owner_last_name)
    with tenant_context(company):
        membership = Membership.objects.create(user=user, company=company, is_owner=True)
        roles = seed_starter_roles(company)
        assign_role(membership, roles["Company Owner"])
        enable_plan_defaults(company, by=user)
        log_action("company.registered", company=company, actor=user, target=company,
                   changes={"plan": plan.code})
    return company, user


def activate(company: Company, *, by: Any = None) -> Company:
    if company.status == Company.Status.SUSPENDED:
        raise NotAllowed("A suspended company cannot be activated here", code="suspended")
    if company.status != Company.Status.ACTIVE:
        company.status = Company.Status.ACTIVE
        company.save(update_fields=["status", "updated_at"])
        log_action("company.activated", company=company, actor=by, target=company)
    return company


def change_plan(company: Company, plan_code: str, *, by: Any = None) -> Company:
    """Switch plans. Features the new plan excludes stop working (``is_enabled`` checks the
    plan) but each company's choices are kept, so they come back on an upgrade."""
    from apps.features.models import Plan

    plan = Plan.objects.filter(code=plan_code).first()
    if plan is None:
        raise InvalidInput(f"Unknown plan {plan_code!r}", code="unknown_plan")
    old = company.plan.code if company.plan else None
    company.plan = plan
    company.save(update_fields=["plan", "updated_at"])
    log_action("company.plan_changed", company=company, actor=by, target=company,
               changes={"from": old, "to": plan.code})
    return company
