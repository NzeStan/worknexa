"""Upload -> validate every row -> preview -> confirm -> one atomic commit."""

from __future__ import annotations

import csv
import io
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.audit.services import log_action
from apps.core.exceptions import InvalidInput, NotAllowed
from apps.features import services as features
from apps.tenants import context
from apps.tenants.models import Company

from .files import read_upload
from .models import ImportBatch
from .spec import ImportContext, ImportSpec, specs


def get_spec(key: str) -> ImportSpec:
    try:
        spec = specs.get(key)
    except KeyError:
        raise InvalidInput(f"Unknown template {key!r}", code="unknown_template") from None
    if spec.feature:
        features.require(spec.feature)
    return spec


def make_context(by: Any = None) -> ImportContext:
    return ImportContext(company=Company.objects.get(pk=context.require_company_id()), user=by)


def _validate(spec: ImportSpec, raw_rows: list[tuple[int, dict[str, Any]]],
              ctx: ImportContext) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    columns = {c.name: c for c in spec.columns(ctx)}
    cleaned: list[tuple[int, dict[str, Any], dict[str, Any], dict[str, str]]] = []
    for number, raw in raw_rows:
        data: dict[str, Any] = {}
        errors: dict[str, str] = {}
        for name, col in columns.items():
            try:
                data[name] = col.clean(raw.get(name))
            except ValueError as exc:
                errors[name] = f"{col.label} {exc}"
        cleaned.append((number, raw, data, errors))

    ctx.rows = [d for _, _, d, e in cleaned if not e]
    ctx.cache.clear()
    seen: dict[str, dict[Any, int]] = {c: {} for c in spec.unique_columns}
    accepted, rejected = [], []
    for number, raw, data, errors in cleaned:
        for col in spec.unique_columns:
            v = data.get(col)
            if v is None:
                continue
            key = str(v).lower()
            if key in seen[col]:
                errors[col] = f"{columns[col].label} repeats row {seen[col][key]}"
            else:
                seen[col][key] = number
        try:  # report reference problems too, even if a column already failed
            extra = spec.validate(data, ctx)
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            # expected when a column already failed; otherwise never let the row through
            extra = {} if errors else {"_row": f"This row could not be checked ({exc})"}
        for col, message in extra.items():
            errors.setdefault(col, message)
        if errors:
            rejected.append({"row": number, "data": {k: _str(v) for k, v in raw.items()},
                             "errors": errors})
        else:
            accepted.append({"row": number, "data": data})
    return accepted, rejected


def _str(v: Any) -> Any:
    return v if v is None or isinstance(v, (str, int, float, bool)) else str(v)


@transaction.atomic
def preview(spec_key: str, upload: Any, *, by: Any = None) -> ImportBatch:
    spec = get_spec(spec_key)
    meta, header, raw_rows = read_upload(upload)
    if meta.get("key") and meta["key"] != spec.key:
        raise InvalidInput(f"This file is the '{meta['key']}' template, not '{spec.key}'",
                           code="wrong_template")
    if meta.get("version") and meta["version"] != str(spec.version):
        raise InvalidInput(
            f"This template is version {meta['version']}; download the current version "
            f"({spec.version}) and copy your data across", code="outdated_template")
    ctx = make_context(by)
    expected = {c.name for c in spec.columns(ctx)}
    missing = sorted(c.name for c in spec.columns(ctx) if c.required and c.name not in header)
    if missing:
        raise InvalidInput(f"Missing columns: {', '.join(missing)}", code="missing_columns")
    extra = sorted(set(h for h in header if h) - expected)
    accepted, rejected = _validate(spec, raw_rows, ctx)
    batch = ImportBatch.objects.create(
        spec_key=spec.key, spec_version=spec.version,
        filename=getattr(upload, "name", "")[:255], total_rows=len(raw_rows),
        accepted=accepted, rejected=rejected, created_by=by,
        result={"ignored_columns": extra} if extra else {},
    )
    return batch


@transaction.atomic
def commit(batch: ImportBatch, *, by: Any = None) -> ImportBatch:
    batch = ImportBatch.objects.select_for_update().get(pk=batch.pk)
    if batch.status != ImportBatch.Status.PREVIEW:
        raise NotAllowed(f"This import is already {batch.get_status_display().lower()}",
                         code="invalid_transition")
    if not batch.accepted:
        raise NotAllowed("There are no accepted rows to save", code="nothing_to_import")
    spec = get_spec(batch.spec_key)
    if spec.version != batch.spec_version:
        raise NotAllowed("The template changed since this preview; upload the file again",
                         code="outdated_template")
    ctx = make_context(by)
    # Re-validate: data may have changed since the preview.
    accepted, rejected = _validate(spec, [(r["row"], r["data"]) for r in batch.accepted], ctx)
    if rejected:
        raise NotAllowed("Some rows are no longer valid; upload the file again",
                         code="import_outdated", details={"rows": rejected[:200]})
    rows = [r["data"] for r in accepted]
    ctx.rows = rows
    with transaction.atomic():
        counts = spec.commit_rows(rows, ctx)
    batch.status = ImportBatch.Status.COMMITTED
    batch.committed_by, batch.committed_at = by, timezone.now()
    batch.result = {**batch.result, **counts}
    batch.save(update_fields=["status", "committed_by", "committed_at", "result", "updated_at"])
    log_action("import.committed", actor=by, target=batch,
               changes={"template": spec.key, **counts})
    return batch


def discard(batch: ImportBatch, *, by: Any = None) -> ImportBatch:
    if batch.status != ImportBatch.Status.PREVIEW:
        raise NotAllowed("Only a preview can be discarded", code="invalid_transition")
    batch.status = ImportBatch.Status.DISCARDED
    batch.save(update_fields=["status", "updated_at"])
    return batch


def errors_csv(batch: ImportBatch) -> bytes:
    """The rejected rows with an 'errors' column, ready to correct and upload again."""
    spec = specs.get(batch.spec_key)
    names = [c.name for c in spec.columns(make_context())]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["row", *names, "errors"])
    for r in batch.rejected:
        writer.writerow([r["row"], *[r["data"].get(n, "") for n in names],
                         "; ".join(f"{k}: {v}" for k, v in r["errors"].items())])
    return out.getvalue().encode("utf-8-sig")
