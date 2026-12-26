# 0004: Attendance through django-fingerprint-attendance

**Status:** accepted, implemented in Step 2

## Context
Attendance (ZKTeco ADMS devices, punches, day processing, adjustments, policies, period locks) is
already built as the reusable package `django-fingerprint-attendance` 0.2.0 (443 tests, 95%
coverage). The package processes device pushes and runs background jobs with no request, so with
no WorkNexa company context, while WorkNexa's employee records are protected by fail-closed
managers and PostgreSQL row-level security.

## Decision
- Install the package unchanged and integrate only through its settings and extension points.
- **Owner key = company UUID.** `OWNER_RESOLVER`: device serial number -> `DeviceClaim`;
  enrollee -> its company; request -> the company the WorkNexa request acts for, or nothing when
  the company has `attendance` switched off.
- **`EMPLOYEE_MODEL = attendance.AttendanceIdentity`**, a small mirror of each employee
  (company, number, display name, active), synced on every employee save. The package never reads
  `employees_employee`, so its context-free code paths cannot collide with row-level security.
  Its manager scopes to the current company when one is set, so employee numbers only need to be
  unique within a company.
- **API access through WorkNexa.** Every package viewset is wrapped (`VIEWSET_OVERRIDES`) in
  `CompanyScopedMixin`; `API_PERMISSION_CLASSES` checks WorkNexa feature switches and `attendance.*`
  permissions; an auth backend answers the package's model-permission checks from the same roles.
- **Adjustment approval** (`APPROVAL_BACKEND`): if the company has an active approval chain for
  `attendance_adjustment`, adjustments go through it and the chain's decision is applied with
  `force=True`; the direct route is then closed. Otherwise `attendance.approve` decides. Never the
  requester.
- **Rules live in the package's dated policies** (per company, shift, or `pay_group:<key>` via
  `POLICY_GROUP_RESOLVER`); WorkNexa does not duplicate them as settings.
- **Absences** (`ABSENCE_PROVIDER`) come from registered WorkNexa sources (leave in Step 3).

## Consequences
Package records are separated by the package's owner scoping (fail closed), not by row-level
security; the mirror table holds only names and numbers. Attendance improvements ship as package
releases; WorkNexa upgrades by version (`>=0.2.0,<0.3`).
