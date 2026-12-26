"""Building template files and reading uploaded ones (CSV and XLSX)."""

from __future__ import annotations

import csv
import io
from typing import Any

from django.conf import settings

from apps.core.exceptions import InvalidInput

from .spec import ImportContext, ImportSpec

META_PREFIX = "#worknexa-template"


def meta_line(spec: ImportSpec) -> str:
    return f"{META_PREFIX}={spec.key};version={spec.version}"


def build_csv(spec: ImportSpec, ctx: ImportContext | None = None) -> bytes:
    cols = spec.columns(ctx)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([meta_line(spec)])
    writer.writerow([c.name for c in cols])
    writer.writerow([c.example for c in cols])
    return out.getvalue().encode("utf-8-sig")


def build_xlsx(spec: ImportSpec, ctx: ImportContext | None = None) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    cols = spec.columns(ctx)
    wb = Workbook()
    data = wb.active
    data.title = "Data"
    data.append([c.name for c in cols])
    data.append([c.example for c in cols])
    bold = Font(bold=True)
    fill = PatternFill("solid", fgColor="DDEBF7")
    for cell in data[1]:
        cell.font = bold
        cell.fill = fill
    for i, c in enumerate(cols, start=1):
        data.column_dimensions[data.cell(row=1, column=i).column_letter].width = max(
            14, len(c.name) + 4)

    info = wb.create_sheet("Instructions")
    info.append([spec.title])
    info["A1"].font = Font(bold=True, size=14)
    info.append([spec.description])
    info.append(["Fill the Data sheet: one row per record. Replace or delete the example row. "
                 "Keep the column names exactly as they are."])
    info.append([])
    info.append(["Column", "Required", "Accepted values", "Example", "Notes"])
    for cell in info[5]:
        cell.font = bold
    for c in cols:
        accepted = ", ".join(c.choices) if c.choices else {
            "date": "Date, e.g. 2026-01-31 or 31/01/2026", "bool": "yes / no",
            "int": "Whole number", "decimal": "Number", "email": "Email address",
        }.get(c.kind, "Text")
        info.append([c.name, "Yes" if c.required else "No", accepted, c.example,
                     c.help or c.label])
    for col, width in zip("ABCDE", (24, 10, 40, 20, 60), strict=True):
        info.column_dimensions[col].width = width

    meta = wb.create_sheet("_meta")
    meta["A1"] = meta_line(spec)
    meta.sheet_state = "hidden"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _parse_meta(text: str) -> dict[str, str]:
    text = text.strip().lstrip("\ufeff")
    if not text.startswith(META_PREFIX):
        return {}
    parts = dict(p.split("=", 1) for p in text[1:].split(";") if "=" in p)
    return {"key": parts.get("worknexa-template", ""), "version": parts.get("version", "")}


def read_upload(upload: Any) -> tuple[dict[str, str], list[str], list[tuple[int, dict[str, Any]]]]:
    """Return (meta, header, [(row_number, {column: value})]) from a CSV or XLSX upload."""
    name = (getattr(upload, "name", "") or "").lower()
    size = getattr(upload, "size", None)
    if size is not None and size > settings.IMPORT_MAX_BYTES:
        raise InvalidInput("The file is too large", code="file_too_large",
                           details={"max_bytes": settings.IMPORT_MAX_BYTES})
    raw = upload.read()
    if name.endswith(".xlsx"):
        meta, table = _read_xlsx(raw)
    elif name.endswith(".csv"):
        meta, table = _read_csv(raw)
    else:
        raise InvalidInput("Upload a .xlsx or .csv file", code="unsupported_file")
    if not table:
        raise InvalidInput("The file has no header row", code="empty_file")
    header_idx, header = table[0]
    header = [str(h).strip() if h is not None else "" for h in header]
    rows = []
    for number, values in table[1:]:
        if all(v is None or str(v).strip() == "" for v in values):
            continue
        rows.append((number, {h: (values[i] if i < len(values) else None)
                              for i, h in enumerate(header) if h}))
    if len(rows) > settings.IMPORT_MAX_ROWS:
        raise InvalidInput(f"The file has more than {settings.IMPORT_MAX_ROWS} rows",
                           code="too_many_rows")
    return meta, header, rows


def _read_csv(raw: bytes) -> tuple[dict[str, str], list[tuple[int, list[Any]]]]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    meta: dict[str, str] = {}
    table = []
    for number, values in enumerate(csv.reader(io.StringIO(text)), start=1):
        if not meta and not table and values and _parse_meta(values[0]):
            meta = _parse_meta(values[0])
            continue
        table.append((number, values))
    return meta, table


def _read_xlsx(raw: bytes) -> tuple[dict[str, str], list[tuple[int, list[Any]]]]:
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:  # corrupt or not really xlsx
        raise InvalidInput("The Excel file could not be read", code="unreadable_file") from exc
    meta = {}
    if "_meta" in wb.sheetnames:
        meta = _parse_meta(str(wb["_meta"]["A1"].value or ""))
    sheet = wb["Data"] if "Data" in wb.sheetnames else wb.worksheets[0]
    table = [(i, list(r)) for i, r in enumerate(sheet.iter_rows(values_only=True), start=1)]
    wb.close()
    return meta, table
