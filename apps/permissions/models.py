from __future__ import annotations

from django.db import models

from apps.core.exceptions import InvalidInput
from apps.core.models import TimeStampedModel
from apps.tenants.models import TenantOwned

from .registry import PERMISSIONS, SCOPES


class Role(TimeStampedModel, TenantOwned):
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=255, blank=True)
    permissions = models.JSONField(default=list, blank=True,
                                   help_text='Permission codes; ["*"] grants all')
    default_scope = models.CharField(max_length=12, default="company")
    is_system = models.BooleanField(default=False,
                                    help_text="Created at sign-up; editable but not deletable")

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["company", "name"],
                                               name="uniq_role_name")]

    def __str__(self) -> str:
        return self.name

    def clean_permissions(self) -> None:
        unknown = [p for p in self.permissions if p != "*" and p not in PERMISSIONS]
        if unknown:
            raise InvalidInput(f"Unknown permissions: {', '.join(unknown)}",
                               code="unknown_permission")
        if self.default_scope not in SCOPES:
            raise InvalidInput("Unknown scope", code="unknown_scope")

    def grants(self, code: str) -> bool:
        return "*" in self.permissions or code in self.permissions


class RoleAssignment(TimeStampedModel, TenantOwned):
    """A role given to a member, limited to a scope.

    * company: everything in the company
    * department: the given department and its sub-departments
    * team: the member's direct and indirect reports
    * self: only the member's own employee record
    """

    membership = models.ForeignKey("accounts.Membership", on_delete=models.CASCADE,
                                   related_name="role_assignments")
    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name="assignments")
    scope = models.CharField(max_length=12, default="company")
    department = models.ForeignKey("organisation.Department", null=True, blank=True,
                                   on_delete=models.CASCADE, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["membership", "role", "scope", "department"], name="uniq_role_assignment",
            nulls_distinct=False)]
