"""Company data must never leak between companies: ORM, database and API."""

from __future__ import annotations

import pytest
from django.db import connection

from apps.core.exceptions import InvalidInput, TenantContextMissing
from apps.organisation.models import Department
from apps.tenants import context
from apps.tenants.rls import missing_rls, tenant_tables


def test_manager_fails_closed_without_company(company_a):
    with pytest.raises(TenantContextMissing):
        list(Department.objects.all())


def test_manager_scopes_to_current_company(company_a, company_b):
    a, b = company_a[0], company_b[0]
    with context.tenant_context(a):
        Department.objects.create(code="ENG", name="Engineering")
    with context.tenant_context(b):
        Department.objects.create(code="OPS", name="Operations")
        assert list(Department.objects.values_list("code", flat=True)) == ["OPS"]
    with context.platform_context():
        assert Department.objects.count() == 2


def test_cannot_write_for_another_company(company_a, company_b):
    a, b = company_a[0], company_b[0]
    with context.tenant_context(a):
        dept = Department.objects.create(code="ENG", name="Engineering")
    with context.tenant_context(b), pytest.raises(InvalidInput):
        Department(company=a, code="X", name="X").save()
    with context.tenant_context(a):
        dept.company_id = b.pk
        with pytest.raises(InvalidInput):
            dept.save()


@pytest.mark.postgres
def test_rls_blocks_raw_sql_across_companies(company_a, company_b):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL only")
    a, b = company_a[0], company_b[0]
    with context.tenant_context(a):
        Department.objects.create(code="ENG", name="Engineering")
    table = Department._meta.db_table
    with context.tenant_context(b), connection.cursor() as cursor:
        cursor.execute(f"SELECT count(*) FROM {table}")  # no WHERE clause at all
        assert cursor.fetchone()[0] == 0
    with connection.cursor() as cursor:  # no context: nothing visible
        cursor.execute(f"SELECT count(*) FROM {table}")
        assert cursor.fetchone()[0] == 0


@pytest.mark.postgres
def test_every_company_table_has_rls():
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL only")
    assert len(tenant_tables()) >= 20
    assert missing_rls() == []


def test_api_never_shows_another_companys_records(company_a, company_b, api):
    (a, owner_a), (b, owner_b) = company_a, company_b
    ca, cb = api(owner_a, a), api(owner_b, b)
    r = ca.post("/api/v1/departments/", {"code": "ENG", "name": "Engineering"}, format="json")
    assert r.status_code == 201, r.content
    dept_uuid = r.json()["uuid"]
    r = ca.post("/api/v1/employees/", {"first_name": "Ada", "last_name": "Obi",
                                       "hire_date": "2026-01-05"}, format="json")
    assert r.status_code == 201, r.content
    emp_uuid = r.json()["uuid"]

    assert cb.get("/api/v1/departments/").json()["results"] == []
    assert cb.get(f"/api/v1/departments/{dept_uuid}/").status_code == 404
    assert cb.get(f"/api/v1/employees/{emp_uuid}/").status_code == 404
    assert cb.patch(f"/api/v1/employees/{emp_uuid}/", {"first_name": "X"},
                    format="json").status_code == 404
    # B cannot point its own records at A's department either
    r = cb.post("/api/v1/employees/", {"first_name": "Bo", "last_name": "Ade",
                                       "hire_date": "2026-01-05",
                                       "assignment": {"effective_from": "2026-01-05",
                                                      "department": dept_uuid}}, format="json")
    assert r.status_code == 400


def test_company_header_must_be_a_membership(company_a, company_b, api):
    (a, owner_a), (b, _) = company_a, company_b
    assert api(owner_a, b).get("/api/v1/company/").status_code == 403
    assert api(owner_a, a).get("/api/v1/company/").json()["name"] == "Alpha Ltd"
    # a single-company user may omit the header
    assert api(owner_a).get("/api/v1/company/").status_code == 200
