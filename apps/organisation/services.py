from __future__ import annotations

from typing import Any

from apps.core.exceptions import InvalidInput

from .models import Department


def department_subtree_ids(department_id: int) -> set[int]:
    """The department and all departments below it (iterative, cycle-safe)."""
    result, frontier = {department_id}, {department_id}
    while frontier:
        children = set(Department.all_objects.filter(parent_id__in=frontier)
                       .values_list("id", flat=True)) - result
        result |= children
        frontier = children
    return result


def validate_parent(department: Department, parent: Any) -> None:
    if parent is None:
        return
    if parent.company_id != department.company_id:
        raise InvalidInput("Parent department belongs to another company",
                           code="company_mismatch")
    if department.pk and parent.pk in department_subtree_ids(department.pk):
        raise InvalidInput("A department cannot sit under itself or its own sub-department",
                           code="department_cycle")
