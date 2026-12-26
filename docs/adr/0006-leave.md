# ADR 0006: Leave balances are calculated, not stored

## Decision

Leave balances are calculated each time from the rules and the records: entitlement for the
leave year (accrual, joiner pro-rating, group and personal overrides), days carried from last
year, ledger entries (opening balances and adjustments, append-only, each with a reason), and
approved and pending requests. No running balance column exists.

## Why

- Companies change rules after launch. A stored balance would be wrong the moment a rule
  changes and would need a migration per company; a calculated one is right at once.
- Every figure can be explained line by line to an employee or an auditor.
- Imports from old systems are ledger entries, so they can be corrected without overwriting.

## Consequences

- Carry-forward is calculated year by year back to the hire date (bounded to 30 years). If this
  becomes slow for large companies, a yearly closing snapshot can be added later as a cache;
  the ledger stays the source of truth.
- Approved leave reaches attendance through the package's absence provider. The day's credit
  is the leave type's pay share, so payroll reads one credit figure per day in Step 4.
- Requests always go through the `leave` approval chain; companies without a chain either set
  one up or choose auto-approval explicitly.
