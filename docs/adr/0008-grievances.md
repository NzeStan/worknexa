# ADR 0008: Grievances are confidential by construction

## Decision

- An anonymous grievance stores no link to its reporter anywhere: not on the grievance, not on
  messages, not in the audit log, and no notification goes to them. They follow it with an
  access key shown once and kept only as a SHA-256 hash.
- Grievance text (subject, description, messages, resolution) is encrypted at rest.
- Visibility is by category: the roles and people a category names, or everyone with
  `grievances.handle` if it names nobody. Holding every permission (the owner) does not widen
  this.
- A grievance is never visible to the person it is about. If that person is the category's
  named handler, the grievance goes to everyone else who handles grievances.
- Internal notes are never shown to the reporter.

## Why

People only report harassment, theft or unsafe work if they trust that the person involved
cannot see the report and that anonymous really means anonymous. Rules enforced in queries and
storage hold even when an admin makes a mistake.

## Consequences

- A lost access key cannot be recovered; the reporter raises a new grievance.
- Anonymity is about what WorkNexa stores. Timing and wording can still reveal who wrote
  something; the portal should say so plainly when someone chooses anonymous.
- Web server access logs are outside the application; keep them short-lived and away from
  grievance handlers.
