"""Payroll runs: calculate, check, submit for approval, freeze, pay. Plus the starter structure."""

from __future__ import annotations

import csv
import io
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.services import log_action
from apps.configuration import services as config
from apps.core.exceptions import InvalidInput, NotAllowed
from apps.employees.models import BankAccount, Employee
from apps.employees.services import current_assignment
from apps.features import services as features
from apps.rules.formula import FormulaError, validate
from apps.tenants import context

from . import engine
from .models import PayComponent, PayrollLine, PayrollRun, PayVariable

REQUEST_TYPE = "payroll"
ZERO = Decimal("0")
EDITABLE = (PayrollRun.Status.DRAFT, PayrollRun.Status.CALCULATED, PayrollRun.Status.REJECTED)


# --------------------------------------------------------------------------- formulas


def check_formula(source: str, *, own_code: str | None = None) -> None:
    """Syntax and names; raises InvalidInput with the formula error."""
    names = set(engine.catalogue())
    if own_code:
        names.add(own_code)
    try:
        f = validate(source, names)
    except FormulaError as exc:
        raise InvalidInput(str(exc), code="invalid_formula") from None
    if own_code and own_code in f.variables:
        raise InvalidInput(f"{own_code} cannot use itself", code="invalid_formula")


# --------------------------------------------------------------------------- runs


def create_run(year: int, month: int, *, by: Any, pay_group: str = "", name: str = "",
               pay_date: date | None = None) -> PayrollRun:
    features.require("payroll")
    start, end = engine.month_bounds(year, month)
    if pay_date is None:
        day = min(int(config.resolve("payroll.pay_day")), end.day)
        pay_date = start.replace(day=day)
    run = PayrollRun.objects.create(
        name=name or f"{start:%B %Y}" + (f" ({pay_group})" if pay_group else ""),
        period_start=start, period_end=end, pay_date=pay_date, pay_group=pay_group,
        created_by=by)
    log_action("payroll.run_created", actor=by, target=run)
    return run


def eligible_employees(run: PayrollRun) -> list[Employee]:
    qs = Employee.objects.filter(hire_date__lte=run.period_end).filter(
        Q(exit_date__isnull=True) | Q(exit_date__gte=run.period_start)).exclude(
        status=Employee.Status.SUSPENDED).order_by("employee_number")
    people = []
    for e in qs:
        if run.pay_group:
            a = current_assignment(e, run.period_end)
            if not a or a.pay_group != run.pay_group:
                continue
        people.append(e)
    return people


def _attendance_locked(run: PayrollRun) -> bool:
    from fingerprint_attendance.models import AttendancePeriod

    from apps.tenants.models import Company

    owner = str(Company.objects.get(pk=context.require_company_id()).uuid)
    return AttendancePeriod.objects.filter(owner_key=owner, status="locked",
                                           start_date__lte=run.period_start,
                                           end_date__gte=run.period_end).exists()


@transaction.atomic
def calculate(run: PayrollRun, *, by: Any) -> PayrollRun:
    """(Re)build every line. Allowed until the run is submitted."""
    run = PayrollRun.objects.select_for_update().get(pk=run.pk)
    if run.status not in EDITABLE:
        raise NotAllowed(f"A {run.get_status_display().lower()} payroll cannot be recalculated",
                         code="invalid_transition")
    run_warnings: list[dict[str, str]] = []
    if features.is_enabled("attendance") and not _attendance_locked(run):
        if config.resolve("payroll.require_locked_attendance"):
            raise NotAllowed("Lock the attendance period first", code="attendance_not_locked")
        run_warnings.append({"employee": "", "message": "Attendance for this period is not "
                             "locked; figures may still change"})
    run.lines.all().delete()
    structure = engine.Structure.load(run.period_end)
    people = eligible_employees(run)
    ytd = engine.year_to_date([e.pk for e in people], run.period_start)
    elsewhere = set(PayrollLine.objects.filter(
        employee__in=people, run__period_start=run.period_start).exclude(run=run).exclude(
        run__status__in=(PayrollRun.Status.CANCELLED, PayrollRun.Status.REJECTED)).values_list(
        "employee_id", flat=True))
    totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
    counts = Counter()
    for emp in people:
        line = PayrollLine(run=run, employee=emp)
        if emp.pk in elsewhere:
            line.status, line.error = PayrollLine.Status.ERROR, \
                "Already in another payroll for this month"
        else:
            facts = engine.period_facts(emp, run.period_start, run.period_end,
                                        structure=structure, ytd=ytd.get(emp.pk))
            line.inputs = engine.jsonable(facts.inputs)
            for w in facts.warnings:
                run_warnings.append({"employee": emp.employee_number, "message": w})
            if facts.error:
                line.status, line.error = PayrollLine.Status.ERROR, facts.error
            else:
                try:
                    r = engine.evaluate(emp, facts.inputs, structure)
                except FormulaError as exc:
                    line.status, line.error = PayrollLine.Status.ERROR, exc.message
                else:
                    line.values, line.items = engine.jsonable(r.values), r.items
                    line.gross, line.total_deductions = r.gross, r.total_deductions
                    line.net, line.employer_cost = r.net, r.employer_cost
                    for k, v in r.values.items():
                        if isinstance(v, Decimal) and k in structure.all_codes | set(
                                engine.AGGREGATES):
                            totals[k] += v
        line.save()
        counts[line.status] += 1
    run_warnings += pre_payment_checks(run)
    run.snapshot = {**structure.snapshot(), "settings": {
        k: str(config.resolve(k)) for k in ("payroll.divisor_basis", "payroll.fixed_divisor",
                                            "payroll.min_days_for_full_pay")}}
    run.totals = {"employees": counts["ok"], "errors": counts["error"],
                  **{k: str(v) for k, v in sorted(totals.items())}}
    run.warnings = run_warnings
    run.status = PayrollRun.Status.CALCULATED
    run.calculated_at = timezone.now()
    run.save()
    log_action("payroll.calculated", actor=by, target=run,
               changes={"employees": counts["ok"], "errors": counts["error"],
                        "net": run.totals.get("net", "0")})
    return run


def pre_payment_checks(run: PayrollRun) -> list[dict[str, str]]:
    """Things a person should look at before approving: missing bank details, big changes,
    and (with reports.ghost_workers) people paid without attendance or sharing an account."""
    out: list[dict[str, str]] = []
    lines = list(run.lines.filter(status=PayrollLine.Status.OK).select_related("employee"))
    if not lines:
        return out
    ids = [ln.employee_id for ln in lines]
    banks: dict[int, list[BankAccount]] = defaultdict(list)
    for b in BankAccount.objects.filter(employee_id__in=ids):
        banks[b.employee_id].append(b)
    limit = Decimal(str(config.resolve("payroll.change_warning_percent")))
    previous: dict[int, Decimal] = {}
    for emp_id, net in PayrollLine.objects.filter(
            employee_id__in=ids, status="ok", run__status__in=PayrollRun.FINAL,
            run__period_start__lt=run.period_start).order_by(
            "employee_id", "run__period_start").values_list("employee_id", "net"):
        previous[emp_id] = net  # last one wins
    for ln in lines:
        who = ln.employee.employee_number
        if not banks.get(ln.employee_id):
            out.append({"employee": who, "message": "No bank account"})
        before = previous.get(ln.employee_id)
        if before and limit and abs(ln.net - before) / before * 100 > limit:
            out.append({"employee": who, "message": f"Net pay changed from {before} to "
                        f"{ln.net}"})
    if features.is_enabled("reports.ghost_workers"):
        if features.is_enabled("attendance"):
            for ln in lines:
                if Decimal(ln.inputs.get("attendance_credit", "0")) == 0 and \
                        Decimal(ln.inputs.get("expected_days", "0")) > 0:
                    out.append({"employee": ln.employee.employee_number,
                                "message": "Paid with no attendance this month"})
        owners: dict[str, list[str]] = defaultdict(list)
        for emp_id, accounts in banks.items():
            for b in accounts:
                owners[f"{b.bank_code}:{b.account_number}"].append(emp_id)
        numbers = {ln.employee_id: ln.employee.employee_number for ln in lines}
        for holders in owners.values():
            if len(set(holders)) > 1:
                names = ", ".join(sorted(numbers[h] for h in set(holders)))
                out.append({"employee": names, "message": "Share one bank account"})
    return out


@transaction.atomic
def exclude_line(line: PayrollLine, *, by: Any, reason: str, include: bool = False) -> None:
    if line.run.status not in EDITABLE:
        raise NotAllowed("This payroll can no longer change", code="invalid_transition")
    if not include and not reason.strip():
        raise InvalidInput("Give a reason", code="reason_required")
    line.status = PayrollLine.Status.OK if include else PayrollLine.Status.EXCLUDED
    line.error = "" if include else f"Excluded: {reason}"
    if include and not line.items and not line.values:
        raise NotAllowed("Recalculate the payroll to include this person", code="recalculate")
    line.save(update_fields=["status", "error", "updated_at"])
    log_action("payroll.line_excluded" if not include else "payroll.line_included", actor=by,
               target=line.run, changes={"employee": line.employee.employee_number,
                                         "reason": reason})


@transaction.atomic
def submit(run: PayrollRun, *, by: Any) -> PayrollRun:
    from apps.approvals import services as approvals

    run = PayrollRun.objects.select_for_update().get(pk=run.pk)
    if run.status != PayrollRun.Status.CALCULATED:
        raise NotAllowed("Calculate the payroll first", code="invalid_transition")
    errors = run.lines.filter(status=PayrollLine.Status.ERROR).count()
    if errors:
        raise NotAllowed(f"{errors} employee(s) need attention; fix or exclude them",
                         code="lines_need_attention", details={"errors": errors})
    net = sum((ln.net for ln in run.lines.filter(status="ok")), ZERO)
    run.status = PayrollRun.Status.SUBMITTED
    run.save(update_fields=["status", "updated_at"])
    approval = approvals.submit(run, REQUEST_TYPE, by=by, amount=net,
                                title=f"Payroll {run.name}: ₦{net:,.2f} for "
                                f"{run.lines.filter(status='ok').count()} people")
    run.approval_request = approval
    run.save(update_fields=["approval_request", "updated_at"])
    log_action("payroll.submitted", actor=by, target=run, changes={"net": net})
    if approval.status != approval.Status.PENDING:
        apply_decision(run, approval.status)
    return run


def apply_decision(run: PayrollRun, status: str) -> None:
    run = PayrollRun.objects.get(pk=run.pk)
    if run.status != PayrollRun.Status.SUBMITTED:
        return
    if status == "approved":
        run.status, run.approved_at = PayrollRun.Status.APPROVED, timezone.now()
        run.save(update_fields=["status", "approved_at", "updated_at"])
        prefix = f"{run.period_start:%Y%m}-{run.uuid.hex[:4].upper()}"
        lines = list(run.lines.filter(status="ok").select_related("employee"))
        for ln in lines:
            ln.payslip_number = f"{prefix}-{ln.employee.employee_number}"
            ln.save(update_fields=["payslip_number", "updated_at"])
        if features.is_enabled("payroll.payslips"):
            _notify_payslips(run, lines)
    elif status == "rejected":
        run.status = PayrollRun.Status.REJECTED
        run.save(update_fields=["status", "updated_at"])
    elif status == "cancelled":
        run.status = PayrollRun.Status.CALCULATED
        run.save(update_fields=["status", "updated_at"])


def on_approval_decided(sender: Any, request: Any, status: str, **kwargs: Any) -> None:
    if request.request_type != REQUEST_TYPE:
        return
    with context.tenant_context(request.company_id):
        run = PayrollRun.objects.filter(pk=request.object_id).first()
        if run is not None:
            apply_decision(run, status)


@transaction.atomic
def cancel(run: PayrollRun, *, by: Any, note: str = "") -> PayrollRun:
    run = PayrollRun.objects.select_for_update().get(pk=run.pk)
    if run.status in PayrollRun.FINAL or run.status == PayrollRun.Status.CANCELLED:
        raise NotAllowed("An approved payroll cannot be cancelled; correct it in a later "
                         "payroll", code="invalid_transition")
    if run.status == PayrollRun.Status.SUBMITTED and run.approval_request:
        a = run.approval_request
        a.status, a.current_step, a.decided_at = a.Status.CANCELLED, None, timezone.now()
        a.save(update_fields=["status", "current_step", "decided_at", "updated_at"])
        a.actions.create(step_order=None, action="cancel", actor=by, note=note)
    run.status = PayrollRun.Status.CANCELLED
    run.note = note
    run.save(update_fields=["status", "note", "updated_at"])
    log_action("payroll.cancelled", actor=by, target=run, changes={"note": note})
    return run


@transaction.atomic
def mark_paid(run: PayrollRun, *, by: Any, reference: str) -> PayrollRun:
    """Record that the company has paid an approved payroll (e.g. uploaded the bank file)."""
    run = PayrollRun.objects.select_for_update().get(pk=run.pk)
    if run.status != PayrollRun.Status.APPROVED:
        raise NotAllowed("Only an approved payroll can be marked paid", code="invalid_transition")
    if not reference.strip():
        raise InvalidInput("Give the payment reference", code="reference_required")
    run.status = PayrollRun.Status.PAID
    run.note = (run.note + "\n" if run.note else "") + f"Paid: {reference}"
    run.save(update_fields=["status", "note", "updated_at"])
    log_action("payroll.paid", actor=by, target=run, changes={"reference": reference})
    return run


def _notify_payslips(run: PayrollRun, lines: list[PayrollLine]) -> None:
    from apps.notifications.services import Recipient, notify
    from apps.tenants.models import Company

    company = Company.objects.get(pk=run.company_id)
    period = f"{run.period_start:%B %Y}"
    for ln in lines:
        notify("payslip_ready", [Recipient.for_employee(ln.employee)],
               {"first_name": ln.employee.first_name, "period": period,
                "company": company.name})


# --------------------------------------------------------------------------- schedules


def schedule_csv(run: PayrollRun, components: list[str], fields: list[str]) -> str:
    """A remittance schedule: one row per person with chosen fields and component amounts.
    Fields: ``state`` (work location's state), ``location``, ``department``, or
    ``custom:<key>`` (e.g. custom:tax_id, custom:pfa, custom:rsa_pin)."""
    if run.status not in PayrollRun.FINAL:
        raise NotAllowed("Schedules are for approved payrolls", code="not_approved")
    known = set(PayComponent.objects.values_list("code", flat=True)) | set(engine.AGGREGATES)
    unknown = [c for c in components if c not in known]
    if unknown or not components:
        raise InvalidInput(f"Unknown components: {', '.join(unknown) or 'none given'}",
                           code="unknown_component")
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["employee_number", "name", *fields, *components, "total"])
    totals = defaultdict(lambda: ZERO)
    rows = []
    for ln in run.lines.filter(status="ok").select_related("employee"):
        a = current_assignment(ln.employee, run.period_end)
        extra = []
        for f in fields:
            if f == "state":
                extra.append(a.location.state if a and a.location else "")
            elif f == "location":
                extra.append(a.location.name if a and a.location else "")
            elif f == "department":
                extra.append(a.department.name if a and a.department else "")
            elif f.startswith("custom:"):
                extra.append(ln.employee.custom_fields.get(f[7:], ""))
            else:
                raise InvalidInput(f"Unknown field {f!r}", code="unknown_field")
        amounts = [Decimal(ln.values.get(c, "0")) for c in components]
        if not any(amounts):
            continue
        for c, v in zip(components, amounts, strict=True):
            totals[c] += v
        rows.append([ln.employee.employee_number, ln.employee.full_name, *extra,
                     *[str(v) for v in amounts], str(sum(amounts, ZERO))])
    rows.sort(key=lambda r: tuple(str(x) for x in r[2:2 + len(fields)]) + (r[0],))
    w.writerows(rows)
    w.writerow(["TOTAL", "", *[""] * len(fields), *[str(totals[c]) for c in components],
                str(sum(totals.values(), ZERO))])
    return out.getvalue()


# --------------------------------------------------------------------------- starter set

STARTER_VARIABLES = [
    ("annual_rent", "Annual rent paid", "standing", "For rent relief; needs proof of rent"),
    ("bonus", "Bonus", "period", ""),
    ("arrears", "Arrears", "period", "Pay owed from earlier months"),
    ("salary_advance", "Salary advance recovery", "period", ""),
    ("other_deduction", "Other deduction", "period", ""),
]

EARNED = ("if(is_daily, daily_rate * payable_days, "
          "if(min_days_for_full_pay > 0 and payable_days >= min_days_for_full_pay, "
          "monthly_salary * service_ratio, "
          "max(0, monthly_salary * service_ratio - monthly_salary / divisor * missed_days)))")

STARTER_COMPONENTS = [
    # code, name, kind, formula, tags, active, show
    ("earned_pay", "Pay earned this month", "info", EARNED, [], True, False),
    ("hourly_rate", "Hourly rate", "info", "if(is_daily, daily_rate, monthly_salary / divisor) / 8",
     [], True, False),
    ("basic", "Basic salary", "earning", "earned_pay * 0.5", ["pensionable"], True, True),
    ("housing", "Housing allowance", "earning", "earned_pay * 0.25", ["pensionable"], True,
     True),
    ("transport", "Transport allowance", "earning", "earned_pay * 0.15", ["pensionable"], True,
     True),
    ("other_allowance", "Other allowances", "earning",
     "earned_pay - basic - housing - transport", [], True, True),
    ("overtime", "Overtime", "earning",
     "hourly_rate * (1.5 * overtime_hours + 2 * overtime_rest_day_hours "
     "+ 2 * overtime_holiday_hours)", [], True, True),
    ("bonus_pay", "Bonus", "earning", "bonus", [], True, True),
    ("arrears_pay", "Arrears", "earning", "arrears", [], True, True),
    ("pension", "Pension (employee 8%)", "deduction", "tag_pensionable * 0.08", [], True, True),
    ("nhf", "National Housing Fund (2.5%)", "deduction", "basic * 0.025", [], False, True),
    ("rent_relief", "Rent relief (monthly)", "info",
     "min(annual_rent * rent_relief_rate, rent_relief_cap) / 12", [], True, False),
    ("taxable_income", "Taxable income", "info",
     "max(0, gross - pension - nhf - rent_relief)", [], True, False),
    ("paye", "PAYE tax", "deduction",
     "if(gross <= minimum_wage_monthly, 0, max(0, progressive((ytd_taxable_income + "
     "taxable_income) * 12 / month_of_year, paye_bands) * month_of_year / 12 - ytd_paye))",
     [], True, True),
    ("salary_advance_recovery", "Salary advance", "deduction", "salary_advance", [], True, True),
    ("other_deductions", "Other deductions", "deduction", "other_deduction", [], True, True),
    ("employer_pension", "Pension (employer 10%)", "employer", "tag_pensionable * 0.10", [],
     True, False),
    ("nsitf", "NSITF (employer 1%)", "employer", "gross * 0.01", [], True, False),
]


@transaction.atomic
def seed_starter_structure(*, by: Any = None) -> dict[str, list[str]]:
    """An editable starting structure (Nigerian conventions, Nigeria Tax Act 2025 PAYE,
    cumulative method). Every rate is the company's to change; have a payroll or tax
    professional check it before the first live payroll."""
    made: dict[str, list[str]] = {"variables": [], "components": []}
    for code, name, kind, desc in STARTER_VARIABLES:
        _, created = PayVariable.objects.get_or_create(
            code=code, defaults={"name": name, "kind": kind, "description": desc})
        if created:
            made["variables"].append(code)
    for i, (code, name, kind, formula, tags, active, show) in enumerate(STARTER_COMPONENTS):
        _, created = PayComponent.objects.get_or_create(
            code=code, defaults={"name": name, "kind": kind, "formula": formula, "tags": tags,
                                 "is_active": active, "show_on_payslip": show,
                                 "order": (i + 1) * 10})
        if created:
            made["components"].append(code)
    log_action("payroll.structure_seeded", actor=by, changes=made)
    return made
