"""Permission codes and the starter roles every new company receives.

Companies can edit the starter roles or create their own; the codes themselves are fixed in
code because each one guards a specific endpoint or action.
"""

from __future__ import annotations

PERMISSIONS: dict[str, str] = {
    "company.view": "See the company profile",
    "company.manage": "Edit the company profile",
    "features.manage": "Switch features on or off",
    "settings.view": "See settings",
    "settings.manage": "Change settings",
    "settings.backdate": "Backdate setting changes",
    "roles.manage": "Create and edit roles and assign them",
    "members.invite": "Invite people to the company",
    "members.manage": "Deactivate members",
    "audit.view": "See the audit log",
    "organisation.view": "See departments, locations, designations and grades",
    "organisation.manage": "Edit departments, locations, designations and grades",
    "employees.view": "See employee records",
    "employees.manage": "Create and edit employee records",
    "employees.view_pay": "See pay and bank details",
    "employees.manage_bank": "Change bank details",
    "custom_fields.manage": "Define custom employee fields",
    "imports.run": "Upload templates and commit imports",
    "approvals.manage_chains": "Configure approval chains",
    "approvals.view": "See approval requests",
    "notifications.manage": "Manage notification templates",
    "formulas.test": "Test formulas",
    "attendance.view": "See devices, punches, attendance days, policies and adjustments",
    "attendance.manage": "Create adjustments, imports, policies, schedules and holidays",
    "attendance.approve": "Approve or reject attendance adjustments",
    "attendance.devices": "Register, approve and control fingerprint devices",
    "attendance.biometrics": "Enroll people and manage fingerprint templates and consent",
    "attendance.lock": "Lock and unlock attendance periods",
    "leave.view": "See leave requests and balances",
    "leave.request": "Request leave for yourself",
    "leave.manage": "Configure leave types and entitlements, adjust balances, record leave "
                    "for others",
    "payroll.view": "See pay structure, pay records and payroll runs",
    "payroll.manage": "Set up pay components and pay records, enter inputs, calculate and "
                      "submit payroll",
    "payslips.view": "See payslips (own payslips for the Employee role)",
    "payments.view": "See payment batches and who has been paid",
    "payments.manage": "Prepare payment batches, download bank files, record results, "
                       "release provider payouts for approval",
    "payments.connect": "Connect or disconnect the company's payout provider account",
    "grievances.submit": "Raise a grievance",
    "grievances.handle": "Handle grievances in the categories assigned to you",
    "grievances.manage": "Set up grievance categories and who handles them",
}

ATTENDANCE_ALL = ["attendance.view", "attendance.manage", "attendance.approve",
                  "attendance.devices", "attendance.biometrics", "attendance.lock"]

SCOPE_COMPANY, SCOPE_DEPARTMENT, SCOPE_TEAM, SCOPE_SELF = "company", "department", "team", "self"
SCOPES = (SCOPE_COMPANY, SCOPE_DEPARTMENT, SCOPE_TEAM, SCOPE_SELF)

ALL = ["*"]
VIEW_BASICS = ["company.view", "organisation.view", "grievances.submit"]

STARTER_ROLES: dict[str, dict[str, object]] = {
    "Company Owner": {"description": "Full control of the company.", "permissions": ALL,
                      "scope": SCOPE_COMPANY},
    "HR Admin": {
        "description": "Runs HR: people, structure, settings, imports and approvals.",
        "permissions": [
            *VIEW_BASICS, "company.manage", "features.manage", "settings.view",
            "settings.manage", "roles.manage", "members.invite", "members.manage", "audit.view",
            "organisation.manage", "employees.view", "employees.manage", "employees.view_pay",
            "custom_fields.manage", "imports.run", "approvals.manage_chains", "approvals.view",
            "notifications.manage", "formulas.test", *ATTENDANCE_ALL, "leave.view",
            "leave.request", "leave.manage", "payroll.view", "payslips.view",
            "grievances.handle", "grievances.manage",
        ],
        "scope": SCOPE_COMPANY,
    },
    "Payroll Admin": {
        "description": "Prepares payroll; sees pay data.",
        "permissions": [*VIEW_BASICS, "settings.view", "employees.view", "employees.view_pay",
                        "employees.manage_bank", "imports.run", "approvals.view",
                        "formulas.test", "attendance.view", "attendance.lock", "leave.view",
                        "payroll.view", "payroll.manage", "payslips.view", "payments.view",
                        "payments.manage"],
        "scope": SCOPE_COMPANY,
    },
    "Finance Approver": {
        "description": "Approves payroll and payments.",
        "permissions": [*VIEW_BASICS, "employees.view", "employees.view_pay", "approvals.view",
                        "leave.request", "payroll.view", "payslips.view", "payments.view"],
        "scope": SCOPE_COMPANY,
    },
    "Department Head": {
        "description": "Sees and approves for their department.",
        "permissions": [*VIEW_BASICS, "employees.view", "approvals.view", "leave.view",
                        "leave.request"],
        "scope": SCOPE_DEPARTMENT,
    },
    "Supervisor": {
        "description": "Sees and approves for the people who report to them.",
        "permissions": [*VIEW_BASICS, "employees.view", "approvals.view", "leave.view",
                        "leave.request"],
        "scope": SCOPE_TEAM,
    },
    "Employee": {
        "description": "Sees their own record and payslips, requests their own leave.",
        "permissions": [*VIEW_BASICS, "employees.view", "leave.view", "leave.request",
                        "payslips.view"],
        "scope": SCOPE_SELF,
    },
}
