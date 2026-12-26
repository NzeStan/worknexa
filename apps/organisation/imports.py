"""Templates for loading a company's structure."""

from __future__ import annotations

from typing import Any

from apps.imports.spec import Column, ImportContext, ImportSpec, register

from .models import Department, Designation, EmploymentCategory, Grade, Location

CODE = Column("code", "Code", required=True, max_length=40, example="ENG",
              help="Short unique code; re-uploading the same code updates the record")
NAME = Column("name", "Name", required=True, max_length=150, example="Engineering")
ACTIVE = Column("is_active", "Active", kind="bool", example="yes",
                help="Leave empty for yes")


class _CodedSpec(ImportSpec):
    model: Any = None
    unique_columns = ("code",)
    extra_columns: tuple[Column, ...] = ()

    def columns(self, ctx: ImportContext | None = None) -> list[Column]:
        return [CODE, NAME, *self.extra_columns, ACTIVE]

    def fields(self, row: dict[str, Any]) -> dict[str, Any]:
        values = {c.name: row.get(c.name) for c in self.extra_columns}
        values = {k: ("" if v is None else v) for k, v in values.items()}
        values["name"] = row["name"]
        values["is_active"] = True if row.get("is_active") is None else row["is_active"]
        return values

    def commit_row(self, row: dict[str, Any], ctx: ImportContext) -> bool:
        _, created = self.model.objects.update_or_create(code=row["code"],
                                                         defaults=self.fields(row))
        return created


@register
class LocationSpec(_CodedSpec):
    key = "locations"
    title = "Locations and work sites"
    description = "Offices, plants and sites where people work."
    model = Location
    extra_columns = (
        Column("address", "Address", example="Plot 5, Trans-Amadi, Port Harcourt"),
        Column("state", "State", example="Rivers", help="Used for PAYE remittance"),
        Column("timezone", "Time zone", example="Africa/Lagos",
               help="Leave empty to use the company time zone"),
    )


@register
class DesignationSpec(_CodedSpec):
    key = "designations"
    title = "Designations and job titles"
    description = "Job titles used in the company."
    model = Designation


@register
class GradeSpec(_CodedSpec):
    key = "grades"
    title = "Grades"
    description = "Grades or levels, lowest first."
    model = Grade
    extra_columns = (Column("level", "Level", kind="int", example="1",
                            help="Number used to sort grades"),)

    def fields(self, row: dict[str, Any]) -> dict[str, Any]:
        values = super().fields(row)
        values["level"] = row.get("level") or 0
        return values


@register
class CategorySpec(_CodedSpec):
    key = "employment_categories"
    title = "Employment categories"
    description = "E.g. permanent, contract, casual, daily-paid."
    model = EmploymentCategory


@register
class DepartmentSpec(_CodedSpec):
    key = "departments"
    title = "Departments"
    description = "Departments and units. A parent code nests a unit under another one."
    model = Department
    extra_columns = (Column("parent_code", "Parent department code", example="",
                            help="Code of the department this one sits under, if any"),)

    def validate(self, row: dict[str, Any], ctx: ImportContext) -> dict[str, str]:
        parent = row.get("parent_code")
        if parent is None:
            return {}
        if parent == row["code"]:
            return {"parent_code": "A department cannot be its own parent"}
        if parent in ctx.file_values("code"):
            return {}
        if not Department.objects.filter(code=parent).exists():
            return {"parent_code": f"No department with code {parent!r}"}
        return {}

    def fields(self, row: dict[str, Any]) -> dict[str, Any]:
        values = super().fields(row)
        values.pop("parent_code", None)
        return values

    def commit_rows(self, rows: list[dict[str, Any]], ctx: ImportContext) -> dict[str, int]:
        counts = super().commit_rows(rows, ctx)  # pass 1: create/update without parents
        from .services import validate_parent

        by_code = {d.code: d for d in Department.objects.all()}
        for row in rows:  # pass 2: link parents (they may be in the same file)
            dept = by_code[row["code"]]
            parent = by_code.get(row["parent_code"]) if row.get("parent_code") else None
            validate_parent(dept, parent)
            if dept.parent_id != (parent.pk if parent else None):
                dept.parent = parent
                dept.save(update_fields=["parent", "updated_at"])
        return counts
