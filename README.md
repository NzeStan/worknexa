# WorkNexa

**Configurable multi-company HR, attendance and payroll platform for Nigerian companies.**
This repository is the Django REST Framework backend. The frontend is built separately on its
API (`/api/docs/`).

WorkNexa's main strength is **per-company flexibility**. Every company runs its own rules, chooses
its own options and can be adjusted at any time after launch, without custom code and without
affecting any other company.

> **Status:** Steps 1 and 2 of the build plan are complete: foundation, companies, templates and
> employees, plus fingerprint attendance through `django-fingerprint-attendance` 0.2.0.
> 69 tests passing, row-level security on every company table, OpenAPI schema generated.
> Steps 3 to 6 (leave, payroll, payments, employee portal) build on top of it.

---

## Contents

- [How flexibility works](#how-flexibility-works)
- [What is built](#what-is-built)
- [Attendance](#attendance)
- [Leave](#leave)
- [Payroll](#payroll)
- [Payments](#payments)
- [Employee portal](#employee-portal)
- [Grievances](#grievances)
- [Quick start](#quick-start)
- [Using the API](#using-the-api)
- [Extending WorkNexa](#extending-worknexa)
- [Security](#security)
- [Testing and quality gates](#testing-and-quality-gates)
- [Roadmap](#roadmap)
- [Project layout](#project-layout)

---

## How flexibility works

Companies differ in data, never in code. Six mechanisms carry every difference:

| Mechanism | What a company controls | Where |
| --- | --- | --- |
| **Feature switches** | Every module and channel is optional: attendance, fingerprint devices, leave, payroll, payslips, remittance files, bank file, Monnify, OPay, portal, grievances, **email, in-app, SMS, WhatsApp**, ghost-worker report, API keys, consultant access. Only the company and its employee records are compulsory. | `apps/features` |
| **Settings and policies** | Typed values such as working days, payroll divisor, minimum days for full pay, PAYE method and which channels each notification uses; attendance rules (grace, rounding, breaks, 1 / 0.5 credit, overtime) as dated attendance policies per company, shift or pay group. | `apps/configuration`, attendance engine |
| **Dates on every change** | A change applies "from" a date. Past versions are history and are never rewritten; future versions can be scheduled and removed until they start. | features and settings |
| **Layers** | A value can be set for the whole company, an employee group (pay group, grade, category, department, location) or one employee. The most specific value wins. | `apps/configuration` |
| **Formulas** | Pay rules written as safe formulas, e.g. `daily_rate * credits` or `progressive(taxable, paye_bands)`. Exact decimals, never Python `eval`. | `apps/rules` |
| **Own structure** | Departments (nested), locations, designations, grades, categories, custom employee fields, editable roles with scopes, and approval chains of any length. | `apps/organisation`, `apps/employees`, `apps/permissions`, `apps/approvals` |

### Resolution order for a setting

```
employee value  >  group values (in order)  >  company value  >  industry template  >  platform override  >  code default
```

Each layer keeps dated versions, and the one in force on the date asked for is used. For example,
a construction company might set a seven-day week for daily-paid site workers while office
staff keep Monday to Friday, give one person a different pattern, and schedule a change for
everyone from 1 March.

### Plans

Plans decide which features a company *may* switch on, and the company decides which it *does*
switch on. Downgrading stops features outside the new plan, but the company's choices are kept,
so they come back on an upgrade. Seeded plans (prices are proposals and can be edited in the admin):

| Plan | Price | Limit | Includes |
| --- | --- | --- | --- |
| Free | ₦0 | 10 employees | payroll, payslips, remittance files, bank file, leave, portal, email, in-app |
| Basic | ₦500/employee/month, ₦15,000 minimum | none | Free plus attendance, fingerprint, adjustments, SMS |
| Pro | ₦1,000/employee/month, ₦15,000 minimum | none | everything |

---

## What is built

| App | Responsibility |
| --- | --- |
| `tenants` | Companies, the tenant context, fail-closed managers, PostgreSQL row-level security, sign-up, plan changes |
| `accounts` | Users (email sign-in, one user can belong to several companies), memberships, invitations |
| `features` | Feature registry, plans, dated per-company switches with dependencies |
| `configuration` | Setting registry, dated layered values, industry templates, platform overrides |
| `rules` | The formula language and dependency-ordered evaluation |
| `permissions` | Permission codes, editable roles, scoped assignments (company, department, team, self) |
| `approvals` | Configurable approval chains, amount conditions, decisions, `approval_decided` signal |
| `imports` | Template engine: download XLSX/CSV, upload, row-level validation, preview, atomic commit, error file |
| `organisation` | Departments, locations, designations, grades, employment categories (+ import templates) |
| `employees` | Employees, dated job assignments, custom fields, encrypted bank accounts (+ import template) |
| `notifications` | Events, channel choice per company/group, personal opt-outs, custom wording, Celery delivery |
| `audit` | Append-only audit log of sensitive actions |
| `attendance` | Bridge to `django-fingerprint-attendance`: employee mirror, device claims, owner resolver, approval backend, absence provider, policy groups, WorkNexa roles on the attendance API |
| `leave` | Company leave types, entitlements by group or person, balances, requests through approval chains, approved leave fed into attendance days |
| `portal` | Employee self-service: own overview, attendance, change requests for details and salary account, portal invitations |
| `grievances` | Confidential grievances: categories with named handlers, anonymous reporting with access keys, encrypted text, case handling |
| `payments` | Paying approved payroll without holding money: bank files in each company's bank layout, results and retries, the company's own Monnify account (approval, OTP, signed webhooks, status checks, name enquiry) |
| `payroll` | Pay components as formulas, group and personal rules, pay records, payroll inputs, runs that freeze on approval, payslips (PDF), remittance schedules, earned-to-date |

---

## Attendance

Attendance runs on [`django-fingerprint-attendance`](https://pypi.org/project/django-fingerprint-attendance/)
0.2.0, installed unchanged and connected through its extension points (`docs/adr/0004`).

**Each company chooses**: `attendance` (days, policies, holidays, schedules),
`attendance.fingerprint` (ZKTeco devices and enrollment), and `attendance.adjustments`
(adjustments and their templates). Each is optional and has its own feature switch.

**Flow for a company**

1. Switch on `attendance` and `attendance.fingerprint`.
2. Register each device's serial number: `POST /api/v1/attendance/device-claims/`. Devices
   push to `/iclock/`; an unregistered serial number stays pending and cannot be approved.
3. Approve the device: `POST /api/attendance/v1/devices/{id}/approve/`.
4. Enroll people by employee number: `POST /api/attendance/v1/enrollees/ {"employee": "EMP-00001"}`.
   Employee numbers only need to be unique within a company.
5. Set the company's rules as dated policies, per company, shift or pay group:
   `POST /api/attendance/v1/attendance-policies/` (grace, rounding, breaks, overtime, and credit
   rules such as 1.0 for 8 hours and 0.5 for 4 hours). The pay group comes from each
   employee's job record (`pay_group:<key>`).
6. Days without a thumbprint (sick, official duty, training, device fault, missed clock-out)
   are adjustments, one at a time or by template (`/api/attendance/v1/attendance-imports/`).
   Imports only create pending requests.
7. Who approves adjustments is the company's choice. With an approval chain for
   `attendance_adjustment`, adjustments go through it (`/api/v1/approval-requests/`) and the
   direct route is closed. Without one, anyone with `attendance.approve` decides. Nobody
   approves their own request.
8. Lock a period before payroll: `/api/attendance/v1/attendance-periods/`.

Results are in `/api/attendance/v1/attendance-days/` and `/api/attendance/v1/attendance-summary/`
(credit, worked, late, overtime by kind, absences), ready for payroll in Step 4.

**Permissions**: `attendance.view`, `attendance.manage`, `attendance.approve`,
`attendance.devices`, `attendance.biometrics`, `attendance.lock` (HR Admin has all; Payroll
Admin has view and lock). The attendance API answers in the package's own JSON format.

---

## Leave

Switch on the `leave` feature. Every rule below belongs to the company and can change at any
time; nothing is hard-coded to one company's policy.

**Leave types** (`/api/v1/leave-types/`, or the `leave_types` template). Each type has its own:

| Rule | Examples |
| --- | --- |
| Days per year | 15; empty = no limit (unpaid leave) |
| Accrual | `upfront` (all at the start of the leave year) or `monthly` (1/12 a month) |
| Day counting | `working` (skips rest days from `company.working_days` and public holidays in the attendance calendar) or `calendar` (e.g. maternity) |
| Pay | `pay_percentage`: 100 full, 50 half, 0 unpaid; this is the attendance credit for the day |
| Carry forward | 0 = none, a number of days, or empty = everything |
| Documents | required after N days (e.g. sick leave longer than 1 day) |
| Limits | notice days, most days per request, half days, months of service, only for some genders, going negative |

`POST /api/v1/leave-types/seed/` adds an editable starter set (annual, sick, casual, maternity,
paternity, compassionate, unpaid). It is a starting point only: check it against your own
policy and Nigerian law before use.

**Different entitlements** for a grade, pay group, category, department, location or one
person: `/api/v1/leave-entitlements/` with `scope_ref` such as `grade:<uuid>` or
`pay_group:senior`. The most specific one wins: the person, then their groups, then the type.

**Settings**: `leave.year_start_month` (the leave year can start in any month),
`leave.prorate_new_joiners`, `leave.allow_backdated_requests`.

**Balances** are calculated each time, never stored, so a rule change applies at once and every
figure can be explained: entitlement + carried forward + adjustments - taken - pending.
`GET /api/v1/leave-balances/?employee=<uuid>&on=YYYY-MM-DD` (without `employee`: your own).
Opening balances from an old system come in with the `leave_balances` template; corrections
go to `/api/v1/leave-ledger/` and always need a reason.

**Requests** (`/api/v1/leave-requests/`, JSON or multipart with a `document`). Employees ask
for themselves; anyone with `leave.manage` can record leave for others, including past dates.
Every request goes through the company's `leave` approval chain. The number of days is the
chain's amount, so a step can apply only to longer leave (e.g. HR only above 5 days). With no
chain, requests are refused unless the company switches on `approvals.auto_approve_without_chain`.
Overlapping requests, too little balance, short notice and missing documents are refused with
a clear message. `POST .../cancel/` withdraws one; leave that has started can only be
cancelled by HR.

**Attendance**: approved leave fills attendance days. A sick day without punches shows as the
leave type with its pay share as credit, not as absent, and the attendance engine recomputes
the days whenever leave is approved or cancelled.

**Notifications**: the employee is told of the decision on the channels the company chose for
`leave_decision`.

**Permissions**: `leave.view` (limited to the people a role can see), `leave.request`,
`leave.manage`. Employees, supervisors and department heads can view and request; HR Admin has
all three.

---

## Payroll

Switch on `payroll` (and, if wanted, `payroll.payslips`, `payroll.remittance_files`,
`payroll.earned_to_date`, `reports.ghost_workers`). Pay is defined by each company; WorkNexa
has no fixed pay structure.

**1. Structure.** Components (`/api/v1/pay-components/`, or the `pay_components` template)
are formulas in WorkNexa's safe formula language. Each is an `earning`, a `deduction`, an
`employer` contribution, or an `info` working figure used by other formulas. Components can be
tagged (e.g. `pensionable`, giving `tag_pensionable`), limited to groups (`applies_to`), dated,
hidden from payslips, or switched off (a switched-off component counts as 0).
`/api/v1/pay-component-rules/` gives a group (`grade:<uuid>`, `pay_group:site`, ...) or one
person a different formula from a date. `GET /api/v1/payroll/variables/` lists every name a
formula can use. Formulas are checked when saved; loops are reported.

`POST /api/v1/pay-components/seed/` adds an editable starter structure: earned pay (daily rate
x credit, or monthly salary with part months, missed days and the minimum-days rule), basic
50%, housing 25%, transport 15%, other allowances, overtime (1.5x, 2x rest days and holidays),
bonus, arrears, pension 8% / 10% of basic + housing + transport, NHF 2.5% (off), NSITF 1%,
rent relief, and PAYE under the Nigeria Tax Act 2025 (cumulative, none at or below the minimum
wage). **Every rate is a starting point: a payroll or tax professional must check the structure
before the first live payroll.**

**2. Statutory tables** are dated settings, so a new law is a new dated value, not a code
change: `statutory.paye_bands`, `statutory.rent_relief_rate`, `statutory.rent_relief_cap`,
`statutory.minimum_wage_monthly`. Defaults follow the Nigeria Tax Act 2025 from
1 January 2026; a company (or group) can override them.

**3. People.** Pay records (`/api/v1/pay-records/`, or `pay_records`): a monthly salary or a
daily rate from a date, plus standing values such as `annual_rent`. Variables
(`/api/v1/pay-variables/`) are either standing (on the pay record) or per payroll (bonus,
arrears, advances), entered at `/api/v1/payroll-inputs/` or with `payroll_inputs`.

**4. Inputs from the rest of WorkNexa**: working days (the person's working week less public
holidays), days employed (joiners and leavers), attendance credit and overtime (when attendance
is on), unpaid and paid leave (when leave is on), and year-to-date totals of every component
from approved payrolls (`ytd_paye`, `ytd_taxable_income`, ...).

**5. Running payroll**

```bash
POST /api/v1/payroll-runs/ {"year": 2026, "month": 3}        # optional pay_group, pay_date
POST /api/v1/payroll-runs/{uuid}/calculate/                   # repeat until right
GET  /api/v1/payroll-runs/{uuid}/lines/                       # every input and value per person
POST /api/v1/payroll-runs/{uuid}/lines/{line}/exclude/ {"note": "..."}   # if needed
POST /api/v1/payroll-runs/{uuid}/submit/                      # the company's "payroll" chain
POST /api/v1/payroll-runs/{uuid}/mark-paid/ {"reference": "..."}
```

`GET /api/v1/payroll/preview/?employee=<uuid>&year=2026&month=3` shows one person's payslip
without saving, for testing a structure. Calculation flags people with no pay record, people
already in another payroll that month, formula errors and negative pay; these must be fixed or
excluded before submitting. Warnings (no bank account, big change against last month, and with
`reports.ghost_workers` people paid without attendance or sharing a bank account) are for the
approver to look at. The setting `payroll.require_locked_attendance` makes locking attendance
compulsory first.

**Frozen once approved.** Submitted payrolls cannot be recalculated; approved and paid lines
cannot be changed or deleted (enforced in the model, not only the API). Each run keeps a
snapshot of the formulas, rules and settings it used. Corrections go into a later payroll
(e.g. as arrears).

**Payslips** (`/api/v1/payslips/`, `/pdf/`): numbered, with earnings, deductions, net pay,
employer contributions shown on payslips, and year-to-date figures. Each person sees their own
(Employee role); payroll staff see everyone's. Employees are told on the channels the company
chose for `payslip_ready`.

**Remittance schedules** (`payroll.remittance_files`): `GET /api/v1/payroll-runs/{uuid}/schedule.csv/?components=paye&fields=state,custom:tax_id`
or `?components=pension,employer_pension&fields=custom:pfa,custom:rsa_pin`. Any components,
grouped by any field, with totals.

**Earned to date** (`payroll.earned_to_date`): `GET /api/v1/payroll/earned-to-date/` shows what
someone has earned so far this month, as an estimate.

**Permissions**: `payroll.view`, `payroll.manage`, `payslips.view`. Payroll Admin has all
three; Finance Approver and HR Admin can view; employees see their own payslips. Approval is
the company's `payroll` chain (amount = total net pay).

**Limits in this version**: one pay record per person per month (the record in force at the
month end; a mid-month change is entered as arrears); the tax year is the calendar year;
payments themselves come in Step 5.

---

## Payments

WorkNexa never holds salary money (`docs/adr/0005`). It prepares the payment, gets it approved,
and tracks each person's result; the money moves from the company's own account.

**Paying a payroll.** Once a payroll is approved:

```bash
POST /api/v1/payment-batches/ {"run": "<payroll uuid>", "method": "bank_file"}
```

The batch takes everyone in the payroll who is not yet paid, with their primary bank account at
that moment. People with no bank account are listed in `warnings` and left out. Only one batch
per payroll can be open at a time; failed or left-out people go into the next batch.

**Bank file** (`payments.bank_file`)

1. `GET /api/v1/payment-batches/{uuid}/file/` downloads the bulk-payment file; upload it to the
   company's bank. Each payment has a unique reference.
2. Record what the bank did: `POST .../mark-paid/ {"note": "<bank confirmation>"}` for the
   whole file, `POST .../items/{reference}/result/ {"status": "failed", "reason": "..."}` for
   one payment, or the `payment_results` template for many.
3. When everyone in the payroll is paid, the payroll is marked paid.

Each bank has its own bulk-payment template, so companies set their own layout at
`/api/v1/bank-file-formats/` (CSV or Excel; any columns from `fields/` or fixed values; naira or
whole kobo; one default). Without one, the standard layout is used (name, account number, bank
code, bank name, amount, narration, reference). The narration follows the setting
`payments.narration` (default "Salary {period}").

**Monnify** (`payments.monnify`, switched on by the platform once Monnify's review is complete
and WorkNexa's static IP is whitelisted; until then no company can turn it on)

1. Connect the company's own account: `PUT /api/v1/payments/monnify/` with its API key, secret
   key and disbursement account number. Keys are encrypted, tested at once and never shown
   again.
2. Prepare a batch with `"method": "monnify"`, then `POST .../release/`. Payouts move money, so
   they always go through the company's `payment` approval chain (amount = batch total).
3. After approval WorkNexa sends the batch. Monnify emails an OTP to the company:
   `POST .../authorize/ {"otp": "..."}` (`resend-otp/` if needed).
4. Results arrive by signed webhook (set `https://<host>/api/payments/webhooks/monnify/<company
   uuid>/` in the company's Monnify dashboard), by the 15-minute background check, or by
   `refresh/`. Unsigned webhooks are never trusted; they only make WorkNexa ask Monnify.

`POST /api/v1/payments/verify-accounts/` runs a name enquiry on primary bank accounts; mismatches
are a common sign of a ghost worker or a typo. `GET /api/v1/payments/summary/?run=<uuid>` shows
how much of a payroll is paid.

**Permissions**: `payments.view`, `payments.manage` (Payroll Admin), `payments.connect`
(company owner). Finance Approver can view; releasing provider payouts needs the `payment`
approval chain.

---

## Employee portal

Switch on `portal`. Employees sign in with their own WorkNexa account, linked to their employee
record by email. `POST /api/v1/portal/invite-employees/` invites everyone with an email and no
account yet (or the employees listed), with the Employee role.

`GET /api/v1/portal/me/` is the employee's own page. Sections appear only for features the
company uses: details and job, salary account (masked), leave balances, latest payslips, earned
so far, this month's attendance, pending requests, unread notifications.
`GET /api/v1/portal/me/attendance/?year=2026&month=3` lists their days. Payslips, leave
requests and earned-to-date work through their own endpoints with the Employee role.

**Changing one's own details** (`/api/v1/portal/me/change-requests/`)

- `profile/ {"changes": {"phone": "...", "custom:next_of_kin": "..."}}`: only the fields in
  `portal.self_editable_fields` (default: phone) and custom fields marked editable by
  employees. They go through the `profile_change` approval chain, unless the company turns off
  `portal.profile_changes_need_approval`.
- `bank/ {"bank_code", "bank_name", "account_number", "account_name"}`: a new salary account.
  This is where payroll fraud happens, so it **always** needs a person: the company must have
  a `bank_change` approval chain (auto-approval never applies), one request at a time, the new
  account becomes primary only after approval, the old one is kept, and the employee is told
  on the `bank_details_changed` channels. The submitted details are wiped from the request once
  it is decided.

HR sees every request at `/api/v1/change-requests/`; decisions are made at
`/api/v1/approval-requests/`.

**SMS and WhatsApp.** Each company chooses channels per event (`notifications.channels.*`) and
switches `notifications.sms` / `notifications.whatsapp` on or off. To send through Termii, set
`SMS_BACKEND=apps.notifications.backends.TermiiBackend`,
`WHATSAPP_BACKEND=apps.notifications.backends.TermiiWhatsAppBackend` and `TERMII_API_KEY`. SMS
uses Termii's transactional (`dnd`) route; the sender ID is the company's
`notifications.sms_sender_name` (registered with Termii). Numbers are normalised to 234...;
failures are recorded on the notification, never raised.

---

## Grievances

Switch on `portal.grievances`. Confidentiality comes first (`docs/adr/0008`):

- **Categories** (`/api/v1/grievance-categories/`, `seed/` for a starter set) name their
  handlers by role or person. A category with nobody named goes to everyone with
  `grievances.handle`. Staff choosing a category see names only.
- **Never the person it is about.** A grievance about someone is hidden from them, even if they
  are a handler or the owner. If it is about a category's own handler, it goes to everyone else
  who handles grievances.
- **Anonymous** (if `grievances.allow_anonymous`): nothing links the grievance to the person,
  not the record, the messages or the audit log. They get a case number and an access key,
  shown once and stored only as a hash, and follow up at `/api/v1/grievances/anonymous/`
  (view, reply, withdraw, confirm). Nobody can recover a lost key.
- **Encrypted**: subject, description, messages and resolution are encrypted in the database.
- **Handling** (`/api/v1/grievance-cases/`, `grievances.handle`): reply (or add internal notes
  the reporter never sees), assign to another handler of that category, set priority, resolve
  with a written resolution. `?overdue=true` lists cases past `grievances.response_days`.
- **Reporters** follow named grievances at `/api/v1/grievances/`, reply (which reopens a
  resolved case), withdraw, or confirm the resolution to close it. Named reporters are told of
  updates on the `grievance_update` channels; handlers of new cases on `grievance_new`.

**Permissions**: `grievances.submit` (every starter role), `grievances.handle` and
`grievances.manage` (HR Admin; the owner holds all permissions but still only sees categories
they handle).

---

## Quick start

### With Docker

```bash
cp .env.example .env            # then set DJANGO_SECRET_KEY and FIELD_ENCRYPTION_KEYS
docker compose up --build       # PostgreSQL, Redis, API on :8000, Celery worker
```

Open http://localhost:8000/api/docs/ for the interactive API.

### Without Docker

Needs Python 3.12+, PostgreSQL 16 and Redis.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# Create the database role (NOT a superuser; see Security):
#   CREATE ROLE worknexa LOGIN PASSWORD 'worknexa' CREATEDB;
#   CREATE DATABASE worknexa OWNER worknexa;
python manage.py migrate        # also applies row-level security policies
python manage.py check --database default
python manage.py createsuperuser   # platform admin at /admin/
python manage.py runserver
```

Generate encryption keys (one for `FIELD_ENCRYPTION_KEYS`, another for
`FPA_TEMPLATE_ENCRYPTION_KEYS`, which protects fingerprint templates) with:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

---

## Using the API

All endpoints are under `/api/v1/`. Authenticate with a JWT (`/auth/token/`), and send
`X-Company-ID: <company uuid or slug>` to choose the company to act for. The header can be left
out when the user belongs to only one company.

### Onboarding a company

```bash
# 1. Sign up: creates the company, the owner, starter roles and plan defaults
curl -X POST localhost:8000/api/v1/auth/register/ -H 'Content-Type: application/json' -d '{
  "company_name": "Delta Scaffolds", "owner_email": "md@delta.ng",
  "owner_password": "a-long-strong-password", "plan_code": "basic"}'

# 2. Invite one or two HR admins
curl -X POST localhost:8000/api/v1/invitations/ -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"email": "hr@delta.ng", "role_names": ["HR Admin"], "accept_url": "https://app.worknexa.ng/accept"}'

# 3. Download, fill and upload templates (preview first, nothing saved until commit)
curl -OJ "localhost:8000/api/v1/import-templates/departments/download/?file_type=xlsx" -H "Authorization: Bearer $TOKEN"
curl -X POST localhost:8000/api/v1/imports/ -H "Authorization: Bearer $TOKEN" \
  -F template=departments -F file=@worknexa-departments-v1.xlsx
curl -X POST localhost:8000/api/v1/imports/<batch-uuid>/commit/ -H "Authorization: Bearer $TOKEN"

# 4. Choose options: e.g. switch on WhatsApp and use it for payslip alerts
curl -X PUT localhost:8000/api/v1/features/notifications.whatsapp/ -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"enabled": true}'
curl -X PUT localhost:8000/api/v1/settings/notifications.channels.payslip_ready/ \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"value": ["whatsapp", "email"]}'

# 5. Activate
curl -X POST localhost:8000/api/v1/company/activate/ -H "Authorization: Bearer $TOKEN"
```

Template order for a new company: `locations`, `designations`, `grades`,
`employment_categories`, `departments`, then `employees`.

### Main endpoints

| Area | Endpoints |
| --- | --- |
| Auth | `auth/register/`, `auth/token/`, `auth/token/refresh/`, `auth/me/` |
| Company | `company/`, `company/activate/`, `members/`, `invitations/`, `invitations/accept/` |
| Options | `plans/`, `features/`, `features/{key}/`, `settings/`, `settings/{key}/` |
| Structure | `departments/`, `locations/`, `designations/`, `grades/`, `employment-categories/` |
| People | `employees/`, `employees/{uuid}/assignments/`, `employees/{uuid}/bank-accounts/`, `custom-fields/` |
| Templates | `import-templates/`, `import-templates/{key}/download/`, `imports/`, `imports/{uuid}/commit/`, `imports/{uuid}/errors.csv/` |
| Access | `permissions/`, `roles/`, `role-assignments/` |
| Approvals | `approval-chains/`, `approval-requests/` (`?view=waiting`), `.../approve/`, `.../reject/`, `.../cancel/` |
| Rules | `formulas/test/` |
| Notifications | `notification-events/`, `notification-templates/`, `notification-preferences/`, `inbox/` |
| Audit | `audit-log/` |
| Payroll | `pay-components/` (+`seed/`), `pay-component-rules/`, `pay-variables/`, `pay-records/`, `payroll-inputs/`, `payroll-runs/` (+`calculate/`, `submit/`, `cancel/`, `mark-paid/`, `lines/`, `lines/{uuid}/exclude/`, `schedule.csv/`), `payslips/` (+`pdf/`), `payroll/variables/`, `payroll/preview/`, `payroll/earned-to-date/` |
| Portal | `portal/me/`, `portal/me/attendance/`, `portal/me/change-requests/` (+`profile/`, `bank/`, `cancel/`), `change-requests/`, `portal/invite-employees/` |
| Grievances | `grievances/` (+`reply/`, `withdraw/`, `confirm/`), `grievances/anonymous/`, `grievance-cases/` (+`reply/`, `update/`), `grievance-categories/` (+`seed/`) |
| Payments | `payment-batches/` (+`file/`, `mark-paid/`, `items/`, `items/{reference}/result/`, `release/`, `authorize/`, `resend-otp/`, `send/`, `refresh/`, `cancel/`), `bank-file-formats/` (+`fields/`), `payments/monnify/`, `payments/verify-accounts/`, `payments/summary/`, webhook `/api/payments/webhooks/monnify/{company}/` |
| Leave | `leave-types/` (+`seed/`), `leave-entitlements/`, `leave-requests/` (+`cancel/`), `leave-balances/`, `leave-ledger/` |
| Attendance | `attendance/device-claims/`, plus the attendance engine at `/api/attendance/v1/` (devices, enrollees, punches, attendance-days, attendance-summary, attendance-policies, attendance-adjustments, attendance-imports, attendance-periods, holidays, work-schedules, ...) and device push at `/iclock/` |

Errors always look like `{"error": {"code": "...", "message": "...", "details": {...}}}`.

---

## Extending WorkNexa

Each extension point is a registry in code. Adding to it makes the option available to every
company, and each company then decides whether to use it.

**A new optional feature**: add a `FeatureDef` in `apps/features/registry.py`, set
`feature_required = "<key>"` on the views it guards, and add it to the plans that include it.

**A new setting**: add a `SettingDef` in `apps/configuration/registry.py` with its type, default,
bounds and allowed scopes. It appears automatically in `GET /settings/`. Read it with
`configuration.services.resolve(key, groups=..., employee=...)`, or for a person
`employees.services.setting(key, employee)`.

**A new import template**: subclass `ImportSpec`, declare `columns()`, `validate()` and
`commit_row()` (or `commit_rows()` for two-pass imports), and decorate it with `@register`.
Download, preview, versioning and error files work automatically.

**A new notification event**: add an `EventDef` in `apps/notifications/registry.py` and a
`notifications.channels.<event>` setting, then call `notify(event, recipients, values)`.

**A new approval type**: call `approvals.services.submit(obj, "<type>", by=user)` and handle
the `approval_decided` signal. Companies configure the chain.

**A new permission**: add the code to `PERMISSIONS` in `apps/permissions/registry.py` and to the
starter roles that should have it.

**A truly unusual company rule**: write a named policy handler that only that company switches
on through a feature. `if company == ...` never goes in the code.

---

## Security

- **Company isolation, twice.** The default manager on every company-owned model scopes to the
  current company and *raises* when no company is set (fails closed). PostgreSQL row-level
  security (`FORCE`d, so it applies to the table owner too) enforces the same rule underneath,
  even for raw SQL.
- **The app must not connect as a superuser.** Superusers bypass row-level security.
  `manage.py check --database default` raises `worknexa.E001` if they do.
- **Encryption.** Bank account numbers are Fernet-encrypted at rest with key rotation
  (`FIELD_ENCRYPTION_KEYS`).
- **Safe formulas and templates.** Formulas are parsed and evaluated by WorkNexa's own
  evaluator, with no `eval`, no attribute access and limits on length, depth and powers.
  Notification templates allow plain `{placeholders}` only.
- **Audit.** Sensitive actions are written to an append-only log per company.
- **No client funds.** WorkNexa never holds client money. Payroll payouts go from each company's
  own bank or Monnify/OPay account (see `docs/adr/0005-payments.md`).

---

## Testing and quality gates

```bash
make test      # pytest with coverage (PostgreSQL, as the non-superuser role)
make lint      # ruff
make schema    # OpenAPI schema, validated
make check     # system checks, missing migrations
```

CI (`.github/workflows/ci.yml`) runs all of these on every push and pull request, with the
tests running as an ordinary database role so row-level security is really exercised.

---

## Roadmap

| Step | Scope | Done when |
| --- | --- | --- |
| **1. Foundation, companies and templates** ✅ | Tenancy, companies, templates, employees, roles, settings, features | Companies stay separate; templates import cleanly |
| **2. Attendance and adjustments** ✅ | `django-fingerprint-attendance` 0.2.0: devices per company, enrollment, policies per pay group, adjustments through approval chains, period locks | Every day has one status and a reason |
| **3. Leave** ✅ | Company leave types, entitlements, accrual, carry-forward, balances, approvals through `approvals` | Approved leave flows into attendance |
| **4. Payroll and payslips** ✅ | Component formulas, group rules, statutory tables (Nigeria Tax Act 2025), frozen snapshots, payslips, remittance schedules | Reference payslips match to the kobo |
| **5. Payments** ✅ | Bank file first; Monnify from each company's own account (switched on after Monnify's review); OPay later | Payouts reconcile per employee |
| **6. Employee portal and grievances** ✅ | Self-service, change requests, confidential grievances, SMS/WhatsApp through Termii | Staff self-serve |

---

## Project layout

```
config/            settings (base, dev, test, prod), urls, celery
apps/<app>/        models.py, services.py (business rules), api.py (REST), registry.py
tests/             pytest suite (tenancy, settings, features, formulas, imports, ...)
docs/adr/          architecture decision records
docs/STATUS.md     what is done, what is next
docker/            PostgreSQL init script (creates the non-superuser role)
```

Business rules live in `services.py`, never in views or serializers, so the API, imports,
Celery tasks and future modules share one implementation.
