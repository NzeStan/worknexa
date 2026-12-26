"""Every optional capability of WorkNexa, declared in code.

Nothing is compulsory except the few ``core`` features without which the platform cannot work
(the company and its employee records). Each company switches the rest on or off, with an
effective date, within what its subscription plan includes.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from apps.core.registry import Registry


@dataclass(frozen=True)
class FeatureDef:
    key: str
    name: str
    description: str
    category: str
    default_enabled: bool = False
    core: bool = False
    requires: tuple[str, ...] = field(default_factory=tuple)
    #: name of a Django setting the platform operator must turn on before any company can
    #: use this feature (e.g. a payment provider awaiting the provider's own review)
    gate: str | None = None

    @property
    def available(self) -> bool:
        from django.conf import settings

        return self.gate is None or bool(getattr(settings, self.gate, False))


features: Registry[FeatureDef] = Registry("features")


def register(*defs: FeatureDef) -> None:
    for d in defs:
        features.register(d.key, d)


register(
    # ---- core: always on
    FeatureDef("core.organisation", "Organisation structure",
               "Departments, locations, designations, grades and categories.", "core",
               core=True),
    FeatureDef("core.employees", "Employee records",
               "Employee records, job history and custom fields.", "core", core=True),
    # ---- attendance
    FeatureDef("attendance", "Attendance", "Daily attendance, shifts and timesheets.",
               "attendance"),
    FeatureDef("attendance.fingerprint", "Fingerprint devices",
               "ZKTeco fingerprint clock-in and clock-out.", "attendance",
               requires=("attendance",)),
    FeatureDef("attendance.adjustments", "Timesheet adjustments",
               "Record sick days, official duty, device faults and missed clock-outs "
               "without a thumbprint, singly or by template.", "attendance",
               requires=("attendance",)),
    # ---- leave
    FeatureDef("leave", "Leave", "Leave types, balances, requests and approvals.", "leave"),
    # ---- payroll
    FeatureDef("payroll", "Payroll", "Pay groups, components, statutory rules and payroll runs.",
               "payroll"),
    FeatureDef("payroll.payslips", "Payslips", "Payslip PDFs for every employee.", "payroll",
               requires=("payroll",)),
    FeatureDef("payroll.remittance_files", "Statutory remittance files",
               "PAYE by state, pension by PFA and NHF schedules ready to upload.", "payroll",
               requires=("payroll",)),
    FeatureDef("payroll.earned_to_date", "Earned-to-date figures",
               "Each employee's pay earned so far this period, from attendance and pay rules.",
               "payroll", requires=("payroll",)),
    # ---- payments
    FeatureDef("payments.bank_file", "Bank payment file",
               "Approved payroll as a bulk-payment file for the company's own bank.",
               "payments", requires=("payroll",)),
    FeatureDef("payments.monnify", "Monnify payouts",
               "Pay salaries from the company's own Monnify account (WorkNexa never holds the "
               "money).", "payments", requires=("payroll",), gate="WORKNEXA_MONNIFY_ENABLED"),
    FeatureDef("payments.opay", "OPay payouts",
               "Pay salaries from the company's own OPay merchant account. Not available yet.",
               "payments", requires=("payroll",), gate="WORKNEXA_OPAY_ENABLED"),
    # ---- employee portal
    FeatureDef("portal", "Employee portal",
               "Employees see attendance and payslips, apply for leave, update details.",
               "portal"),
    FeatureDef("portal.grievances", "Grievances",
               "Confidential grievance reporting and case handling.", "portal",
               requires=("portal",)),
    # ---- notifications (every channel is the company's choice)
    FeatureDef("notifications.email", "Email notifications", "Send notifications by email.",
               "notifications", default_enabled=True),
    FeatureDef("notifications.in_app", "In-app notifications",
               "Show notifications inside WorkNexa.", "notifications", default_enabled=True),
    FeatureDef("notifications.sms", "SMS notifications",
               "Send payslip alerts and reminders by SMS.", "notifications"),
    FeatureDef("notifications.whatsapp", "WhatsApp notifications",
               "Send payslip alerts and reminders by WhatsApp.", "notifications"),
    # ---- reports and integrations
    FeatureDef("reports.ghost_workers", "Ghost-worker report",
               "Flags people paid without attendance or sharing bank accounts.", "reports",
               requires=("attendance", "payroll")),
    FeatureDef("integrations.api", "Public API keys",
               "Let the company connect its own systems through the API.", "integrations"),
    FeatureDef("access.consultants", "Consultant access",
               "Allow outside payroll consultants to manage this company.", "access"),
)
