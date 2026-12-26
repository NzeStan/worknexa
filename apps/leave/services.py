"""Leave rules: day counting, entitlements, balances, requests and their effect on attendance.

Balances are worked out, not stored: entitlement for the leave year (with accrual and joiner
pro-rating), plus days carried from last year, plus ledger entries (opening balances and
adjustments), minus approved and pending requests. So a rule change applies at once and the
figures can always be explained line by line.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.audit.services import log_action
from apps.configuration import services as config
from apps.core.exceptions import InvalidInput, NotAllowed, PermissionRequired
from apps.employees.models import Employee
from apps.employees.services import current_assignment
from apps.employees.services import setting as employee_setting
from apps.features import services as features
from apps.tenants import context

from .models import LeaveEntitlement, LeaveLedgerEntry, LeaveRequest, LeaveType

REQUEST_TYPE = "leave"
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
ZERO = Decimal("0")
HALF = Decimal("0.5")
ACTIVE = (LeaveRequest.Status.PENDING, LeaveRequest.Status.APPROVED)


def _q(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# --------------------------------------------------------------------------- leave years


def start_month() -> int:
    return int(config.resolve("leave.year_start_month"))


def leave_year_of(day: date) -> int:
    m = start_month()
    return day.year if day.month >= m else day.year - 1


def year_bounds(year: int) -> tuple[date, date]:
    m = start_month()
    start = date(year, m, 1)
    end = date(year + 1, m, 1) - timedelta(days=1)
    return start, end


def _months_between(first: date, last: date) -> int:
    """Calendar months touched from ``first`` to ``last`` inclusive (0 if last < first)."""
    if last < first:
        return 0
    return (last.year - first.year) * 12 + last.month - first.month + 1


# --------------------------------------------------------------------------- counting days


def public_holidays(start: date, end: date) -> set[date]:
    """Company-wide public holidays from the attendance calendar, if attendance is on."""
    if not features.is_enabled("attendance"):
        return set()
    from fingerprint_attendance.models import Holiday

    from apps.tenants.models import Company

    company = Company.objects.get(pk=context.require_company_id())
    rows = Holiday.objects.filter(owner_key=str(company.uuid), scope="all", is_cancelled=False)
    days: set[date] = set()
    for h in rows.filter(date__range=(start, end)):
        days.add(h.date)
    for h in rows.filter(recurring=True):
        for year in range(start.year, end.year + 1):
            try:
                d = h.date.replace(year=year)
            except ValueError:  # 29 February
                continue
            if start <= d <= end:
                days.add(d)
    return days


def counted_dates(employee: Employee, leave_type: LeaveType, start: date,
                  end: date) -> list[date]:
    """The dates a request covers that use up leave."""
    every = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    if leave_type.day_count == LeaveType.DayCount.CALENDAR:
        return every
    working = set(employee_setting("company.working_days", employee, on=start))
    holidays = public_holidays(start, end)
    return [d for d in every if WEEKDAYS[d.weekday()] in working and d not in holidays]


def count_days(employee: Employee, leave_type: LeaveType, start: date, end: date,
               half_day: bool = False) -> Decimal:
    days = Decimal(len(counted_dates(employee, leave_type, start, end)))
    if half_day:
        return HALF if days else ZERO
    return days


# --------------------------------------------------------------------------- entitlements


def base_entitlement(employee: Employee, leave_type: LeaveType, on: date) -> Decimal | None:
    """Employee override, then group overrides (job record order), then the type's default."""
    rows = LeaveEntitlement.objects.filter(leave_type=leave_type, effective_from__lte=on)
    row = rows.filter(scope="employee", scope_ref=str(employee.uuid)).order_by(
        "-effective_from").first()
    if row is None:
        assignment = current_assignment(employee, on)
        for ref in assignment.groups() if assignment else []:
            row = rows.filter(scope="group", scope_ref=ref).order_by("-effective_from").first()
            if row:
                break
    if row is not None:
        return row.days
    return leave_type.entitlement_days


def entitled(employee: Employee, leave_type: LeaveType, year: int,
             as_of: date | None = None) -> Decimal | None:
    """Days earned in a leave year by ``as_of`` (default: today, or the year end if past)."""
    start, end = year_bounds(year)
    as_of = min(as_of or timezone.localdate(), end)
    base = base_entitlement(employee, leave_type, max(min(as_of, end), start))
    if base is None:
        return None
    service_start = max(start, employee.hire_date)
    if employee.hire_date > end or as_of < service_start:
        return ZERO
    if leave_type.accrual == LeaveType.Accrual.MONTHLY:
        return _q(base * _months_between(service_start, as_of) / 12)
    if employee.hire_date > start and config.resolve("leave.prorate_new_joiners"):
        return _q(base * _months_between(service_start, end) / 12)
    return _q(base)


def _ledger(employee: Employee, leave_type: LeaveType, year: int) -> Decimal:
    total = LeaveLedgerEntry.objects.filter(employee=employee, leave_type=leave_type,
                                            leave_year=year).aggregate(s=Sum("days"))["s"]
    return total or ZERO


def _requested(employee: Employee, leave_type: LeaveType, year: int, status: str) -> Decimal:
    total = LeaveRequest.objects.filter(employee=employee, leave_type=leave_type,
                                        leave_year=year, status=status).aggregate(
        s=Sum("days"))["s"]
    return total or ZERO


def carried_in(employee: Employee, leave_type: LeaveType, year: int, _depth: int = 0) -> Decimal:
    """Unused days moved into ``year`` from the year before, up to the type's limit."""
    if leave_type.carry_forward_max == 0 or leave_type.unlimited or _depth > 30:
        return ZERO
    previous = year - 1
    if year_bounds(previous)[1] < employee.hire_date:
        return ZERO
    earned = entitled(employee, leave_type, previous, as_of=year_bounds(previous)[1]) or ZERO
    remaining = (earned + carried_in(employee, leave_type, previous, _depth + 1)
                 + _ledger(employee, leave_type, previous)
                 - _requested(employee, leave_type, previous, LeaveRequest.Status.APPROVED))
    remaining = max(remaining, ZERO)
    limit = leave_type.carry_forward_max
    return _q(remaining if limit is None else min(remaining, limit))


@dataclass
class Balance:
    leave_type: str
    leave_type_name: str
    leave_year: int
    unlimited: bool
    entitlement: Decimal | None
    carried_forward: Decimal
    adjustments: Decimal
    taken: Decimal
    pending: Decimal
    available: Decimal | None

    def as_dict(self) -> dict[str, Any]:
        return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in asdict(self).items()}


def balance(employee: Employee, leave_type: LeaveType, on: date | None = None) -> Balance:
    on = on or timezone.localdate()
    year = leave_year_of(on)
    earned = entitled(employee, leave_type, year, as_of=on)
    carried = carried_in(employee, leave_type, year)
    adjust = _ledger(employee, leave_type, year)
    taken = _requested(employee, leave_type, year, LeaveRequest.Status.APPROVED)
    pending = _requested(employee, leave_type, year, LeaveRequest.Status.PENDING)
    available = None if earned is None else earned + carried + adjust - taken - pending
    return Balance(leave_type.code, leave_type.name, year, earned is None, earned, carried,
                   adjust, taken, pending, available)


# --------------------------------------------------------------------------- requests


def _months_of_service(employee: Employee, on: date) -> int:
    hd = employee.hire_date
    months = (on.year - hd.year) * 12 + on.month - hd.month
    return months - (1 if on.day < hd.day else 0)


def validate_request(employee: Employee, leave_type: LeaveType, start: date, end: date, *,
                     half_day: bool, document: Any, on_behalf: bool,
                     exclude: LeaveRequest | None = None) -> Decimal:
    """Check every company rule; return the number of days the request uses."""
    today = timezone.localdate()
    if not leave_type.is_active:
        raise InvalidInput(f"{leave_type.name} is not available", code="leave_type_inactive")
    if end < start:
        raise InvalidInput("The end date is before the start date", code="invalid_dates")
    if leave_year_of(start) != leave_year_of(end):
        raise InvalidInput("A request cannot cross into the next leave year; split it in two",
                           code="crosses_leave_year")
    if half_day and (start != end or not leave_type.allow_half_day):
        raise InvalidInput("Half days are only for one-day requests of a type that allows "
                           "them", code="half_day_not_allowed")
    if leave_type.eligible_genders:
        allowed = {g.lower() for g in leave_type.eligible_genders}
        if (employee.gender or "").lower() not in allowed:
            raise NotAllowed(f"{leave_type.name} is not available to this employee",
                             code="not_eligible")
    if _months_of_service(employee, start) < leave_type.eligible_after_months:
        raise NotAllowed(f"{leave_type.name} is available after "
                         f"{leave_type.eligible_after_months} months of service",
                         code="not_eligible_yet")
    if not on_behalf:
        if start < today and not config.resolve("leave.allow_backdated_requests"):
            raise InvalidInput("Leave cannot start in the past; ask HR to record it",
                               code="backdated")
        if (start - today).days < leave_type.min_notice_days:
            raise InvalidInput(f"{leave_type.name} needs {leave_type.min_notice_days} days' "
                               "notice", code="notice_too_short")
    days = count_days(employee, leave_type, start, end, half_day)
    if days == 0:
        raise InvalidInput("Those dates contain no working days", code="no_working_days")
    if leave_type.max_days_per_request is not None and days > leave_type.max_days_per_request:
        raise InvalidInput(f"At most {leave_type.max_days_per_request} days per request",
                           code="too_many_days")
    overlap = LeaveRequest.objects.filter(employee=employee, status__in=ACTIVE,
                                          start_date__lte=end, end_date__gte=start)
    if exclude is not None:
        overlap = overlap.exclude(pk=exclude.pk)
    if overlap.exists():
        raise NotAllowed("These dates overlap another leave request", code="overlap")
    if (leave_type.requires_document and days > leave_type.document_after_days
            and not document):
        raise InvalidInput(f"{leave_type.name} longer than {leave_type.document_after_days} "
                           "days needs a supporting document", code="document_required")
    if not leave_type.unlimited and not leave_type.allow_negative:
        b = balance(employee, leave_type, on=start)
        if b.available is not None and b.available < days:
            raise NotAllowed(f"Not enough {leave_type.name} left: {b.available} available, "
                             f"{days} requested", code="insufficient_balance",
                             details={"available": str(b.available), "requested": str(days)})
    return days


@transaction.atomic
def request_leave(employee: Employee, leave_type: LeaveType, start: date, end: date, *,
                  by: Any, half_day: bool = False, reason: str = "", document: Any = None,
                  handover_to: Employee | None = None, on_behalf: bool = False) -> LeaveRequest:
    """Submit a request. It goes through the company's approval chain for 'leave'; the number of
    days is the chain's amount, so steps can depend on length (e.g. HR above 5 days)."""
    from apps.approvals import services as approvals

    features.require("leave")
    days = validate_request(employee, leave_type, start, end, half_day=half_day,
                            document=document, on_behalf=on_behalf)
    req = LeaveRequest.objects.create(
        employee=employee, leave_type=leave_type, start_date=start, end_date=end,
        half_day=half_day, days=days, leave_year=leave_year_of(start), reason=reason,
        document=document, handover_to=handover_to, requested_by=by)
    approval = approvals.submit(req, REQUEST_TYPE, by=by, amount=days, employee=employee,
                                title=f"{leave_type.name}: {employee.full_name}, {start}"
                                + (f" to {end}" if end != start else "")
                                + f" ({days} day{'s' if days != 1 else ''})")
    req.approval_request = approval
    req.save(update_fields=["approval_request", "updated_at"])
    if approval.status != approval.Status.PENDING:  # no steps applied: decided already
        apply_decision(req, approval.status, note="")
    log_action("leave.requested", actor=by, target=req,
               changes={"type": leave_type.code, "start": start, "end": end, "days": days})
    return req


def apply_decision(req: LeaveRequest, status: str, *, note: str = "", by: Any = None) -> None:
    if req.status != LeaveRequest.Status.PENDING:
        return
    req.status = status
    req.decided_at = timezone.now()
    req.decision_note = note
    req.save(update_fields=["status", "decided_at", "decision_note", "updated_at"])
    if status == LeaveRequest.Status.APPROVED:
        refresh_attendance(req)
    if status in (LeaveRequest.Status.APPROVED, LeaveRequest.Status.REJECTED):
        _notify(req)


def on_approval_decided(sender: Any, request: Any, status: str, **kwargs: Any) -> None:
    if request.request_type != REQUEST_TYPE:
        return
    with context.tenant_context(request.company_id):
        req = LeaveRequest.objects.filter(pk=request.object_id).first()
        if req is None:
            return
        last = request.actions.order_by("-created_at", "-id").first()
        apply_decision(req, status, note=last.note if last else "",
                       by=last.actor if last else None)


@transaction.atomic
def cancel_request(req: LeaveRequest, *, by: Any, note: str = "",
                   can_manage: bool = False) -> LeaveRequest:
    """Withdraw a request. People cancel their own pending or future leave; leave that has
    started can only be cancelled by someone with ``leave.manage``."""
    req = LeaveRequest.objects.select_for_update().get(pk=req.pk)
    own = by is not None and (req.requested_by_id == by.pk or req.employee.user_id == by.pk)
    if req.status not in ACTIVE:
        raise NotAllowed(f"This request is already {req.status}", code="invalid_transition")
    if req.status == LeaveRequest.Status.APPROVED and req.start_date <= timezone.localdate() \
            and not can_manage:
        raise PermissionRequired("Leave that has started can only be cancelled by HR",
                                 code="leave_started")
    if not own and not can_manage:
        raise PermissionRequired("You can only cancel your own leave", code="not_owner")
    was_approved = req.status == LeaveRequest.Status.APPROVED
    if req.approval_request and req.approval_request.status == "pending":
        approval = req.approval_request
        approval.status = approval.Status.CANCELLED
        approval.current_step = None
        approval.decided_at = timezone.now()
        approval.save(update_fields=["status", "current_step", "decided_at", "updated_at"])
        approval.actions.create(step_order=None, action="cancel", actor=by, note=note)
    req.status = LeaveRequest.Status.CANCELLED
    req.decision_note = note
    req.decided_at = timezone.now()
    req.save(update_fields=["status", "decision_note", "decided_at", "updated_at"])
    if was_approved:
        refresh_attendance(req)
    log_action("leave.cancelled", actor=by, target=req, changes={"was_approved": was_approved})
    return req


@transaction.atomic
def adjust_balance(employee: Employee, leave_type: LeaveType, days: Decimal, *, by: Any,
                   note: str, leave_year: int | None = None,
                   kind: str = LeaveLedgerEntry.Kind.ADJUSTMENT) -> LeaveLedgerEntry:
    if not note.strip():
        raise InvalidInput("Give a reason for the adjustment", code="reason_required")
    entry = LeaveLedgerEntry.objects.create(
        employee=employee, leave_type=leave_type,
        leave_year=leave_year or leave_year_of(timezone.localdate()), kind=kind, days=days,
        note=note, created_by=by)
    log_action("leave.balance_adjusted", actor=by, target=employee,
               changes={"type": leave_type.code, "days": days, "year": entry.leave_year,
                        "note": note})
    return entry


# --------------------------------------------------------------------------- attendance


def refresh_attendance(req: LeaveRequest) -> None:
    """Ask the attendance engine to recompute the request's days (if the person is enrolled)."""
    if not features.is_enabled("attendance"):
        return
    from fingerprint_attendance import services as fpa
    from fingerprint_attendance.models import Enrollee

    enrollee = Enrollee.objects.filter(employee__employee_id=req.employee_id).first()
    if enrollee is None:
        return
    fpa.calendar_changed(req.start_date, req.end_date, enrollee_ids=[enrollee.pk],
                         reason=f"leave {req.uuid}")


def leave_absences(employee: Employee, start: date, end: date) -> list[Any]:
    """Absence source for the attendance engine: approved leave, day by day, with its pay."""
    from fingerprint_attendance.calendar.absences import AbsenceInfo

    result = []
    rows = LeaveRequest.objects.select_related("leave_type").filter(
        employee=employee, status=LeaveRequest.Status.APPROVED, start_date__lte=end,
        end_date__gte=start)
    for req in rows:
        lt = req.leave_type
        share = HALF if req.half_day else Decimal("1")
        credit = _q(lt.pay_percentage / 100 * share)
        for day in counted_dates(employee, lt, max(req.start_date, start),
                                 min(req.end_date, end)):
            result.append(AbsenceInfo(day, type=lt.code, credit=credit, paid=lt.is_paid,
                                      reference=str(req.uuid)[:8], label=lt.name))
    return result


# --------------------------------------------------------------------------- notifications


def _notify(req: LeaveRequest) -> None:
    from apps.notifications.services import Recipient, notify
    from apps.tenants.models import Company

    company = Company.objects.get(pk=req.company_id)
    dates = str(req.start_date) + (f" to {req.end_date}" if req.end_date != req.start_date
                                   else "")
    notify("leave_decision", [Recipient.for_employee(req.employee)],
           {"first_name": req.employee.first_name, "status": req.status, "dates": dates,
            "company": company.name})


# --------------------------------------------------------------------------- starter set

STARTER_TYPES = [
    {"code": "annual", "name": "Annual leave", "entitlement_days": Decimal("15"),
     "carry_forward_max": Decimal("5"), "min_notice_days": 7, "eligible_after_months": 0},
    {"code": "sick", "name": "Sick leave", "entitlement_days": Decimal("10"),
     "requires_document": True, "document_after_days": Decimal("1")},
    {"code": "casual", "name": "Casual leave", "entitlement_days": Decimal("3")},
    {"code": "maternity", "name": "Maternity leave", "entitlement_days": Decimal("84"),
     "day_count": "calendar", "allow_half_day": False, "eligible_genders": ["female"]},
    {"code": "paternity", "name": "Paternity leave", "entitlement_days": Decimal("10"),
     "eligible_genders": ["male"]},
    {"code": "compassionate", "name": "Compassionate leave", "entitlement_days": Decimal("5")},
    {"code": "unpaid", "name": "Unpaid leave", "entitlement_days": None,
     "pay_percentage": Decimal("0")},
]


def seed_starter_types(*, by: Any = None) -> list[LeaveType]:
    """A starting set the company edits to match its own policy (and the law)."""
    created = []
    for i, spec in enumerate(STARTER_TYPES):
        obj, made = LeaveType.objects.get_or_create(code=spec["code"],
                                                    defaults={**spec, "order": i})
        if made:
            created.append(obj)
    if created:
        log_action("leave.types_seeded", actor=by, changes={"codes": [c.code for c in created]})
    return created
