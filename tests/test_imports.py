"""Download template -> fill -> upload -> preview -> commit."""

import io

import pytest
from openpyxl import load_workbook

from apps.core.exceptions import InvalidInput, NotAllowed
from apps.employees.models import CustomFieldDefinition, Employee
from apps.employees.services import current_assignment
from apps.imports import services
from apps.imports.files import meta_line
from apps.imports.spec import specs
from apps.organisation.models import Department
from apps.tenants import context
from tests.conftest import csv_upload

DEPT_META = meta_line(specs.get("departments"))


def test_departments_with_parents_in_the_same_file(company_a):
    company, owner = company_a
    text = (f"{DEPT_META}\ncode,name,parent_code,is_active\n"
            "OPS,Operations,,yes\nSCAF,Scaffolding,OPS,\nRIG,Rigging,OPS,no\n"
            "BAD,,OPS,\nLOOP,Loop,LOOP,\nGHOST,Ghost,NOPE,\nOPS,Duplicate,,\n")
    with context.tenant_context(company):
        batch = services.preview("departments", csv_upload("d.csv", text), by=owner)
        assert len(batch.accepted) == 3
        reasons = {r["row"]: r["errors"] for r in batch.rejected}
        assert "name" in reasons[6]
        assert "parent_code" in reasons[7] and "parent_code" in reasons[8]
        assert "repeats row" in reasons[9]["code"]
        assert Department.objects.count() == 0  # nothing saved before commit
        batch = services.commit(batch, by=owner)
        assert batch.result["created"] == 3
        scaf = Department.objects.get(code="SCAF")
        assert scaf.parent.code == "OPS"
        assert Department.objects.get(code="RIG").is_active is False
        with pytest.raises(NotAllowed):
            services.commit(batch, by=owner)
        # re-upload updates by code
        again = services.preview("departments", csv_upload(
            "d.csv", f"{DEPT_META}\ncode,name\nOPS,Field Operations\n"), by=owner)
        services.commit(again, by=owner)
        assert Department.objects.get(code="OPS").name == "Field Operations"


def test_wrong_or_outdated_templates_are_refused(company_a):
    company, owner = company_a
    with context.tenant_context(company):
        with pytest.raises(InvalidInput, match="outdated|version"):
            services.preview("departments", csv_upload(
                "d.csv", "#worknexa-template=departments;version=0\ncode,name\nA,B\n"), by=owner)
        with pytest.raises(InvalidInput, match="not 'departments'"):
            services.preview("departments", csv_upload(
                "d.csv", "#worknexa-template=grades;version=1\ncode,name\nA,B\n"), by=owner)
        with pytest.raises(InvalidInput, match="Missing columns"):
            services.preview("departments", csv_upload("d.csv", "code\nA\n"), by=owner)


def test_employees_with_supervisors_and_custom_fields(company_a):
    company, owner = company_a
    with context.tenant_context(company):
        Department.objects.create(code="OPS", name="Operations")
        CustomFieldDefinition.objects.create(key="union_number", label="Union number")
        CustomFieldDefinition.objects.create(key="site_badge", label="Site badge",
                                             field_type="choice", choices=["red", "green"])
        text = ("employee_number,first_name,last_name,hire_date,department_code,"
                "supervisor_number,pay_group,cf_union_number,cf_site_badge\n"
                "E2,Bola,Ade,05/01/2026,OPS,E1,daily-site,U-77,green\n"
                "E1,Chi,Eze,2026-01-02,OPS,,monthly,,red\n"
                "E3,Dan,Ola,2026-01-02,NOPE,,,,blue\n")
        batch = services.preview("employees", csv_upload("e.csv", text), by=owner)
        assert len(batch.accepted) == 2
        assert set(batch.rejected[0]["errors"]) == {"department_code", "cf_site_badge"}
        services.commit(batch, by=owner)
        e2 = Employee.objects.get(employee_number="E2")
        a = current_assignment(e2)
        assert a.supervisor.employee_number == "E1"
        assert a.pay_group == "daily-site" and a.department.code == "OPS"
        assert e2.custom_fields == {"union_number": "U-77", "site_badge": "green"}
        assert str(e2.hire_date) == "2026-01-05"


def test_plan_employee_limit(make_company):
    company, owner = make_company("Tiny Co", plan="free")
    rows = "".join(f"E{i},First{i},Last{i},2026-01-01\n" for i in range(11))
    with context.tenant_context(company):
        batch = services.preview("employees", csv_upload(
            "e.csv", "employee_number,first_name,last_name,hire_date\n" + rows), by=owner)
        with pytest.raises(NotAllowed, match="up to 10"):
            services.commit(batch, by=owner)
        assert Employee.objects.count() == 0


def test_template_download_and_xlsx_round_trip(company_a, api):
    company, owner = company_a
    c = api(owner, company)
    r = c.get("/api/v1/import-templates/departments/download/?file_type=xlsx")
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    assert {"Data", "Instructions", "_meta"} <= set(wb.sheetnames)
    data = wb["Data"]
    data.delete_rows(2)
    data.append(["HR", "Human Resources", None, "yes"])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    buf.name = "departments.xlsx"
    r = c.post("/api/v1/imports/", {"template": "departments", "file": buf},
               format="multipart")
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["accepted_count"] == 1 and body["status"] == "preview"
    r = c.post(f"/api/v1/imports/{body['uuid']}/commit/")
    assert r.status_code == 200 and r.json()["status"] == "committed"
    assert c.get("/api/v1/departments/?code=HR").json()["results"][0]["name"] == "Human Resources"
    templates = {t["key"] for t in c.get("/api/v1/import-templates/").json()}
    assert {"departments", "employees", "locations", "grades"} <= templates


def test_errors_file(company_a, api):
    company, owner = company_a
    c = api(owner, company)
    f = csv_upload("d.csv", "code,name\n,No code\n")
    r = c.post("/api/v1/imports/", {"template": "departments", "file": f}, format="multipart")
    errors = c.get(f"/api/v1/imports/{r.json()['uuid']}/errors.csv/")
    assert errors.status_code == 200
    assert "Code is required" in errors.content.decode("utf-8-sig")
