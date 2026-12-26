"""Raising, following and handling grievances, with confidentiality as the first rule."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.services import log_action
from apps.configuration import services as config
from apps.core.exceptions import InvalidInput, NotAllowed, PermissionRequired
from apps.features import services as features
from apps.permissions import services as perms
from apps.permissions.models import RoleAssignment

from .models import Grievance, GrievanceCategory, GrievanceMessage

STARTER_CATEGORIES = [
    ("Harassment or discrimination", "Bullying, sexual harassment, unfair treatment"),
    ("Pay and benefits", "Wrong pay, deductions, allowances, benefits"),
    ("Health and safety", "Unsafe work, equipment, injuries"),
    ("Management or supervision", "How you are managed or supervised"),
    ("Workload and hours", "Hours, shifts, overtime, rest"),
    ("Other", "Anything else"),
]


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def seed_categories(*, by: Any) -> list[str]:
    made = []
    for i, (name, desc) in enumerate(STARTER_CATEGORIES):
        _, created = GrievanceCategory.objects.get_or_create(
            name=name, defaults={"description": desc, "order": i})
        if created:
            made.append(name)
    log_action("grievances.categories_seeded", actor=by, changes={"names": made})
    return made


# --------------------------------------------------------------------------- who sees what


def handler_categories(membership: Any) -> list[int]:
    """Categories this member may handle (empty if they cannot handle grievances)."""
    if membership is None or not perms.has_company_perm(membership, "grievances.handle"):
        return []
    role_ids = set(RoleAssignment.objects.filter(membership=membership)
                   .values_list("role_id", flat=True))
    allowed = []
    for cat in GrievanceCategory.objects.prefetch_related("handler_roles", "handler_users"):
        roles = {r.pk for r in cat.handler_roles.all()}
        users = {u.pk for u in cat.handler_users.all()}
        if (not roles and not users) or membership.user_id in users or roles & role_ids:
            allowed.append(cat.pk)
    return allowed


def handled_by(membership: Any) -> Any:
    """Grievances this member may handle. Never one about themselves.

    A grievance about one of its own category's named handlers goes to everyone who handles
    grievances (except that person), so it never sits where only the accused could see it.
    """
    if membership is None or not perms.has_company_perm(membership, "grievances.handle"):
        return Grievance.objects.none()
    cats = handler_categories(membership)
    escalated = [g.pk for g in Grievance.objects.filter(about_employee__user__isnull=False)
                 .select_related("about_employee").prefetch_related("category__handler_users")
                 if g.about_employee.user_id in {u.pk for u in g.category.handler_users.all()}]
    return Grievance.objects.filter(Q(category_id__in=cats) | Q(pk__in=escalated)).exclude(
        about_employee__user_id=membership.user_id)


def handlers_for(grievance: Grievance) -> list[Any]:
    from apps.accounts.models import Membership

    out = []
    for m in Membership.objects.filter(company_id=grievance.company_id, is_active=True) \
            .select_related("user"):
        if handled_by(m).filter(pk=grievance.pk).exists():
            out.append(m.user)
    return out


# --------------------------------------------------------------------------- reporters


@transaction.atomic
def raise_grievance(*, by: Any, category: GrievanceCategory, subject: str, description: str,
                    anonymous: bool = False, about_employee: Any = None) -> tuple[Grievance,
                                                                                  str | None]:
    """Returns the grievance and, if anonymous, the access key (shown once, never stored)."""
    features.require("portal.grievances")
    if not category.is_active:
        raise InvalidInput("Choose an available category", code="category_inactive")
    if anonymous and not config.resolve("grievances.allow_anonymous"):
        raise NotAllowed("This company does not accept anonymous grievances",
                         code="anonymous_off")
    if len(description.strip()) < 10:
        raise InvalidInput("Describe what happened", code="description_required")
    year = timezone.localdate().year
    n = Grievance.all_objects.filter(company_id=category.company_id,
                                     case_number__startswith=f"GRV-{year}-").count() + 1
    key = secrets.token_urlsafe(24) if anonymous else None
    g = Grievance.objects.create(
        case_number=f"GRV-{year}-{n:04d}", category=category, subject=subject.strip()[:200],
        description=description.strip(), anonymous=anonymous,
        reporter=None if anonymous else by, access_key_hash=_hash(key) if key else "",
        about_employee=about_employee,
        due_on=timezone.localdate() + timedelta(days=int(config.resolve(
            "grievances.response_days"))))
    log_action("grievances.raised", actor=None if anonymous else by, target=g,
               changes={"category": category.name, "anonymous": anonymous})
    transaction.on_commit(lambda: _notify_handlers(g.pk, g.company_id))
    return g, key


def for_reporter(by: Any) -> Any:
    return Grievance.objects.filter(reporter=by, anonymous=False)


def by_access_key(case_number: str, key: str) -> Grievance:
    g = Grievance.objects.filter(case_number=case_number, anonymous=True).first()
    if g is None or not secrets.compare_digest(g.access_key_hash, _hash(key or "")):
        raise PermissionRequired("Case number or access key is wrong", code="bad_access_key")
    return g


def reporter_messages(g: Grievance) -> Any:
    return g.messages.filter(internal=False)


@transaction.atomic
def reporter_reply(g: Grievance, body: str, *, by: Any) -> GrievanceMessage:
    if g.status in (Grievance.Status.CLOSED, Grievance.Status.WITHDRAWN):
        raise NotAllowed("This grievance is closed", code="closed")
    if not body.strip():
        raise InvalidInput("Write a message", code="empty")
    reopened = g.status == Grievance.Status.RESOLVED
    msg = GrievanceMessage.objects.create(grievance=g, from_reporter=True, body=body.strip(),
                                          author=None if g.anonymous else by)
    if reopened:
        g.status = Grievance.Status.IN_REVIEW
        g.save(update_fields=["status", "updated_at"])
    log_action("grievances.reporter_replied", actor=None if g.anonymous else by, target=g,
               changes={"reopened": reopened})
    return msg


@transaction.atomic
def withdraw(g: Grievance, *, by: Any) -> Grievance:
    if g.status not in Grievance.ACTIVE:
        raise NotAllowed("Only an open grievance can be withdrawn", code="invalid_transition")
    g.status = Grievance.Status.WITHDRAWN
    g.save(update_fields=["status", "updated_at"])
    log_action("grievances.withdrawn", actor=None if g.anonymous else by, target=g)
    return g


@transaction.atomic
def confirm_resolved(g: Grievance, *, by: Any) -> Grievance:
    if g.status != Grievance.Status.RESOLVED:
        raise NotAllowed("This grievance is not resolved yet", code="invalid_transition")
    g.status = Grievance.Status.CLOSED
    g.save(update_fields=["status", "updated_at"])
    log_action("grievances.closed", actor=None if g.anonymous else by, target=g)
    return g


# --------------------------------------------------------------------------- handlers


def require_handler(g: Grievance, membership: Any) -> None:
    if not handled_by(membership).filter(pk=g.pk).exists():
        raise PermissionRequired("You cannot handle this grievance", code="not_handler")


@transaction.atomic
def handler_reply(g: Grievance, body: str, *, by: Any, membership: Any,
                  internal: bool = False) -> GrievanceMessage:
    require_handler(g, membership)
    if g.status in (Grievance.Status.CLOSED, Grievance.Status.WITHDRAWN):
        raise NotAllowed("This grievance is closed", code="closed")
    if not body.strip():
        raise InvalidInput("Write a message", code="empty")
    msg = GrievanceMessage.objects.create(grievance=g, author=by, internal=internal,
                                          body=body.strip())
    if g.status == Grievance.Status.OPEN:
        g.status = Grievance.Status.IN_REVIEW
        g.save(update_fields=["status", "updated_at"])
    log_action("grievances.handler_replied", actor=by, target=g,
               changes={"internal": internal})
    if not internal:
        _notify_reporter(g)
    return msg


@transaction.atomic
def update_case(g: Grievance, *, by: Any, membership: Any, status: str | None = None,
                priority: str | None = None, assigned_to: Any = "unset",
                resolution: str | None = None) -> Grievance:
    require_handler(g, membership)
    changes: dict[str, Any] = {}
    if assigned_to != "unset":
        if assigned_to is not None:
            from apps.accounts.models import Membership

            m = Membership.objects.filter(company_id=g.company_id, user=assigned_to,
                                          is_active=True).first()
            if m is None or not handled_by(m).filter(pk=g.pk).exists():
                raise InvalidInput("That person cannot handle this grievance",
                                   code="not_handler")
        g.assigned_to = assigned_to
        changes["assigned_to"] = assigned_to.email if assigned_to else None
    if priority:
        g.priority = priority
        changes["priority"] = priority
    if status and status != g.status:
        allowed = {"open": {"in_review", "resolved"}, "in_review": {"resolved"},
                   "resolved": {"in_review", "closed"}}
        if status not in allowed.get(g.status, set()):
            raise NotAllowed(f"Cannot move from {g.status} to {status}",
                             code="invalid_transition")
        if status == "resolved":
            if not (resolution or g.resolution).strip():
                raise InvalidInput("Write the resolution", code="resolution_required")
            g.resolved_at = timezone.now()
        g.status = status
        changes["status"] = status
    if resolution is not None:
        g.resolution = resolution.strip()
        changes["resolution"] = "updated"
    g.save()
    log_action("grievances.updated", actor=by, target=g, changes=changes)
    if "status" in changes:
        _notify_reporter(g)
    return g


# --------------------------------------------------------------------------- notifications


def _notify_handlers(grievance_id: int, company_id: int) -> None:
    from apps.notifications.services import Recipient, notify
    from apps.tenants import context
    from apps.tenants.models import Company

    with context.tenant_context(company_id):
        g = Grievance.objects.select_related("category").get(pk=grievance_id)
        company = Company.objects.get(pk=company_id)
        users = handlers_for(g)
        if users:
            notify("grievance_new", [Recipient(user=u, email=u.email) for u in users],
                   {"case_number": g.case_number, "category": g.category.name,
                    "company": company.name})


def _notify_reporter(g: Grievance) -> None:
    if g.anonymous or g.reporter is None:
        return  # anonymous reporters check with their access key
    from apps.employees.models import Employee
    from apps.notifications.services import Recipient, notify
    from apps.tenants.models import Company

    emp = Employee.objects.filter(user=g.reporter).first()
    r = Recipient.for_employee(emp) if emp else Recipient(user=g.reporter,
                                                          email=g.reporter.email)
    notify("grievance_update", [r], {
        "first_name": emp.first_name if emp else g.reporter.email, "case_number": g.case_number,
        "status": g.get_status_display().lower(),
        "company": Company.objects.get(pk=g.company_id).name})


def overdue() -> Any:
    return Grievance.objects.filter(Q(status__in=Grievance.ACTIVE),
                                    due_on__lt=timezone.localdate())
