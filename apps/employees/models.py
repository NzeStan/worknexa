from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.crypto import EncryptedTextField
from apps.core.models import TimeStampedModel
from apps.tenants.models import TenantOwned


class Employee(TimeStampedModel, TenantOwned):
    """A person employed by the company. Job details live in dated Assignments."""

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended"
        EXITED = "exited", "Exited"

    employee_number = models.CharField(max_length=40)
    first_name = models.CharField(max_length=80)
    last_name = models.CharField(max_length=80)
    other_names = models.CharField(max_length=120, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    gender = models.CharField(max_length=20, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    hire_date = models.DateField(default=timezone.localdate)
    exit_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                             on_delete=models.SET_NULL, related_name="employee_records")
    custom_fields = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["employee_number"]
        constraints = [
            models.UniqueConstraint(fields=["company", "employee_number"],
                                    name="uniq_employee_number"),
            models.UniqueConstraint(fields=["company", "user"], name="uniq_employee_user",
                                    condition=models.Q(user__isnull=False)),
        ]

    def __str__(self) -> str:
        return f"{self.employee_number} {self.full_name}"

    @property
    def full_name(self) -> str:
        return " ".join(p for p in (self.first_name, self.other_names, self.last_name) if p)


class Assignment(TimeStampedModel, TenantOwned):
    """An employee's job from a date: where they sit, who they report to and how they are paid.

    A promotion or transfer is a new Assignment from its date; the old one gets an end date.
    Payroll uses these dates to pro-rate part months.
    """

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="assignments")
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    department = models.ForeignKey("organisation.Department", null=True, blank=True,
                                   on_delete=models.PROTECT, related_name="+")
    location = models.ForeignKey("organisation.Location", null=True, blank=True,
                                 on_delete=models.PROTECT, related_name="+")
    designation = models.ForeignKey("organisation.Designation", null=True, blank=True,
                                    on_delete=models.PROTECT, related_name="+")
    grade = models.ForeignKey("organisation.Grade", null=True, blank=True,
                              on_delete=models.PROTECT, related_name="+")
    category = models.ForeignKey("organisation.EmploymentCategory", null=True, blank=True,
                                 on_delete=models.PROTECT, related_name="+")
    supervisor = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    pay_group = models.CharField(max_length=60, blank=True,
                                 help_text="Company-defined pay group key, e.g. 'monthly', "
                                 "'daily-site'")
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["employee", "-effective_from"]
        constraints = [models.UniqueConstraint(fields=["employee", "effective_from"],
                                               name="uniq_assignment_date")]

    def groups(self) -> list[str]:
        """Setting-group references for this assignment, most specific first."""
        refs = []
        if self.pay_group:
            refs.append(f"pay_group:{self.pay_group}")
        if self.grade_id:
            refs.append(f"grade:{self.grade.uuid}")
        if self.category_id:
            refs.append(f"category:{self.category.uuid}")
        if self.department_id:
            refs.append(f"department:{self.department.uuid}")
        if self.location_id:
            refs.append(f"location:{self.location.uuid}")
        return refs


class CustomFieldDefinition(TimeStampedModel, TenantOwned):
    """An extra employee field a company adds, e.g. 'Safety induction date' or 'Union number'."""

    class FieldType(models.TextChoices):
        TEXT = "text"
        NUMBER = "number"
        DATE = "date"
        BOOLEAN = "boolean"
        CHOICE = "choice"

    key = models.SlugField(max_length=60)
    label = models.CharField(max_length=120)
    field_type = models.CharField(max_length=10, choices=FieldType.choices,
                                  default=FieldType.TEXT)
    choices = models.JSONField(default=list, blank=True)
    required = models.BooleanField(default=False)
    help_text = models.CharField(max_length=255, blank=True)
    visible_to_employee = models.BooleanField(default=True)
    editable_by_employee = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["order", "label"]
        constraints = [models.UniqueConstraint(fields=["company", "key"],
                                               name="uniq_custom_field_key")]


class BankAccount(TimeStampedModel, TenantOwned):
    """Salary account. The account number is encrypted at rest."""

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="bank_accounts")
    bank_code = models.CharField(max_length=10)
    bank_name = models.CharField(max_length=100, blank=True)
    account_number = EncryptedTextField()
    account_name = models.CharField(max_length=150, blank=True)
    is_primary = models.BooleanField(default=True)
    verified_at = models.DateTimeField(null=True, blank=True,
                                       help_text="When the name enquiry last matched")

    class Meta:
        ordering = ["-is_primary", "-created_at"]

    @property
    def masked_number(self) -> str:
        n = self.account_number or ""
        return f"******{n[-4:]}" if len(n) >= 4 else "****"
