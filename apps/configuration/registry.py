"""Every configurable setting, declared in code with its type, default and allowed scopes.

A setting's *value* lives in the database and is resolved through layers (see services.py):

    employee  >  employee group(s)  >  company  >  industry template  >  platform  >  default

Each layer holds dated versions, so a change applies "from" a date and never rewrites history.
To add a setting: register it here (or in the owning app's ``settings_registry.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from decimal import Decimal, InvalidOperation
from typing import Any

from apps.core.exceptions import InvalidInput
from apps.core.registry import Registry

COMPANY, GROUP, EMPLOYEE = "company", "group", "employee"
ALL_SCOPES = (COMPANY, GROUP, EMPLOYEE)

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
CHANNELS = ("email", "in_app", "sms", "whatsapp")


@dataclass(frozen=True)
class SettingDef:
    key: str
    label: str
    type: str  # int | decimal | bool | str | choice | time | list | json
    default: Any
    description: str = ""
    category: str = "general"
    choices: tuple[str, ...] = ()
    minimum: Any = None
    maximum: Any = None
    nullable: bool = False
    scopes: tuple[str, ...] = (COMPANY,)
    feature: str | None = None  # only meaningful while this feature is on

    def clean(self, value: Any) -> Any:
        """Validate and normalise to a JSON-storable value."""
        if value is None:
            if self.nullable:
                return None
            raise InvalidInput(f"{self.label} cannot be empty", code="required",
                               details={"key": self.key})
        try:
            cleaned = _CLEANERS[self.type](self, value)
        except (TypeError, ValueError, InvalidOperation) as exc:
            raise InvalidInput(f"{self.label}: {exc}", code="invalid_value",
                               details={"key": self.key}) from exc
        return cleaned

    def parse(self, stored: Any) -> Any:
        """Turn a stored JSON value back into a Python value."""
        if stored is None:
            return None
        if self.type == "decimal":
            return Decimal(str(stored))
        if self.type == "time":
            return time.fromisoformat(stored)
        return stored


def _bounds(d: SettingDef, v: Any) -> Any:
    if d.minimum is not None and v < d.minimum:
        raise ValueError(f"must be at least {d.minimum}")
    if d.maximum is not None and v > d.maximum:
        raise ValueError(f"must be at most {d.maximum}")
    return v


def _int(d: SettingDef, v: Any) -> int:
    if isinstance(v, bool):
        raise ValueError("must be a whole number")
    iv = int(v)
    if str(v).strip() not in (str(iv), f"{iv}.0") and not isinstance(v, int):
        raise ValueError("must be a whole number")
    return _bounds(d, iv)


def _decimal(d: SettingDef, v: Any) -> str:
    if isinstance(v, bool):
        raise ValueError("must be a number")
    dv = Decimal(str(v))
    if not dv.is_finite():
        raise ValueError("must be a finite number")
    _bounds(d, dv)
    return str(dv)


def _bool(d: SettingDef, v: Any) -> bool:
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("true", "yes", "1", "on"):
        return True
    if s in ("false", "no", "0", "off"):
        return False
    raise ValueError("must be true or false")


def _str(d: SettingDef, v: Any) -> str:
    s = str(v).strip()
    if d.maximum is not None and len(s) > d.maximum:
        raise ValueError(f"must be at most {d.maximum} characters")
    return s


def _choice(d: SettingDef, v: Any) -> str:
    s = str(v).strip()
    if s not in d.choices:
        raise ValueError(f"must be one of {', '.join(d.choices)}")
    return s


def _time(d: SettingDef, v: Any) -> str:
    t = v if isinstance(v, time) else time.fromisoformat(str(v).strip())
    return t.isoformat(timespec="minutes")


def _list(d: SettingDef, v: Any) -> list[str]:
    if isinstance(v, str):
        v = [p.strip() for p in v.split(",") if p.strip()]
    if not isinstance(v, (list, tuple)):
        raise ValueError("must be a list")
    items = [str(x).strip() for x in v]
    if d.choices:
        bad = [x for x in items if x not in d.choices]
        if bad:
            raise ValueError(f"unknown values {bad}; allowed: {', '.join(d.choices)}")
    return list(dict.fromkeys(items))


def _json(d: SettingDef, v: Any) -> Any:
    if not isinstance(v, (dict, list)):
        raise ValueError("must be an object or list")
    return v


_CLEANERS = {"int": _int, "decimal": _decimal, "bool": _bool, "str": _str, "choice": _choice,
             "time": _time, "list": _list, "json": _json}

settings_registry: Registry[SettingDef] = Registry("settings")


def register(*defs: SettingDef) -> None:
    for d in defs:
        if d.type not in _CLEANERS:
            raise ValueError(f"{d.key}: unknown type {d.type}")
        if d.default is not None or not d.nullable:
            d.clean(d.default)  # defaults must be valid
        settings_registry.register(d.key, d)


register(
    # ---- company calendar
    SettingDef("company.working_days", "Working days", "list", ["mon", "tue", "wed", "thu", "fri"],
               "Days normally worked.", "calendar", choices=WEEKDAYS,
               scopes=(COMPANY, GROUP, EMPLOYEE)),
    SettingDef("company.week_starts_on", "Week starts on", "choice", "mon", category="calendar",
               choices=WEEKDAYS),
    # ---- attendance: grace, rounding, breaks, credit (1 / 0.5 / 0) and overtime rules live in
    # the attendance engine's own dated policies (/api/attendance/v1/attendance-policies/),
    # per company, shift or pay group, so they are not duplicated here.
    # ---- payroll
    SettingDef("payroll.divisor_basis", "Daily-rate divisor", "choice", "working_days",
               "How a monthly salary is divided into a daily amount for part months and "
               "deductions.", "payroll", choices=("working_days", "calendar_days", "fixed"),
               scopes=(COMPANY, GROUP), feature="payroll"),
    SettingDef("payroll.fixed_divisor", "Fixed divisor (days)", "int", 22, category="payroll",
               minimum=1, maximum=31, scopes=(COMPANY, GROUP), feature="payroll"),
    SettingDef("payroll.min_days_for_full_pay", "Minimum days for full pay", "int", None,
               "Leave empty for no minimum.", "payroll", minimum=0, maximum=31, nullable=True,
               scopes=(COMPANY, GROUP), feature="payroll"),
    SettingDef("payroll.require_locked_attendance", "Attendance must be locked first", "bool",
               False, "Refuse to calculate payroll until the attendance period is locked.",
               "payroll", feature="payroll"),
    SettingDef("payroll.change_warning_percent", "Warn when net pay changes by more than (%)",
               "decimal", "30", "Flags unusual changes against the last approved payroll.",
               "payroll", minimum=0, feature="payroll"),
    SettingDef("payroll.payslip_footer", "Payslip footer", "str", "", category="payroll",
               feature="payroll"),
    # ---- payments
    SettingDef("payments.narration", "Payment narration", "str", "Salary {period}",
               "What employees see on their bank statement. {period} = e.g. Mar 2026, "
               "{company} = company name.", "payments", feature="payroll"),
    # ---- employee portal
    SettingDef("portal.self_editable_fields", "Details employees may change", "list",
               ["phone"], "Custom fields marked 'editable by employee' are always allowed.",
               "portal", choices=("phone", "email", "other_names"), feature="portal"),
    SettingDef("portal.profile_changes_need_approval", "Profile changes need approval",
               "bool", True, "Bank account changes always need an approval chain.", "portal",
               feature="portal"),
    # ---- grievances
    SettingDef("grievances.response_days", "Respond to grievances within (days)", "int", 5,
               category="grievances", minimum=1, maximum=90, feature="portal.grievances"),
    SettingDef("grievances.allow_anonymous", "Allow anonymous grievances", "bool", True,
               category="grievances", feature="portal.grievances"),
    # ---- statutory tables: platform values dated by law, overridable per company (or group)
    # Each is available to pay formulas by the name after "statutory.". PAYE method
    # (cumulative or not) is the company's PAYE formula, not a setting.
    SettingDef("statutory.paye_bands", "PAYE bands (annual)", "json",
               [[800000, 0], [2200000, 0.15], [9000000, 0.18], [13000000, 0.21],
                [25000000, 0.23], [None, 0.25]],
               "Nigeria Tax Act 2025, First Schedule, from 1 January 2026: [[width, rate], ...]; "
               "a null width is the rest.", "statutory", scopes=(COMPANY, GROUP),
               feature="payroll"),
    SettingDef("statutory.rent_relief_rate", "Rent relief rate", "decimal", "0.20",
               "Share of annual rent deductible (Nigeria Tax Act 2025, s.30).", "statutory",
               minimum=0, maximum=1, feature="payroll"),
    SettingDef("statutory.rent_relief_cap", "Rent relief cap (annual)", "decimal", "500000",
               "", "statutory", minimum=0, feature="payroll"),
    SettingDef("statutory.minimum_wage_monthly", "National minimum wage (monthly)", "decimal",
               "70000", "Employees earning no more than this pay no PAYE.", "statutory",
               minimum=0, feature="payroll"),
    SettingDef("payroll.pay_day", "Pay day of month", "int", 25, category="payroll",
               minimum=1, maximum=31, scopes=(COMPANY, GROUP), feature="payroll"),
    # ---- leave (per-type rules such as documents, notice and pay live on each leave type)
    SettingDef("leave.year_start_month", "Leave year starts in month", "int", 1,
               "1 = January. Balances, accrual and carry-forward follow this year.", "leave",
               minimum=1, maximum=12, feature="leave"),
    SettingDef("leave.prorate_new_joiners", "Pro-rate new joiners", "bool", True,
               "People hired during the leave year get a share of upfront entitlements.",
               "leave", feature="leave"),
    SettingDef("leave.allow_backdated_requests", "Employees may request past dates", "bool",
               False, "HR can always record past leave.", "leave", feature="leave"),
    # ---- approvals
    SettingDef("approvals.auto_approve_without_chain", "Auto-approve when no chain is set",
               "bool", False,
               "If no approval chain exists for a request type, approve it immediately "
               "instead of refusing it.", "approvals"),
    # ---- notifications: which channels each event uses (the company's choice)
    SettingDef("notifications.channels.payslip_ready", "Payslip ready: channels", "list",
               ["email", "in_app"], category="notifications", choices=CHANNELS,
               scopes=(COMPANY, GROUP)),
    SettingDef("notifications.channels.leave_decision", "Leave decision: channels", "list",
               ["email", "in_app"], category="notifications", choices=CHANNELS,
               scopes=(COMPANY, GROUP)),
    SettingDef("notifications.channels.approval_needed", "Approval needed: channels", "list",
               ["email", "in_app"], category="notifications", choices=CHANNELS),
    SettingDef("notifications.channels.invitation", "Invitation: channels", "list",
               ["email"], category="notifications", choices=CHANNELS),
    SettingDef("notifications.channels.change_decision", "Change decided: channels", "list",
               ["email", "in_app"], category="notifications", choices=CHANNELS),
    SettingDef("notifications.channels.bank_details_changed",
               "Bank details changed: channels", "list", ["email", "in_app"],
               category="notifications", choices=CHANNELS),
    SettingDef("notifications.channels.grievance_new", "New grievance: channels", "list",
               ["email", "in_app"], category="notifications", choices=CHANNELS),
    SettingDef("notifications.channels.grievance_update", "Grievance update: channels", "list",
               ["email", "in_app"], category="notifications", choices=CHANNELS),
    SettingDef("notifications.sms_sender_name", "SMS sender name", "str", "WorkNexa",
               category="notifications", maximum=11, feature="notifications.sms"),
    # ---- employees
    SettingDef("employees.number_prefix", "Employee number prefix", "str", "EMP",
               category="employees", maximum=10),
)
