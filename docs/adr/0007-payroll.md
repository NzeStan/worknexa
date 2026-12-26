# ADR 0007: Payroll is company formulas over frozen snapshots

## Decision

- Pay is defined by each company as components written in the safe formula language, with
  per-group and per-person formula rules from a date. WorkNexa ships no fixed structure, only
  an editable starter set.
- Statutory figures (PAYE bands, rent relief, minimum wage) are dated settings with platform
  defaults, so a change in the law is a dated value, not a release, and companies can override
  them.
- Every money line is rounded to the kobo as soon as it is worked out; totals are sums of the
  rounded lines.
- A run stores every input, every value and a snapshot of the structure used. Submitted runs
  cannot be recalculated; approved lines cannot be changed or deleted (model-level guard).
  Corrections go into a later run.
- Year-to-date figures come only from approved payrolls.

## Why

- Companies differ (the core requirement), and laws change after launch.
- A payslip must add up exactly and be explainable years later, even after the company changes
  its formulas.
- Freezing approved pay protects employees and the company: nothing paid can be silently
  rewritten.

## Consequences

- The starter structure and PAYE formula need a payroll or tax professional's review before
  live use; tests prove the engine computes what the formulas say, not that the formulas match
  every reading of the law.
- One pay record per person per month in this version (the record in force at month end);
  mid-month changes are entered as arrears.
