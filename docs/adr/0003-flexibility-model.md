# 0003: Flexibility through registries, dated layered data and formulas

**Status:** accepted

## Context
Every company operates differently, and companies must be adjustable after launch without custom
code or affecting others. Nothing beyond the core should be compulsory.

## Decision
- **Registries in code** declare what the platform can do: features, settings, permissions,
  import templates, notification events.
- **Data per company** decides what each company does: feature switches, setting values, roles,
  approval chains, custom fields, notification wording.
- Every change is **dated** ("from" a date). Past versions are kept as history and never edited;
  backdating needs a specific permission.
- Settings resolve through **layers**: employee, groups, company, industry template, platform,
  default.
- Pay rules are **formulas** in a small safe language with exact decimals.
- Truly exceptional rules become named policy handlers switched on per company, never
  `if company == ...`.

## Consequences
New options are added once and offered to all companies. Payroll can always reproduce what applied
on a past date. The settings and features APIs double as the frontend's configuration screens.
