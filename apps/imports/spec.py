"""Import templates: declare columns once, get download, validation, preview and commit.

Every bulk upload in WorkNexa (company structure, employees, later attendance adjustments,
leave balances, pay data) is an ``ImportSpec``. The engine handles files, versions, row
errors, previews and atomic commits; a spec only describes its columns and how to save a row.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from apps.core.registry import Registry

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass(frozen=True)
class Column:
    name: str
    label: str
    kind: str = "str"  # str | int | decimal | date | bool | choice | email
    required: bool = False
    choices: tuple[str, ...] = ()
    help: str = ""
    example: str = ""
    max_length: int | None = None

    def clean(self, raw: Any) -> Any:
        if raw is None or (isinstance(raw, str) and raw.strip() == ""):
            if self.required:
                raise ValueError("is required")
            return None
        if self.kind == "str":
            s = str(raw).strip()
            if self.max_length and len(s) > self.max_length:
                raise ValueError(f"must be at most {self.max_length} characters")
            return s
        if self.kind == "email":
            s = str(raw).strip().lower()
            if not EMAIL.match(s):
                raise ValueError("is not a valid email address")
            return s
        if self.kind == "int":
            if isinstance(raw, float) and raw.is_integer():
                raw = int(raw)
            s = str(raw).strip()
            if not re.fullmatch(r"-?\d+", s):
                raise ValueError("must be a whole number")
            return int(s)
        if self.kind == "decimal":
            try:
                return str(Decimal(str(raw).strip().replace(",", "")))
            except InvalidOperation:
                raise ValueError("must be a number") from None
        if self.kind == "date":
            if isinstance(raw, datetime):
                return raw.date().isoformat()
            if isinstance(raw, date):
                return raw.isoformat()
            s = str(raw).strip()
            for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
                try:
                    return datetime.strptime(s, fmt).date().isoformat()
                except ValueError:
                    continue
            raise ValueError("must be a date like 2026-01-31 or 31/01/2026")
        if self.kind == "bool":
            s = str(raw).strip().lower()
            if s in ("yes", "y", "true", "1"):
                return True
            if s in ("no", "n", "false", "0"):
                return False
            raise ValueError("must be yes or no")
        if self.kind == "choice":
            s = str(raw).strip()
            lookup = {c.lower(): c for c in self.choices}
            if s.lower() not in lookup:
                raise ValueError(f"must be one of: {', '.join(self.choices)}")
            return lookup[s.lower()]
        raise ValueError(f"unknown column kind {self.kind}")


@dataclass
class ImportContext:
    company: Any
    user: Any
    rows: list[dict[str, Any]] = field(default_factory=list)  # cleaned rows of this file
    cache: dict[str, Any] = field(default_factory=dict)

    def file_values(self, column: str) -> set[Any]:
        key = f"file_values:{column}"
        if key not in self.cache:
            self.cache[key] = {r.get(column) for r in self.rows if r.get(column) is not None}
        return self.cache[key]


class ImportSpec:
    key: str = ""
    version: int = 1
    title: str = ""
    description: str = ""
    feature: str | None = None
    unique_columns: tuple[str, ...] = ()  # must not repeat within one file

    def columns(self, ctx: ImportContext | None = None) -> list[Column]:
        raise NotImplementedError

    def validate(self, row: dict[str, Any], ctx: ImportContext) -> dict[str, str]:
        """Extra checks on a cleaned row; return ``{column: message}``."""
        return {}

    def commit_rows(self, rows: list[dict[str, Any]], ctx: ImportContext) -> dict[str, int]:
        created = updated = 0
        for row in rows:
            was_created = self.commit_row(row, ctx)
            created += int(was_created)
            updated += int(not was_created)
        return {"created": created, "updated": updated}

    def commit_row(self, row: dict[str, Any], ctx: ImportContext) -> bool:
        """Save one row; return True if a record was created, False if updated."""
        raise NotImplementedError


specs: Registry[ImportSpec] = Registry("import specs")


def register(spec_cls: type[ImportSpec]) -> type[ImportSpec]:
    specs.register(spec_cls.key, spec_cls())
    return spec_cls
