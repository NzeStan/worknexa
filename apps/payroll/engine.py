"""Works out one person's pay for one month from the company's own components.

Inputs come from the pay record, the calendar, attendance (when on), leave (when on), payroll
inputs, statutory tables (settings) and year-to-date totals of approved payrolls. Components
are evaluated in dependency order; every money amount is rounded to the kobo as soon as it is
worked out, and totals are sums of those rounded amounts, so a payslip always adds up.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from apps.configuration import services as config
from apps.employees.models import Employee
from apps.employees.services import current_assignment
from apps.employees.services import setting as employee_setting
from apps.features import services as features
from apps.rules.formula import Formula, FormulaError, dependency_order, to_value

from .models import (
    EmployeePay,
    PayComponent,
    PayComponentRule,
    PayrollInput,
    PayrollLine,
    PayrollRun,
    PayVariable,
)

ZERO = Decimal("0")
CENT = Decimal("0.01")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
AGGREGATES = ("gross", "total_deductions", "net", "employer_cost")
STATUTORY = ("paye_bands", "rent_relief_rate", "rent_relief_cap", "minimum_wage_monthly")

#: inputs WorkNexa provides to every formula, with what they mean
BASE_INPUTS: dict[str, str] = {
    "is_daily": "true for daily-rate staff",
    "monthly_salary": "monthly salary from the pay record (0 for daily-rate staff)",
    "daily_rate": "daily rate from the pay record (0 for monthly staff)",
    "calendar_days": "days in the month",
    "working_days": "working days in the month (the person's working week, less public "
                    "holidays)",
    "expected_days": "working days in the month while employed",
    "service_ratio": "expected_days / working_days (part months for joiners and leavers)",
    "divisor": "days a monthly salary is divided by (setting payroll.divisor_basis)",
    "min_days_for_full_pay": "setting payroll.min_days_for_full_pay (0 = none)",
    "attendance_credit": "attendance credit for the month, rest days included",
    "payable_days": "days earned: attendance credit (working days only for monthly staff), or "
                    "expected days less unpaid leave when attendance is off",
    "missed_days": "expected_days - payable_days, never below 0",
    "paid_leave_days": "approved leave days with pay",
    "unpaid_leave_days": "approved leave days without pay (half pay counts half)",
    "overtime_hours": "overtime hours on working days",
    "overtime_rest_day_hours": "overtime hours on rest days",
    "overtime_holiday_hours": "overtime hours on public holidays",
    "late_minutes": "minutes late in the month",
    "month_of_year": "1 for January ... 12 for December (the tax year is the calendar year)",
}


def _q(v: Decimal) -> Decimal:
    return v.quantize(CENT, rounding=ROUND_HALF_UP)


def month_bounds(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def _dates(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def working_dates(employee: Employee, start: date, end: date) -> list[date]:
    from apps.leave.services import public_holidays

    week = set(employee_setting("company.working_days", employee, on=start))
    holidays = public_holidays(start, end)
    return [d for d in _dates(start, end) if WEEKDAYS[d.weekday()] in week and d not in holidays]


# --------------------------------------------------------------------------- the structure


@dataclass
class Structure:
    """The company's components, rules and variables in force for a month (loaded once)."""

    components: list[PayComponent]
    rules: dict[int, list[PayComponentRule]]
    variables: dict[str, PayVariable]
    on: date
    all_codes: set[str] = field(default_factory=set)
    all_tags: set[str] = field(default_factory=set)

    @classmethod
    def load(cls, on: date) -> Structure:
        comps = [c for c in PayComponent.objects.filter(is_active=True)
                 if (c.effective_from is None or c.effective_from <= on)
                 and (c.effective_to is None or c.effective_to >= on)]
        rules: dict[int, list[PayComponentRule]] = defaultdict(list)
        for r in PayComponentRule.objects.filter(effective_from__lte=on).order_by(
                "-effective_from"):
            rules[r.component_id].append(r)
        variables = {v.code: v for v in PayVariable.objects.all()}
        everything = list(PayComponent.objects.values_list("code", "tags"))
        return cls(comps, rules, variables, on, {c for c, _ in everything},
                   {f"tag_{t}" for _, ts in everything for t in ts})

    def snapshot(self) -> dict[str, Any]:
        return {
            "components": [{"code": c.code, "name": c.name, "kind": c.kind, "formula": c.formula,
                            "tags": c.tags, "applies_to": c.applies_to} for c in self.components],
            "rules": [{"component": r.component.code, "scope": r.scope, "scope_ref": r.scope_ref,
                       "formula": r.formula, "effective_from": str(r.effective_from)}
                      for rs in self.rules.values() for r in rs],
            "variables": {k: {"kind": v.kind, "default": str(v.default)}
                          for k, v in self.variables.items()},
        }

    def formula_for(self, comp: PayComponent, employee: Employee, groups: list[str]) -> str:
        rules = self.rules.get(comp.pk, [])
        for r in rules:
            if r.scope == "employee" and r.scope_ref == str(employee.uuid):
                return r.formula
        for ref in groups:
            for r in rules:
                if r.scope == "group" and r.scope_ref == ref:
                    return r.formula
        return comp.formula


def catalogue(structure: Structure | None = None) -> dict[str, str]:
    """Every name a formula may use, with a description."""
    names = dict(BASE_INPUTS)
    for key in STATUTORY:
        names[key] = config.settings_registry.get(f"statutory.{key}").label
    variables = PayVariable.objects.all() if structure is None else structure.variables.values()
    for v in variables:
        names[v.code] = f"{v.name} ({v.get_kind_display().lower()})"
    for c in PayComponent.objects.all():
        names[c.code] = c.name
        names[f"ytd_{c.code}"] = f"{c.name}, approved payrolls earlier this year"
        for tag in c.tags:
            names[f"tag_{tag}"] = f"sum of lines tagged {tag}"
    for a in AGGREGATES:
        names[a] = a.replace("_", " ")
        names[f"ytd_{a}"] = f"{a.replace('_', ' ')}, approved payrolls earlier this year"
    return names


# --------------------------------------------------------------------------- facts


@dataclass
class Facts:
    inputs: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    error: str = ""


def _attendance(employee: Employee, expected: list[date], start: date, end: date,
                daily: bool) -> dict[str, Any] | None:
    from fingerprint_attendance.models import AttendanceDay, Enrollee

    enrollee = Enrollee.objects.filter(employee__employee_id=employee.pk).first()
    if enrollee is None:
        return None
    expected_set = set(expected)
    credit = credit_expected = ZERO
    ot = ot_rest = ot_hol = late = 0
    seen = set()
    for day in AttendanceDay.objects.filter(enrollee=enrollee, work_date__range=(start, end)):
        c = day.credit or ZERO
        credit += c
        if day.work_date in expected_set:
            credit_expected += c
            seen.add(day.work_date)
        ot += day.overtime_minutes or 0
        ot_rest += day.overtime_rest_day_minutes or 0
        ot_hol += day.overtime_holiday_minutes or 0
        late += day.late_minutes or 0
    return {"attendance_credit": credit,
            "payable_days": credit if daily else credit_expected,
            "overtime_hours": Decimal(ot) / 60, "overtime_rest_day_hours": Decimal(ot_rest) / 60,
            "overtime_holiday_hours": Decimal(ot_hol) / 60, "late_minutes": Decimal(late),
            "_missing": len(expected_set - seen)}


def _leave(employee: Employee, expected: list[date], start: date, end: date) -> tuple[Decimal,
                                                                                        Decimal]:
    if not features.is_enabled("leave"):
        return ZERO, ZERO
    from apps.leave.services import leave_absences

    wanted = set(expected)
    paid = unpaid = ZERO
    for a in leave_absences(employee, start, end):
        if a.date in wanted:
            paid += a.effective_credit
            unpaid += 1 - a.effective_credit
    return paid, unpaid


def period_facts(employee: Employee, start: date, end: date, *, structure: Structure,
                 as_of: date | None = None, ytd: dict[str, Decimal] | None = None) -> Facts:
    facts = Facts()
    pay = (EmployeePay.objects.filter(employee=employee, effective_from__lte=end)
           .order_by("-effective_from").first())
    if pay is None:
        facts.error = "No pay record for this period"
        return facts
    daily = pay.basis == EmployeePay.Basis.DAILY
    cut = min(end, as_of) if as_of else end
    all_working = working_dates(employee, start, end)
    first = max(start, employee.hire_date)
    last = min(cut, employee.exit_date) if employee.exit_date else cut
    expected = [d for d in all_working if first <= d <= last]
    basis = employee_setting("payroll.divisor_basis", employee, on=end)
    divisor = {"working_days": Decimal(len(all_working)),
               "calendar_days": Decimal((end - start).days + 1),
               "fixed": Decimal(employee_setting("payroll.fixed_divisor", employee, on=end))
               }[basis]
    min_days = employee_setting("payroll.min_days_for_full_pay", employee, on=end)
    paid_leave, unpaid_leave = _leave(employee, expected, start, last)
    i: dict[str, Any] = {
        "is_daily": daily,
        "monthly_salary": ZERO if daily else pay.amount,
        "daily_rate": pay.amount if daily else ZERO,
        "calendar_days": Decimal((end - start).days + 1),
        "working_days": Decimal(len(all_working)),
        "expected_days": Decimal(len(expected)),
        "service_ratio": (Decimal(len(expected)) / len(all_working)) if all_working else ZERO,
        "divisor": divisor or Decimal(1),
        "min_days_for_full_pay": Decimal(min_days or 0),
        "paid_leave_days": paid_leave,
        "unpaid_leave_days": unpaid_leave,
        "attendance_credit": ZERO, "overtime_hours": ZERO, "overtime_rest_day_hours": ZERO,
        "overtime_holiday_hours": ZERO, "late_minutes": ZERO,
        "month_of_year": Decimal(start.month),
    }
    att = _attendance(employee, expected, start, last, daily) \
        if features.is_enabled("attendance") and expected else None
    if att is not None:
        missing = att.pop("_missing")
        if missing:
            facts.warnings.append(f"{missing} working day(s) have no attendance record")
        i.update(att)
    else:
        if features.is_enabled("attendance"):
            facts.warnings.append("Not enrolled in attendance: paid for expected days less "
                                  "unpaid leave")
        i["payable_days"] = Decimal(len(expected)) - unpaid_leave
        i["attendance_credit"] = i["payable_days"]
    i["missed_days"] = max(ZERO, i["expected_days"] - i["payable_days"])
    assignment = current_assignment(employee, end)
    groups = assignment.groups() if assignment else []
    for key in STATUTORY:
        i[key] = config.resolve(f"statutory.{key}", company=employee.company_id, on=end,
                                groups=groups, employee=employee)
    period_values = {p.variable.code: p.amount for p in PayrollInput.objects.filter(
        employee=employee, period_start=start).select_related("variable")}
    for code, var in structure.variables.items():
        if var.kind == PayVariable.Kind.STANDING:
            raw = pay.values.get(code, var.default)
        else:
            raw = period_values.get(code, var.default)
        i[code] = to_value(raw)
    for code in structure.all_codes | set(AGGREGATES):
        i[f"ytd_{code}"] = (ytd or {}).get(code, ZERO)
    i["_groups"] = groups
    facts.inputs = i
    return facts


# --------------------------------------------------------------------------- evaluation


@dataclass
class Result:
    values: dict[str, Any]
    items: list[dict[str, Any]]
    gross: Decimal
    total_deductions: Decimal
    net: Decimal
    employer_cost: Decimal


def evaluate(employee: Employee, inputs: dict[str, Any], structure: Structure) -> Result:
    """Run the company's components for one person. Raises FormulaError with a clear message."""
    groups = inputs.get("_groups", [])
    known = {k: to_value(v) for k, v in inputs.items() if not k.startswith("_")}
    applicable, formulas = [], {}
    for comp in structure.components:
        if comp.applies_to and not set(comp.applies_to) & set(groups):
            continue
        applicable.append(comp)
        formulas[comp.code] = Formula(structure.formula_for(comp, employee, groups))
    by_kind: dict[str, list[str]] = defaultdict(list)
    tags: dict[str, list[str]] = defaultdict(list)
    for comp in applicable:
        by_kind[comp.kind].append(comp.code)
        for tag in comp.tags:
            tags[f"tag_{tag}"].append(comp.code)

    def total(codes: list[str]) -> str:
        return " + ".join(codes) or "0"

    formulas["gross"] = Formula(total(by_kind["earning"]))
    formulas["total_deductions"] = Formula(total(by_kind["deduction"]))
    formulas["net"] = Formula("gross - total_deductions")
    formulas["employer_cost"] = Formula("gross + " + total(by_kind["employer"]))
    for tag, codes in tags.items():
        formulas[tag] = Formula(total(codes))
    for code in (structure.all_codes | structure.all_tags) - set(formulas):
        known.setdefault(code, ZERO)  # switched off, or not for this person
    for name, f in formulas.items():
        unknown = f.variables - set(known) - set(formulas)
        if unknown:
            raise FormulaError(f"{name}: unknown name(s) {', '.join(sorted(unknown))}")
    money = {c.code for c in applicable if c.is_money} | set(AGGREGATES) | set(tags)
    values = dict(known)
    computed: dict[str, Any] = {}
    for name in dependency_order({k: f.variables for k, f in formulas.items()}):
        try:
            v = formulas[name].evaluate(values)
        except FormulaError as exc:
            raise FormulaError(f"{name}: {exc.message}", exc.position) from None
        if name in money:
            if isinstance(v, bool) or not isinstance(v, Decimal):
                raise FormulaError(f"{name}: must give an amount, not {v!r}")
            v = _q(v)
        values[name] = computed[name] = v
    for comp in applicable:
        if comp.is_money and computed[comp.code] < 0:
            raise FormulaError(f"{comp.code} is negative ({computed[comp.code]}); use a "
                               "deduction instead")
    if computed["net"] < 0:
        raise FormulaError(f"Net pay is below zero ({computed['net']})")
    items = [{"code": c.code, "name": c.name, "kind": c.kind, "amount": str(computed[c.code])}
             for c in applicable
             if c.is_money and c.show_on_payslip and (computed[c.code] != 0 or c.show_if_zero)]
    return Result(computed, items, computed["gross"], computed["total_deductions"],
                  computed["net"], computed["employer_cost"])


def jsonable(values: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in values.items():
        if k.startswith("_"):
            continue
        out[k] = str(v) if isinstance(v, Decimal) else v
    return out


# --------------------------------------------------------------------------- year to date


def year_to_date(employee_ids: list[int], before: date) -> dict[int, dict[str, Decimal]]:
    """Totals of every value in approved payrolls earlier in the same calendar year."""
    totals: dict[int, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
    lines = PayrollLine.objects.filter(
        employee_id__in=employee_ids, status=PayrollLine.Status.OK,
        run__status__in=PayrollRun.FINAL, run__period_start__year=before.year,
        run__period_start__lt=before).values_list("employee_id", "values")
    for emp_id, values in lines:
        for k, v in values.items():
            if isinstance(v, str):
                try:
                    totals[emp_id][k] += Decimal(v)
                except ArithmeticError:
                    continue
    return totals


def preview(employee: Employee, year: int, month: int, *, as_of: date | None = None
            ) -> dict[str, Any]:
    """A person's pay for a month without saving anything (or earned so far, with as_of)."""
    start, end = month_bounds(year, month)
    structure = Structure.load(end)
    ytd = year_to_date([employee.pk], start).get(employee.pk, {})
    facts = period_facts(employee, start, end, structure=structure, as_of=as_of, ytd=ytd)
    out: dict[str, Any] = {"employee": str(employee.uuid), "period_start": start,
                           "period_end": end, "as_of": as_of, "warnings": facts.warnings}
    if facts.error:
        return {**out, "error": facts.error}
    try:
        r = evaluate(employee, facts.inputs, structure)
    except FormulaError as exc:
        return {**out, "error": exc.message, "inputs": jsonable(facts.inputs)}
    return {**out, "gross": str(r.gross), "total_deductions": str(r.total_deductions),
            "net": str(r.net), "employer_cost": str(r.employer_cost), "items": r.items,
            "inputs": jsonable(facts.inputs), "values": jsonable(r.values)}
