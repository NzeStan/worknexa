"""PostgreSQL row-level security for every company-owned table.

The second wall behind the ORM manager: even raw SQL or a forgotten filter cannot read or write
another company's rows. Policies read two session settings set by ``context._apply_db``:

* ``app.current_company`` - the company id the session acts for
* ``app.bypass_rls`` - ``on`` only inside ``platform_context``

``FORCE ROW LEVEL SECURITY`` makes the policies apply to the table owner too. Superusers always
bypass RLS, so the application must connect as an ordinary role.
"""

from __future__ import annotations

from typing import Any

from django.apps import apps
from django.conf import settings
from django.db import connection

POLICY = "worknexa_company_isolation"
CONDITION = (
    "(current_setting('app.bypass_rls', true) = 'on' "
    "OR company_id::text = current_setting('app.current_company', true))"
)


def tenant_tables() -> list[str]:
    from .models import TenantOwned

    return sorted(
        m._meta.db_table
        for m in apps.get_models()
        if issubclass(m, TenantOwned) and not m._meta.proxy and m._meta.managed
    )


def apply_rls(using: Any = None) -> list[str]:
    if connection.vendor != "postgresql" or not settings.WORKNEXA_ENFORCE_RLS:
        return []
    existing = set(connection.introspection.table_names())
    done = []
    with connection.cursor() as cursor:
        for table in tenant_tables():
            if table not in existing:
                continue
            q = connection.ops.quote_name(table)
            cursor.execute(f"ALTER TABLE {q} ENABLE ROW LEVEL SECURITY")
            cursor.execute(f"ALTER TABLE {q} FORCE ROW LEVEL SECURITY")
            cursor.execute(f"DROP POLICY IF EXISTS {POLICY} ON {q}")
            cursor.execute(
                f"CREATE POLICY {POLICY} ON {q} USING {CONDITION} WITH CHECK {CONDITION}"
            )
            done.append(table)
    return done


def missing_rls() -> list[str]:
    """Existing tenant tables without the policy (used by a test and a system check).

    Tables not created yet are ignored: ``migrate`` runs system checks before it migrates.
    """
    if connection.vendor != "postgresql":
        return []
    existing = set(connection.introspection.table_names())
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename FROM pg_policies WHERE policyname = %s", [POLICY]
        )
        covered = {row[0] for row in cursor.fetchall()}
    return [t for t in tenant_tables() if t in existing and t not in covered]
