"""Checking what a member may do, and over whom."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from apps.core.exceptions import InvalidInput, PermissionRequired

from .models import Role, RoleAssignment
from .registry import (
    PERMISSIONS,
    SCOPE_COMPANY,
    SCOPE_DEPARTMENT,
    SCOPE_SELF,
    SCOPE_TEAM,
    STARTER_ROLES,
)


@dataclass
class Reach:
    """The set of employees a permission reaches. ``everyone`` short-circuits the rest."""

    everyone: bool = False
    department_ids: set[int] = field(default_factory=set)
    team_of: set[int] = field(default_factory=set)  # employee ids whose reports are reached
    self_employee_ids: set[int] = field(default_factory=set)

    @property
    def any(self) -> bool:
        return self.everyone or bool(self.department_ids or self.team_of or self.self_employee_ids)


def _assignments(membership: Any) -> list[RoleAssignment]:
    cache = getattr(membership, "_assignment_cache", None)
    if cache is None:
        cache = list(RoleAssignment.all_objects.select_related("role")
                     .filter(membership=membership, company_id=membership.company_id))
        membership._assignment_cache = cache
    return cache


def reach(membership: Any, code: str) -> Reach:
    if code not in PERMISSIONS:
        raise InvalidInput(f"Unknown permission {code!r}")
    r = Reach()
    if membership is None or not membership.is_active:
        return r
    if membership.is_owner:
        r.everyone = True
        return r
    employee_id = _employee_id(membership)
    for a in _assignments(membership):
        if not a.role.grants(code):
            continue
        if a.scope == SCOPE_COMPANY:
            r.everyone = True
            return r
        if a.scope == SCOPE_DEPARTMENT and a.department_id:
            from apps.organisation.services import department_subtree_ids

            r.department_ids |= department_subtree_ids(a.department_id)
        elif a.scope == SCOPE_TEAM and employee_id:
            r.team_of.add(employee_id)
        elif a.scope == SCOPE_SELF and employee_id:
            r.self_employee_ids.add(employee_id)
    return r


def _employee_id(membership: Any) -> int | None:
    from apps.employees.models import Employee

    if not hasattr(membership, "_employee_id"):
        membership._employee_id = (Employee.all_objects
                                   .filter(company_id=membership.company_id,
                                           user_id=membership.user_id)
                                   .values_list("id", flat=True).first())
    return membership._employee_id


def has_perm(membership: Any, code: str) -> bool:
    """True if the member holds the permission at any scope."""
    return reach(membership, code).any


def has_company_perm(membership: Any, code: str) -> bool:
    """True only if the member holds the permission company-wide."""
    return reach(membership, code).everyone


def require(membership: Any, code: str, *, company_wide: bool = False) -> None:
    ok = has_company_perm(membership, code) if company_wide else has_perm(membership, code)
    if not ok:
        raise PermissionRequired(f"You need the '{code}' permission",
                                 details={"permission": code})


def can_reach_employee(membership: Any, code: str, employee: Any) -> bool:
    r = reach(membership, code)
    if r.everyone:
        return True
    if employee.pk in r.self_employee_ids:
        return True
    from apps.employees.services import current_assignment, is_in_team

    if r.team_of and any(is_in_team(employee, lead_id) for lead_id in r.team_of):
        return True
    if r.department_ids:
        a = current_assignment(employee)
        if a and a.department_id in r.department_ids:
            return True
    return False


def seed_starter_roles(company: Any) -> dict[str, Role]:
    roles = {}
    for name, spec in STARTER_ROLES.items():
        role, _ = Role.all_objects.get_or_create(
            company=company, name=name,
            defaults={"description": spec["description"], "permissions": spec["permissions"],
                      "default_scope": spec["scope"], "is_system": True},
        )
        roles[name] = role
    return roles


def assign_role(membership: Any, role: Role, *, scope: str | None = None,
                department: Any = None) -> RoleAssignment:
    scope = scope or role.default_scope
    if role.company_id != membership.company_id:
        raise InvalidInput("Role belongs to another company", code="company_mismatch")
    if scope == SCOPE_DEPARTMENT and department is None:
        raise InvalidInput("Department scope needs a department", code="department_required")
    if scope != SCOPE_DEPARTMENT:
        department = None
    assignment, _ = RoleAssignment.all_objects.get_or_create(
        company_id=membership.company_id, membership=membership, role=role, scope=scope,
        department=department)
    if hasattr(membership, "_assignment_cache"):
        del membership._assignment_cache
    return assignment
