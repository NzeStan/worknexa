"""Clear names for choice sets in the OpenAPI schema (referenced by ENUM_NAME_OVERRIDES).

Imported lazily by drf-spectacular after Django has started.
"""

from apps.approvals.models import ApprovalRequest
from apps.configuration.models import SettingValue
from apps.employees.models import Employee
from apps.imports.models import ImportBatch
from apps.leave.models import LeaveLedgerEntry
from apps.notifications.models import Notification
from apps.payroll.models import (
    EmployeePay,
    PayComponent,
    PayComponentRule,
    PayrollLine,
    PayrollRun,
    PayVariable,
)

EMPLOYEE_STATUS = Employee.Status.choices
REQUEST_STATUS = ApprovalRequest.Status.choices  # also leave requests
IMPORT_STATUS = ImportBatch.Status.choices
NOTIFICATION_STATUS = Notification.Status.choices
SETTING_SCOPE = SettingValue.Scope.choices
GROUP_OR_EMPLOYEE = PayComponentRule.Scope.choices  # also leave entitlements
LEAVE_LEDGER_KIND = LeaveLedgerEntry.Kind.choices
PAY_COMPONENT_KIND = PayComponent.Kind.choices
PAY_VARIABLE_KIND = PayVariable.Kind.choices
PAY_BASIS = EmployeePay.Basis.choices
PAYROLL_RUN_STATUS = PayrollRun.Status.choices
PAYROLL_LINE_STATUS = PayrollLine.Status.choices
