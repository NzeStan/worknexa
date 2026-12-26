# 0002: Shared database, company context, and row-level security

**Status:** accepted

## Context
One application serves many companies. Company A must never see Company B's data. A forgotten
filter in one view must not be enough to leak data.

## Decision
- One PostgreSQL database; every company-owned table has a `company_id` (`TenantOwned`).
- A context variable holds the current company. API views set it from the user's membership and
  the `X-Company-ID` header; tasks set it explicitly.
- The default manager filters by that company and **raises** when none is set.
- PostgreSQL row-level security, `FORCE`d on every tenant table, checks
  `company_id = current_setting('app.current_company')` for reads and writes.
  `platform_context()` sets `app.bypass_rls` for genuine platform operations.
- The application connects as an ordinary role; a system check rejects superusers.

## Consequences
Two independent walls. Platform code must state its intent with `platform_context()`. Large
customers can later move to a dedicated database without changing application code.
