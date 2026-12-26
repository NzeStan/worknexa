# Status

Updated at the end of every working session.

## Done: Step 1, foundation

- Multi-company tenancy: fail-closed managers, PostgreSQL row-level security on all company
  tables, the `worknexa.E001` check for superuser connections
- Company sign-up, owner account, starter roles, plan defaults, activation, plan changes
- Invitations and acceptance; members, deactivation
- Feature switches per company: dated, plan-limited, with dependencies; every option but core is
  optional (including email, in-app, SMS and WhatsApp)
- Settings engine: typed registry, dated versions, layers (employee, group, company, template,
  platform, default), backdating only with permission
- Formula language: exact decimals, functions incl. `progressive` bands, dependency ordering,
  cycle detection, safety limits
- Roles with scopes (company, department, team, self) and a permission catalogue
- Approval engine: chains, amount conditions, supervisor/department-head/role/user steps,
  no self-approval
- Template import engine (XLSX/CSV, versioned, preview, error file, atomic commit) with
  templates for locations, designations, grades, categories, departments and employees
- Employees: dated assignments, custom fields, encrypted bank accounts, plan employee limits
- Notifications: per-company channel choice per event and group, personal opt-outs, custom
  wording, Celery delivery with pluggable SMS/WhatsApp backends
- Audit log; OpenAPI schema; Docker; CI

## Done: Step 2, attendance

- `django-fingerprint-attendance` 0.2.0 installed unchanged, configured through its extension
  points; owner key = company UUID
- `AttendanceIdentity` mirror as the package's employee model, synced from `Employee`
  (so device pushes and background jobs never touch row-level-secured employee records)
- Device claims per company; unregistered devices stay pending
- Package API wrapped in WorkNexa company scoping, roles (`attendance.*`) and feature switches
  (`attendance`, `attendance.fingerprint`, `attendance.adjustments`)
- Adjustments: WorkNexa approval chain when the company has one, otherwise
  `attendance.approve`; never self-approval
- Policy groups from each employee's pay group; absence provider ready for leave
- WorkNexa's duplicate `attendance.*` settings removed: the package's dated policies own the rules

## Done: Step 3, leave

- Leave types per company with their own rules: entitlement (or none), upfront or monthly
  accrual, working or calendar days, pay share, carry-forward limit, documents after N days,
  notice, maximum per request, half days, service months, gender eligibility, going negative
- Entitlements for a group or one person (most specific wins); joiners pro-rated; any leave
  year start month
- Balances calculated on demand (entitlement, carried, adjustments, taken, pending, available)
- Templates: `leave_types`, `leave_balances` (opening balances and corrections)
- Requests through the approval engine (`leave`), with the day count as the chain amount;
  cancellation rules; HR can record past leave for others
- Approved leave is an attendance absence source (credit = pay share); the attendance engine
  recomputes on approval and cancellation
- Decision notifications on the company's chosen channels
- Removed `leave.sick_requires_document` (now a rule on each leave type)
- Editable starter set of leave types (to be checked against company policy and law)

## Done: Step 4, payroll and payslips

- Pay components as formulas (earning, deduction, employer, working figure) with tags, group
  limits, dates and on/off; formula rules per group or person from a date
- Variables: standing (on the pay record) and per payroll; pay records (monthly or daily) from
  a date
- Statutory tables as dated settings: Nigeria Tax Act 2025 PAYE bands, rent relief rate and
  cap, minimum wage (PAYE exemption)
- Engine: calendar, joiners/leavers, attendance credit and overtime, leave, year-to-date
  totals; kobo rounding at each money line so payslips always add up; loops, unknown names,
  negative lines and negative net pay reported per person
- Runs: create, calculate (repeatable), exclude with reason, submit through the `payroll`
  approval chain, frozen once submitted, locked in the model once approved, mark paid, cancel;
  snapshot of formulas, rules and settings
- Checks before approval: missing bank accounts, large net changes, and with
  `reports.ghost_workers` people paid with no attendance and shared bank accounts
- Payslips (numbered, PDF, year to date) and `payslip_ready` notifications
- Remittance schedules (any components and fields, CSV); earned-to-date; preview
- Templates: `pay_components`, `pay_records`, `payroll_inputs`
- Editable starter structure (to be checked by a payroll or tax professional)
- Three hand-calculated reference companies in `tests/test_payroll.py` match to the kobo:
  monthly staff with cumulative PAYE and rent relief; daily workers paid on attendance credit
  with overtime and the minimum-wage exemption; minimum days for full pay, unpaid leave, a
  mid-month joiner, a bonus and a grade-only allowance
- Fixed in the template engine: a crashed row check no longer lets the row through
- Removed the `payroll.paye_method` setting: the method is the company's PAYE formula

## Done: Step 5, payments

- Payment batches from approved payrolls: everyone not yet paid, with a snapshot of their
  primary bank account; people without an account listed, not paid; one open batch per payroll
- Bank files: standard layout or each company's own (CSV/Excel, any columns, naira or kobo,
  leading zeros kept); every download audited
- Results: whole file, per payment, or the `payment_results` template; retries in a new batch;
  payroll marked paid when every payable line is paid
- Monnify, from the company's own account: encrypted keys tested on connect, `payment`
  approval chain, bulk transfer, OTP, signed webhooks (HMAC-SHA512), unsigned events only
  trigger a status check, background status check every 15 minutes, account name enquiry,
  safe handling when Monnify cannot be reached (never resent blindly)
- Operator switches: Monnify off until `WORKNEXA_MONNIFY_ENABLED`; OPay not available; the
  features API shows `available`
- Payment narration setting; permissions `payments.view`, `payments.manage`, `payments.connect`

## Before switching Monnify on

1. Monnify's Compliance/Legal approval of the client-owned account model
2. Host with a static outbound IP and have it whitelisted (integration-support@monnify.com)
3. Test every call in `apps/payments/monnify.py` against Monnify's sandbox with a test
   company (paths follow Monnify's published guides; confirm each one and the field names)
4. Set `WORKNEXA_MONNIFY_ENABLED=True`

## Done: Step 6, employee portal and grievances

- Portal: own overview by feature (details, masked salary account, leave, payslips, earned to
  date, attendance, pending requests, unread notifications), own attendance by month
- Change requests: profile fields chosen by the company plus employee-editable custom fields
  (approval optional per company); salary account changes always through a `bank_change`
  chain, one at a time, security notice to the employee, submitted details wiped after the
  decision
- Portal invitations for employees with an email and no account
- Grievances: categories with named handlers, never visible to the person it is about
  (escalated when that is the category's handler), anonymous with hashed access keys and no
  identity anywhere, encrypted text, internal notes, assignment, priority, resolution,
  response deadline and overdue list, reporter reply/withdraw/confirm, notifications
- Termii SMS (transactional route) and WhatsApp backends; Nigerian number normalisation
- New notification events: change_decision, bank_details_changed, grievance_new,
  grievance_update (each company chooses channels)

## All six steps are built. Before launch

1. **Payroll**: a payroll or tax professional checks the starter structure and PAYE formula
2. **Monnify** (only if wanted at launch): Compliance/Legal approval, static outbound IP
   whitelisted, sandbox test of `apps/payments/monnify.py`, then `WORKNEXA_MONNIFY_ENABLED`
3. **Termii**: account, registered sender IDs, `TERMII_API_KEY`; a test SMS and WhatsApp
4. **Hosting**: PostgreSQL with a non-superuser app role (checked by `worknexa.E001`), Redis,
   Celery worker and beat, HTTPS, backups, a static outbound IP, secrets in the environment
5. **Pricing** confirmed and plans set up (free, basic, pro)
6. **Starter roles** are copied into each company at sign-up; companies created before a
   release keep their roles (pre-launch this does not matter; after launch, add a data
   migration when new permissions should reach existing companies)
7. **A pilot run** with one real company end to end: onboarding templates, a month of
   attendance, leave, payroll, a bank file, payslips, the portal

## Package follow-ups (django-fingerprint-attendance 0.2.1)

- Declare serializers on the agent, summary, calendar and health views so they appear in the
  OpenAPI schema (they work; they are only missing from the generated docs)
- Name the package's own choice sets for the schema (device source, import status, adjustment
  import kind)

## Open items

- Monnify: Compliance/Legal review of the client-owned account model; shared static IP question
- Hosting with a static outbound IP
- Payroll or tax professional to check the starter structure and PAYE formula before the
  first live payroll (rates such as pension, NHF and NSITF are company-editable)
- Confirm pricing
