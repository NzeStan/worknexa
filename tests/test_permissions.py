"""Roles with scopes: company, department, team, self."""

from apps.employees.services import create_employee
from apps.organisation.models import Department
from apps.tenants import context
from tests.conftest import add_member


def _setup(company, owner):
    with context.tenant_context(company):
        ops = Department.objects.create(code="OPS", name="Operations")
        scaf = Department.objects.create(code="SCAF", name="Scaffolding", parent=ops)
        hr = Department.objects.create(code="HR", name="HR")
        lead = create_employee(first_name="Lead", last_name="One", email="lead@example.com",
                               assignment={"department": ops})
        worker = create_employee(first_name="Work", last_name="Er", email="worker@example.com",
                                 assignment={"department": scaf, "supervisor": lead})
        clerk = create_employee(first_name="Cle", last_name="Rk", assignment={"department": hr})
    return ops, scaf, hr, lead, worker, clerk


def _numbers(client):
    return sorted(e["first_name"] for e in client.get("/api/v1/employees/").json()["results"])


def test_scoped_visibility(company_a, api):
    company, owner = company_a
    ops, scaf, hr, lead, worker, clerk = _setup(company, owner)

    lead_user, _ = add_member(company, "lead@example.com", ["Supervisor"])
    worker_user, _ = add_member(company, "worker@example.com", ["Employee"])
    head_user, _ = add_member(company, "head@example.com", ["Department Head"],
                              scope="department", department=ops)
    hr_user, _ = add_member(company, "hr@example.com", ["HR Admin"])
    with context.tenant_context(company):
        from apps.accounts.services import _link_employee

        _link_employee(lead_user)
        _link_employee(worker_user)

    assert _numbers(api(owner, company)) == ["Cle", "Lead", "Work"]
    assert _numbers(api(hr_user, company)) == ["Cle", "Lead", "Work"]
    assert _numbers(api(head_user, company)) == ["Lead", "Work"]  # OPS and its sub-department
    assert _numbers(api(lead_user, company)) == ["Lead", "Work"]  # self + team
    assert _numbers(api(worker_user, company)) == ["Work"]         # self only

    w = api(worker_user, company)
    assert w.get(f"/api/v1/employees/{clerk.uuid}/").status_code == 404
    assert w.patch(f"/api/v1/employees/{worker.uuid}/", {"first_name": "Me"},
                   format="json").status_code == 403
    assert w.get("/api/v1/settings/").status_code == 403
    assert api(hr_user, company).patch(f"/api/v1/employees/{worker.uuid}/",
                                       {"first_name": "Worker"}, format="json").status_code == 200


def test_roles_are_editable_but_starter_roles_not_deletable(company_a, api):
    company, owner = company_a
    c = api(owner, company)
    roles = {r["name"]: r for r in c.get("/api/v1/roles/").json()["results"]}
    assert {"Company Owner", "HR Admin", "Payroll Admin", "Finance Approver", "Department Head",
            "Supervisor", "Employee"} <= set(roles)
    r = c.patch(f"/api/v1/roles/{roles['Employee']['uuid']}/",
                {"permissions": ["company.view", "employees.view", "audit.view"]},
                format="json")
    assert r.status_code == 200
    assert c.delete(f"/api/v1/roles/{roles['Employee']['uuid']}/").status_code == 409
    r = c.post("/api/v1/roles/", {"name": "Site Clerk", "permissions": ["made.up"]},
               format="json")
    assert r.status_code == 400
    r = c.post("/api/v1/roles/", {"name": "Site Clerk", "permissions": ["employees.view"],
                                  "default_scope": "department"}, format="json")
    assert r.status_code == 201


def test_undeclared_actions_fail_closed(rf, company_a):
    from types import SimpleNamespace

    from apps.permissions.drf import CompanyPermission

    company, owner = company_a
    from apps.accounts.models import Membership

    request = rf.post("/x")
    request.membership = Membership.objects.get(user=owner)
    view = SimpleNamespace(action="something_new", permission_map={"list": "employees.view"})
    assert CompanyPermission().has_permission(request, view) is False
    view.permission_map = {"something_new": None}
    assert CompanyPermission().has_permission(request, view) is True


def test_member_level_endpoints(company_a, api):
    company, _ = company_a
    user, _ = add_member(company, "staff@example.com", ["Employee"])
    c = api(user, company)
    assert c.get("/api/v1/inbox/").status_code == 200
    r = c.put("/api/v1/notification-preferences/", {"whatsapp": False}, format="json")
    assert r.status_code == 200 and r.json()["whatsapp"] is False
    assert c.get("/api/v1/audit-log/").status_code == 403
