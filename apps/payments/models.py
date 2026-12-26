"""Paying an approved payroll, without WorkNexa ever holding the money.

A ``PaymentBatch`` takes the approved lines of a payroll that are not yet paid and snapshots
each person's bank details into ``PaymentItem`` rows. The batch then leaves WorkNexa either as
a bank file the company uploads to its own bank, or as a payout request from the company's own
provider account (Monnify). Results come back by template, provider status checks or signed
webhooks; when every line is paid, the payroll is marked paid.
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models

from apps.core.crypto import EncryptedTextField
from apps.core.models import TimeStampedModel
from apps.tenants.models import TenantOwned

#: fields a bank file column can show
FILE_FIELDS = {
    "account_number": "Beneficiary account number",
    "account_name": "Beneficiary account name (from the bank account record)",
    "bank_code": "Bank code (CBN / NIP)",
    "bank_name": "Bank name",
    "amount": "Amount",
    "narration": "Narration",
    "reference": "Unique payment reference",
    "employee_number": "Employee number",
    "employee_name": "Employee full name",
    "email": "Employee email",
    "phone": "Employee phone",
    "pay_date": "Pay date",
    "payslip_number": "Payslip number",
}


class BankFileFormat(TimeStampedModel, TenantOwned):
    """A company's own bulk-payment layout, matching the template its bank asks for."""

    class FileType(models.TextChoices):
        CSV = "csv", "CSV"
        XLSX = "xlsx", "Excel"

    class AmountFormat(models.TextChoices):
        NAIRA = "naira", "Naira with kobo (12345.67)"
        KOBO = "kobo", "Whole kobo (1234567)"

    name = models.CharField(max_length=100)
    file_type = models.CharField(max_length=4, choices=FileType.choices, default=FileType.CSV)
    include_header = models.BooleanField(default=True)
    columns = models.JSONField(help_text='[{"header": "Account Number", "field": '
                                         '"account_number"}, {"header": "Note", "value": '
                                         '"Salary"}]')
    amount_format = models.CharField(max_length=5, choices=AmountFormat.choices,
                                     default=AmountFormat.NAIRA)
    date_format = models.CharField(max_length=20, default="%d/%m/%Y")
    is_default = models.BooleanField(default=False)

    class Meta:
        ordering = ["name"]


class ProviderAccount(TimeStampedModel, TenantOwned):
    """The company's own payout account at a provider. Keys are encrypted and never shown."""

    class Provider(models.TextChoices):
        MONNIFY = "monnify", "Monnify"

    class Environment(models.TextChoices):
        SANDBOX = "sandbox", "Sandbox (test)"
        LIVE = "live", "Live"

    provider = models.CharField(max_length=10, choices=Provider.choices)
    environment = models.CharField(max_length=8, choices=Environment.choices,
                                   default=Environment.SANDBOX)
    api_key = EncryptedTextField()
    secret_key = EncryptedTextField()
    contract_code = models.CharField(max_length=40, blank=True)
    source_account_number = models.CharField(max_length=20,
                                             help_text="The company's disbursement wallet")
    is_active = models.BooleanField(default=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=255, blank=True)
    connected_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["company", "provider"],
                                               name="uniq_provider_account")]


class PaymentBatch(TimeStampedModel, TenantOwned):
    class Method(models.TextChoices):
        BANK_FILE = "bank_file", "Bank file"
        MONNIFY = "monnify", "Monnify"

    class Status(models.TextChoices):
        PREPARED = "prepared", "Prepared"
        AWAITING_APPROVAL = "awaiting_approval", "Waiting for approval"
        READY = "ready", "Approved, not yet sent"
        AWAITING_OTP = "awaiting_otp", "Waiting for the provider's OTP"
        SENT = "sent", "Sent, waiting for results"
        COMPLETED = "completed", "Paid"
        PARTLY_FAILED = "partly_failed", "Some payments failed"
        FAILED = "failed", "Failed"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Cancelled"

    OPEN = (Status.PREPARED, Status.AWAITING_APPROVAL, Status.READY, Status.AWAITING_OTP,
            Status.SENT)

    run = models.ForeignKey("payroll.PayrollRun", on_delete=models.PROTECT,
                            related_name="payment_batches")
    method = models.CharField(max_length=10, choices=Method.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PREPARED)
    reference = models.CharField(max_length=40, unique=True)
    narration = models.CharField(max_length=100)
    total = models.DecimalField(max_digits=18, decimal_places=2, default=Decimal("0"))
    count = models.PositiveIntegerField(default=0)
    warnings = models.JSONField(default=list, blank=True)
    file_format = models.ForeignKey(BankFileFormat, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="+")
    downloads = models.PositiveIntegerField(default=0)
    provider_status = models.CharField(max_length=40, blank=True)
    provider_message = models.CharField(max_length=255, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    approval_request = models.ForeignKey("approvals.ApprovalRequest", null=True, blank=True,
                                         on_delete=models.SET_NULL, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.reference


class PaymentItem(TimeStampedModel, TenantOwned):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        PAID = "paid", "Paid"
        FAILED = "failed", "Failed"
        REVERSED = "reversed", "Reversed"
        CANCELLED = "cancelled", "Cancelled"

    ACTIVE = (Status.PENDING, Status.SENT, Status.PAID)
    DONE = (Status.PAID, Status.FAILED, Status.REVERSED, Status.CANCELLED)

    batch = models.ForeignKey(PaymentBatch, on_delete=models.CASCADE, related_name="items")
    line = models.ForeignKey("payroll.PayrollLine", on_delete=models.PROTECT,
                             related_name="payment_items")
    employee = models.ForeignKey("employees.Employee", on_delete=models.PROTECT,
                                 related_name="payment_items")
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    bank_code = models.CharField(max_length=10)
    bank_name = models.CharField(max_length=100, blank=True)
    account_number = EncryptedTextField()
    account_name = models.CharField(max_length=150, blank=True)
    reference = models.CharField(max_length=60, unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    provider_reference = models.CharField(max_length=100, blank=True)
    provider_status = models.CharField(max_length=40, blank=True)
    failure_reason = models.CharField(max_length=255, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["employee__employee_number"]

    @property
    def masked_account(self) -> str:
        n = self.account_number or ""
        return f"******{n[-4:]}" if len(n) >= 4 else "****"
