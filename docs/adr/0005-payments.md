# 0005: WorkNexa never holds client funds

**Status:** accepted

## Context
Monnify confirmed that holding client funds requires a licence, and that the model where WorkNexa
stores client API credentials and initiates disbursements needs Monnify Compliance and Legal
review.

## Decision
- Salary money never passes through WorkNexa. WorkNexa prepares payments, collects approvals and
  tracks each employee's result.
- **At launch:** a bulk-payment file the company uploads to its own bank.
- **After Monnify's review:** payouts from each company's own Monnify account (its credentials
  encrypted, MFA on, the OTP entered by the company's finance approver, per-employee status from
  webhooks, batches of up to 5,000).
- **Later:** OPay through the same provider interface.
- Earned wage access or salary advances only ever through a licensed partner.
- Each route is a feature (`payments.bank_file`, `payments.monnify`, `payments.opay`) that each
  company chooses.

## Implementation (Step 5)
- `apps.payments`: a payment batch snapshots the approved, unpaid lines of a payroll with each
  person's primary bank account. People without an account are listed, not paid.
- Bank file: the standard layout or each company's own (`BankFileFormat`: CSV or Excel, any
  columns, naira or kobo). Results come back by `mark-paid`, per payment, or the
  `payment_results` template. Generating a file moves no money, so it needs no extra approval.
- Monnify: the company's own keys, encrypted and never shown again; a `payment` approval chain
  before anything is sent; Monnify's OTP entered by the company; signed webhooks applied,
  unsigned ones only trigger a status check; a 15-minute background status check; account name
  enquiry. An unreachable Monnify leaves the batch waiting for a status check, never resent.
- Monnify and OPay are behind operator switches (`WORKNEXA_MONNIFY_ENABLED`, OPay not built):
  no company can switch them on until the platform offers them.
- When every payable line is paid, the payroll is marked paid.

## Consequences
No licence needed to launch; payroll is fully usable from day one. Revenue comes from
subscriptions, devices and setup, not from transfer markups or balances.
