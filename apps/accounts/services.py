"""Invitations: how HR admins and other members join a company."""

from __future__ import annotations

from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.audit.services import log_action
from apps.core.exceptions import InvalidInput, NotAllowed
from apps.tenants import context
from apps.tenants.context import platform_context, tenant_context
from apps.tenants.models import Company

from .models import Invitation, Membership, User


@transaction.atomic
def invite(email: str, *, role_names: list[str], by: Any, accept_url: str = "") -> Invitation:
    from apps.notifications.services import Recipient, notify
    from apps.permissions.models import Role

    email = email.strip().lower()
    company_id = context.require_company_id()
    known = set(Role.objects.filter(name__in=role_names).values_list("name", flat=True))
    unknown = sorted(set(role_names) - known)
    if unknown:
        raise InvalidInput(f"Unknown roles: {', '.join(unknown)}", code="unknown_role")
    if Membership.objects.filter(company_id=company_id, user__email=email, is_active=True).exists():
        raise NotAllowed("This person is already a member", code="already_member")
    Invitation.objects.filter(email=email, accepted_at__isnull=True,
                              revoked_at__isnull=True).update(revoked_at=timezone.now())
    invitation = Invitation.objects.create(email=email, role_names=role_names, invited_by=by)
    company = Company.objects.get(pk=company_id)
    link = f"{accept_url.rstrip('/')}/{invitation.token}" if accept_url else invitation.token
    notify("invitation", [Recipient(email=email)],
           {"company": company.name, "link": link,
            "inviter": by.get_full_name() or by.email if by else "Your HR team"})
    log_action("member.invited", actor=by, target=invitation,
               changes={"email": email, "roles": role_names})
    return invitation


@transaction.atomic
def accept(token: str, *, password: str | None = None, first_name: str = "",
           last_name: str = "", user: Any = None) -> Membership:
    """Accept an invitation as a new user (password) or a signed-in existing user."""
    from apps.permissions.models import Role
    from apps.permissions.services import assign_role

    with platform_context():
        invitation = Invitation.all_objects.select_for_update().filter(token=token).first()
        if invitation is None or not invitation.is_open:
            raise NotAllowed("This invitation is no longer valid", code="invalid_invitation")
        company_id = invitation.company_id
    with tenant_context(company_id):
        if user is not None and user.is_authenticated:
            if user.email.lower() != invitation.email:
                raise NotAllowed("This invitation was sent to a different email",
                                 code="email_mismatch")
        else:
            with platform_context():
                if User.objects.filter(email=invitation.email).exists():
                    raise NotAllowed("Sign in to accept this invitation", code="sign_in_required")
            if not password:
                raise InvalidInput("Choose a password", code="password_required")
            user = User.objects.create_user(email=invitation.email, password=password,
                                            first_name=first_name, last_name=last_name)
        membership, _ = Membership.objects.get_or_create(user=user, company_id=company_id,
                                                         defaults={"is_active": True})
        if not membership.is_active:
            membership.is_active = True
            membership.save(update_fields=["is_active", "updated_at"])
        for role in Role.objects.filter(name__in=invitation.role_names):
            assign_role(membership, role)
        _link_employee(user)
        invitation.accepted_at = timezone.now()
        invitation.save(update_fields=["accepted_at", "updated_at"])
        log_action("member.joined", actor=user, target=invitation,
                   changes={"roles": invitation.role_names})
    return membership


def _link_employee(user: Any) -> None:
    """Connect the new member to their employee record when the emails match."""
    from apps.employees.models import Employee

    Employee.objects.filter(email__iexact=user.email, user__isnull=True).update(user=user)
