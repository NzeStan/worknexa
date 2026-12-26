"""Notification events and their default wording per channel.

Which channels an event uses is each company's choice (the setting
``notifications.channels.<event>``), and a channel only sends while its feature
(``notifications.<channel>``) is switched on. Companies can override the wording per channel.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from apps.core.registry import Registry


@dataclass(frozen=True)
class EventDef:
    key: str
    label: str
    variables: tuple[str, ...]
    subject: str
    body: str
    short: str  # SMS / WhatsApp text
    extra: dict[str, str] = field(default_factory=dict)


events: Registry[EventDef] = Registry("notification events")


def register(*defs: EventDef) -> None:
    for d in defs:
        events.register(d.key, d)


register(
    EventDef("payslip_ready", "Payslip ready", ("first_name", "period", "company"),
             "Your payslip for {period} is ready",
             "Hello {first_name},\n\nYour payslip for {period} from {company} is ready in "
             "WorkNexa.",
             "{company}: your payslip for {period} is ready."),
    EventDef("leave_decision", "Leave decision", ("first_name", "status", "dates", "company"),
             "Your leave request was {status}",
             "Hello {first_name},\n\nYour leave request for {dates} was {status}.",
             "{company}: your leave for {dates} was {status}."),
    EventDef("approval_needed", "Approval needed", ("first_name", "title", "company"),
             "Approval needed: {title}",
             "Hello {first_name},\n\n'{title}' is waiting for your approval in WorkNexa.",
             "{company}: '{title}' needs your approval."),
    EventDef("invitation", "Invitation", ("company", "link", "inviter"),
             "You are invited to {company} on WorkNexa",
             "{inviter} has invited you to join {company} on WorkNexa.\n\nAccept here: {link}",
             "{inviter} invited you to {company} on WorkNexa: {link}"),
    EventDef("change_decision", "Profile or bank change decided",
             ("first_name", "what", "status", "company"),
             "Your {what} change was {status}",
             "Hello {first_name},\n\nYour request to change your {what} at {company} was "
             "{status}.",
             "{company}: your {what} change was {status}."),
    EventDef("bank_details_changed", "Bank details changed (security notice)",
             ("first_name", "masked_account", "company"),
             "Your salary bank account was changed",
             "Hello {first_name},\n\nThe bank account {company} pays your salary into is now "
             "{masked_account}. If you did not ask for this, tell HR immediately.",
             "{company}: your salary account is now {masked_account}. Not you? Tell HR now."),
    EventDef("grievance_new", "New grievance (for handlers)",
             ("case_number", "category", "company"),
             "New grievance {case_number} ({category})",
             "A new {category} grievance, {case_number}, was submitted at {company}. Open "
             "WorkNexa to review it.",
             "{company}: new {category} grievance {case_number}."),
    EventDef("grievance_update", "Grievance update (for the person who raised it)",
             ("first_name", "case_number", "status", "company"),
             "Update on your grievance {case_number}",
             "Hello {first_name},\n\nThere is an update on your grievance {case_number} "
             "({status}). Open WorkNexa to read it.",
             "{company}: update on grievance {case_number} ({status})."),
)
